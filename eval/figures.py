"""把 eval/measurements.csv 畫成前後對比圖，另外畫一張驗證流程。結果放 docs/assets/，說明在 docs/evaluation.md。

    uv run python -m eval.figures
改數字只改 CSV，再跑一次；圖裡的字不會自己和文件不一樣。
"""
from __future__ import annotations

import csv
import html
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/assets"
BG, INK, SUB, OLD, NEW, LINE, HOT = "#f6f7f8", "#15181b", "#4b535b", "#b3bcc4", "#0d5688", "#dce1e5", "#b3400f"
FONT = "'Geist','Noto Sans TC','PingFang TC','Microsoft JhengHei',sans-serif"
AREAS = [["回答品質", "提示詞", "安全"], ["很多人同時用", "讀 PDF", "畫面與文字", "其他語言"]]  # 左欄、右欄


def width(s: str, size: float) -> float:
    return sum(size if ord(c) > 255 else size * .56 for c in s)


def text(x, y, s, size=14, fill=INK, weight=400, anchor="start") -> str:
    return f'<text x="{x:.0f}" y="{y:.0f}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}">{html.escape(str(s))}</text>'


def svg(name: str, title: str, desc: str, w: int, h: int, body: list[str]) -> None:
    (OUT / name).write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" aria-labelledby="t d" font-family="{FONT}">'
        f'<title id="t">{html.escape(title)}</title><desc id="d">{html.escape(desc)}</desc>'
        '<defs><marker id="a" markerWidth="8" markerHeight="6" refX="7" refY="3" orient="auto"><path d="M0 0 8 3 0 6z" fill="#4b535b"/></marker></defs>'
        f'<rect width="{w}" height="{h}" fill="{BG}"/>{"".join(body)}</svg>\n', encoding="utf-8", newline="\n")
    print("寫到", OUT / name)


def results() -> None:
    rows = [r for r in csv.DictReader((ROOT / "eval/measurements.csv").open(encoding="utf-8-sig")) if r["畫圖"]]
    W, col, gap, row = 1240, 556, 48, 46
    body = [text(40, 58, "改了什麼，量到什麼", 30, weight=700),
            text(40, 88, "同一種測法，改之前和改之後。每一列各有自己的比例，只比同一列的兩條。", 15, SUB),
            f'<rect x="850" y="47" width="14" height="10" rx="2" fill="{OLD}"/>', text(870, 57, "以前", 14, SUB),
            f'<rect x="920" y="47" width="14" height="10" rx="2" fill="{NEW}"/>', text(940, 57, "現在", 14, SUB),
            text(1000, 57, "↓ 越低越好　↑ 越高越好", 14, SUB)]
    bottom = 0
    for k, areas in enumerate(AREAS):
        x, y = 40 + k * (col + gap), 132
        for area in areas:
            mine = [r for r in rows if r["領域"] == area]
            how = next((r["圖上說明"] for r in mine if r["圖上說明"]), "")
            body += [text(x, y, area, 18, weight=700), text(x + width(area, 18) + 14, y, how, 13, SUB), f'<path d="M{x} {y + 12}h{col}" stroke="{LINE}"/>']
            y += 24
            for r in mine:
                a, b = float(r["以前"]), float(r["現在"])
                top, u = max(a, b) or 1, r["單位"]
                label = r["短名"] + (" ↓" if r["方向"] == "低" else " ↑")
                assert width(label, 14) <= 218, label
                body.append(text(x, y + 22, label, 14))
                for i, (v, raw, c, weight) in enumerate(((a, r["以前"], OLD, 400), (b, r["現在"], NEW, 600))):
                    w = max(2, 220 * v / top)
                    shown = raw if "." in raw else f"{v:,.0f}"
                    body += [f'<rect x="{x + 222}" y="{y + 4 + i * 17}" width="{w:.0f}" height="12" rx="2" fill="{c}"/>',
                             text(x + 222 + w + 8, y + 14 + i * 17, f"{shown}{u if u in ('%',) else ' ' + u}", 13, SUB if i == 0 else INK, weight)]
                y += row
            y += 26
        bottom = max(bottom, y)
    svg("evaluation-results.svg", "改了什麼，量到什麼", "七個領域的前後對比：回答品質、提示詞、安全、很多人同時用、讀 PDF、畫面與文字、其他語言。", W, bottom + 8, body)


GATES = [
    ("自動測試", "每次改完都跑", ["壞掉的 PDF 刪不掉", "改 20 次後，AI 的原稿被擠掉", "還原兩次會蓋掉可以反悔的那份"]),
    ("真的模型", "qwen4，新舊各跑", ["提示詞壓不住簡體字，改用轉換", "假的結束標籤會漏翻半頁"]),
    ("壓測", "30 個假帳號", ["同時存檔有人失敗", "發問被背景工作擋住", "有人上傳時，全站跟著停住"]),
    ("瀏覽器", "照使用者的順序點", ["逾時疊加，實際等了 100 多秒", "太快送出，新問題會不見"]),
    ("看畫面", "淺色、深色、手機；使用者同意才算", ["深色選單黑底黑字", "手機表格擠成一團", "錯誤訊息太囉唆"]),
    ("容器", "升級、退回、換磁碟", ["舊版能接著用新資料庫", "資料碟換掉，0.6 秒還原"]),
]


def process() -> None:
    w, gap, x0 = 180, 16, 40
    body = [text(40, 58, "一項修改怎麼驗證", 30, weight=700), text(40, 88, "用過的六種驗證，和每一種實際抓到、已經修掉的問題。藍點是確認沒問題的。小改動只跑前面幾種。", 15, SUB)]
    for i, (name, how, found) in enumerate(GATES):
        x = x0 + i * (w + gap)
        body.append(f'<rect x="{x}" y="120" width="{w}" height="92" rx="6" fill="#fff" stroke="{INK}" stroke-width="1.2"/>')
        body += [text(x + 14, 148, f"{i + 1}", 14, NEW, 600), text(x + 32, 149, name, 18, weight=700)]
        lines = [how] if width(how, 13) <= w - 28 else how.split("；")
        body += [text(x + 14, 174 + 19 * j, s, 13, SUB) for j, s in enumerate(lines)]
        if i < len(GATES) - 1:
            body.append(f'<path d="M{x + w} 166h{gap - 3}" stroke="{SUB}" stroke-width="1.5" marker-end="url(#a)"/>')
        y = 248
        for s in found:
            parts, cur = [], ""
            for ch in s:  # 每行放得下多少字就放多少
                if width(cur + ch, 14) > w - 18 and ch not in "，。、；":
                    parts.append(cur)
                    cur = ""
                cur += ch
            parts.append(cur)
            body.append(f'<circle cx="{x + 5}" cy="{y - 5}" r="3" fill="{HOT if i < 5 else NEW}"/>')
            body += [text(x + 16, y + 20 * j, p, 14) for j, p in enumerate(parts)]
            y += 20 * len(parts) + 12
    svg("evaluation-process.svg", "一項修改怎麼驗證", "六種驗證：自動測試、真的模型、壓測、瀏覽器、看畫面、容器，以及每一種抓到的問題。", 1240, 384, body)


def table() -> None:
    """docs/evaluation.md 裡的前後對比表。"""
    rows = list(csv.DictReader((ROOT / "eval/measurements.csv").open(encoding="utf-8-sig")))
    md = []
    for area in dict.fromkeys(r["領域"] for r in rows):
        md += [f"### {area}", "| 指標 | 以前 | 現在 | 樣本 | 版本 | 備註 |", "|---|---|---|---|---|---|"]
        md += [f"| {r['指標']} | {r['以前']} {r['單位']} | **{r['現在']} {r['單位']}** | {r['樣本']} | {r['版本']} | {r['備註']} |" for r in rows if r["領域"] == area] + [""]
    f = ROOT / "docs/evaluation.md"
    s = f.read_text(encoding="utf-8")
    a, b = s.index("<!-- 表格開始"), s.index("<!-- 表格結束 -->")
    head = s[a:s.index("-->", a) + 3]
    f.write_text(s[:a] + head + "\n" + "\n".join(md) + s[b:], encoding="utf-8", newline="\n")


if __name__ == "__main__":
    results()
    process()
    table()
