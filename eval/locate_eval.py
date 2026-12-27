"""點回答裡的頁碼，亮出的段落和句子對不對。docs/chat-rag.md「引用」

用法：DATA_DIR=<資料副本> uv run python -m eval.locate_eval
- 題目：從 eval/answers.json（chat_eval 的作答）固定抽 240 個引用。前 120 個用來挑門檻，後 120 個只拿來驗證。
- 標準答案：模型看整頁（一行一句）指出是哪幾句，存在 eval/locate_gold.json，重跑只補沒標的；重新作答後要刪掉它。
- 結果寫到 eval/results/locate.json，不含論文文字。會真的呼叫模型，不要指到正式的 DATA_DIR。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
from pathlib import Path
from statistics import median

from backend import db, llm, reading, sentalign
from eval.chat_eval import AFILE, HERE, papers

GOLD, OUT, N = HERE / "locate_gold.json", HERE / "results" / "locate.json", 240
GATE = asyncio.Semaphore(4)


def items() -> list[tuple[str, int, str]]:
    """真實回答裡的引用：(論文, 頁, 頁碼前面那句話)。取句子的方式和前端 showSource() 一樣。"""
    out = []
    for k, tries in json.loads(AFILE.read_text(encoding="utf-8")).items():
        if not k.startswith("reader|"):
            continue
        for x in tries:
            a, start = reading._tidy(x["answer"]), 0
            for m in reading._CITE.finditer(a):
                said = [t.strip() for t in re.split(r"[。！？\n]", reading._CITE.sub("", a[start:m.start()])) if t.strip()]
                start = m.end()
                if said and len(said[-1]) > 8:
                    out.append((k.split("|")[1], int(m[1]) - 1, said[-1][-1500:]))
    random.Random(3).shuffle(out)
    return out[:N]


def page(pid: str, no: int) -> tuple[list[dict], list[tuple[int, str]]]:
    """這一頁的段落，和每一句（含標題、編號）屬於第幾段。"""
    chunks = [c for c in db.load_chunks(pid) if c["page"] == no]
    return chunks, [(i, part[a:b]) for i, c in enumerate(chunks) for part in re.sub(r"\n(?=[a-z])", " ", c["text"]).split("\n")
                    for a, b in sentalign.split_tr(part, [])]


async def label(gold: dict, k: int, pid: str, no: int, claim: str) -> None:
    lines = page(pid, no)[1]
    ask = "\n".join(f"#{i} {s}" for i, (_, s) in enumerate(lines)) + f"""

---
上面是論文一頁的文字，一行一句，表格一列是一行。下面這句話的內容出自哪幾行？
「{claim}」
只列真的寫到這件事的行，最直接的排最前面。只輸出 JSON：{{"ids": [行號], "found": true}}；這一頁沒有就 {{"ids": [], "found": false}}"""
    async with GATE:
        d = await llm.complete_json([{"role": "user", "content": ask}], task="eval", max_tokens=4000)
    gold[str(k)] = [i for i in d.get("ids", []) if isinstance(i, int) and 0 <= i < len(lines)]
    GOLD.write_text(json.dumps(gold), encoding="utf-8")


async def score(k: int, ids: list[int], pid: str, no: int, claim: str) -> dict:
    chunks, lines = page(pid, no)
    async with GATE:
        rects, line = await reading.locate({"id": pid}, no, claim)
    at = {i for i, c in enumerate(chunks) if c["bbox"] == rects}  # 太長的段落切成好幾份，亮的是同一塊
    whole = sum(len(chunks[i]["text"]) for i in at)
    return {"k": k, "paper": pid, "page": no + 1, "gold": ids, "para": bool(at & {lines[i][0] for i in ids}),
            "lit": bool(line), "line": bool(line) and line in {lines[i][1] for i in ids}, "whole": whole, "read": len(line) or whole}


async def main() -> None:
    db.init()
    logging.disable(logging.INFO)
    todo, gold = items(), json.loads(GOLD.read_text(encoding="utf-8")) if GOLD.exists() else {}
    papers()  # 資料副本裡沒有論文就早點失敗
    await asyncio.gather(*(label(gold, k, *it) for k, it in enumerate(todo) if str(k) not in gold), return_exceptions=True)
    rows = await asyncio.gather(*(score(k, gold[str(k)], *it) for k, it in enumerate(todo) if gold.get(str(k))))
    for name, part in (("挑門檻用的", [r for r in rows if r["k"] < N / 2]), ("只拿來驗證的", [r for r in rows if r["k"] >= N / 2]), ("合計", rows)):
        lit = [r for r in part if r["lit"]]
        print(f"{name}：{len(part)} 個引用，段落對 {sum(r['para'] for r in part) / len(part):.1%}；"
              f"亮到句 {len(lit)}（{len(lit) / len(part):.1%}），其中對 {sum(r['line'] for r in lit) / len(lit):.1%}")
    print(f"亮起來要看的字數，中位：整段 {median(r['whole'] for r in rows):.0f}，現在 {median(r['read'] for r in rows):.0f}")
    OUT.write_text("[\n" + ",\n".join(map(json.dumps, rows)) + "\n]\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
