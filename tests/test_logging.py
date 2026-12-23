"""日誌：JSON 格式、WARNING 以上進 events 表、沒接住的例外回 500 並留下 traceback。"""
from __future__ import annotations

import json
import logging
import sys
import uuid
from datetime import datetime


def _events(msg_like: str) -> list[dict]:
    from backend import db
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM events WHERE message LIKE ?", (f"%{msg_like}%",))]


def test_warning_goes_to_events_with_context():
    from backend import llm, log, main  # noqa: F401  import main 會建表並呼叫 log.setup()
    log.setup()  # 重複呼叫不能多掛 handler
    assert sum(isinstance(h, log.EventHandler) for h in logging.getLogger().handlers) == 1
    tag = uuid.uuid4().hex
    token = llm.usage_ctx.set(("alice", "p-123"))
    try:
        logging.getLogger("lantern.test").warning("something odd %s", tag)
    finally:
        llm.usage_ctx.reset(token)
    [e] = _events(tag)
    assert (e["level"], e["source"], e["user_id"], e["paper_id"]) == ("WARNING", "lantern.test", "alice", "p-123")
    assert e["detail"] is None
    logging.getLogger("lantern.test").info("not stored %s", tag + "x")
    assert _events(tag + "x") == []


def test_json_line():
    from backend import log
    try:
        1 / 0
    except ZeroDivisionError:
        rec = logging.LogRecord("lantern.test", logging.ERROR, __file__, 1, "boom %s", ("中文",), sys.exc_info())
    out = json.loads(log.JsonFormatter().format(rec))
    assert out["level"] == "ERROR" and out["msg"] == "boom 中文" and out["logger"] == "lantern.test"
    assert datetime.fromisoformat(out["ts"]).tzinfo is not None
    assert "ZeroDivisionError" in out["exc"]


def test_unhandled_exception_500_and_event(fake_server, monkeypatch):
    from fastapi.testclient import TestClient

    from backend import db
    from backend.main import app
    tag = uuid.uuid4().hex

    def boom(*a, **k):
        raise RuntimeError(f"kaboom {tag}")

    monkeypatch.setattr(db, "list_papers", boom)
    with TestClient(app, raise_server_exceptions=False) as c:
        c.post("/api/auth/login", json={"user_id": "alice"})
        r = c.get("/api/papers")
    assert r.status_code == 500 and r.json() == {"detail": "internal error"}
    with db.conn() as cx:
        [e] = [dict(x) for x in cx.execute("SELECT * FROM events WHERE detail LIKE ?", (f"%kaboom {tag}%",))]
    assert e["level"] == "ERROR" and e["source"] == "lantern.http" and "GET /api/papers" in e["message"]
    assert "Traceback" in e["detail"] and "RuntimeError" in e["detail"]
    assert e["user_id"] == "alice"


def test_failed_model_call_records_its_task(client, papers):
    """後台總覽靠 task 說「哪個功能故障中」：真的讓模型呼叫失敗，看有沒有記到。"""
    from backend import db
    from tests.conftest import sse
    old, tag = db.get_system_config(), f"no-such-{uuid.uuid4().hex[:8]}"
    try:
        db.set_system_config({**old, "model": tag})
        _, _, err = sse(client, "POST", f"/api/papers/{papers['numeric']['id']}/explain", {"text": "lantern encoder", "page": 0})
        assert err and tag in err
    finally:
        db.set_system_config(old)
    assert [(e["level"], e["task"], e["user_id"]) for e in _events(tag)] == [("ERROR", "explain", "alice")]
