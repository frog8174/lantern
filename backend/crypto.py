"""金鑰加密儲存與密碼雜湊。

使用者與系統設定的 API Key 以 Fernet（AES-CBC + HMAC）加密後寫入 SQLite；
主金鑰優先讀 LANTERN_SECRET_KEY，否則自動產生並保存於 DATA_DIR/.secret_key。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from . import config

_log = logging.getLogger("lantern.crypto")
_PREFIX = "enc:v1:"
SECRET_FIELDS = (
    "api_key",
    "anthropic_api_key",
    "vlm_api_key",
    "ocr_api_key",
    "embed_api_key",
    "rerank_api_key",
    "align_embed_api_key",
    "s2_api_key",
)
_fernet_cache: dict[tuple[str, str], tuple[bytes, Fernet]] = {}


def _derive_fernet_key(raw: str) -> bytes:
    try:
        Fernet(raw.encode("ascii"))
        return raw.encode("ascii")
    except Exception:
        return base64.urlsafe_b64encode(hashlib.sha256(raw.encode("utf-8")).digest())


def _master_pair() -> tuple[bytes, Fernet]:
    env_key = os.environ.get("LANTERN_SECRET_KEY", "").strip()
    key_path = Path(config.DATA_DIR) / ".secret_key"
    cache_key = (env_key, str(key_path))
    if cache_key in _fernet_cache:
        return _fernet_cache[cache_key]
    if env_key:
        raw_key = _derive_fernet_key(env_key)
    else:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists() and key_path.read_bytes().strip():
            raw_key = key_path.read_bytes().strip()
        else:
            raw_key = Fernet.generate_key()
            key_path.write_bytes(raw_key)
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
    pair = (raw_key, Fernet(raw_key))
    if len(_fernet_cache) > 8:
        _fernet_cache.clear()
    _fernet_cache[cache_key] = pair
    return pair


def _get_fernet() -> Fernet:
    return _master_pair()[1]


def session_secret() -> str:
    """簽章 session cookie 金鑰：優先用 SESSION_SECRET，否則從主金鑰穩定衍生。"""
    if config.SESSION_SECRET:
        return config.SESSION_SECRET
    raw_key, _ = _master_pair()
    return hashlib.sha256(b"lantern-session:" + raw_key).hexdigest()


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    if plain.startswith(_PREFIX):
        return plain
    return _PREFIX + _get_fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    if not token:
        return ""
    if not token.startswith(_PREFIX):
        return token
    try:
        return _get_fernet().decrypt(token[len(_PREFIX):].encode("ascii")).decode("utf-8")
    except InvalidToken:
        _log.warning("failed to decrypt secret token (key mismatch)")
        return ""


def mask_key(plain: str) -> str:
    if not plain:
        return ""
    if len(plain) <= 8:
        return "••••"
    return f"{plain[:3]}••••{plain[-4:]}"


def pack_secrets(incoming: dict, existing_raw: dict, keys: tuple[str, ...] = SECRET_FIELDS) -> dict:
    """儲存前加密敏感欄位：__CLEAR__ 清空；空值或遮罩保留原值；其餘加密。"""
    out = dict(incoming)
    for k in keys:
        if k not in out:
            if k in existing_raw:
                out[k] = existing_raw[k]
            continue
        val = out[k]
        if val == "__CLEAR__":
            out[k] = ""
        elif val is None or not str(val).strip() or "••••" in str(val):
            out[k] = existing_raw.get(k, "")
        else:
            out[k] = encrypt(str(val).strip())
    return out


def runtime_view(raw: dict, keys: tuple[str, ...] = SECRET_FIELDS) -> dict:
    """後端執行用：將加密欄位還原成明文。"""
    out = dict(raw or {})
    for k in keys:
        if out.get(k):
            out[k] = decrypt(str(out[k]))
    return out


def public_view(raw: dict, keys: tuple[str, ...] = SECRET_FIELDS) -> dict:
    """API 回傳用：敏感欄位轉成遮罩並附帶 has_<key> 布林標記。"""
    out = dict(raw or {})
    for k in keys:
        plain = decrypt(str(out.get(k) or ""))
        out[k] = mask_key(plain)
        out[f"has_{k}"] = bool(plain)
    return out


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt.encode("ascii"), n=16384, r=8, p=1)
    return f"scrypt${salt}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    if not pw or not stored or not stored.startswith("scrypt$"):
        return False
    parts = stored.split("$")
    if len(parts) != 3:
        return False
    _, salt, digest_hex = parts
    try:
        dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt.encode("ascii"), n=16384, r=8, p=1)
    except ValueError:
        return False
    return hmac.compare_digest(dk.hex(), digest_hex)
