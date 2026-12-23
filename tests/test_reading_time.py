"""閱讀時間（docs/usage.md）：只記自己的論文、只給自己看，關掉就不記。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from backend import db

T = date.today()


@pytest.fixture(autouse=True)
def clean():
    yield
    with db.conn() as c:
        c.execute("DELETE FROM reading")


def post(c, pid, *spans, day=T):
    return c.post("/api/me/reading", json={"paper_id": pid, "day": day.isoformat(), "spans": [{"page": p, "tr": tr, "secs": s} for p, tr, s in spans]})


def test_reading_is_private_and_optional(client, bob, papers):
    pid = papers["numeric"]["id"]
    assert post(client, pid, (0, False, 60), (0, False, 30), (1, True, 40), (2, False, 4)).status_code == 200
    r = client.get("/api/me/reading").json()
    assert (r["total"], r["papers"], r["pages"]) == (134, 1, 2)  # 第 3 頁只停 4 秒，不算讀過
    assert r["per_page"] == {"all": 65, "orig": 0, "tr": 0}  # 頁數太少不比較原文和譯文
    assert r["daily"] == {T.isoformat(): 134} and (r["streak"], r["best"], r["active"], r["prev"]) == (1, 1, 1, 0)

    post(bob, pid, (0, False, 60))  # 別人的論文：不記
    assert bob.get("/api/me/reading").json()["total"] == 0
    post(client, pid, (0, False, 60), day=T - timedelta(days=9))  # 不是現在的日期：不記
    assert post(client, pid, (0, False, 9999)).status_code == 422
    client.put("/api/me/settings", json={"track_reading": False})
    try:
        post(client, pid, (0, False, 60))
        assert client.get("/api/me/reading").json()["total"] == 134
    finally:
        assert client.put("/api/me/settings", json={"track_reading": True}).json() == {"track_reading": True}


def test_report_adds_up(client, papers):
    a, b = papers["numeric"]["id"], papers["authoryear"]["id"]
    w1, w2 = (client.post("/api/workspaces", json={"name": n}).json()["id"] for n in ("甲", "乙"))
    try:
        for w in (w1, w2):
            db.add_to_workspace(w, a)
        for n in (1, 2, 3, 20, 21, 40):  # 昨天、前天、大前天連續；今天還沒讀
            db.add_reading("alice", a, (T - timedelta(days=n)).isoformat(), [(p, False, 100) for p in range(5)])
        db.add_reading("alice", b, (T - timedelta(days=1)).isoformat(), [(p, True, 50) for p in range(5)])
        r = db.reading_report("alice", 30, T)
        assert r["total"] == 5 * 500 + 250 and (r["streak"], r["best"], r["active"]) == (3, 3, 6)
        assert r["prev"] == 0  # 紀錄不夠長：不和前一個期間比
        assert r["per_page"]["orig"] == 500 and r["per_page"]["tr"] == 50 and r["pages"] == 10
        assert {t["name"]: t["s"] for t in r["topics"]} == {"甲": 1250, "乙": 1250, "未分類": 250}
        assert db.reading_report("alice", 7, T)["prev"] == 0 and db.reading_report("alice", 14, T)["prev"] == 1000
    finally:
        for w in (w1, w2):
            client.delete(f"/api/workspaces/{w}")
