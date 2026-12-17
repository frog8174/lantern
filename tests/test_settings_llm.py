"""Step 1 測試：金鑰加密與密碼雜湊、三層動態設定解析、動態語言與 OpenAI 用量記錄。"""
from __future__ import annotations

from backend import crypto, db, features, llm, settings
from tests import fake_api
from tests.conftest import sse


def test_crypto_encrypt_mask_and_pack():
    enc = crypto.encrypt("sk-secret-123456")
    assert enc.startswith("enc:v1:") and enc != "sk-secret-123456"
    assert crypto.encrypt(enc) == enc
    assert crypto.decrypt(enc) == "sk-secret-123456"
    assert crypto.decrypt("legacy-plain") == "legacy-plain"
    assert crypto.mask_key("sk-secret-123456") == "sk-••••3456"
    assert crypto.mask_key("short") == "••••"
    assert crypto.mask_key("") == ""

    existing = {"api_key": enc, "vlm_api_key": crypto.encrypt("sk-vlm-999999")}
    # 留空或送遮罩都不覆蓋舊 key；送 __CLEAR__ 才清空
    packed = crypto.pack_secrets({"api_key": "sk-••••3456", "vlm_api_key": "__CLEAR__", "model": "gpt-4o"}, existing)
    assert packed["api_key"] == enc
    assert packed["vlm_api_key"] == ""
    pub = crypto.public_view(packed)
    assert pub["api_key"] == "sk-••••3456" and pub["has_api_key"] is True
    assert pub["vlm_api_key"] == "" and pub["has_vlm_api_key"] is False


def test_password_hash_verify():
    h = crypto.hash_password("hunter2345")
    assert h.startswith("scrypt$")
    assert crypto.verify_password("hunter2345", h) is True
    assert crypto.verify_password("wrong", h) is False
    assert crypto.verify_password("hunter2345", "bad-format") is False


def test_settings_three_layer_override_and_fast_model(client):
    old_sys = db.get_system_config()
    old_alice = db.get_settings("alice")
    try:
        db.set_system_config({
            "provider": "openai",
            "model": "strict-model",
            "fast_model": "reasoning-model",
            "api_key": crypto.encrypt("sys-key-1234"),
            "target_lang": "English",
            "context_tokens": 128000,
        })
        c_sys = settings.resolve("alice")
        assert c_sys["source"] == "system"
        assert c_sys["api_key"] == "sys-key-1234"
        assert c_sys["task_models"]["translate"] == "reasoning-model"
        assert c_sys["task_models"]["align"] == "reasoning-model"
        assert c_sys["task_models"]["chat"] == ""

        # 使用者 BYOK 覆寫系統設定
        db.set_settings("alice", {
            **old_alice,
            "target_lang": "日本語",
            "llm": {
                "enabled": True,
                "provider": "openai",
                "model": "vision-model",
                "fast_model": "strict-model",
                "api_key": crypto.encrypt("user-key-5678"),
                "context_tokens": 32000,
            },
        })
        c_user = settings.resolve("alice")
        assert c_user["source"] == "user"
        assert c_user["model"] == "vision-model"
        assert c_user["api_key"] == "user-key-5678"
        assert c_user["task_models"]["translate"] == "strict-model"
        assert c_user["target_lang"] == "日本語"
        assert c_user["context_tokens"] == 32000

        # features 應動態讀取當前使用者的語言與 context_tokens
        token = llm.usage_ctx.set(("alice", None))
        try:
            msgs = features.translate_messages({"meta": {"title": "T"}}, "Hello", 0)
            assert "日本語" in msgs[0]["content"]
            assert "不可出現簡體字" not in msgs[0]["content"]
            big_paper = {"meta": {"pages": ["a" * 30000]}}
            assert features.full_text_fits(big_paper) is True  # 10000 tokens < 32000 * 0.6
        finally:
            llm.usage_ctx.reset(token)
    finally:
        db.set_system_config(old_sys)
        db.set_settings("alice", old_alice)


def test_openai_stream_records_usage(papers, client):
    pid = papers["numeric"]["id"]
    with db.conn() as c:
        before = c.execute("SELECT COUNT(*) FROM llm_usage WHERE user_id='alice' AND paper_id=?", (pid,)).fetchone()[0]
    fake_api.calls.clear()
    text, _, err = sse(client, "POST", f"/api/papers/{pid}/explain", {"text": "lantern encoder", "page": 0})
    assert err is None and text
    with db.conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM llm_usage WHERE user_id='alice' AND paper_id=? ORDER BY rowid DESC", (pid,)
        )]
    assert len(rows) == before + 1
    assert rows[0]["task"] == "explain" and rows[0]["model"] == "strict-model"
    assert (rows[0]["input"], rows[0]["output"]) == (12, 6)
    rep = db.user_usage_report("alice", 7)
    assert rep["total"]["calls"] >= 1
