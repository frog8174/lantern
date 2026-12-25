"""表格的格子、圖上的標籤，整頁翻譯之後還在不在原位。不用翻譯模型，只看譯文的框會畫在哪裡。

用法：uv run python -m eval.cells <放 PDF 的資料夾>…    結果寫到 eval/results/cells.json

哪裡是表格和圖，聽 PyMuPDF 內建的版面模型的，不聽自己的拆格程式：以前只算「拆出來的格子」，整張沒拆到的表格根本不在分母裡。
它一頁約一秒，認出來的框存在 eval/results/layout-boxes.json，下次直接用。

表格和圖裡要翻的字，一段算一次。在原位：自己一個框；散掉：和左右隔壁的字擠在同一個框，攤成一串字；
留英文：沒送翻，也沒被蓋到；被蓋住：別人的框壓在上面。內文則是看有沒有被誤拆成格子。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

from backend import features, pdf_parse

RESULTS = Path(__file__).parent / "results"


def _sent_061(text: str) -> bool:
    """0.6.1 送翻的條件。"""
    return len(text) >= 4 and len(re.findall(r"[A-Za-z]{2,}", text)) >= 2


def _covers(box, cell) -> bool:
    """框蓋住這一格三成以上。"""
    w, h = pdf_parse._over(box, cell), min(box[3], cell[3]) - max(box[1], cell[1])
    return w > 0 and h > 0 and w * h > .3 * (cell[2] - cell[0]) * (cell[3] - cell[1])


def _pieces(page) -> list[tuple]:
    """頁上印的每一段字：(文字, 框, 字級)。PDF 遇到隔得開的地方就會分段，表格的一格就是一段（換行的格子是幾段）。"""
    out = []
    for ln in (ln for b in page.get_text("dict")["blocks"] for ln in b.get("lines", []) if abs(ln["dir"][1]) < .1):
        text, s = "".join(s["text"] for s in ln["spans"]).strip(), max(ln["spans"], key=lambda s: len(s["text"].strip()))
        if text:
            out.append((text, (ln["bbox"][0], s["origin"][1] - .7 * s["size"], ln["bbox"][2], s["origin"][1] + .2 * s["size"]), s["size"]))
    return out


def score(page, pno: int, boxes: list) -> dict[str, Counter]:
    w, h = page.rect.width, page.rect.height
    word = lambda t: re.sub(r"\W+", "", t)
    drawn = {name: [([b.bbox[0] * w, b.bbox[1] * h, b.bbox[2] * w, b.bbox[3] * h], word(b.text), b.cell) for b in blocks if sent(b.text)] for name, blocks, sent in (
        ("0.6.1", pdf_parse._page_blocks(page, pno), _sent_061), ("現在", pdf_parse._page_blocks(page, pno, cells=True), features._translatable))}
    pieces, out = _pieces(page), {name: Counter() for name in drawn}
    for text, at, size in pieces:
        x, y = (at[0] + at[2]) / 2, (at[1] + at[3]) / 2
        inside = [b for b in boxes if b[1] - 2 <= x <= b[3] + 2 and b[2] - 2 <= y <= b[4] + 2]
        if not inside or not features._translatable(text):
            continue
        box = min(inside, key=lambda b: (b[3] - b[1]) * (b[4] - b[2]))
        beside = [p for p in pieces if abs(p[1][3] - at[3]) < .5 * size and pdf_parse._over(p[1], at) < -.8 * size]
        for name, blocks in drawn.items():
            own = [b for b in blocks if _covers(b[0], at) and word(text) in b[1]]
            if box[0] == "text":
                out[name]["內文誤拆" if any(b[2] for b in own) else "內文"] += 1
            elif any(_covers(b[0], at) for b in blocks if b not in own):
                out[name]["被蓋住"] += 1
            elif not own:
                out[name]["留英文"] += 1
            else:
                out[name]["散掉" if any(_covers(b[0], p[1]) and word(p[0]) in b[1] for b in own for p in beside) else "在原位"] += 1
    return out


def one(job: tuple) -> dict:
    """一篇。boxes：每頁的 [種類, x0, y0, x1, y1]，沒有就問版面模型。"""
    f, boxes = job
    with pymupdf.open(f) as doc:
        if boxes is None:
            from pymupdf import layout  # noqa: F401  載入後 get_layout() 才有結果
            boxes = []
            for page in doc:
                page.get_layout()
                tall = [b for b in page.layout_information or [] if b[4] in ("table", "picture") or b[4] == "text" and b[3] - b[1] > 30]  # 內文只看三行以上的
                boxes.append([[b[4], *(round(float(v)) for v in b[:4])] for b in tall])
        total = {"0.6.1": Counter(), "現在": Counter()}
        for pno, page in enumerate(doc):
            for name, c in score(page, pno, boxes[pno]).items():
                total[name] += c
        return {"pages": len(doc), **total, "boxes": boxes}


def main() -> None:
    files = {hashlib.sha1(f.read_bytes()).hexdigest()[:12]: f for d in sys.argv[1:] for f in sorted(Path(d).glob("*.pdf"))}  # 同一篇放在兩個資料夾只算一次
    saved = RESULTS / "layout-boxes.json"
    known = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}
    with ProcessPoolExecutor(4) as pool:
        papers = dict(zip(files, pool.map(one, [(f, known.get(k)) for k, f in files.items()])))
    saved.write_text(json.dumps(known | {k: p.pop("boxes") for k, p in papers.items()}, separators=(",", ":")) + "\n", encoding="utf-8", newline="\n")
    kinds = ("在原位", "散掉", "留英文", "被蓋住")
    papers = sorted(papers.values(), key=lambda p: -sum(p["現在"][k] for k in kinds))  # 第一篇是全是表格的規格書，格子比其他幾篇加起來還多，分開看才公平
    (RESULTS / "cells.json").write_text(json.dumps(papers, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    for name, some in (("全部", papers), ("不含格子最多的那篇", papers[1:])):
        print(name, len(some), "篇", sum(p["pages"] for p in some), "頁")
        for v in ("0.6.1", "現在"):
            c = sum((p[v] for p in some), Counter())
            n = sum(c[k] for k in kinds)
            print("  ", v, n, "段", {k: c[k] for k in kinds}, f"在原位 {100 * c['在原位'] / n:.1f}%", "內文", c["內文"] + c["內文誤拆"], "誤拆", c["內文誤拆"])


if __name__ == "__main__":
    main()
