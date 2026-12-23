"""通知（docs/notify.md）：同一件事只說一次、不外流內容、送不出去會再試。"""
from __future__ import annotations

import asyncio
import http.server
import json
import threading
import time

import pytest

from backend import config, db, notify


@pytest.fixture
def hook(monkeypatch):
    """收訊息的假頻道；got 是收到的文字，status 可以改成 500。"""
    got: list[str] = []

    class H(http.server.BaseHTTPRequestHandler):
        code = 200

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            assert list(body) == ["text"]  # Google Chat 多一個欄位就會拒收
            self.send_response(H.code)
            self.end_headers()
            if H.code == 200:
                got.append(body["text"])

        def log_message(self, *a):
            pass

    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "NOTIFY_URL", f"http://127.0.0.1:{s.server_port}/hook")
    monkeypatch.setattr(notify, "_last", {})
    with db.conn() as c:
        c.execute("DELETE FROM events")
    db.set_state("notify", {"after": time.time() - 1, "said": {}})
    yield got, H
    s.shutdown()
    with db.conn() as c:
        c.execute("DELETE FROM events")
        c.execute("DELETE FROM app_config WHERE key='notify'")


def event(level, msg, task=None, source="lantern.sse"):
    db.add_event(time.time(), level, source, "alice", None, task, msg, None)
    time.sleep(.01)


def test_same_problem_is_said_once_and_leaks_nothing(client, hook, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    got, _ = hook
    for n in range(3):
        event("ERROR", f"stream failed: RateLimitError: paper SECRET-TITLE req_{n}", "chat")
    event("WARNING", "rerank failed")
    client.post("/api/report", json={"text": "我的信箱 a@b.c 打不開"})
    assert asyncio.run(notify.check()) == 2
    assert "chat：RateLimitError，3 次" in got[0] and "有人回報問題" in got[0] and "/console/#issues" in got[0]
    assert not any(x in got[0] for x in ("SECRET", "a@b.c", "alice", "rerank"))
    event("ERROR", "stream failed: RateLimitError: paper OTHER req_9", "chat")
    assert asyncio.run(notify.check()) == 0 and len(got) == 1  # 同一件事 6 小時內不再說

    key = next(i["key"] for i in db.issues() if i["task"] == "chat")
    client.put("/api/console/issues", json={"key": key, "until": time.time()})
    time.sleep(.01)
    event("ERROR", "stream failed: RateLimitError: again req_10", "chat")  # 說處理好了又發生
    assert asyncio.run(notify.check()) == 1 and len(got) == 2
    assert client.post("/api/console/notify-test").json() == {"ok": True} and "測試訊息" in got[2]
    up = client.get("/api/console/pulse").json()["upkeep"]
    assert up["notify"]["on"] and up["backup"] == {"on": False} and up["disk"]["free"] > 0


def test_retries_until_delivered(client, hook):
    got, H = hook
    event("ERROR", "backup failed: OSError: disk", source="lantern.backup")
    H.code = 500
    assert asyncio.run(notify.check()) == 0 and "HTTP 500" in notify.status()["error"]
    H.code = 200
    assert asyncio.run(notify.check()) == 1 and "備份或磁碟：OSError" in got[0] and notify.status()["error"] is None


def test_first_run_does_not_replay_old_events(client, hook):
    got, _ = hook
    event("ERROR", "old: ValueError", "chat")
    db.set_state("notify", {})
    assert asyncio.run(notify.check()) == 0 and not got
    event("ERROR", "new: ValueError", "chat")
    assert asyncio.run(notify.check()) == 1


def test_long_lists_are_cut(hook):
    text = notify.message({f"t{n}：KeyError": 1 for n in range(9)})
    assert "9 件事" in text and "還有 4 件" in text and text.count("•") == 5
