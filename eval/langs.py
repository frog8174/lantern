"""每種語言 × 每種任務：有沒有用對語言、混進多少中文字、數字有沒有掉（docs/languages.md）。

    uv run --env-file <.env> python -m eval.langs --paper <id> [--langs ja,ko] [--tasks chat,blocks] [--repeat 2] [--save <檔名>]

用真的模型，會花錢。只讀論文，不寫快取。程式只看得出語言對不對，通不通順要找母語的人看。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
import unicodedata
from contextvars import ContextVar
from pathlib import Path

from backend import config, db, features, lang, llm, pdf_parse

OUT = Path(__file__).parent / "results/raw/langs"
NOW: ContextVar[str] = ContextVar("NOW", default=lang.ZH_TW)
_cfg = llm.current_cfg
llm.current_cfg = lambda cfg=None: {**_cfg(cfg), "target_lang": NOW.get(), "concurrency": 8}

SCRIPT = {"ja": "HIRAGANA KATAKANA CJK", "ko": "HANGUL", "ru": "CYRILLIC", "uk": "CYRILLIC", "ar": "ARABIC", "fa": "ARABIC", "he": "HEBREW",
          "hi": "DEVANAGARI", "bn": "BENGALI", "th": "THAI", "zh-CN": "CJK", "zh-TW": "CJK"}
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")


def strays(text: str, code: str) -> list[str]:
    """不該出現的中文字。日文、簡體、繁體本來就有漢字：只抓那個語言的字集裡沒有的字。"""
    text = re.sub(r"\[\[[^\]]*\]\]|<<[^<>]*>>", "", text)
    charset = {"ja": "cp932", "zh-CN": "gb2312", "zh-TW": "big5"}.get(code)
    if not charset:
        return _HAN.findall(text)
    return [c for run in _HAN.findall(text) for c in run if not _fits(c, charset)]


def _fits(c: str, charset: str) -> bool:
    try:
        return bool(c.encode(charset))
    except UnicodeEncodeError:
        return False


def share(text: str, code: str) -> float:
    """字母裡有多少是這個語言的文字（專有名詞是英文，所以不會是 100%）。"""
    want = SCRIPT.get(code, "LATIN").split()
    letters = [unicodedata.name(c, "").split()[0].split("-")[0] for c in text if c.isalpha()]
    return sum(x in want for x in letters) / max(1, len(letters))


def numbers(text: str) -> set[str]:
    text = re.sub(r"\[[\d,;–\- ]+\]", "", text)  # [10,13,19] 是文獻編號，不是小數
    text = "".join(str(unicodedata.digit(c)) if unicodedata.digit(c, None) is not None else c for c in text)
    return {n.replace(",", ".") for n in re.findall(r"\d+[.,]\d+", text.replace("٫", "."))}


async def _all(stream) -> str:
    return "".join([x async for x in stream if isinstance(x, str)])


QUESTIONS = ["How much less accurate is it than Mask R-CNN, and why is it still worth using?", "What are the limitations of this method?"]


def tasks(paper: dict) -> dict:
    """代號 → 做一次這個任務，回傳寫出來的文字。提示詞和正式的一樣，直接叫 features。"""
    pdf = str(config.DATA_DIR / "pdfs" / f"{paper['id']}.pdf")
    blocks = [{"bbox": b.bbox, "text": b.text, "size": b.size} for i in range(paper["meta"]["num_pages"]) for b in pdf_parse.page_blocks(pdf, i)
              if len(b.text) > 450]
    num = next(iter(paper["meta"]["references"]), "")
    note = [{"id": f"a{i}", "page": 0, "created": i, "kind": "user", "text": b["text"][:200], "comment": ""} for i, b in enumerate(blocks[:4])]
    wiki = {"slug": "leaf-counting", "title": "Leaf counting", "markdown": f"# Leaf counting\n\nCounting leaves. [[paper:{paper['id']}#p1]]", "sources": [paper["id"]]}
    source = f"論文 id：{paper['id']}\n" + features._fence(paper, features._header(paper))

    async def translate() -> str:
        got = [x async for x in features.stream_block_translation(paper, [dict(b) for b in blocks[:4]])]
        assert not [x for x in got if "error" in x], got
        lost = numbers(" ".join(b["text"] for b in blocks[:4])) - numbers(" ".join(x["tr"] for x in got))
        return "\n".join(x["tr"] for x in got) + (f"\n<!--漏數字 {sorted(lost)}-->" if lost else "")

    async def plan() -> str:
        p = await features._wiki_plan(source, [wiki], {})
        return json.dumps([p.get("paper_page"), [{k: v for k, v in c.items() if k != "slug"} for c in p.get("concepts") or []]], ensure_ascii=False)

    async def qa() -> str:
        return json.dumps(await features.wiki_qa_page(QUESTIONS[1], "It cannot tell crops from weeds. [[paper:x#p5]]"), ensure_ascii=False)

    def say(messages, task, **kw):
        return _all(llm.stream_chat(messages, task=task, **kw))
    return {
        **{f"chat{i + 1}": lambda q=q: _all(features.chat_stream(paper, [], q, 0)) for i, q in enumerate(QUESTIONS)},
        "blocks": translate,
        "translate": lambda: say(features.translate_messages(paper, blocks[1]["text"]), "translate"),
        "explain": lambda: say(features.explain_messages(paper, blocks[2]["text"][:300], 0), "explain"),
        "summary": lambda: _summary(paper),
        "cite": lambda: say(features.cite_reason_messages(paper, num, paper["meta"]["references"].get(num, "")), "cite"),
        "note": lambda: say(features.note_draft_messages(paper, note, None), "note"),
        "suggest": lambda: _join(features.suggested_questions(paper)),
        "wiki_plan": plan,
        "wiki_page": lambda: features._wiki_concept(wiki, wiki["slug"], wiki["title"], "It counts leaves.", source, {}),
        "wiki_index": lambda: features._wiki_index([wiki]),
        "wiki_save": qa,
    }


async def _summary(paper: dict) -> str:
    return await _all(llm.stream_chat(await features.summary_messages(paper), task="summary", max_tokens=3000))


async def _join(coro) -> str:
    return "\n".join(await coro)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--paper", required=True)
    ap.add_argument("--langs", default=",".join(c for c in lang.LANGS if c != "zh-TW"))
    ap.add_argument("--tasks", default="")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--save", default="")
    a = ap.parse_args()
    db.init()
    todo, rows, gate, began = tasks(db.get_paper(a.paper)), [], asyncio.Semaphore(10), time.time()
    names = a.tasks.split(",") if a.tasks else list(todo)

    async def one(code: str, name: str) -> None:
        async with gate:
            NOW.set(lang.LANGS[code])
            try:
                text = await todo[name]()
            except Exception as e:
                rows.append({"lang": code, "task": name, "error": f"{type(e).__name__}: {e}"[:200]})
                return
            rows.append({"lang": code, "task": name, "strays": strays(text, code), "share": round(share(text, code), 2), "chars": len(text), "text": text})
            print(".", end="", flush=True)
    await asyncio.gather(*(asyncio.create_task(one(c, n)) for _ in range(a.repeat) for c in a.langs.split(",") for n in names))
    ok = [r for r in rows if "error" not in r]
    print(f"\n{len(rows)} 份，{time.time() - began:.0f} 秒，失敗 {len(rows) - len(ok)}；混進中文字的 {sum(bool(r['strays']) for r in ok)} 份，共 {sum(len(r['strays']) for r in ok)} 處")
    for key, items in (("lang", a.langs.split(",")), ("task", names)):
        print("  " + "  ".join(f"{x} {sum(bool(r['strays']) for r in ok if r[key] == x)}/{sum(r[key] == x for r in ok)}" for x in items))
    for r in rows:
        if r.get("error"):
            print("  失敗", r["lang"], r["task"], r["error"])
        elif r["strays"]:
            print(f"  {r['lang']:<5} {r['task']:<10} {len(r['strays'])} 處：{'、'.join(dict.fromkeys(r['strays']))[:70]}")
        elif r["share"] < .5:
            print(f"  {r['lang']:<5} {r['task']:<10} 語言可能不對：{r['share']:.0%}　{r['text'][:60]!r}")
    if a.save:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f"{a.save}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    asyncio.run(main())
