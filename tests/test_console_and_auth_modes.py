"""Step 2 測試：local / password 登入模式、BYOK API、SSRF 防護、Console 管理端點。"""
from __future__ import annotations

import json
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
            assert c.put("/api/me/llm", json={"target_lang": "English"}).status_code == 400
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
