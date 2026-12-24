"""測試 workspace wiki（規格見 docs/wiki.md）。LLM_MOCK：不打模型。"""
from __future__ import annotations

import json

import pytest

from backend import config, db, features, llm, main, prompts
from tests.conftest import sse


def test_wiki_update(client, bob, pdfs, monkeypatch, allow_duplicates):
    monkeypatch.setattr(config, "LLM_MOCK", True)
    w = client.post("/api/workspaces", json={"name": "Wiki"}).json()
    base = f"/api/workspaces/{w['id']}/wiki"
    with open(pdfs["numeric"], "rb") as f:
        pid = client.post("/api/papers", files={"file": ("w.pdf", f, "application/pdf")},
                          data={"workspace": w["id"]}).json()["id"]
    assert client.get(base).json() == {"pages": [], "pending": 1, "running": False}

    _, events, err = sse(client, "POST", base + "/update")
    assert err is None
    steps = [json.loads(e) for e in events]
    assert steps[-1]["done"] == steps[-1]["total"] == 1 and all("msg" in s for s in steps)

    r = client.get(base).json()
    slugs = [p["slug"] for p in r["pages"]]
    assert r["pending"] == 0 and slugs[0] == "index"
    assert {f"paper-{pid}", "mock-concept"} <= set(slugs)
    page = client.get(f"{base}/mock-concept").json()
    assert page["sources"] == [pid] and page["markdown"] and page["updated"]
    assert client.get(f"{base}/index").json()["sources"] == [pid]
    assert client.get(f"{base}/nope").status_code == 404

    _, events, _ = sse(client, "POST", base + "/update")  # 沒有新論文：什麼都不做
    assert [json.loads(e)["total"] for e in events] == [0]
    assert [p["updated"] for p in client.get(base).json()["pages"]] == [p["updated"] for p in r["pages"]]

    assert client.get(base).json()["running"] is False
    steps = main._wiki_jobs[w["id"]] = [{"msg": "x", "done": 0, "total": 1}, None]  # 假裝正在跑
    try:
        assert client.get(base).json()["running"] is True
        _, events, _ = sse(client, "POST", base + "/update")  # 接上同一個進度，不另跑一份
        assert [json.loads(e)["msg"] for e in events] == ["x"] and main._wiki_jobs[w["id"]] is steps
    finally:
        main._wiki_jobs.pop(w["id"], None)

    for path in (base, f"{base}/index"):
        assert bob.get(path).status_code == 404
    assert bob.post(base + "/update").status_code == 404

    client.delete(f"/api/papers/{pid}")
    with db.conn() as c:
        assert not c.execute("SELECT 1 FROM wiki_ingested WHERE paper_id=?", (pid,)).fetchall()
    client.delete(f"/api/workspaces/{w['id']}")
    assert db.wiki_pages(w["id"]) == []


def test_wiki_ask_and_backlinks(client, bob, pdfs, monkeypatch, allow_duplicates):
    monkeypatch.setattr(config, "LLM_MOCK", True)
    w = client.post("/api/workspaces", json={"name": "Ask"}).json()
    ask = f"/api/workspaces/{w['id']}/ask"
    with open(pdfs["numeric"], "rb") as f:
        pid = client.post("/api/papers", files={"file": ("a.pdf", f, "application/pdf")},
                          data={"workspace": w["id"]}).json()["id"]
    assert client.post(ask, json={"question": "q"}).status_code == 400  # wiki 還沒有頁面
    sse(client, "POST", f"/api/workspaces/{w['id']}/wiki/update")

    text, _, err = sse(client, "POST", ask, {"question": "這篇在做什麼？"})
    assert err is None and text
    hist = client.get(ask).json()
    assert [(m["role"], m["content"]) for m in hist] == [("user", "這篇在做什麼？"), ("assistant", text)]
    sse(client, "POST", ask, {"question": "第二題"})
    assert bob.delete(f"{ask}/{hist[0]['id']}").status_code == 404
    assert client.delete(f"{ask}/{hist[0]['id']}").json() == {"ok": True}  # 只刪第一題（問題 + 回答）
    assert [m["content"] for m in client.get(ask).json() if m["role"] == "user"] == ["第二題"]
    assert client.delete(f"{ask}/{hist[0]['id']}").status_code == 404
    assert client.delete(ask).json() == {"ok": True} and client.get(ask).json() == []

    r = client.post(ask + "/save", json={"question": "Q", "answer": f"A [[paper:{pid}#p1]] [[paper:zzz#p2]]"}).json()
    assert r["slug"].startswith("qa-") and r["title"]
    assert client.get(f"/api/workspaces/{w['id']}/wiki/{r['slug']}").json()["sources"] == [pid]

    links = client.get(f"/api/papers/{pid}/wiki").json()
    assert links[0] == {"workspace_id": w["id"], "workspace_name": "Ask", "slug": f"paper-{pid}", "title": "MOCK 論文頁"}
    assert {"index", "mock-concept", r["slug"]} <= {x["slug"] for x in links}

    assert bob.get(f"/api/papers/{pid}/wiki").status_code == 404
    assert bob.get(ask).status_code == 404 and bob.delete(ask).status_code == 404
    assert bob.post(ask, json={"question": "q"}).status_code == 404
    assert bob.post(ask + "/save", json={"question": "q", "answer": "a"}).status_code == 404
    client.delete(f"/api/workspaces/{w['id']}")
    assert db.list_wiki_messages(w["id"]) == [] and client.get(f"/api/papers/{pid}/wiki").json() == []
    client.delete(f"/api/papers/{pid}")


def test_auto_wiki_is_per_workspace(client, papers, monkeypatch):
    import time
    monkeypatch.setattr(config, "LLM_MOCK", True)
    pid = papers["numeric"]["id"]
    off, on = (client.post("/api/workspaces", json={"name": n}).json()["id"] for n in ("Off", "On"))
    rules = client.get(f"/api/workspaces/{on}/wiki-rules").json()
    assert rules == {"length": "mid", "parts": ["def", "use", "compare", "debate"], "note": "", "auto": False}
    assert client.put(f"/api/workspaces/{on}/wiki-rules", json=rules | {"auto": True}).json()["auto"] is True
    for wid in (off, on):
        client.post(f"/api/workspaces/{wid}/papers", json={"paper_id": pid})
    for _ in range(100):  # 背景任務在 app 的事件迴圈裡跑
        if not db.wiki_pending(on) and on not in main._wiki_jobs:
            break
        time.sleep(0.1)
    assert db.wiki_pending(on) == [] and db.wiki_page(on, "index")
    assert db.wiki_pending(off) == [pid] and not db.wiki_pages(off)
    for wid in (off, on):
        client.delete(f"/api/workspaces/{wid}")
    assert db.wiki_rules(on) == {}


@pytest.fixture
def ws(client, papers, monkeypatch):
    """一個已經整理好 Wiki 的研究主題，裡面有兩篇論文。"""
    monkeypatch.setattr(config, "LLM_MOCK", True)
    wid = client.post("/api/workspaces", json={"name": "Edit"}).json()["id"]
    client.post(f"/api/workspaces/{wid}/papers", json={"paper_id": papers["numeric"]["id"]})
    sse(client, "POST", f"/api/workspaces/{wid}/wiki/update")
    client.post(f"/api/workspaces/{wid}/papers", json={"paper_id": papers["authoryear"]["id"]})
    yield wid
    client.delete(f"/api/workspaces/{wid}")


def test_edited_pages_survive_an_update(client, bob, papers, ws):
    url = f"/api/workspaces/{ws}/wiki/mock-concept"
    page, mine = client.get(url).json(), f"我自己寫的 [[paper:{papers['authoryear']['id']}#p1]] [[paper:zzz#p2]]"
    assert page["edited"] is None
    renamed = client.put(url, json={"title": "新名字", "markdown": page["markdown"], "base": page["updated"]}).json()
    assert renamed["title"] == "新名字" and renamed["edited"] is None  # 只改名不算改內容
    assert client.put(url, json={"title": "x", "markdown": "y", "base": page["updated"]}).status_code == 409  # 拿舊的那份來存
    saved = client.put(url, json={"title": "新名字", "markdown": mine, "base": renamed["updated"]}).json()
    assert saved["edited"] and set(saved["sources"]) == {papers["numeric"]["id"], papers["authoryear"]["id"]}  # 不在主題裡的 zzz 不收
    assert [p["slug"] for p in client.get(f"/api/workspaces/{ws}/wiki").json()["pages"] if p["edited"]] == ["mock-concept"]

    saved = client.put(url, json={"title": "新名字", "markdown": "我自己寫的", "base": saved["updated"]}).json()
    with db.conn() as c:  # 當作還沒收過第二篇
        c.execute("UPDATE wiki_pages SET sources=? WHERE workspace_id=? AND slug='mock-concept'", (json.dumps([papers["numeric"]["id"]]), ws))
    sse(client, "POST", f"/api/workspaces/{ws}/wiki/update")
    after = client.get(url).json()
    assert after["markdown"].startswith("我自己寫的\n\n## 新加入的論文\n") and "MOCK 重點" in after["markdown"] and after["edited"]
    assert after["title"] == "新名字" and papers["authoryear"]["id"] in after["sources"]

    vs = client.get(url + "/versions").json()
    assert [v["mine"] for v in vs] == [True, True, False] and vs[-1]["markdown"] == page["markdown"]
    back = client.post(f"{url}/versions/{vs[-1]['id']}/restore").json()
    assert back["markdown"] == page["markdown"] and back["edited"] is None  # 換回 AI 那份，之後照常更新
    assert client.post(f"{url}/versions/999999/restore").status_code == 404
    for n in range(db.WIKI_KEEP + 5):
        db.wiki_save(ws, "mock-concept", "T", f"第 {n} 次", [], mine=True)
    kept = db.wiki_versions(ws, "mock-concept")
    assert len(kept) == db.WIKI_KEEP + 1 and [v["mine"] for v in kept].count(False) == 1  # AI 那份不會被擠掉

    for r in (bob.put(url, json={"title": "x", "markdown": "y", "base": 0}), bob.get(url + "/versions"), bob.delete(url),
              bob.post(url + "/revise", json={"instruction": "x"}), bob.get(f"/api/workspaces/{ws}/wiki-rules"),
              bob.put(f"/api/workspaces/{ws}/wiki-rules", json={})):
        assert r.status_code == 404
    assert client.delete(f"/api/workspaces/{ws}/wiki/index").status_code == 400
    assert client.delete(url).status_code == 200 and client.get(url).status_code == 404 and db.wiki_versions(ws, "mock-concept") == []


def test_an_edit_during_an_update_wins(client, papers, ws, monkeypatch):
    """模型在寫概念頁的時候使用者存了自己的版本：留使用者的，新論文接在後面。"""
    async def slow(old, *a):
        db.wiki_save(ws, "mock-concept", "T", "剛剛存的", old["sources"], mine=True)
        return "模型寫的"
    monkeypatch.setattr(features, "_wiki_concept", slow)
    sse(client, "POST", f"/api/workspaces/{ws}/wiki/update")
    md = db.wiki_page(ws, "mock-concept")["markdown"]
    assert md.startswith("剛剛存的") and "模型寫的" not in md and "MOCK 重點" in md


def test_our_own_headings_follow_the_reader(client, papers, ws, monkeypatch):
    """首頁的名稱和「新加入的論文」是程式寫的，也要是讀者的語言；換過語言也只有一個標題。"""
    a, b = papers["numeric"]["id"], papers["authoryear"]["id"]
    db.wiki_save(ws, "mine", "T", "自己寫的", [], mine=True)
    monkeypatch.setattr(config, "TARGET_LANG", "Deutsch")
    monkeypatch.setattr(db, "get_system_config", lambda get=db.get_system_config: {k: v for k, v in get().items() if k != "target_lang"})
    features._add_to_mine(ws, "mine", a, "A", "eins")
    monkeypatch.setattr(config, "TARGET_LANG", "日本語")
    features._add_to_mine(ws, "mine", b, "B", "二つ")
    md = db.wiki_page(ws, "mine")["markdown"]
    assert md.startswith("自己寫的\n\n## Neu hinzugefügte Artikel\n") and md.count("\n## ") == 1 and "eins" in md and "二つ" in md
    with db.conn() as c:
        c.execute("DELETE FROM wiki_pages WHERE workspace_id=? AND slug='index'", (ws,))
    sse(client, "POST", f"/api/workspaces/{ws}/wiki/update")
    assert db.wiki_page(ws, "index")["title"] == "ホーム"


@pytest.fixture
def sent(monkeypatch):
    """送給模型的訊息，全部接成一段文字。"""
    out: list[str] = []

    async def fake(msgs, **kw):
        out.append(json.dumps(msgs, ensure_ascii=False))
        yield "好"
    monkeypatch.setattr(llm, "stream_chat", fake)
    return out


def test_ask_reads_only_the_picked_papers(client, papers, ws, sent):
    a, b = papers["numeric"]["id"], papers["authoryear"]["id"]
    ask = f"/api/workspaces/{ws}/ask"
    db.wiki_save(ws, f"paper-{a}", "甲頁", "只講甲", [a])
    db.wiki_save(ws, f"paper-{b}", "乙頁", "只講乙", [b])
    db.wiki_save(ws, "mixed", "混合頁", "甲乙都講", [a, b])
    sse(client, "POST", ask, {"question": "全部的問題"})
    assert all(x in sent[-1] for x in ("只講甲", "只講乙", "甲乙都講"))

    sse(client, "POST", ask, {"question": "lantern encoder only", "papers": [b, "nope"]})
    msg = sent[-1]
    assert "只講乙" in msg and f"paper:{b}#" in msg and "這一題只看這幾篇論文" in msg
    assert not any(x in msg for x in ("只講甲", "甲乙都講", f"paper:{a}#", "全部的問題"))  # 別篇的頁面、原文、先前的對話都不給
    sse(client, "POST", ask, {"question": "再問乙", "papers": [b]})
    assert "lantern encoder only" in sent[-1] and "全部的問題" not in sent[-1]
    assert [m["papers"] for m in client.get(ask).json()] == [None, None, [b], None, [b], None]
    assert client.post(ask, json={"question": "q", "papers": ["nope"]}).status_code == 400


def test_revise_sends_the_page_and_its_sources(client, papers, ws, sent):
    a = papers["numeric"]["id"]
    db.wiki_save(ws, "c", "頁名", f"原本的內容 [[paper:{a}#p1]]", [a])
    text, _, err = sse(client, "POST", f"/api/workspaces/{ws}/wiki/c/revise", {"instruction": "加一張比較表"})
    assert err is None and text == "好" and "原本的內容" in sent[-1] and "使用者的要求：加一張比較表" in sent[-1]
    assert db.wiki_page(ws, "c")["markdown"].startswith("原本的內容")  # 採用之前不存


def test_wiki_rules_reach_the_prompt():
    assert "段落：定義、各論文怎麼用、比較、爭議。" in prompts.wiki("wiki_page", {})
    text = prompts.wiki("wiki_page", {"length": "short", "parts": ["ideas", "def"], "note": "以育種的角度寫"})
    assert "段落：定義、可以做的題目。" in text and "每段最多 3 點" in text and "以育種的角度寫" in text


def test_old_automation_settings_move_to_workspaces(client):
    wid = client.post("/api/workspaces", json={"name": "Old"}).json()["id"]
    before = db.get_settings("alice")
    db.set_settings("alice", {**before, "auto_wiki": True, "auto_translate": True})
    db.init()
    try:
        assert db.wiki_rules(wid) == {"auto": True} and db.get_settings("alice") == before
        client.put(f"/api/workspaces/{wid}/wiki-rules", json={"auto": False})
        db.init()
        assert db.wiki_rules(wid)["auto"] is False  # 只搬一次
    finally:
        db.set_settings("alice", before)
        with db.conn() as c:
            c.execute("DELETE FROM wiki_rules")
        client.delete(f"/api/workspaces/{wid}")
