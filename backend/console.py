"""管理後台（Console）API router：系統模型設定、使用者管理、用量、事件與診斷。"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import auth, config, crypto, db, llm, settings

router = APIRouter(prefix="/api/console", tags=["console"])


class SystemConfigIn(BaseModel):
    preset: str | None = None
    provider: Literal["openai", "anthropic"] | None = None
    base_url: str | None = None
    api_key: str | None = None
    anthropic_api_key: str | None = None
    anthropic_base_url: str | None = None
    model: str | None = None
    fast_model: str | None = None
    vlm_base_url: str | None = None
    vlm_api_key: str | None = None
    vlm_model: str | None = None
    ocr_enabled: bool | None = None
    ocr_base_url: str | None = None
    ocr_api_key: str | None = None
    ocr_model: str | None = None
    embed_base_url: str | None = None
    embed_api_key: str | None = None
    embed_model: str | None = None
    rerank_base_url: str | None = None
    rerank_api_key: str | None = None
    rerank_model: str | None = None
    align_embed_url: str | None = None
    align_embed_model: str | None = None
    align_embed_api_key: str | None = None
    context_tokens: int | None = Field(None, ge=1024, le=10_000_000)
    max_tokens: int | None = Field(None, ge=128, le=200_000)
    concurrency: int | None = Field(None, ge=1, le=64)
    reasoning: Literal["auto", "off", "low", "medium", "high", "xhigh", "max"] | None = None
    target_lang: str | None = None
    s2_lookup: bool | None = None
    s2_api_key: str | None = None
    oidc_label: str | None = None
    allow_user_keys: bool | None = None
    allow_signup: bool | None = None
    allow_private_urls: bool | None = None


class CreateUserIn(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    email: str = Field("", max_length=200)
    password: str = Field(min_length=8, max_length=200)
    role: Literal["admin", "user"] = "user"


class UpdateUserIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    email: str | None = Field(None, max_length=200)
    role: Literal["admin", "user"] | None = None
    disabled: bool | None = None
    password: str | None = Field(None, min_length=8, max_length=200)


@router.get("/overview")
def overview(_: auth.AdminUid):
    eff = settings.resolve(include_user=False)
    usage = db.usage_report(30)["total"]
    return {
        "version": config.VERSION,
        "auth_mode": config.AUTH_MODE,
        **db.console_overview_stats(),
        "calls_30d": usage.get("calls") or 0,
        "tokens_30d": usage.get("tokens") or 0,
        "cost_30d": usage.get("cost") or 0.0,
        "effective": settings.effective_summary(eff),
        "policies": {
            "allow_user_keys": eff["allow_user_keys"],
            "allow_signup": eff["allow_signup"],
            "allow_private_urls": eff["allow_private_urls"],
        },
    }


def _config_payload() -> dict:
    raw = db.get_system_config()
    eff = settings.resolve(include_user=False)
    env_eff = settings._env_layer()
    return {
        "auth_mode": config.AUTH_MODE,
        "config": crypto.public_view(raw),
        "effective": settings.effective_summary(eff),
        "policies": {
            "allow_user_keys": eff["allow_user_keys"],
            "allow_signup": eff["allow_signup"],
            "allow_private_urls": eff["allow_private_urls"],
            "oidc_label": eff["oidc_label"],
            "s2_lookup": eff["s2_lookup"],
        },
        "env_defaults": {
            "provider": env_eff["provider"],
            "base_url": env_eff["base_url"],
            "model": env_eff["model"],
            "context_tokens": env_eff["context_tokens"],
            "max_tokens": env_eff["max_tokens"],
            "target_lang": env_eff["target_lang"],
        },
        "presets": settings.PROVIDER_PRESETS,
    }


@router.get("/config")
def get_console_config(_: auth.AdminUid):
    return _config_payload()


@router.put("/config")
def put_console_config(body: SystemConfigIn, _: auth.AdminUid):
    existing = db.get_system_config()
    incoming = body.model_dump(exclude_unset=True)
    merged = {**existing, **incoming}
    packed = crypto.pack_secrets(merged, existing)
    db.set_system_config(packed)
    return _config_payload()


@router.post("/test-llm")
async def test_console_llm(_: auth.AdminUid, body: SystemConfigIn | None = None):
    draft = body.model_dump(exclude_unset=True) if body else None
    cfg = settings.resolve(uid=None, draft=draft, include_user=False)
    return await llm.check_all(cfg)


@router.get("/users")
def list_console_users(_: auth.AdminUid):
    return db.console_users_list(config.ADMIN_USERS)


@router.post("/users")
def create_console_user(body: CreateUserIn, _: auth.AdminUid):
    uname = body.username.strip()
    email = (body.email or "").strip()
    if db.get_user_by_login(uname) or (email and db.get_user_by_login(email)):
        raise HTTPException(409, "使用者帳號或 email 已存在")
    u = db.create_password_user(uname, body.name.strip(), email, crypto.hash_password(body.password), body.role)
    return u | {"role": body.role}


@router.patch("/users/{target_uid}")
def patch_console_user(target_uid: str, body: UpdateUserIn, uid: auth.AdminUid):
    if target_uid == uid:
        if body.disabled is True:
            raise HTTPException(400, "無法停用目前登入中的自己")
        if body.role == "user":
            raise HTTPException(400, "無法取消目前登入中自己的管理員權限")
    pw_hash = crypto.hash_password(body.password) if body.password else None
    updated = db.update_user_admin(
        target_uid,
        name=body.name.strip() if body.name is not None else None,
        email=body.email.strip() if body.email is not None else None,
        role=body.role,
        disabled=body.disabled,
        password_hash=pw_hash,
    )
    if not updated:
        raise HTTPException(404, "user not found")
    updated.pop("password_hash", None)
    return updated


@router.delete("/users/{target_uid}")
def delete_console_user(target_uid: str, uid: auth.AdminUid):
    if target_uid == uid:
        raise HTTPException(400, "無法刪除目前登入中的自己")
    if not db.get_user_meta(target_uid):
        raise HTTPException(404, "user not found")
    pids = db.delete_user_data(target_uid)
    pdf_dir = config.DATA_DIR / "pdfs"
    thumb_dir = config.DATA_DIR / "thumbs"
    for pid in pids:
        (pdf_dir / f"{pid}.pdf").unlink(missing_ok=True)
        (thumb_dir / f"{pid}.png").unlink(missing_ok=True)
    return {"ok": True, "deleted_papers": len(pids)}


@router.get("/usage")
def console_usage(_: auth.AdminUid, days: int = 30):
    return db.usage_report(max(1, min(days, 365)))


@router.get("/usage/export")
def console_usage_export(_: auth.AdminUid, days: int = 30):
    return auth.usage_csv_response(days)


@router.get("/events")
def console_events(_: auth.AdminUid, days: int = 7, user: str = "", paper: str = "", level: str = ""):
    return db.list_events(max(1, min(days, 365)), user or None, paper or None, level or None, limit=200)


def paper_diagnostics(pid: str) -> dict:
    p = db.get_paper(pid)
    if not p:
        raise HTTPException(404, "paper not found")
    m = p["meta"]
    return {
        "id": pid,
        "title": p["title"],
        "filename": p["filename"],
        "owner": auth.display_user(p["user_id"]),
        "owner_id": p["user_id"],
        "created": p["created"],
        "num_pages": m["num_pages"],
        "scanned_pages": len(m.get("scanned_pages", [])),
        "ocr_pages": len(m.get("ocr_pages", [])),
        **db.paper_stats(pid),
        "events": db.list_events(365, paper_id=pid, limit=50),
    }


@router.get("/papers/{pid}")
def console_paper(pid: str, _: auth.AdminUid):
    return paper_diagnostics(pid)
