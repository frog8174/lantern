"""換成別的語言，答得一樣準嗎：同一份考題翻成那個語言來問、用那個語言回答，照中文的參考答案評分。docs/languages.md

    DATA_DIR=<資料副本> uv run python -m eval.lang_quality [--langs zh-TW,en,es] [--details 3] [--absent 1] [--whole 1] [--save quality]

考題是 eval/questions.json 的（eval/chat_eval.py 出的）：細節、論文沒寫的、問整篇的；作答、翻譯題目、評分都是後台設定的模型，會花錢。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time

from backend import db, features, lang, llm, reading
from eval import chat_eval
from eval.langs import NOW, OUT


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--langs", default="zh-TW,en,es,de,ko,ar,ja")
    ap.add_argument("--details", type=int, default=3)
    ap.add_argument("--absent", type=int, default=1)
    ap.add_argument("--whole", type=int, default=1, help="問整篇的題目，每篇最多 1 題")
    ap.add_argument("--papers", type=int, default=99)
    ap.add_argument("--save", default="")
    a = ap.parse_args()
    db.init()
    chat_eval.GATE, gate = asyncio.Semaphore(8), asyncio.Semaphore(8)
    qs, rows, began = json.loads(chat_eval.QFILE.read_text(encoding="utf-8")), [], time.time()

    async def one(p: dict, t: dict, code: str) -> None:
        NOW.set(lang.LANGS[code])
        async with gate:
            q = t["q"] if code == "zh-TW" else await llm.complete(
                [{"role": "user", "content": f"Translate this question about a research paper into {lang.LANGS[code]}. Keep names and technical terms. Output only the question.\n\n{t['q']}"}],
                task="eval", max_tokens=400, temperature=0.0)
            t0 = time.monotonic()
            try:
                text = "".join([x async for x in features.chat_stream(p, [], q, None) if isinstance(x, str)])
            except Exception as e:
                rows.append({"lang": code, "type": t["type"], "q": t["q"], "asked": q, "error": f"{type(e).__name__}: {e}"[:200]})
                return
            secs = time.monotonic() - t0
        NOW.set(lang.ZH_TW)  # 評分一律用中文的規則
        mark = await chat_eval.judge(t, None, {"answer": text})
        want = reading._nums(t["answer"]) if t["type"] != "absent" else set()
        mark["nums"] = len(want & reading._claimed(text)) / len(want) if want else None  # 「73,9」也算答到 73.9
        rows.append({"lang": code, "type": t["type"], "paper": p["meta"]["title"][:60], "q": t["q"], "asked": q, "answer": text, "secs": round(secs, 1), **mark})
        print(".", end="", flush=True)
    jobs = [one(p, t, code) for p in chat_eval.papers()[:a.papers] if p["id"] in qs for kind, n in (("local", a.details), ("absent", a.absent), ("global", a.whole))
            for t in [t for t in qs[p["id"]]["turns" if kind == "global" else "singles"] if t["type"] == kind][:n] for code in a.langs.split(",")]
    await asyncio.gather(*(asyncio.create_task(j) for j in jobs))
    print(f"\n{len(rows)} 題，{time.time() - began:.0f} 秒，失敗 {sum('error' in r for r in rows)}")
    if a.save:
        rows.sort(key=lambda r: (a.langs.split(",").index(r["lang"]), r["q"]))
        (OUT / f"{a.save}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("語言   細節題（0–2） 沒寫的題（0–2） 問整篇（0–2） 數字答到 頁碼標對 0 分的題")
    for code in a.langs.split(","):
        r = [r for r in rows if r["lang"] == code and "error" not in r]
        d, n, w = ([x for x in r if x["type"] == k] for k in ("local", "absent", "global"))
        print(f"{code:<6} {chat_eval.mean(x['score'] for x in d)}（{len(d)}）  {chat_eval.mean(x['score'] for x in n)}（{len(n)}）  {chat_eval.mean(x['score'] for x in w)}（{len(w)}）  "
              f"{chat_eval.mean(x['nums'] for x in d)}  {chat_eval.mean(x['page'] for x in d)}  {sum(x['score'] == 0 for x in r)}")


if __name__ == "__main__":
    asyncio.run(main())
