"""Step 2 測試：local / password 登入模式、BYOK API、SSRF 防護、Console 管理端點。"""
from __future__ import annotations

import json
import time
import uuid

from fastapi.testclient import TestClient

from backend import config, db
from backend.main import app
from tests import fake_api
from tests.conftest import PORT, sse


def test_health_anonymous_is_lightweight(fake_server):
    fake_api.calls.clear()
    with TestClient(app) as anon:
        r = anon.get("/api/health")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True and "tasks" not in body and "llm" not in body
    assert fake_api.calls == []


def test_local_mode_auto_login_and_admin(fake_server, monkeypatch):
    monkeypatch.setattr(config, "AUTH_MODE", "local")
    with TestClient(app) as c:
        assert c.get("/api/auth/config").json() == {"mode": "local", "version": config.VERSION}
        me = c.get("/api/me").json()
        assert me["id"] == config.LOCAL_USER_ID and me["admin"] is True
        ov = c.get("/api/console/overview").json()
        assert ov["auth_mode"] == "local" and ov["users_count"] >= 1


def test_local_mode_single_settings_layer(fake_server, monkeypatch):
    """個人版只有系統層：舊使用者層設定搬進系統層、之後 /api/me/llm 不能寫、resolve 不看使用者層。"""
    from backend import crypto, settings
    old_sys, uid = db.get_system_config(), config.LOCAL_USER_ID
    monkeypatch.setattr(config, "AUTH_MODE", "local")
    try:
        db.set_system_config({"model": "sys-model", "target_lang": "English"})
        with TestClient(app) as c:
            c.get("/api/me")  # 建立 local 使用者
            enc = crypto.pack_secrets({"api_key": "sk-user"}, {})["api_key"]
            db.set_settings(uid, {"auto_translate": True, "target_lang": "日本語",
                                  "llm": {"enabled": True, "model": "user-model", "api_key": enc, "fast_model": ""}})
            settings.migrate_local_user_llm()
            sys_cfg = db.get_system_config()
            assert sys_cfg["model"] == "user-model" and sys_cfg["target_lang"] == "日本語"
            assert crypto.decrypt(sys_cfg["api_key"]) == "sk-user" and "fast_model" not in sys_cfg
            assert db.get_settings(uid) == {"auto_translate": True}
            settings.migrate_local_user_llm()  # 再跑一次不會動
            assert db.get_system_config() == sys_cfg

            db.set_settings(uid, {"llm": {"enabled": True, "model": "stale"}})
            assert settings.resolve(uid)["model"] == "user-model"
            assert c.put("/api/me/llm", json={"target_lang": "English", "llm": {"enabled": True}}).status_code == 400
            assert c.put("/api/me/llm", json={"target_lang": "한국어"}).json()["target_lang"] == "한국어"  # 語言例外：閱讀頁上就能換
            assert db.get_system_config() == {**sys_cfg, "target_lang": "한국어"}
    finally:
        db.set_system_config(old_sys)
        db.set_settings(uid, {})


def test_password_auth_lifecycle_and_console_users(fake_server, monkeypatch):
    old_sys = db.get_system_config()
    monkeypatch.setattr(config, "AUTH_MODE", "password")
    monkeypatch.setattr(config, "ADMIN_USERS", set())
    u_admin = f"adm_{uuid.uuid4().hex[:6]}"
    u_bob = f"usr_{uuid.uuid4().hex[:6]}"
    created_ids: list[str] = []
    try:
        db.set_system_config({**old_sys, "allow_signup": False})
        with TestClient(app) as c:
            cfg = c.get("/api/auth/config").json()
            assert cfg["mode"] == "password" and cfg["needs_setup"] is True and cfg["allow_signup"] is False

            # 初始化第一個管理員
            r = c.post("/api/auth/setup", json={
                "username": u_admin, "name": "Admin User", "email": f"{u_admin}@example.com", "password": "pw-admin-123"
            })
            assert r.status_code == 200 and r.json()["admin"] is True
            created_ids.append(u_admin)
            assert c.get("/api/auth/config").json()["needs_setup"] is False

            # 不可重複 setup
            assert c.post("/api/auth/setup", json={
                "username": "x", "name": "X", "password": "pw-admin-123"
            }).status_code == 409

            # 未開放註冊時回 403
            assert c.post("/api/auth/register", json={
                "username": u_bob, "name": "Bob", "password": "pw-user-123"
            }).status_code == 403

            # 禁止自己把自己停用、降權或刪除
            assert c.patch(f"/api/console/users/{u_admin}", json={"disabled": True}).status_code == 400
            assert c.patch(f"/api/console/users/{u_admin}", json={"role": "user"}).status_code == 400
            assert c.delete(f"/api/console/users/{u_admin}").status_code == 400

            # Console 開啟註冊並建立使用者
            assert c.put("/api/console/config", json={"allow_signup": True}).status_code == 200
            assert c.get("/api/auth/config").json()["allow_signup"] is True

            # 登出並測試帳密登入
            c.post("/api/auth/logout")
            assert c.get("/api/me").status_code == 401
            assert c.post("/api/auth/login", json={"username": u_admin, "password": "wrong"}).status_code == 401
            assert c.post("/api/auth/login", json={"username": f"{u_admin}@example.com", "password": "pw-admin-123"}).status_code == 200

        # 第二個 client 註冊一般使用者
        with TestClient(app) as uclient:
            r = uclient.post("/api/auth/register", json={
                "username": u_bob, "name": "User Bob", "email": f"{u_bob}@example.com", "password": "pw-user-123"
            })
            assert r.status_code == 200 and r.json()["admin"] is False
            created_ids.append(u_bob)
            assert uclient.get("/api/console/overview").status_code == 403

            # 改密碼
            assert uclient.post("/api/auth/password", json={"old_password": "bad", "new_password": "pw-user-999"}).status_code == 400
            assert uclient.post("/api/auth/password", json={"old_password": "pw-user-123", "new_password": "pw-user-999"}).status_code == 200
            uclient.post("/api/auth/logout")
            assert uclient.post("/api/auth/login", json={"username": u_bob, "password": "pw-user-123"}).status_code == 401
            assert uclient.post("/api/auth/login", json={"username": u_bob, "password": "pw-user-999"}).status_code == 200

            # Admin 停用該使用者後，現有 session 立即失效
            with TestClient(app) as acl:
                acl.post("/api/auth/login", json={"username": u_admin, "password": "pw-admin-123"})
                users = acl.get("/api/console/users").json()
                assert any(x["id"] == u_bob and x["has_password"] for x in users)
                assert acl.patch(f"/api/console/users/{u_bob}", json={"disabled": True}).status_code == 200
                assert uclient.get("/api/me").status_code == 401
                assert acl.delete(f"/api/console/users/{u_bob}").json()["ok"] is True
                created_ids.remove(u_bob)
    finally:
        for uid in created_ids:
            db.delete_user_data(uid)
        db.set_system_config(old_sys)


def test_byok_me_llm_and_ssrf_and_console_config(client, bob, papers, monkeypatch):
    old_sys = db.get_system_config()
    old_bob = db.get_settings("bob")
    pid = papers["numeric"]["id"]
    try:
        # Bob 預設為非 admin，先確保系統關閉 allow_private_urls 時會阻擋私網 URL
        monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
        db.set_system_config({**old_sys, "allow_private_urls": False, "allow_user_keys": True})
        assert bob.put("/api/me/llm", json={"llm": {"enabled": True, "base_url": "http://127.0.0.1:8000/v1"}}).status_code == 400
        assert bob.post("/api/me/llm/test", json={"llm": {"enabled": True, "base_url": "http://169.254.169.254/latest"}}).status_code == 400
        assert bob.post("/api/papers/arxiv", json={"url": "http://10.0.0.1/secret.pdf"}).status_code == 400

        # 打開 allow_private_urls，Bob 設自己的 BYOK key（走假 API），確認金鑰在 DB 加密、回傳遮罩
        assert client.put("/api/console/config", json={"allow_private_urls": True}).status_code == 200
        res = bob.put("/api/me/llm", json={
            "target_lang": "繁體中文（台灣用語）",
            "llm": {
                "enabled": True,
                "preset": "custom",
                "provider": "openai",
                "base_url": f"http://127.0.0.1:{PORT}/v1",
                "api_key": fake_api.API_KEY,
                "model": "vision-model",
                "fast_model": "strict-model",
            },
        })
        assert res.status_code == 200
        data = res.json()
        assert data["llm"]["api_key"] == "••••" and data["llm"]["has_api_key"] is True
        assert data["effective"]["source"] == "user" and data["effective"]["model"] == "vision-model"

        raw_db = db.get_settings("bob")
        assert raw_db["llm"]["api_key"].startswith("enc:v1:")
        assert fake_api.API_KEY not in json.dumps(raw_db)

        # 留空 / 遮罩再 PUT，不可洗掉原金鑰
        res2 = bob.put("/api/me/llm", json={"llm": {"enabled": True, "api_key": "••••", "model": "vision-model"}})
        assert res2.json()["llm"]["has_api_key"] is True

        # 草稿測試連線
        t = bob.post("/api/me/llm/test", json={"llm": {"enabled": True, "model": "vision-model"}}).json()
        assert t["ok"] is True and t["llm"]["model"] == "vision-model"

        # 關閉 allow_user_keys 後，非 admin 不可改 BYOK
        assert client.put("/api/console/config", json={"allow_user_keys": False}).status_code == 200
        assert bob.put("/api/me/llm", json={"llm": {"enabled": True, "model": "strict-model"}}).status_code == 403
        # 但仍可看自己用量
        assert bob.get("/api/me/usage?days=7").status_code == 200

        # Alice 透過 Console 改系統模型並熱測試
        c_res = client.put("/api/console/config", json={"provider": "openai", "model": "vision-model", "api_key": fake_api.API_KEY})
        assert c_res.status_code == 200 and c_res.json()["config"]["has_api_key"] is True
        ct = client.post("/api/console/test-llm").json()
        assert ct["ok"] is True and ct["llm"]["model"] == "vision-model"

        # 確認 Alice 實際呼叫吃到系統新設定的模型
        fake_api.calls.clear()
        text, _, err = sse(client, "POST", f"/api/papers/{pid}/explain", {"text": "lantern encoder", "page": 0})
        assert err is None and text
        assert fake_api.calls[-1]["model"] == "vision-model"
    finally:
        db.set_system_config(old_sys)
        db.set_settings("bob", old_bob)


def test_legacy_thinking_settings_map_to_reasoning():
    from backend import settings
    state = settings._env_layer()
    settings._apply_layer(state, {"disable_thinking": True, "effort": "medium"})
    assert state["reasoning"] == "off"  # 舊的「關閉 Qwen 思考」
    state = settings._env_layer()
    settings._apply_layer(state, {"provider": "anthropic", "disable_thinking": False, "effort": "high"})
    assert state["reasoning"] == "high"  # 舊的 Claude effort
    state = settings._env_layer()
    settings._apply_layer(state, {"disable_thinking": True, "reasoning": "medium"})
    assert state["reasoning"] == "medium"  # 新欄位優先


# ---------- 後台：總覽、問題、用量（docs/admin.md）----------
def _clean_console(tag_model: str) -> None:
    with db.conn() as c:
        c.execute("DELETE FROM llm_usage WHERE model LIKE ?", (tag_model + "%",))
        c.execute("DELETE FROM events WHERE source='t.console'")
        c.execute("DELETE FROM issue_state")


def test_console_issues_merge_handle_reopen(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    now = time.time()

    def ev(ago, level, msg, uid="bob", detail=None):
        db.add_event(now - ago, level, "t.console", uid, None, "chat", msg, detail)

    def mine():
        return {i["message"]: i for i in client.get("/api/console/issues").json() if i["source"] == "t.console"}
    try:
        ev(900, "ERROR", "過載 529（request 1001）")
        ev(600, "ERROR", "過載 529（request 1002）", "alice", "trace new")
        ev(500, "ERROR", "過載 429（request 1003）")     # 狀態碼不同就是另一件事
        ev(300, "REPORT", "一直轉圈", detail='{"page": 2}')
        ev(200, "REPORT", "一直轉圈")                    # 兩個人說一樣的話還是兩件
        ev(100, "WARNING", "慢")
        for page in (3, 4):                             # 預翻譯逐頁失敗：論文 id、頁碼不同也是同一件
            ev(50, "ERROR", f"{uuid.uuid4().hex[:12]} p.{page}: APITimeoutError: Request timed out.")
        rows = [i for i in client.get("/api/console/issues").json() if i["source"] == "t.console"]
        assert len(rows) == 6 and sum(i["count"] == 2 for i in rows) == 2
        e = mine()["過載 529（request 1002）"]
        assert e["count"] == 2 and e["open"] and e["detail"] == "trace new" and {u["id"] for u in e["users"]} == {"alice", "bob"}
        assert not mine()["慢"]["open"]
        assert e["key"] in mine()["一直轉圈"]["related"]  # bob 回報前後遇到的錯誤

        # 處理好 → 收起來；之後又發生 → 自己回來，並說明又發生幾次
        assert client.put("/api/console/issues", json={"key": e["key"], "until": e["last"]}).status_code == 200
        assert not mine()["過載 529（request 1002）"]["open"]
        ev(0, "ERROR", "過載 529（request 1009）")
        back = mine()["過載 529（request 1009）"]
        assert back["key"] == e["key"] and back["open"] and (back["count"], back["again"]) == (3, 1)
        client.put("/api/console/issues", json={"key": e["key"], "until": back["last"]})
        client.put("/api/console/issues", json={"key": e["key"]})  # 放回待處理
        assert mine()["過載 529（request 1009）"]["open"]
    finally:
        _clean_console("t-")


def test_console_usage_filters_and_pulse(client, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    tag = f"t-{uuid.uuid4().hex[:6]}"
    day = 86400

    def add(ago, task, model, uid, tokens, cost):
        with db.conn() as c:
            c.execute("INSERT INTO llm_usage VALUES (?,?,?,?,?,?,?,?,?,?)", (time.time() - ago, uid, None, task, tag + model, tokens, 0, 0, 0, cost))
    try:
        add(1, "chat", "a", "bob", 100, 1.0)
        add(1, "translate", "b", "bob", 10, .5)
        add(2 * day, "chat", "b", "alice", 1000, 2.0)
        add(40 * day, "chat", "a", "bob", 7, 9.0)

        def use(**q):
            return client.get("/api/console/usage", params={"days": 7, **q}).json()
        r = use(model=tag + "a")
        assert (r["total"]["calls"], r["total"]["tokens"], len(r["series"])) == (1, 100, 7)
        assert sum(s["tokens"] for s in r["series"]) == 100 and r["series"][-1]["tokens"] == 100
        assert {m["model"] for m in r["by_model"]} >= {tag + "a", tag + "b"}  # 自己那一項不套用，才能換看別的
        assert [t["task"] for t in r["by_task"]] == ["chat"]
        r = use(model=tag + "b", user="alice")
        assert r["total"]["tokens"] == 1000 and r["previous"]["calls"] == 0
        assert use(model=tag + "b", t=r["series"][-1]["t"])["total"]["tokens"] == 10  # 只看今天
        assert len(client.get("/api/console/usage", params={"days": 1}).json()["series"]) == 24

        start = client.get("/api/console/pulse", params={"days": 7}).json()
        flow = {(f["task"], f["model"]): f["calls"] for f in start["flow"]}
        assert flow[("chat", tag + "b")] == 1 and ("chat", tag + "a") in flow
        assert sum(f["calls"] for f in start["flow"]) == start["total"]["calls"] == sum(s["calls"] for s in start["series"])
        time.sleep(.02)
        add(0, "chat", "a", "bob", 1, 0)
        later = client.get("/api/console/pulse", params={"days": 7, "since": start["now"]}).json()
        assert later["recent"] == [{"task": "chat", "model": tag + "a", "calls": 1}]
        assert client.get("/api/console/find", params={"q": "%"}).json() == {"users": [], "papers": []}  # % 只是字，不是萬用字元
        assert [u["id"] for u in client.get("/api/console/find", params={"q": "BOB"}).json()["users"]] == ["bob"]
    finally:
        _clean_console(tag)


def test_console_new_endpoints_admin_only(client, bob, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    for path in ("pulse", "issues", "usage", "find?q=a"):
        assert bob.get(f"/api/console/{path}").status_code == 403, path
    assert bob.put("/api/console/issues", json={"key": "x"}).status_code == 403
