"""聊天每一題附什麼（docs/chat-rag.md）：目前頁只附一次、可以改成一律整篇、附了什麼要存起來。小節的部分在 test_reading.py。"""
from __future__ import annotations

import asyncio

import pytest

from backend import config, db, features, reading, retrieval

PAPER = {"id": "chat-rag-paper", "meta": {"title": "Lantern", "abstract": "A lantern encoder.", "num_pages": 2,
                                          "pages": ["Page one text about the encoder. " * 100, "Page two results. " * 100]}}
HITS = [{"page": 0, "idx": 0, "text": "The lantern encoder uses sparse attention."},
        {"page": 1, "idx": 1, "text": "Accuracy improves by 3 points."}]


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(config, "LLM_CONTEXT_TOKENS", 100_000)  # 測試設定刻意很小；這裡要「全文放得下」
    calls = {"plan": [], "search": []}

    async def plan(history, question, zh=False):
        calls["plan"].append(question)
        return {"query": "lantern encoder drawbacks" if "缺點" in question else question,
                "scope": "global" if "貢獻" in question else "local"}

    async def search(pid, query, k=6, ranked=False):
        calls["search"].append(query)
        return HITS

    monkeypatch.setattr(features, "plan_question", plan)
    monkeypatch.setattr(retrieval, "search", search)
    return calls


def run(history, q, page=None, strategy=None):
    return asyncio.run(features.chat_messages(PAPER, history, q, page, strategy))


def test_current_page_sent_once(fake, monkeypatch):
    monkeypatch.setattr(reading, "BUDGET", 100)  # 短文會直接送整篇；這裡要走小節
    _, ctx = run([], "這頁在說什麼？", page=1)
    assert "=== 第 2 頁 ===" in ctx
    _, again = run([{"role": "user", "content": "q", "ctx": ctx}, {"role": "assistant", "content": "a"}], "還有呢？", page=1)
    assert "=== 第 2 頁 ===" not in again


def test_full_strategy_sends_the_whole_paper(fake):
    _, ctx = run([], "encoder 怎麼運作？", strategy="full")
    assert ctx == features.FULL and not fake["plan"]


def test_endpoint_stores_ctx(papers, client):
    pid = papers["numeric"]["id"]
    client.delete(f"/api/papers/{pid}/chat")
    from tests.conftest import sse
    sse(client, "POST", f"/api/papers/{pid}/chat", {"question": "What is the lantern encoder?", "page": 0})
    hist = db.list_messages(pid, ctx=True)
    assert hist[0]["role"] == "user" and hist[0]["ctx"]           # 附了什麼存起來，下一題才能原樣重組
    assert "ctx" not in client.get(f"/api/papers/{pid}/chat").json()[0]  # 前端拿不到
