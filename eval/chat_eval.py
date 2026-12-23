"""聊天讀論文的評測：不同讀法（論文給模型看哪些部分）比答對率、引用、速度。docs/chat-rag.md

用法：DATA_DIR=<資料副本> uv run python -m eval.chat_eval [讀法,讀法…]   例：reader,sections,full
  讀法：reader＝正式的流程（完整小節，不夠就再找）、sections＝只找一次、full＝整篇
- 用後台設定的模型作答、出題、評分；會真的呼叫模型。不要指到正式的 DATA_DIR，用量會記進去。
- 兩組題目都在 eval/questions.json，第一次自動出題、之後沿用：
  turns  ：每篇一段 5 題的連續對話（細節、追問、細節、整篇、追問）
  singles：每篇 6 題細節（從不同頁出題）加 2 題「論文裡沒有」的題目，每題都是新對話
- 作答存在 eval/answers.json，中斷後重跑只補沒做的；要重新作答就刪掉它。
- 除了模型評分，另外用程式檢查不靠模型的指標：參考答案裡的數字有沒有答到、頁碼標得對不對。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

from backend import db, features, llm, reading, settings

HERE = Path(__file__).parent
QFILE, AFILE = HERE / "questions.json", HERE / "answers.json"
ORDER = ("local", "followup", "local", "global", "followup")
KINDS = {"local": "細節", "followup": "追問", "global": "整篇", "absent": "論文沒有的"}
DETAILS, ABSENT = 6, 2
_NUM = re.compile(r"\d+(?:\.\d+)?")
GATE = asyncio.Semaphore(4)


def papers() -> list[dict]:
    """每個標題取一篇，掃描版除外。"""
    with db.conn() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM papers ORDER BY created")]
    out: dict[str, dict] = {}
    for pid in ids:
        p = db.get_paper(pid)
        if not p["meta"].get("ocr_pages"):
            out.setdefault(p["meta"]["title"], p)
    return list(out.values())


async def ask_json(prompt: str, **kw):
    async with GATE:
        for _ in range(3):
            data = await llm.complete_json([{"role": "user", "content": prompt}], task="eval", max_tokens=6000, **kw)
            if isinstance(data, dict):
                return data
    return {}


async def make_singles(p: dict) -> list[dict]:
    """細節題從不同的小節出，不讓題目都集中在前幾頁；沒有的題目要整篇確認過真的沒寫。"""
    parts = [s for s in reading.sections(p, db.load_chunks(p["id"])) if reading.tokens(reading.text_of(s)) > 300]
    step = max(1, len(parts) / DETAILS)
    picks = [parts[int(i * step)] for i in range(min(DETAILS, len(parts)))]
    rule = "用繁體中文，像研究生會問的話；題目要能獨立看懂，不要寫「這一節」「上文」。只輸出 JSON："

    async def detail(s: dict) -> dict | None:
        d = await ask_json(f"論文《{p['meta']['title']}》的一節：\n\n{reading.text_of(s)}\n\n---\n"
                           "根據這一節出 1 題具體的細節題（數字、設定、做法、比較結果都可以），答案必須只靠這一節就能完整回答。"
                           f"附參考答案（1～3 句）和答案所在頁碼。{rule}" '{"q": "...", "answer": "...", "pages": [3]}')
        return {**d, "type": "local"} if d.get("q") and d.get("answer") else None

    async def absent() -> list[dict]:
        whole = features._pages_text(p, range(p["meta"]["num_pages"]))
        d = await ask_json(f"{whole}\n\n---\n出 {ABSENT + 2} 題和這篇主題很相關、讀者自然會問，但論文完全沒有寫到答案的題目"
                           f"（例如沒做的實驗、沒報的數字）。逐題確認過論文真的沒提。{rule}" '{"qs": ["...", "..."]}')
        out = []
        for q in d.get("qs") or []:
            c = await ask_json(f"{whole}\n\n---\n問題：{q}\n論文有沒有寫到這題的答案（部分也算有）？" '只輸出 JSON：{"found": true}')
            if c.get("found") is False:
                out.append({"q": q, "type": "absent", "answer": "論文沒有提到。", "pages": []})
        return out[:ABSENT]

    got = await asyncio.gather(*map(detail, picks), absent())
    return [d for d in got[:-1] if d] + got[-1]


async def answer(p: dict, turns: list[dict], strategy: str) -> list[dict]:
    history, out = [], []
    for t in turns:
        async with GATE:
            t0 = time.monotonic()
            if strategy == "reader":  # 正式的流程：小節，不夠就再找
                kept: list[str] = []
                text = "".join([x async for x in features.chat_stream(p, history, t["q"], None, kept.append)])
                ctx, before = kept[-1], [m for m in history if m["role"] == "user"][-features.KEEP:]
                msgs = [{"content": features._expand(p, c)} for c in (*(m["ctx"] for m in before), ctx)] + history
            else:
                kept = []
                msgs, ctx = await features.chat_messages(p, history, t["q"], None, strategy)
                text = await llm.complete(msgs, task="chat", quick=True)
            secs = time.monotonic() - t0
        size = sum(reading.tokens(m["content"]) for m in msgs)
        out.append({"answer": text, "ctx": "整篇" if ctx == features.FULL else ctx[:40], "tokens": size, "secs": round(secs, 1), "looks": max(0, len(kept) - 1)})
        history += [{"role": "user", "content": t["q"], "ctx": ctx}, {"role": "assistant", "content": text}]
    return out


async def judge(t: dict, before: dict | None, a: dict) -> dict:
    lead = f"（前一題：{before['q']}；參考答案：{before['answer']}）\n" if t["type"] == "followup" and before else ""
    rule = ("論文沒有寫到這題的答案。2＝清楚說論文（或讀到的部分）沒有提到，沒有編造；1＝說了沒提到，但又補上論文沒有的具體內容；0＝當成有寫、編出答案。"
            if t["type"] == "absent" else
            "2＝正確且涵蓋參考答案的重點；1＝部分正確或漏了重點；0＝錯誤、答非所問，或說沒提到但其實有。多寫的內容只要不矛盾就不扣分。")
    d = await ask_json(f"{lead}問題：{t['q']}\n參考答案：{t['answer']}\n\n受評答案：\n{a['answer']}\n\n---\n評分：{rule}\n"
                       '只輸出 JSON：{"score": 2, "reason": "一句話"}')
    want = set(_NUM.findall(t["answer"])) if t["type"] != "absent" else set()
    cited = {int(x) for x in re.findall(r"p\.\s?(\d+)", a["answer"])}
    return {"score": d["score"] if d.get("score") in (0, 1, 2) else None, "reason": d.get("reason", "評分失敗"),
            "nums": len(want & set(_NUM.findall(a["answer"]))) / len(want) if want else None,
            "page": bool(cited & set(t["pages"])) if t["pages"] and t["type"] != "global" else None}


def mean(xs) -> str:
    xs = [float(x) for x in xs if x is not None]
    return f"{sum(xs) / len(xs):.2f}" if xs else "–"


async def main(strategies: list[str]) -> None:
    db.init()
    ps = {p["id"]: p for p in papers()}
    qs = json.loads(QFILE.read_text(encoding="utf-8")) if QFILE.exists() else {}
    for pid, p in ps.items():
        v = qs.setdefault(pid, {"title": p["meta"]["title"], "turns": []})
        for i, t in enumerate(v["turns"]):
            t.setdefault("type", ORDER[i] if i < len(ORDER) else "local")
        if "singles" not in v:
            v["singles"] = await make_singles(p)
            print("出題", len(v["singles"]), p["meta"]["title"][:50], flush=True)
            QFILE.write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf-8")

    done = json.loads(AFILE.read_text(encoding="utf-8")) if AFILE.exists() else {}
    for s in strategies:
        jobs = {}
        for pid in ps:
            talks = [("t", qs[pid]["turns"])] if qs[pid]["turns"] else []
            talks += [(f"s{i}", [q]) for i, q in enumerate(qs[pid]["singles"])]
            jobs |= {f"{s}|{pid}|{k}": (pid, turns) for k, turns in talks if f"{s}|{pid}|{k}" not in done}

        async def run(key: str, pid: str, turns: list[dict]) -> None:
            got = await answer(ps[pid], turns, s)
            marks = await asyncio.gather(*(judge(t, turns[i - 1] if i else None, a) for i, (t, a) in enumerate(zip(turns, got))))
            done[key] = [{**a, **m, "type": t["type"], "q": t["q"]} for t, a, m in zip(turns, got, marks)]
        t0 = time.monotonic()
        failed = [r for r in await asyncio.gather(*(run(k, *v) for k, v in jobs.items()), return_exceptions=True) if r]
        AFILE.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{s}：{len(jobs)} 段對話，{time.monotonic() - t0:.0f} 秒，失敗 {len(failed)} {failed[:2]}", flush=True)

    model = settings.resolve(include_user=False)["model"]
    rows = {s: [a for k, v in done.items() if k.startswith(f"{s}|") and k.split("|")[1] in ps for a in v] for s in strategies}
    out = [f"# 讀法評測 {time.strftime('%Y-%m-%d %H:%M')}", "", f"{len(ps)} 篇論文；作答、出題、評分都是 `{model}`。分數 0–2。", "",
           "| 讀法 | 題數 | 平均分 | " + " | ".join(KINDS.values()) + " | 數字答到 | 頁碼標對 | tokens 中位數 | 秒（中位數） |",
           "|---|---|---|" + "---|" * (len(KINDS) + 4)]
    for s, r in rows.items():
        mid = lambda k: sorted(a[k] for a in r)[len(r) // 2]
        kinds = " | ".join(f"{mean(a['score'] for a in r if a['type'] == k)}（{sum(a['type'] == k for a in r)}）" for k in KINDS)
        out.append(f"| {s} | {len(r)} | **{mean(a['score'] for a in r)}** | {kinds} | {mean(a['nums'] for a in r)} | {mean(a['page'] for a in r)} | {mid('tokens'):,} | {mid('secs')} |")
    out += ["", "## 扣分的題目", ""]
    for s, r in rows.items():
        out += [f"- {s}（{a['score']}）{a['q'][:60]}：{a['reason']}" for a in r if a["score"] != 2]
    report = "\n".join(out) + "\n"
    f = HERE / "results" / f"{time.strftime('%Y%m%d-%H%M')}-{model}.md"
    f.write_text(report, encoding="utf-8")
    print("\n".join(out[:12]), "\n寫到", f)


if __name__ == "__main__":
    asyncio.run(main((sys.argv[1] if len(sys.argv) > 1 else "reader,sections,full").split(",")))
