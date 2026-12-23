"""Wiki 問答的評測：把所有論文放進一個研究主題、建好 Wiki，再問三種問題。docs/wiki.md

用法：DATA_DIR=<資料副本> uv run python -m eval.wiki_eval [名稱]
- 細節題和「論文沒有的」沿用 chat_eval 的題目；跨論文的比較題第一次自動出題，存在 questions.json 的 "wiki"。
- Wiki 只建一次（很花時間），作答存在 eval/answers.json，中斷後重跑只補沒做的。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time

from backend import db, features, llm, reading

from .chat_eval import AFILE, GATE, QFILE, ask_json, judge, mean, papers

NAME = "評測用研究主題"
KINDS = {"local": "細節", "cross": "跨論文", "absent": "論文沒有的"}


async def workspace(ps: list[dict]) -> str:
    uid = ps[0]["user_id"]
    wid = next((w["id"] for w in db.list_workspaces(uid) if w["name"] == NAME), None) or db.add_workspace(uid, NAME)
    for p in ps:
        db.add_to_workspace(wid, p["id"])
    if db.wiki_pending(wid):
        async for step in features.update_wiki(wid):
            print(f"  {step['done']}/{step['total']} {step['msg'][:70]}", flush=True)
    return wid


async def cross(a: dict, b: dict) -> dict:
    both = "\n\n".join(f"論文《{p['meta']['title']}》：\n" + await_body for p, await_body in
                       zip((a, b), await asyncio.gather(features._paper_body(a), features._paper_body(b))))
    d = await ask_json(f"{both}\n\n---\n出 1 題要同時看這兩篇才答得出來的比較題（方法、資料、結果或限制的異同），"
                       "用繁體中文，像研究生會問的話，題目要寫出兩篇各在做什麼，讀者才知道是哪兩篇；附 2～4 句參考答案，只寫論文裡有的。"
                       '只輸出 JSON：{"q": "...", "answer": "..."}')
    return {"q": d.get("q"), "answer": d.get("answer"), "pages": [], "type": "cross"}


async def main(name: str) -> None:
    db.init()
    ps = papers()
    qs = json.loads(QFILE.read_text(encoding="utf-8"))
    if "wiki" not in qs:
        qs["wiki"] = [q for q in await asyncio.gather(*(cross(a, b) for a, b in zip(ps, ps[1:] + ps[:1]))) if q["q"] and q["answer"]]
        QFILE.write_text(json.dumps(qs, ensure_ascii=False, indent=1), encoding="utf-8")
    wid = await workspace(ps)
    todo = {f"cross{i}": ("", q) for i, q in enumerate(qs["wiki"])}
    for p in ps:
        single = qs[p["id"]]["singles"]
        for i, q in enumerate([q for q in single if q["type"] == "local"][::2] + [q for q in single if q["type"] == "absent"][:1]):
            todo[f"{p['id']}-{i}"] = (p["id"], q)
    done = json.loads(AFILE.read_text(encoding="utf-8")) if AFILE.exists() else {}

    async def run(key: str, pid: str, q: dict) -> None:
        async with GATE:
            t0 = time.monotonic()
            msgs = await features.wiki_ask_messages(wid, [], q["q"])
            text = await llm.complete(msgs, task="wiki")
            secs = time.monotonic() - t0
        # 換成 chat_eval 認得的頁碼寫法；標到別篇的不算
        plain = re.sub(r"\[\[paper:(\w+)#p(\d+)\]\]", lambda m: f"[p.{m[2]}]" if m[1] == pid else "[別篇]", text)
        read = {m for m in re.findall(r"\[\[paper:(\w+)#p\d+\]\] ", msgs[1]["content"].split("原文段落（", 1)[-1])}
        done[f"wiki-{name}|{key}"] = [{"answer": text, "tokens": sum(reading.tokens(m["content"]) for m in msgs), "secs": round(secs, 1),
                                       "read": pid in read if pid else None, "cites": len(re.findall(r"\[\[paper:\w+#p\d+\]\]", text)),
                                       **await judge(q, None, {"answer": plain}), "type": q["type"], "q": q["q"]}]
    jobs = {k: v for k, v in todo.items() if f"wiki-{name}|{k}" not in done}
    failed = [r for r in await asyncio.gather(*(run(k, *v) for k, v in jobs.items()), return_exceptions=True) if r]
    AFILE.write_text(json.dumps(done, ensure_ascii=False, indent=1), encoding="utf-8")
    r = [done[f"wiki-{name}|{k}"][0] for k in todo if f"wiki-{name}|{k}" in done]
    mid = lambda k: sorted(a[k] for a in r)[len(r) // 2]
    print(f"{name}：{len(r)} 題，失敗 {len(failed)} {failed[:2]}\n平均 {mean(a['score'] for a in r)}",
          "、".join(f"{v} {mean(a['score'] for a in r if a['type'] == k)}（{sum(a['type'] == k for a in r)}）" for k, v in KINDS.items()),
          f"\n數字 {mean(a['nums'] for a in r)}，頁碼 {mean(a['page'] for a in r)}，讀到那篇 {mean(a['read'] for a in r)}，"
          f"引用 {mid('cites')} 個，{mid('tokens'):,} tokens，{mid('secs')} 秒")
    for a in r:
        if a["score"] != 2:
            print(f"- （{a['score']}，讀到那篇：{a['read']}）{a['q'][:60]}：{a['reason'][:160]}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "new"))
