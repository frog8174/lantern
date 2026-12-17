"""管理者：事件、論文診斷、唯讀檢視別人的論文、使用者回報（docs/admin.md）。alice 當管理者，bob 是一般使用者。"""
from __future__ import annotations

import json
import time
import uuid

import pytest

from backend import config, db


def _as_bob(fn):
    from fastapi.testclient import TestClient

    from backend.main import app
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"user_id": "bob"})
        return fn(c)


def _upload(c, path):
    with open(path, "rb") as f:
        r = c.post("/api/papers", files={"file": ("bob.pdf", f, "application/pdf")})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    c.post(f"/api/papers/{pid}/annotations", json={"page": 0, "rects": [], "text": "bob's"})
    return pid


@pytest.fixture(scope="module")
def bob_pid(fake_server, pdfs):
    """bob 自己匯入一篇（整個模組共用）；結束時刪掉，別的測試假設 bob 沒有論文。"""
    pid = _as_bob(lambda c: _upload(c, pdfs["numeric"]))
    yield pid
    assert _as_bob(lambda c: c.delete(f"/api/papers/{pid}").status_code) == 200


@pytest.fixture
def admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})


def test_admin_only(client, bob, bob_pid, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", set())
    for path in ("/api/admin/events", f"/api/admin/papers/{bob_pid}"):
        assert client.get(path).status_code == 403, path
        assert bob.get(path).status_code == 403, path


def test_events_filter(client, admin, bob_pid):
    tag = uuid.uuid4().hex
    db.add_event(time.time(), "ERROR", "lantern.test", "bob", bob_pid, "chat", f"boom {tag}", "Traceback…")
    db.add_event(time.time(), "WARNING", "lantern.test", "bob", bob_pid, None, f"odd {tag}", None)
    db.add_event(time.time(), "ERROR", "lantern.test", "alice", "other", None, f"else {tag}", None)
    rows = [e for e in client.get("/api/admin/events", params={"level": "ERROR", "paper": bob_pid}).json()
            if tag in e["message"]]
    assert [e["message"] for e in rows] == [f"boom {tag}"]
    assert rows[0]["user"] == "bob" and rows[0]["paper_title"] and rows[0]["detail"] == "Traceback…"
    mine = [e["message"] for e in client.get("/api/admin/events", params={"user": "alice", "days": 0}).json()]
    assert f"else {tag}" in mine and f"odd {tag}" not in mine  # days 會被夾到 1
    assert client.get("/api/admin/papers/nope").status_code == 404
    d = client.get(f"/api/admin/papers/{bob_pid}").json()
    assert (d["owner"], d["owner_id"]) == ("bob", "bob") and d["chunks"] > 0 and d["num_pages"] > 0
    assert set(d["cache"]) >= {"summary", "translated_pages"} and isinstance(d["usage"], list)
    assert {f"boom {tag}", f"odd {tag}"} <= {e["message"] for e in d["events"]}


def test_report(client, papers, bob_pid):
    assert client.post("/api/report", json={"text": ""}).status_code == 422
    assert client.post("/api/report", json={"text": "   "}).status_code == 422
    assert client.post("/api/report", json={"text": "x" * 2001}).status_code == 422
    own = papers["numeric"]["id"]
    for pid, want in ((own, own), (bob_pid, None)):  # 別人的論文 id 不附上
        tag = uuid.uuid4().hex
        assert client.post("/api/report", json={"paper_id": pid, "page": 3, "text": f"壞了 {tag}"}).json() == {"ok": True}
        with db.conn() as c:
            e = dict(c.execute("SELECT * FROM events WHERE message=?", (f"壞了 {tag}",)).fetchone())
        assert (e["level"], e["source"], e["user_id"], e["paper_id"]) == ("REPORT", "user.report", "alice", want)
        assert json.loads(e["detail"]) == {"page": 3}


def test_admin_reads_other_paper_read_only(client, bob, bob_pid, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", set())
    assert client.get(f"/api/papers/{bob_pid}").status_code == 404
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    p = client.get(f"/api/papers/{bob_pid}").json()
    assert p["owner"] == "bob"
    assert "owner" not in bob.get(f"/api/papers/{bob_pid}").json()
    assert all(x["id"] != bob_pid for x in client.get("/api/papers").json())  # 論文庫不變
    for path in ("/pdf", "/annotations", "/chat", "/note"):
        assert client.get(f"/api/papers/{bob_pid}{path}").status_code == 200, path
    [a] = client.get(f"/api/papers/{bob_pid}/annotations").json()
    ws = client.post("/api/workspaces", json={"name": "admin ws"}).json()
    blocked = [("POST", f"/api/papers/{bob_pid}/chat", {"question": "hi"}),
               ("DELETE", f"/api/papers/{bob_pid}/chat", None),
               ("POST", f"/api/papers/{bob_pid}/annotations", {"page": 0, "rects": []}),
               ("PATCH", f"/api/annotations/{a['id']}", {"comment": "x"}),
               ("DELETE", f"/api/annotations/{a['id']}", None),
               ("PUT", f"/api/papers/{bob_pid}/note", {"markdown": "x"}),
               ("PATCH", f"/api/papers/{bob_pid}", {"tags": ["x"]}),
               ("DELETE", f"/api/papers/{bob_pid}", None),
               ("POST", f"/api/papers/{bob_pid}/auto-highlight?refresh=true", None),  # 會刪掉擁有者的 auto:* 標註
               ("POST", f"/api/workspaces/{ws['id']}/papers", {"paper_id": bob_pid})]
    for method, path, body in blocked:
        r = client.request(method, path, json=body)
        assert (r.status_code, r.json()["detail"]) == (403, "管理者檢視為唯讀"), (method, path)
    assert bob.get(f"/api/papers/{bob_pid}/annotations").json()[0]["comment"] == ""  # 沒被改到
    client.delete(f"/api/workspaces/{ws['id']}")
