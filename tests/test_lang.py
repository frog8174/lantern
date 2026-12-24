"""回答和翻譯的語言（docs/languages.md）：怎麼決定、各語言分開存。"""
from __future__ import annotations

import asyncio
import re

import pytest

from backend import config, db, features, lang, llm, settings
from tests.conftest import sse

JA, KO = lang.LANGS["ja"], lang.LANGS["ko"]


@pytest.mark.parametrize("header, want", [
    ("zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7", lang.ZH_TW),
    ("en-US,en;q=0.9,zh-TW;q=0.8,zh;q=0.7", lang.ZH_TW),  # 英文版 Windows：論文就是英文，翻成英文沒有用
    ("en-US,en;q=0.9", "English"),
    ("ja", JA), ("zh-CN,zh;q=0.9", "简体中文"), ("zh-Hant-HK", lang.ZH_TW), ("zh", "简体中文"),
    ("en;q=0.5,de-AT;q=0.9,fr;q=0.8", "Deutsch"),  # 看 q，不看先後
    ("sv-SE,sv;q=0.9,en;q=0.8", "English"),  # 沒有瑞典文：退到下一個
    ("", ""), ("*", ""), ("tlh", ""), ("de;q=abc", ""),
])
def test_browser_language(header, want):
    assert lang.from_header(header) == want


def test_every_language_has_its_own_sentence():
    assert lang.NOT_FOUND.keys() == lang.LANGS.keys() and len(set(lang.NOT_FOUND.values())) == len(lang.LANGS) == 23
    assert lang.WIKI.keys() == lang.LANGS.keys() and lang.WRITE.keys() | {"zh-TW"} == lang.LANGS.keys()
    assert [lang.code(n) for n in ("繁體中文", "台灣中文", "日本語", "Klingon")] == ["zh-TW", "zh-TW", "ja", ""]
    assert [lang.wiki(n)[0] for n in ("Deutsch", "Klingon", "粵語")] == ["Startseite", "Home", "首頁"]


@pytest.fixture
def clean():
    old_sys, old_user = db.get_system_config(), db.get_settings("alice")
    yield
    db.set_system_config(old_sys)
    db.set_settings("alice", old_user)


def test_who_decides(client, clean, monkeypatch):
    """自己選的 > 後台設的 > .env > 瀏覽器 > 繁體中文。"""
    def now(**headers):
        return client.get("/api/me/llm", headers=headers).json()
    db.set_system_config({k: v for k, v in db.get_system_config().items() if k != "target_lang"})
    db.set_settings("alice", {})
    assert now()["target_lang"] == lang.ZH_TW and not now()["lang_picked"]
    ko = {"Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"}
    assert now(**ko)["target_lang"] == KO
    assert client.get("/api/console/config", headers=ko).status_code in (200, 403)
    monkeypatch.setattr(config, "TARGET_LANG", "Français")
    assert now(**ko)["target_lang"] == "Français"
    db.set_system_config({**db.get_system_config(), "target_lang": "Deutsch"})
    assert now(**ko)["target_lang"] == "Deutsch"
    assert client.put("/api/me/llm", json={"target_lang": JA}, headers=ko).json()["lang_picked"]
    assert now(**ko)["target_lang"] == JA
    client.put("/api/me/llm", json={"target_lang": ""})  # 改回「自動」
    assert now(**ko)["target_lang"] == "Deutsch"
    assert client.put("/api/me/llm", json={"target_lang": "x" * 61}).status_code == 422
    assert settings.resolve(None)["target_lang"] == "Deutsch"


def test_each_language_keeps_its_own_pages(papers, client, clean):
    """換語言不會看到舊語言的翻譯；換回來也不用重翻。"""
    pid = papers["numeric"]["id"]

    def pick(name):
        assert client.put("/api/me/llm", json={"target_lang": name}).status_code == 200

    def done():
        return next(p for p in client.get("/api/papers").json() if p["id"] == pid)["tr_done"]

    def kinds():
        with db.conn() as c:
            return {r[0] for r in c.execute("SELECT kind FROM cache WHERE paper_id=? AND key='0'", (pid,))}
    pick(lang.ZH_TW)
    sse(client, "POST", f"/api/papers/{pid}/translate-blocks", {"page": 0})
    zh = done()
    assert zh and "block_translation" in kinds()
    pick(JA)
    assert done() == 0 and f"block_translation@{JA}" not in kinds()
    _, _, err = sse(client, "POST", f"/api/papers/{pid}/translate-blocks", {"page": 0})
    assert err is None and done() == 1 and f"block_translation@{JA}" in kinds()
    sse(client, "GET", f"/api/papers/{pid}/summary?refresh=true")
    assert db.cache_get(pid, f"summary@{JA}") and client.get(f"/api/papers/{pid}").json()["summary"]
    assert db.paper_stats(pid)["cache"]["translated_pages"] == zh  # 同一頁翻成兩種語言只算一頁
    old = db.cache_get(pid, "summary")  # 其他測試可能寫過；假模型每次都回一樣的字，要放不同的才看得出拿到哪一份
    db.cache_set(pid, "summary", "中文的摘要")
    pick(lang.ZH_TW)
    assert done() == zh and client.get(f"/api/papers/{pid}").json()["summary"] == "中文的摘要" != db.cache_get(pid, f"summary@{JA}")
    db.cache_set(pid, "summary", old or "")


def test_reparsed_drops_every_language(papers, client):
    pid = papers["numeric"]["id"]
    for k in ("cite_reason", f"cite_reason@{JA}", f"digest@{KO}", f"summary@{KO}"):
        db.cache_set(pid, k, "old", "z")
    db.reparsed(pid, db.get_paper(pid)["meta"])
    assert [bool(db.cache_get(pid, k, "z")) for k in ("cite_reason", f"cite_reason@{JA}", f"digest@{KO}", f"summary@{KO}")] == [False, False, False, True]


@pytest.mark.parametrize("first, again", [
    ("<<0>> A\n\n<<1>> B and C\n\n<<3>> D", ["1", "2"]),  # 把 2 併進 1：兩段都重翻
    ("<<0>> A\n\n<<1>> B", ["1", "2", "3"]),  # 提早停
    ("<<0>> A\n\n<<1>> B\n\n<<2>>\n\n<<3>> D", ["1", "2"]),  # 有標記沒內容
    ("## 自己加的標題\n\nA B C D", ["0", "1", "2", "3"]),  # 整批不寫標記
    ("<<0>> A\n\n<<1>> B\n\n<<2>> C\n\n<<3>> D\n\n<<99>> X", []),
])
def test_skipped_paragraphs_are_translated_again(monkeypatch, first, again):
    """真的 qwen4 在日文、阿拉伯文、俄文、印地文都漏過：漏的那段會一直是英文，還被當成翻完了存起來。"""
    asked = []

    async def stream(messages, **kw):
        ids = re.findall(r"<<(\d+)>>", messages[-1]["content"])
        if len(ids) > 1:
            yield first
            return
        asked.append(ids[0])
        k = int(ids[0])
        yield {0: "## 標題\n\nA", 1: "<<1>> B", 2: ">>2 C", 3: "D"}[k]  # 單獨重翻時也可能不寫標記，或寫壞
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", stream)

    async def go():
        out = {}
        async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": f"some words {k}"} for k in range(4)]):
            out[x["i"]] = x["tr"]
        return out
    assert asyncio.run(go()) == {0: "A", 1: "B", 2: "C", 3: "D"} and asked == again
