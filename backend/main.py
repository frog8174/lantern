"""FastAPI 入口。啟動：uv run uvicorn backend.main:app --reload --port 7800

API 一覽（前端 app.js 會呼叫）：
  POST   /api/papers                 上傳 PDF（multipart）；已有同一篇就回傳既有那篇 + duplicate: true
  POST   /api/papers/arxiv           用 arXiv 網址或編號匯入
  GET    /api/papers                 論文列表
  GET    /api/papers/{id}            論文資訊（標題、大綱、摘要…）
  GET    /api/papers/{id}/pdf        PDF 原檔（給 PDF.js 顯示）
  DELETE /api/papers/{id}
  POST   /api/papers/{id}/explain        選字解釋        （SSE 串流）
  POST   /api/papers/{id}/translate      選字翻譯        （SSE）
  POST   /api/papers/{id}/translate-page 整頁翻譯        （SSE，會快取）
  POST   /api/papers/{id}/explain-image  框選圖片/公式解釋（SSE）
  POST   /api/papers/{id}/chat           聊天            （SSE）
  GET    /api/papers/{id}/summary        摘要            （SSE，會快取）
  POST   /api/papers/{id}/auto-highlight 自動標註
  GET    /api/papers/{id}/outline-ai     AI 產生大綱
  GET    /api/papers/{id}/reference/{n}  引用卡片
  PATCH  /api/papers/{id}                標籤、備註、星號
  GET    /api/papers/{id}/cite           複製引用（APA/IEEE/MLA/BibTeX）
  GET/POST/PATCH/DELETE .../annotations  螢光筆與註解
  GET/PUT /api/papers/{id}/note          我的論文筆記（每人每篇一份；PUT 帶 base_updated，過期回 409）
  POST   /api/papers/{id}/note/draft     AI 從標註擬筆記初稿（SSE，不寫入資料庫）
  /api/auth/*、/api/me、/api/workspaces…  測試登入與 workspace（見 docs/workspaces.md）
  POST   /api/report                 回報問題（寫進 events，level=REPORT）
  /api/admin/*                       管理者：用量、事件、論文診斷（見 docs/admin.md）

SSE（Server-Sent Events）：伺服器用一條 HTTP 連線持續推送 "data: ...\n\n"，
前端邊收邊顯示，所以模型生成時你就能看到字一個個出來。
"""
from __future__ import annotations

import asyncio
import base64
import csv
import hashlib
import io
import json
import logging
import os
import re
import shutil
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Annotated, AsyncIterator, Callable, Literal

import secrets
from urllib.parse import urlencode

import anthropic
import httpx
import openai
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import Cookie, Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import auth, backup, cite, config, console, crypto, db, features, lang, llm, log, notify, pdf_parse, prompts, reading, retrieval, sentalign, settings
from .pdf_parse import parse_pdf


@asynccontextmanager
async def lifespan(_: FastAPI):
    jobs = [asyncio.create_task(x.loop()) for x in (backup, notify)]
    yield
    for job in jobs:
        job.cancel()


# API 說明頁不公開：不用登入就能看到全部介面。要看就在自己電腦上 `python -c "from backend.main import app; print(app.routes)"`
app = FastAPI(title="Lantern", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(console.router)
db.init()
if config.AUTH_MODE == "local":
    settings.migrate_local_user_llm()
log.setup()


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """沒接住的例外：記下 traceback（使用者、論文由 usage_ctx 帶），前端只看到 internal error。"""
    logging.getLogger("lantern.http").error("%s %s failed", request.method, request.url.path, exc_info=exc)
    return JSONResponse({"detail": "internal error"}, status_code=500)



@app.exception_handler(llm.ModelSilent)
@app.exception_handler(openai.APIConnectionError)
@app.exception_handler(anthropic.APIConnectionError)
async def model_silent(request: Request, exc: Exception):
    """不是串流的功能（目錄、自動標註…）遇到模型沒回應、連不上：告訴使用者原因。"""
    logging.getLogger("lantern.http").error("%s %s: %s: %s", request.method, request.url.path, type(exc).__name__, exc)
    return JSONResponse({"detail": llm.explain(exc)}, status_code=504)


MAX_PDF_BYTES = 150 * 1024 * 1024


class LimitBody:
    """請求太大就不收。FastAPI 會先把整個上傳存到 /tmp 才進到我們的程式，所以要在最外層擋，不然磁碟和記憶體先被塞滿。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit, seen = MAX_PDF_BYTES + 1024 * 1024, 0  # 多留 1 MB 給表單的其他欄位
        too_big = HTTPException(413, "PDF 超過 150 MB")
        if int(dict(scope["headers"]).get(b"content-length", b"0")) > limit:  # uvicorn 已經檢查過是數字
            return await JSONResponse({"detail": too_big.detail}, 413)(scope, receive, send)

        async def counted():  # 沒寫長度的（chunked）邊收邊算
            nonlocal seen
            m = await receive()
            seen += len(m.get("body", b""))
            if seen > limit:
                raise too_big
            return m
        await self.app(scope, counted, send)


app.add_middleware(LimitBody)
# 程式和樣式壓到約三分之一。串流回答、圖片、分段下載的 PDF 不壓（前三種 Starlette 本來就跳過）
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6, exclude_content_types=(*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/pdf"))

# 登入 session：簽章 cookie（OIDC 的 state／nonce／PKCE 與 password 登入皆存在這裡）。
# OIDC 模式一定要設 SESSION_SECRET；其他模式未設則從持久化主金鑰穩定衍生。
if config.AUTH_MODE == "oidc" and not (config.SESSION_SECRET and config.OIDC_ISSUER and config.OIDC_CLIENT_ID and config.OIDC_CLIENT_SECRET):
    raise RuntimeError("AUTH_MODE=oidc 需要 OIDC_ISSUER、OIDC_CLIENT_ID、OIDC_CLIENT_SECRET、SESSION_SECRET（見 docs/auth.md）")
app.add_middleware(SessionMiddleware, secret_key=crypto.session_secret(),
                   session_cookie="lantern_session", max_age=config.SESSION_MAX_AGE, same_site="lax",
                   https_only=config.PUBLIC_BASE_URL.startswith("https://"))
oauth = OAuth()
if config.AUTH_MODE == "oidc":
    oauth.register("kc", client_id=config.OIDC_CLIENT_ID, client_secret=config.OIDC_CLIENT_SECRET,
                   server_metadata_url=f"{config.OIDC_ISSUER}/.well-known/openid-configuration",
                   client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256"})

PDF_DIR = config.DATA_DIR / "pdfs"


# ---------------- 登入（docs/auth.md） ----------------
current_user = auth.current_user
_is_admin = auth.is_admin
_display = auth.display_user
Uid = auth.Uid


def _admin_or_403(uid: str) -> None:
    if not _is_admin(db.get_user(uid)):
        raise HTTPException(403, "admins only")


@app.get("/api/auth/config")
def auth_config():
    """前端用來決定登入頁長什麼樣：dev／local／oidc／password。"""
    mode = config.AUTH_MODE
    out: dict = {"mode": mode, "version": config.VERSION}
    if mode == "oidc":
        out["oidc_label"] = settings.resolve(include_user=False)["oidc_label"]
    elif mode == "password":
        eff = settings.resolve(include_user=False)
        out["needs_setup"] = db.password_user_count() == 0
        out["allow_signup"] = eff["allow_signup"]
    return out


@app.get("/api/auth/users")
def auth_users():
    if config.AUTH_MODE != "dev":
        raise HTTPException(404, "Not Found")
    return db.list_users()


class LoginIn(BaseModel):
    user_id: str | None = None
    username: str | None = None
    password: str | None = None


class SetupIn(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    email: str = Field("", max_length=200)
    password: str = Field(min_length=8, max_length=200)


class RegisterIn(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    email: str = Field("", max_length=200)
    password: str = Field(min_length=8, max_length=200)


class PasswordChangeIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@app.post("/api/auth/setup")
def auth_setup(body: SetupIn, request: Request):
    if config.AUTH_MODE != "password":
        raise HTTPException(404, "Not Found")
    if db.password_user_count() > 0:
        raise HTTPException(409, "已完成初始化")
    uname, email = body.username.strip(), body.email.strip()
    if db.get_user_by_login(uname) or (email and db.get_user_by_login(email)):
        raise HTTPException(409, "帳號或 email 已存在")
    u = db.create_password_user(uname, body.name.strip(), email, crypto.hash_password(body.password), role="admin")
    request.session.clear()
    request.session["uid"] = u["id"]
    return u | {"admin": True}


@app.post("/api/auth/register")
def auth_register(body: RegisterIn, request: Request):
    if config.AUTH_MODE != "password":
        raise HTTPException(404, "Not Found")
    if not settings.resolve(include_user=False)["allow_signup"]:
        raise HTTPException(403, "目前未開放註冊")
    uname, email = body.username.strip(), body.email.strip()
    if db.get_user_by_login(uname) or (email and db.get_user_by_login(email)):
        raise HTTPException(409, "帳號或 email 已存在")
    u = db.create_password_user(uname, body.name.strip(), email, crypto.hash_password(body.password), role="user")
    request.session.clear()
    request.session["uid"] = u["id"]
    return u | {"admin": _is_admin(u)}


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request, response: Response):
    if config.AUTH_MODE == "dev":
        u = db.get_user(body.user_id or "")
        if not u:
            raise HTTPException(401, "unknown user")
        response.set_cookie("uid", u["id"], httponly=True, samesite="lax")
        return u | {"admin": _is_admin(u)}
    if config.AUTH_MODE == "password":
        name, ip = (body.username or "").strip().lower(), request.client.host if request.client else ""
        if wait := auth.login_wait(name, ip):
            raise HTTPException(429, f"試太多次了，請 {-(-wait // 60)} 分鐘後再試", {"Retry-After": str(wait)})
        u = db.get_user_by_login(body.username or "")
        if not u or u["disabled"] or not crypto.verify_password(body.password or "", u["password_hash"]):
            auth.login_failed(name, ip)
            raise HTTPException(401, "帳號或密碼錯誤")
        auth.login_ok(name, ip)
        request.session.clear()
        request.session["uid"] = u["id"]
        pub = {"id": u["id"], "name": u["name"], "email": u["email"]}
        return pub | {"admin": _is_admin(pub)}
    raise HTTPException(401, "unsupported login mode")


@app.post("/api/auth/password")
def change_password(body: PasswordChangeIn, uid: Uid):
    if config.AUTH_MODE != "password":
        raise HTTPException(404, "Not Found")
    meta = db.get_user_meta(uid)
    if not meta or not crypto.verify_password(body.old_password, meta["password_hash"]):
        raise HTTPException(400, "原密碼不正確")
    db.update_user_admin(uid, password_hash=crypto.hash_password(body.new_password))
    return {"ok": True}


@app.get("/api/auth/login")
async def oidc_login(request: Request):
    """導到 Keycloak 登入頁（Authorization Code + PKCE S256；state、nonce 存在 session）。"""
    if config.AUTH_MODE != "oidc":
        raise HTTPException(404, "Not Found")
    return await oauth.kc.authorize_redirect(request, f"{config.PUBLIC_BASE_URL}/api/auth/callback")


@app.get("/api/auth/callback")
async def oidc_callback(request: Request):
    """Keycloak 帶 code 回來：換 token、驗 ID token（簽章、iss、aud、exp、nonce 由 Authlib 檢查），建立或更新使用者。"""
    if config.AUTH_MODE != "oidc":
        raise HTTPException(404, "Not Found")
    try:
        token = await oauth.kc.authorize_access_token(request)
    except OAuthError as e:  # 使用者按取消、state 不符、code 過期…回首頁顯示登入失敗
        logging.getLogger("lantern.auth").warning("oidc callback failed: %s", e.error)
        return RedirectResponse("/?login_error=1", status_code=302)
    info = token.get("userinfo") or {}
    sub = info.get("sub")
    if not sub:
        return RedirectResponse("/?login_error=1", status_code=302)
    db.upsert_user(sub, info.get("name") or info.get("preferred_username") or info.get("email") or sub, info.get("email") or "")
    request.session.clear()
    request.session.update({"uid": sub, "id_token": token.get("id_token", "")})
    return RedirectResponse("/", status_code=302)


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    """dev：清 cookie。password：清 session。oidc：清 session 並回傳 Keycloak 登出網址。"""
    response.delete_cookie("uid")
    if config.AUTH_MODE != "oidc":
        request.session.clear()
        return {"ok": True}
    id_token = request.session.get("id_token", "")
    request.session.clear()
    meta = await oauth.kc.load_server_metadata()
    query = {"client_id": config.OIDC_CLIENT_ID, "post_logout_redirect_uri": f"{config.PUBLIC_BASE_URL}/"}
    if id_token:
        query["id_token_hint"] = id_token
    return {"ok": True, "logout_url": f"{meta['end_session_endpoint']}?{urlencode(query)}"}


@app.get("/api/livez")
def livez():
    """給 k8s probe：只確認程式活著，不碰模型（/api/health 會真的呼叫模型）。"""
    return {"ok": True}


@app.get("/api/me")
def me(uid: Uid):
    u = db.get_user(uid)
    return u | {"admin": _is_admin(u)}


@app.get("/api/admin/usage")
def admin_usage(uid: Uid, days: int = 30):
    _admin_or_403(uid)
    return db.usage_report(max(1, min(days, 365)))


USAGE_COLS = auth.USAGE_COLS


@app.get("/api/admin/usage/export")
def admin_usage_export(uid: Uid, days: int = 30):
    """每一筆呼叫的 CSV（docs/usage.md）。開頭加 BOM，Excel 才認得 UTF-8 中文。"""
    _admin_or_403(uid)
    return auth.usage_csv_response(days)


@app.get("/api/admin/events")
def admin_events(uid: Uid, days: int = 7, user: str = "", paper: str = "", level: str = ""):
    """故障與回報（docs/admin.md）。"""
    _admin_or_403(uid)
    # shortcut: 固定最多 200 筆、沒有分頁；事件多到看不完時再加 before=ts 分頁
    return db.list_events(max(1, min(days, 365)), user or None, paper or None, level or None, limit=200)


@app.get("/api/admin/papers/{pid}")
def admin_paper(pid: str, uid: Uid):
    """一篇論文的診斷資訊（唯讀，不呼叫模型）。"""
    _admin_or_403(uid)
    return console.paper_diagnostics(pid)


class ReportIn(BaseModel):
    paper_id: str | None = None
    page: int | None = None  # 從 1 起，使用者看到的頁碼
    text: str = Field(min_length=1, max_length=2000)


@app.post("/api/report")
def report(body: ReportIn, uid: Uid):
    """使用者回報問題：寫進 events（level=REPORT），管理者在後台「問題」看得到。"""
    if not body.text.strip():
        raise HTTPException(422, "請描述發生了什麼")
    p = db.get_paper(body.paper_id) if body.paper_id else None
    pid = p["id"] if p and p["user_id"] == uid else None  # 只附自己的論文
    db.add_event(time.time(), "REPORT", "user.report", uid, pid, None, body.text, json.dumps({"page": body.page}))
    return {"ok": True}


class SettingsIn(BaseModel):
    track_reading: bool = True  # 記錄閱讀時間（docs/usage.md）


@app.get("/api/me/settings")
def get_settings(uid: Uid):
    return SettingsIn(track_reading=db.get_settings(uid).get("track_reading", True)).model_dump()


@app.put("/api/me/settings")
def put_settings(body: SettingsIn, uid: Uid):
    merged = db.get_settings(uid) | body.model_dump()
    db.set_settings(uid, merged)
    return body.model_dump()


class UserLlmPatch(BaseModel):
    enabled: bool | None = None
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
    context_tokens: int | None = Field(None, ge=1024, le=10_000_000)
    max_tokens: int | None = Field(None, ge=128, le=200_000)
    concurrency: int | None = Field(None, ge=1, le=64)
    reasoning: Literal["auto", "off", "low", "medium", "high", "xhigh", "max"] | None = None


class UserLlmIn(BaseModel):
    target_lang: str | None = Field(None, max_length=60)  # 空的＝跟著瀏覽器
    s2_api_key: str | None = None
    llm: UserLlmPatch | None = None


_URL_KEYS = ("base_url", "anthropic_base_url", "vlm_base_url", "ocr_base_url", "embed_base_url")


def _validate_user_urls(uid: str, llm_data: dict, eff: dict) -> None:
    if _is_admin(db.get_user(uid)) or eff["allow_private_urls"]:
        return
    for k in _URL_KEYS:
        val = (llm_data.get(k) or "").strip()
        if val and val != "__CLEAR__":
            settings.validate_http_url(val, allow_private=False)


def _me_llm_payload(uid: str) -> dict:
    raw = db.get_settings(uid)
    eff = settings.resolve(uid)
    mine = db.get_system_config() if config.AUTH_MODE == "local" else raw  # 個人版只有一份設定
    user_llm = crypto.public_view(raw.get("llm") or {})
    s2_plain = crypto.decrypt(str(raw.get("s2_api_key") or ""))
    return {
        "auth_mode": config.AUTH_MODE,
        "allow_user_keys": eff["allow_user_keys"],
        "is_admin": _is_admin(db.get_user(uid)),
        "llm_configured": eff["llm_configured"],
        "target_lang": eff["target_lang"],
        "lang_picked": bool(mine.get("target_lang")),  # 沒選過＝用全站預設，或跟著瀏覽器
        "langs": lang.LANGS,
        "s2_api_key": crypto.mask_key(s2_plain),
        "has_s2_api_key": bool(s2_plain),
        "llm": user_llm,
        "effective": settings.effective_summary(eff),
        "presets": settings.PROVIDER_PRESETS,
    }


@app.get("/api/me/llm")
def get_me_llm(uid: Uid):
    return _me_llm_payload(uid)


@app.put("/api/me/llm")
def put_me_llm(body: UserLlmIn, uid: Uid):
    if config.AUTH_MODE == "local":
        if body.target_lang is None or body.llm is not None or body.s2_api_key is not None:
            raise HTTPException(400, "個人版的模型請到「管理後台 → 模型」設定")
        db.set_system_config({**db.get_system_config(), "target_lang": body.target_lang.strip()})
        return _me_llm_payload(uid)
    raw = db.get_settings(uid)
    eff = settings.resolve(uid)
    is_adm = _is_admin(db.get_user(uid))
    if body.llm is not None:
        if not eff["allow_user_keys"] and not is_adm:
            raise HTTPException(403, "目前未開放使用者自訂 API Key")
        inc = body.llm.model_dump(exclude_unset=True)
        _validate_user_urls(uid, inc, eff)
        existing_llm = raw.get("llm") if isinstance(raw.get("llm"), dict) else {}
        merged_llm = {**existing_llm, **inc}
        raw["llm"] = crypto.pack_secrets(merged_llm, existing_llm)
    if body.target_lang is not None:
        raw["target_lang"] = body.target_lang.strip()
    if body.s2_api_key is not None:
        packed = crypto.pack_secrets({"s2_api_key": body.s2_api_key}, raw, keys=("s2_api_key",))
        raw["s2_api_key"] = packed["s2_api_key"]
    db.set_settings(uid, raw)
    return _me_llm_payload(uid)


@app.post("/api/me/llm/test")
async def test_me_llm(uid: Uid, body: UserLlmIn | None = None):
    eff = settings.resolve(uid)
    is_adm = _is_admin(db.get_user(uid))
    draft: dict | None = None
    if body is not None and body.llm is not None:
        if not eff["allow_user_keys"] and not is_adm:
            raise HTTPException(403, "目前未開放使用者自訂 API Key")
        draft = body.llm.model_dump(exclude_unset=True)
        _validate_user_urls(uid, draft, eff)
    cfg = settings.resolve(uid, draft=draft)
    return await llm.check_all(cfg)


@app.get("/api/me/usage")
def me_usage(uid: Uid, days: int = 30):
    return db.user_usage_report(uid, max(1, min(days, 365)))


# ---------------- 閱讀時間（docs/usage.md）：只記自己的、只給自己看 ----------------
class ReadSpan(BaseModel):
    page: int = Field(ge=0, le=5000)
    tr: bool = False  # 當時有沒有開譯文
    secs: float = Field(gt=0, le=600)


class ReadingIn(BaseModel):
    paper_id: str
    day: date  # 使用者當地的日期：半夜讀的算哪一天，由他的時區決定
    spans: list[ReadSpan] = Field(min_length=1, max_length=200)


@app.post("/api/me/reading")
def add_reading(body: ReadingIn, uid: Uid):
    p = db.get_paper(body.paper_id)
    near = abs((body.day - date.today()).days) <= 1  # 時區最多差一天，其他的是亂填或放太久的
    if p and p["user_id"] == uid and near and db.get_settings(uid).get("track_reading", True):
        db.add_reading(uid, p["id"], body.day.isoformat(), [(s.page, s.tr, s.secs) for s in body.spans])
    return {"ok": True}


@app.get("/api/me/reading")
def me_reading(uid: Uid, days: int = 30, today: date | None = None):
    return db.reading_report(uid, max(1, min(days, 365)), today or date.today())


# ---------------- 工具函式 ----------------
def _paper_or_404(pid: str, uid: str, write: bool = False) -> dict:
    """自己的論文；管理者也能開別人的（docs/admin.md），但 write=True 的路由（改到擁有者看得到的內容）回 403。
    用量記在檢視者 uid 上：管理者測試別人論文的花費算管理者的。"""
    p = db.get_paper(pid)
    if not p or (p["user_id"] != uid and not _is_admin(db.get_user(uid))):
        raise HTTPException(404, "paper not found")
    if write and p["user_id"] != uid:
        raise HTTPException(403, "管理者檢視為唯讀")
    llm.usage_ctx.set((uid, pid))
    return p


def _ws_or_404(wid: str, uid: str) -> dict:
    w = db.get_workspace(uid, wid)
    if not w:
        raise HTTPException(404, "workspace not found")
    return w


def _pdf_path(pid: str) -> str:
    return str(PDF_DIR / f"{pid}.pdf")


def sse(gen: AsyncIterator[str], on_done: Callable[[str], None] | None = None) -> StreamingResponse:
    """回答在另一個 task 產生，等模型的時候才送得出「排隊中」（llm.progress）。
    瀏覽器斷線（按停止、離開）會取消它，模型的位子馬上讓出來。"""
    out: asyncio.Queue[dict | None] = asyncio.Queue()

    async def produce():
        llm.progress.set(out.put_nowait)
        full = []
        try:
            async for piece in gen:
                if isinstance(piece, dict):  # 回答以外的資訊（例如聊天的「這次讀了哪裡」）
                    out.put_nowait(piece)
                    continue
                full.append(piece)
                out.put_nowait({"t": piece})
            if on_done:
                on_done("".join(full))
        except Exception as e:  # 模型連不上、context 太長…都回報給前端顯示
            quiet = isinstance(e, llm.ModelSilent)  # 等太久不是程式錯，traceback 沒有用
            logging.getLogger("lantern.sse").error("stream failed: %s: %s", type(e).__name__, e, exc_info=not quiet)
            out.put_nowait({"error": llm.explain(e)})
        finally:
            out.put_nowait(None)

    async def wrapped():
        job = asyncio.create_task(produce())
        _bg_tasks.add(job)
        job.add_done_callback(_bg_tasks.discard)
        try:
            while (m := await out.get()) is not None:
                yield f"data: {json.dumps(m, ensure_ascii=False)}\n\n"
        finally:
            job.cancel()
        yield "data: [DONE]\n\n"

    return StreamingResponse(wrapped(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _cached_text(text: str) -> AsyncIterator[str]:
    yield text


async def _ocr_pages(path: str, pages: list[int]) -> tuple[dict[int, str], str | None]:
    """掃描頁丟給 OCR 模型。一次最多 2 頁並行，避免單張 GPU 被塞爆。"""
    sem = asyncio.Semaphore(2)

    async def one(pno: int):
        async with sem:
            png = await asyncio.to_thread(pdf_parse.render_page_png, path, pno, 150)
            return pno, await llm.ocr_image("data:image/png;base64," + base64.b64encode(png).decode())

    try:
        return dict(await asyncio.gather(*(one(p) for p in pages))), None
    except Exception as e:  # 模型不支援影像、連不上…論文照樣匯入，只是那幾頁沒文字
        return {}, llm.explain(e)


_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s\"<>]+")


def _first_doi(parsed) -> str | None:
    """第一頁上的 DOI（期刊論文通常印在頁首或頁尾）。"""
    m = _DOI_RE.search(" ".join(b.text for b in parsed.blocks if b.page == 0))
    return m.group(0).rstrip(".,;)]") if m else None


def _duplicate(uid: str, pid: str, path: str, workspace: str | None) -> dict:
    """已經有這篇：丟掉剛存的檔案，回傳既有那篇；在研究主題裡上傳就把它加進去。"""
    os.remove(path)
    if workspace:
        db.add_to_workspace(workspace, pid)
        _auto_wiki(uid, workspace)
    return {"id": pid, "title": db.get_paper(pid)["title"], "duplicate": True}


_parsing = asyncio.Semaphore(2)  # 同時最多解析兩篇：很多人一起上傳時，看論文的人還是順的


def _sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _try_parse(path: str) -> pdf_parse.ParsedPaper | None:
    try:
        return parse_pdf(path)
    except Exception as e:  # 壞掉、有密碼、其實不是 PDF。在這裡就處理完：例外還握著檔案時，Windows 刪不掉
        logging.getLogger("lantern.ingest").warning("cannot parse pdf: %s", type(e).__name__)
    return None


async def _parse(path: str) -> pdf_parse.ParsedPaper | None:
    """在旁邊的執行緒解析。直接在這裡做的話，那段時間整個站都不會動。打不開回 None。"""
    began = time.monotonic()
    async with _parsing:
        start = time.monotonic()
        parsed = await asyncio.to_thread(_try_parse, path)
    logging.getLogger("lantern.ingest").info("parsed" if parsed else "not parsed", extra={"data": {
        "pages": parsed.num_pages if parsed else 0, "mb": round(os.path.getsize(path) / 1e6, 1),
        "queued": round(start - began, 2), "secs": round(time.monotonic() - start, 2)}})
    return parsed


async def _ingest(uid: str, pid: str, filename: str, path: str, workspace: str | None) -> dict:
    llm.usage_ctx.set((uid, pid))  # OCR、書目都算這篇
    sha = await asyncio.to_thread(_sha256, path)
    if dup := db.find_duplicate(uid, sha256=sha):  # 同一個檔案：連解析都不用
        return _duplicate(uid, dup, path, workspace)
    parsed = await _parse(path)
    if not parsed:
        os.remove(path)
        raise HTTPException(400, "這個 PDF 打不開，檔案可能壞了或有密碼保護")
    cfg = llm.current_cfg()
    ocr_error = None
    if parsed.scanned_pages and cfg["ocr_enabled"]:
        results, ocr_error = await _ocr_pages(path, parsed.scanned_pages)
        pdf_parse.apply_ocr(parsed, results)
    if dup := db.find_duplicate(uid, doi=_first_doi(parsed), title=parsed.title):  # 在建索引（最花時間）之前
        return _duplicate(uid, dup, path, workspace)
    n = await retrieval.build_index(pid, parsed.blocks, parsed.outline)
    meta = parsed.to_dict()
    db.add_paper(uid, pid, filename, parsed.title, meta, sha)
    if workspace:
        db.add_to_workspace(workspace, pid)
        _auto_wiki(uid, workspace)
    task = asyncio.create_task(_prefetch_bib(pid))
    _bg_tasks.add(task)  # 留住參考，不然 task 可能被回收
    task.add_done_callback(_bg_tasks.discard)
    return {"id": pid, "title": parsed.title, "num_pages": parsed.num_pages, "chunks": n,
            "scanned_pages": len(parsed.scanned_pages), "ocr_pages": len(parsed.ocr_pages),
            "ocr_error": ocr_error, "ocr_enabled": cfg["ocr_enabled"]}


def _public(p: dict, uid: str) -> dict:
    """給前端的論文資訊；管理者看別人的論文時多一個 owner（前端據此顯示唯讀橫幅）。"""
    m = p["meta"]
    return {"id": p["id"], "filename": p["filename"], "title": m["title"], "num_pages": m["num_pages"],
            "page_sizes": m["page_sizes"], "outline": m["outline"], "abstract": m["abstract"],
            "references": len(m["references"]), "full_text_fits": features.full_text_fits(p),
            "scanned_pages": m.get("scanned_pages", []), "ocr_pages": m.get("ocr_pages", []), "hidden": m.get("hidden", []),
            "tags": p.get("tags", []), "note": p.get("note") or "",  # note：論文卡備註，筆記分頁頂端唯讀顯示
            **({"owner": _display(p["user_id"])} if p["user_id"] != uid else {})}


# ---------------- 論文 ----------------
@app.post("/api/papers")
async def upload(file: UploadFile, uid: Uid, workspace: str | None = Form(None)):
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "只接受 PDF")
    if workspace:
        _ws_or_404(workspace, uid)
    pid = db.new_id()
    path = _pdf_path(pid)
    with open(path, "wb") as f:
        await asyncio.to_thread(shutil.copyfileobj, file.file, f)  # 一段一段寫，不把整個檔案讀進記憶體
    return await _ingest(uid, pid, file.filename, path, workspace)


class ArxivIn(BaseModel):
    url: str
    workspace: str | None = None




@app.post("/api/papers/arxiv")
async def import_url(body: ArxivIn, uid: Uid):
    """用 arXiv 編號 / 網址，或任何直接指向 PDF 的網址匯入。
    伺服器在你的電腦上下載，所以學校網路（IP 授權）能看的期刊 PDF 也抓得到。"""
    if body.workspace:
        _ws_or_404(body.workspace, uid)
    url = body.url.strip()
    m = re.fullmatch(r"(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)", url, re.I) or \
        (re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}(?:v\d+)?)", url) if "arxiv.org" in url else None)
    if m:
        src, name = f"https://arxiv.org/pdf/{m.group(1)}", f"arXiv-{m.group(1)}.pdf"
    elif re.match(r"https?://", url, re.I):
        src = settings.validate_http_url(url, llm.current_cfg()["allow_private_urls"])
        name = (re.sub(r"[^\w.-]", "_", url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]) or "paper")[:80]
        name = name if name.lower().endswith(".pdf") else name + ".pdf"
    else:
        raise HTTPException(400, "請輸入 arXiv 編號（例：2401.01234）或 PDF 的網址（http/https）")
    try:
        async with httpx.AsyncClient(timeout=90, headers={"User-Agent": "Mozilla/5.0 (Lantern paper reader)"}) as client:
            for _ in range(8):  # 自己跟著轉址走：每一站都要檢查，不然轉到內網就擋不住
                r = await client.get(src)
                if not r.is_redirect:
                    break
                src = settings.validate_http_url(str(r.next_request.url), llm.current_cfg()["allow_private_urls"])
    except httpx.HTTPError as e:
        raise HTTPException(502, f"下載失敗：{type(e).__name__}")
    if r.status_code != 200:
        raise HTTPException(502, f"下載失敗（HTTP {r.status_code}）")
    if not r.content.startswith(b"%PDF"):
        # 期刊的 DOI / 文章頁通常是 HTML，要的是頁面上「下載 PDF」那個連結
        raise HTTPException(400, "這個網址回傳的不是 PDF（可能是文章頁）。請貼上「下載 PDF」按鈕的連結")
    if len(r.content) > MAX_PDF_BYTES:
        raise HTTPException(413, "PDF 超過 150 MB")
    pid = db.new_id()
    path = _pdf_path(pid)
    with open(path, "wb") as f:
        f.write(r.content)
    return await _ingest(uid, pid, name, path, body.workspace)


@app.get("/api/papers")
def papers(uid: Uid, workspace: str | None = None):
    if workspace:
        _ws_or_404(workspace, uid)
    return [{**p, "fetching_bib": p["id"] in _fetching_bib}
            for p in db.list_papers(uid, workspace, prompts.kind("block_translation"))]


@app.get("/api/papers/{pid}")
def paper(pid: str, uid: Uid):
    # summary：已經產生過的摘要直接帶上，前端打開就看得到，不必再按一次
    return _public(_paper_or_404(pid, uid), uid) | {"summary": db.cache_get(pid, prompts.kind("summary")) or ""}


@app.get("/api/papers/{pid}/pdf")
def paper_pdf(pid: str, uid: Uid):
    _paper_or_404(pid, uid)
    return FileResponse(_pdf_path(pid), media_type="application/pdf")


class TagsIn(BaseModel):  # 欄位都選填，只改有給的
    tags: list[str] | None = None
    note: str | None = Field(None, max_length=20000)
    starred: bool | None = None


@app.patch("/api/papers/{pid}")
def edit_paper(pid: str, uid: Uid, body: TagsIn):
    p = _paper_or_404(pid, uid, write=True)
    tags = p["tags"] if body.tags is None else         list(dict.fromkeys(t.strip() for t in body.tags if t.strip()))  # 去空白、去重複、保留順序
    note = (p["note"] or "") if body.note is None else body.note
    starred = bool(p["starred"]) if body.starred is None else body.starred
    db.update_paper(pid, tags, note, starred)
    return {"tags": tags, "note": note, "starred": starred}


@app.get("/api/papers/{pid}/cite")
async def cite_paper(pid: str, uid: Uid):
    """書目資料 + APA / IEEE / MLA / BibTeX。第一次才取書目並快取（docs/paper-cards.md）。"""
    p = _paper_or_404(pid, uid)
    try:
        bib = await _ensure_bib(p)
    except Exception as e:  # LLM 也失敗：回原因給前端，不寫快取
        raise HTTPException(502, f"取得書目資料失敗：{e}")
    return {"bib": bib, "styles": cite.styles(bib)}


async def _ensure_bib(p: dict) -> dict:
    bib = db.cache_get(p["id"], "bib")
    if bib is None:
        bib = await features.fetch_bib(p)
        db.cache_set(p["id"], "bib", bib)
    return bib


async def _prefetch_bib(pid: str) -> None:
    """匯入後在背景先取書目，卡片才一開始就有作者與出處；失敗就等使用者按「引用」再試。"""
    llm.background.set(True)
    _fetching_bib.add(pid)
    try:
        await _ensure_bib(db.get_paper(pid))
    except Exception as e:
        logging.getLogger("lantern.bib").warning("%s: %s: %s", pid, type(e).__name__, e)
    finally:
        _fetching_bib.discard(pid)


_fetching_bib: set[str] = set()  # 背景取書目中的論文 id（卡片上的「取得書目中」）


THUMB_DIR = config.DATA_DIR / "thumbs"


@app.get("/api/papers/{pid}/thumb.png")
def paper_thumb(pid: str, uid: Uid, big: bool = False):
    """第一頁縮圖（論文列、紙堆用；big＝首頁燈下那張）。畫一次就存檔。"""
    _paper_or_404(pid, uid)
    f = THUMB_DIR / f"{pid}{'-big' if big else ''}.png"
    if not f.exists():
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        f.write_bytes(pdf_parse.render_page_png(_pdf_path(pid), 0, dpi=110 if big else 36))
    return FileResponse(f, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/search")
def search(q: str, uid: Uid):
    """全文搜尋所有論文，回傳 [{paper_id, title, page, snippet}]。"""
    q = q.strip()
    if len(q) < 2:
        return []
    out = []
    for r in db.search_chunks(uid, q):
        i = r["text"].lower().find(q.lower())
        s = max(0, i - 60)
        out.append({"paper_id": r["paper_id"], "title": r["title"], "page": r["page"],
                    "snippet": ("…" if s else "") + r["text"][s: i + len(q) + 80] + "…"})
    return out


@app.delete("/api/papers/{pid}")
def delete(pid: str, uid: Uid):
    _paper_or_404(pid, uid, write=True)
    db.delete_paper(pid)
    for f in (PDF_DIR / f"{pid}.pdf", THUMB_DIR / f"{pid}.png", THUMB_DIR / f"{pid}-big.png"):
        f.unlink(missing_ok=True)
    return {"ok": True}


# ---------------- AI 功能 ----------------
class SelectionIn(BaseModel):
    text: str
    page: int = 0
    question: str = ""  # 選字工具列的「Ask AI」：針對選取段落提問
    history: str = ""   # 接續之前的解釋對話時，先前的問答（Markdown）


@app.post("/api/papers/{pid}/explain")
async def explain(pid: str, uid: Uid, body: SelectionIn):
    p = _paper_or_404(pid, uid)
    return sse(llm.stream_chat(features.explain_messages(p, body.text, body.page, body.question, body.history), task="explain"))


@app.post("/api/papers/{pid}/translate")
async def translate(pid: str, uid: Uid, body: SelectionIn):
    p = _paper_or_404(pid, uid)
    return sse(llm.stream_chat(features.translate_messages(p, body.text), task="translate"))


class PageIn(BaseModel):
    page: int


@app.post("/api/papers/{pid}/translate-page")
async def translate_page(pid: str, uid: Uid, body: PageIn):
    p = _paper_or_404(pid, uid)
    kind = prompts.kind("page_translation")
    cached = db.cache_get(pid, kind, str(body.page))
    if cached:
        return sse(_cached_text(cached))
    return sse(llm.stream_chat(features.translate_messages(p, p["meta"]["pages"][body.page]), task="translate", max_tokens=4096),
               on_done=lambda t: db.cache_set(pid, kind, t, str(body.page)))


@app.post("/api/papers/{pid}/translate-blocks")
async def translate_blocks(pid: str, uid: Uid, body: PageIn):
    """對照翻譯（SSE）。第一則訊息是整頁的區塊座標 {"blocks": [...]}，
    之後每翻完一段推一則 {"i": 序號, "tr": 譯文}。整頁翻完才寫快取。"""
    return sse(_block_translation(_paper_or_404(pid, uid), body.page))


async def _block_translation(p: dict, page: int) -> AsyncIterator[str]:
    pid, key, kind = p["id"], str(page), prompts.kind("block_translation")  # 翻到一半換語言：還是存在開始時的那種
    cached = db.cache_get(pid, kind, key) or []
    if cached and "cell" in cached[0]:
        yield json.dumps({"blocks": cached}, ensure_ascii=False)
        return
    old = {b["text"]: b["tr"] for b in cached if b.get("tr")}  # 0.6.1 以前翻的頁，表格是整塊翻的：段落沿用，只翻拆出來的格子
    blocks = [{"bbox": b.bbox, "text": b.text, "size": b.size, "cell": b.cell} | {k: v for k, v in (("bg", b.bg), ("fg", b.fg), ("tr", old.get(b.text))) if v}
              for b in await asyncio.to_thread(pdf_parse.page_blocks, _pdf_path(pid), page) if not b.cell or features._translatable(b.text)]
    yield json.dumps({"blocks": blocks}, ensure_ascii=False)
    failed = False
    async for item in features.stream_block_translation(p, blocks):
        if "error" in item:
            failed = True
            if old:
                continue  # 段落都還在，表格先看原文；下次打開再試
        else:
            blocks[item["i"]]["tr"] = item["tr"]
        yield json.dumps(item, ensure_ascii=False)
    if not failed:
        db.cache_set(pid, kind, blocks, key)
        # 翻完就在背景算逐句對應表；不擋翻譯串流
        task = asyncio.create_task(_align_map(pid, page, blocks))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)


def _in_block(rects: list, bbox: list) -> list:
    """同一句可能在頁上出現好幾次，只留中心落在這個區塊裡的。"""
    x0, y0, x1, y1 = bbox
    return [r for r in rects if x0 - .01 <= (r[0] + r[2]) / 2 <= x1 + .01 and y0 - .01 <= (r[1] + r[3]) / 2 <= y1 + .01]


_amap_jobs: dict[str, asyncio.Task] = {}  # 同一頁同一版譯文只算一次（背景與前端請求撞在一起時）


async def _align_map(pid: str, page: int, blocks: list[dict]) -> dict:
    """這頁的逐句對應表（快取 kind align_map；譯文變了雜湊就不同，自動重算）。沒設定或失敗回 {}。"""
    if not llm.current_cfg()["align_embed_url"]:
        return {}
    h = hashlib.sha1(json.dumps([[b["text"], b.get("tr", "")] for b in blocks], ensure_ascii=False).encode()).hexdigest()
    cached = db.cache_get(pid, prompts.kind("align_map"), str(page))
    if cached and cached["h"] == h:
        return cached["blocks"]
    jk = f"{pid}:{page}:{h}"
    if jk not in _amap_jobs:
        _amap_jobs[jk] = asyncio.create_task(_build_align_map(pid, page, blocks, h))
        _amap_jobs[jk].add_done_callback(lambda _: _amap_jobs.pop(jk, None))
    return await asyncio.shield(_amap_jobs[jk])


async def _build_align_map(pid: str, page: int, blocks: list[dict], h: str) -> dict:
    try:
        amap = await sentalign.page_map(blocks)
        # 英文句在原文頁上的位置先算好，選中文時不用再問伺服器
        pairs = [(b, p) for k, ps in amap.items() for b in [blocks[int(k)]] for p in ps]
        hits = await asyncio.to_thread(pdf_parse.find_texts_rects, _pdf_path(pid), page,
                                       [b["text"][p["en"][0]:p["en"][1]] for b, p in pairs])
    except Exception as e:  # 端點掛了不影響閱讀：前端退回問 LLM；不印例外內容以免帶出設定
        status = getattr(getattr(e, "response", None), "status_code", "")
        logging.getLogger("lantern.align").warning("align-map %s p.%s failed: %s %s", pid, page, type(e).__name__, status)
        return {}
    for (b, p), rs in zip(pairs, hits):
        p["rects"] = _in_block(rs, b["bbox"]) or [b["bbox"]]
    db.cache_set(pid, prompts.kind("align_map"), {"h": h, "blocks": amap}, str(page))
    return amap


@app.get("/api/papers/{pid}/align-map")
async def align_map(pid: str, uid: Uid, page: int):
    """逐句對應表 {"blocks": {區塊序號: [{"en": [s,e], "zh": [s,e], "score", "rects"}]}}。
    位置是 b.text / b.tr 的字元索引。還沒翻完、沒設定 LaBSE 或端點失敗都回空的 blocks。"""
    _paper_or_404(pid, uid)
    blocks = db.cache_get(pid, prompts.kind("block_translation"), str(page))
    return {"blocks": await _align_map(pid, page, blocks) if blocks else {}}


class AlignIn(BaseModel):
    page: int
    block: int
    quote: str = Field(min_length=1, max_length=2000)
    direction: Literal["en2zh", "zh2en"] = "en2zh"


@app.post("/api/papers/{pid}/align")
async def align(pid: str, uid: Uid, body: AlignIn):
    """中英對齊：在對照翻譯的同一個區塊裡，找出 quote 對應的那段。
    回傳 {"match": 對應段落（必是子字串，找不到為 ""）, "fallback": 是否只能標整段}；
    zh2en 另回 "rects"：英文原句在頁上的位置（找不到就是整個區塊）。"""
    p = _paper_or_404(pid, uid)
    blocks = db.cache_get(pid, prompts.kind("block_translation"), str(body.page)) or []
    if not 0 <= body.block < len(blocks) or not blocks[body.block].get("tr"):
        raise HTTPException(409, "translation not ready")
    b = blocks[body.block]
    src, dst = (b["text"], b["tr"]) if body.direction == "en2zh" else (b["tr"], b["text"])
    key = f"{body.page}:{body.block}:{body.direction}:{body.quote}"
    match = db.cache_get(pid, prompts.kind("align"), key)
    if match is None:
        match = await features.align_span(src, dst, body.quote)
        if match:  # 失敗的不快取：可能只是暫時連不上
            db.cache_set(pid, prompts.kind("align"), match, key)
    out = {"match": match, "fallback": not match}
    if body.direction == "zh2en":
        hits = await asyncio.to_thread(pdf_parse.find_text_rects, _pdf_path(pid), body.page, match) if match else []
        out["rects"] = _in_block(hits, b["bbox"]) or [b["bbox"]]
    return out


_bg_tasks: set[asyncio.Task] = set()


class ImageIn(BaseModel):
    image: str  # data:image/png;base64,...
    page: int = 0
    question: str = ""
    history: str = ""


@app.post("/api/papers/{pid}/explain-image")
async def explain_image(pid: str, uid: Uid, body: ImageIn):
    p = _paper_or_404(pid, uid)
    return sse(llm.stream_chat(features.image_messages(p, body.image, body.page, body.question, body.history), task="vision"))


class ChatIn(BaseModel):
    question: str
    page: int | None = None


@app.post("/api/papers/{pid}/chat")
async def chat(pid: str, uid: Uid, body: ChatIn):
    p = _paper_or_404(pid, uid, write=True)
    history = db.list_messages(pid, limit=1000, ctx=True)
    if history and (history[-1]["role"], history[-1]["content"]) == ("user", body.question):
        mid = history.pop()["id"]  # 上次沒答完，再試一次：不要留下兩個一樣的問題
    else:
        mid = db.add_message(pid, "user", body.question)
    kept = [""]

    def save(ctx: str) -> None:
        kept[0] = ctx
        db.set_message_ctx(mid, ctx)

    async def answer() -> AsyncIterator[str | dict]:
        text = ""
        async for piece in features.chat_stream(p, history, body.question, body.page, save):
            text += piece
            yield piece
        before = [m["ctx"] for m in history if m["role"] == "user"][-features.KEEP:]
        yield reading.receipt(p, [*before, kept[0]], text)
    return sse(answer(), on_done=lambda t: db.add_message(pid, "assistant", t))


@app.get("/api/papers/{pid}/chat")
def chat_history(pid: str, uid: Uid):
    p = _paper_or_404(pid, uid)
    out, ctxs = [], []
    for m in db.list_messages(pid, limit=200, ctx=True):
        if m["role"] == "user":
            ctxs.append(m["ctx"])
        extra = {} if m["role"] == "user" else reading.receipt(p, ctxs[-features.KEEP - 1:], m["content"])
        out.append({"role": m["role"], "content": m["content"], **extra})
    return out


class ClaimIn(BaseModel):
    page: int  # 從 0 起
    text: str = Field(min_length=1, max_length=2000)


@app.post("/api/papers/{pid}/locate")
async def locate(pid: str, body: ClaimIn, uid: Uid):
    """回答裡某句引用對應到那一頁的哪一段、段裡的哪一句（座標 0–1），點引用時亮出來。沒把握是哪一句時 line 是空的。"""
    rects, line = await reading.locate(_paper_or_404(pid, uid), body.page, body.text)
    hits = await asyncio.to_thread(pdf_parse.find_text_rects, _pdf_path(pid), body.page, line) if line else []
    return {"rects": rects, "line": [r for r in hits if any(_in_block([r], b) for b in rects)]}


@app.delete("/api/papers/{pid}/chat")
def chat_clear(pid: str, uid: Uid):
    _paper_or_404(pid, uid, write=True)
    db.clear_messages(pid)
    return {"ok": True}


@app.get("/api/papers/{pid}/summary")
async def summary(pid: str, uid: Uid, refresh: bool = False):
    p = _paper_or_404(pid, uid)
    kind = prompts.kind("summary")
    cached = None if refresh else db.cache_get(pid, kind)
    if cached:
        return sse(_cached_text(cached))
    if refresh:
        db.cache_set(pid, prompts.kind("digest"), "")  # 重新產生＝重讀，逐章重點也重做

    async def write() -> AsyncIterator[str]:  # 長論文要先逐章讀過；放在串流裡，出錯時使用者才看得到原因
        async for piece in llm.stream_chat(await features.summary_messages(p), task="summary", max_tokens=3000):
            yield piece
    return sse(write(), on_done=lambda t: db.cache_set(pid, kind, t))


@app.post("/api/papers/{pid}/auto-highlight")
async def auto_highlight(pid: str, uid: Uid, refresh: bool = False):
    p = _paper_or_404(pid, uid, write=True) | {"id": pid}  # refresh 會刪掉擁有者的 auto:* 標註，不算快取
    existing = [a for a in db.list_annotations(pid) if a["kind"].startswith("auto:")]
    if existing and not refresh:
        return existing
    for a in existing:
        db.delete_annotation(a["id"])
    hls = await features.auto_highlight(p, _pdf_path(pid))
    return [db.add_annotation(pid, h) for h in hls]


@app.get("/api/papers/{pid}/outline-ai")
async def outline_ai(pid: str, uid: Uid):
    p = _paper_or_404(pid, uid)
    cached = db.cache_get(pid, "outline")
    if cached is None:
        cached = await features.ai_outline(p)
        db.cache_set(pid, "outline", cached)
    return cached


def _figures(pid: str) -> list[dict]:
    cached = db.cache_get(pid, "figures")
    if cached is None:
        cached = pdf_parse.find_figures(_pdf_path(pid))
        db.cache_set(pid, "figures", cached)
    return cached


@app.get("/api/papers/{pid}/figures")
def figures(pid: str, uid: Uid):
    """所有圖 / 表的位置與圖說，前端滑過 "Figure 3" 時用來預覽。"""
    _paper_or_404(pid, uid)
    return _figures(pid)


@app.get("/api/papers/{pid}/figures/{kind}/{num}.png")
def figure_png(pid: str, uid: Uid, kind: str, num: str):
    _paper_or_404(pid, uid)
    fig = next((f for f in _figures(pid) if f["kind"] == kind and f["num"] == num), None)
    if not fig:
        raise HTTPException(404, "找不到這張圖")
    png = pdf_parse.render_page_png(_pdf_path(pid), fig["page"], 144, fig["bbox"])
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


def _mark_in_library(recs: list[dict], uid: str) -> list[dict]:
    """推薦清單裡已經在論文庫的，標上 in_library（用 arXiv 編號或標題比對）。"""
    have_arxiv, have_title = set(), set()
    for p in db.list_papers(uid):
        m = re.match(r"arXiv-(\d{4}\.\d{4,5})", p["filename"] or "")
        if m:
            have_arxiv.add(m.group(1))
        have_title.add((p["title"] or "").lower().strip())
    for r in recs:
        ax = (r.get("externalIds") or {}).get("ArXiv")
        r["in_library"] = ax in have_arxiv or (r.get("title") or "").lower().strip() in have_title
    return recs


@app.get("/api/papers/{pid}/related")
async def related(pid: str, uid: Uid, refresh: bool = False):
    """與這篇相關的論文。"""
    p = _paper_or_404(pid, uid)
    if not llm.current_cfg()["s2_lookup"]:
        raise HTTPException(503, "已關閉 Semantic Scholar（.env 的 SEMANTIC_SCHOLAR_LOOKUP=false），沒有推薦資料來源")
    cached = None if refresh else db.cache_get(pid, "related")
    if cached is None:
        try:
            sid = await features.s2_paper_id(p)
            if not sid:
                raise HTTPException(404, "Semantic Scholar 找不到這篇論文，無法推薦")
            cached = await features.recommend([sid])
        except features.S2Error as e:
            raise HTTPException(503, str(e))
        db.cache_set(pid, "related", cached)
    return _mark_in_library(cached, uid)


@app.get("/api/recommendations")
async def recommendations(uid: Uid):
    """依整個論文庫推薦（Moonlight 的 Scholar Deep Search 類似功能）。"""
    if not llm.current_cfg()["s2_lookup"]:
        raise HTTPException(503, "已關閉 Semantic Scholar（.env 的 SEMANTIC_SCHOLAR_LOOKUP=false），沒有推薦資料來源")
    ids = []
    try:
        for p in db.list_papers(uid)[:30]:
            sid = await features.s2_paper_id(db.get_paper(p["id"]))
            if sid:
                ids.append(sid)
        if not ids:
            raise HTTPException(404, "論文庫是空的，或都在 Semantic Scholar 找不到")
        recs = await features.recommend(ids, limit=20)
    except features.S2Error as e:
        raise HTTPException(503, str(e))
    return _mark_in_library(recs, uid)


@app.get("/api/papers/{pid}/region.png")
def region_png(pid: str, uid: Uid, page: int, x0: float, y0: float, x1: float, y1: float):
    """頁面上任一塊區域（0~1 座標）的 PNG：接續框選解釋的對話時，重新取得當時框的圖。"""
    p = _paper_or_404(pid, uid)
    if not (0 <= page < p["meta"]["num_pages"] and 0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise HTTPException(400, "頁碼或區域超出範圍")
    png = pdf_parse.render_page_png(_pdf_path(pid), page, 150, [x0, y0, x1, y1])
    return Response(png, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/papers/{pid}/reference-search")
async def reference_search(pid: str, uid: Uid, author: str, year: str):
    """作者-年份引用：(Peters et al., 2018a) → author=Peters&year=2018a"""
    p = _paper_or_404(pid, uid)
    key = pdf_parse.match_author_year(p["meta"]["references"], author, year)
    if key is None:
        return {"num": f"{author} {year}", "raw": None, "paper": None}
    return await reference(pid, uid, key)


@app.get("/api/papers/{pid}/reference/{num}")
async def reference(pid: str, uid: Uid, num: str):
    p = _paper_or_404(pid, uid)
    cached = db.cache_get(pid, "reference", num)
    if cached is None:
        cached = await features.lookup_reference(p, num)
        if cached.get("paper"):
            db.cache_set(pid, "reference", cached, num)
    return cached


@app.get("/api/papers/{pid}/references")
def references(pid: str, uid: Uid):
    """整篇的參考文獻清單，給活動面板的「引用」分頁。"""
    refs = _paper_or_404(pid, uid)["meta"]["references"]
    return [{"num": k, "raw": v} for k, v in refs.items()]


@app.get("/api/papers/{pid}/reference/{num}/why")
async def reference_why(pid: str, uid: Uid, num: str):
    """引用卡片的「為何引用」：找出正文引用它的句子，請 AI 說明引用原因、值不值得讀（SSE，會快取）。"""
    p = _paper_or_404(pid, uid)
    ref = p["meta"]["references"].get(num)
    if not ref:
        raise HTTPException(404, "找不到這筆參考文獻")
    kind = prompts.kind("cite_reason")
    cached = db.cache_get(pid, kind, num)
    if cached:
        return sse(_cached_text(cached))
    return sse(llm.stream_chat(features.cite_reason_messages(p, num, ref), task="cite"),
               on_done=lambda t: db.cache_set(pid, kind, t, num))


@app.get("/api/papers/{pid}/suggestions")
async def suggestions(pid: str, uid: Uid):
    p = _paper_or_404(pid, uid)
    kind = prompts.kind("suggestions")
    cached = db.cache_get(pid, kind)
    if cached is None:
        cached = await features.suggested_questions(p)
        if cached:
            db.cache_set(pid, kind, cached)
    return cached

# ---------------- 註解 ----------------
class AlignMark(BaseModel):
    """螢光筆在譯文裡的對應：第 block 個翻譯區塊裡的 zh 這段（空字串 = 標整段）。"""
    block: int = Field(ge=0)
    zh: str = Field("", max_length=4000)


class AnnotIn(BaseModel):
    page: int
    rects: list[list[float]]
    # 標準色名稱或自訂色 #rrggbb；explain / image / comment 是解釋（文字 / 框選）與註解的標記
    color: str = Field("yellow", pattern=r"^(yellow|green|blue|pink|purple|explain|image|comment|#[0-9a-fA-F]{6})$")
    text: str = ""
    comment: str = ""  # 螢光筆的備註；kind=explain 時存 AI 的解釋（含追問）；kind=comment 時是註解內容
    kind: Literal["user", "explain", "comment"] = "user"  # auto:* 只能由自動標註產生
    align: AlignMark | None = None


@app.get("/api/papers/{pid}/annotations")
def annotations(pid: str, uid: Uid):
    _paper_or_404(pid, uid)
    return db.list_annotations(pid)


@app.post("/api/papers/{pid}/annotations")
def add_annotation(pid: str, uid: Uid, body: AnnotIn):
    _paper_or_404(pid, uid, write=True)
    return db.add_annotation(pid, body.model_dump())


class CommentIn(BaseModel):
    comment: str | None = None
    align: AlignMark | None = None


def _own_annotation(aid: str, uid: str) -> None:
    pid = db.annotation_paper(aid)
    if not pid:
        raise HTTPException(404, "annotation not found")
    _paper_or_404(pid, uid, write=True)  # 只給修改、刪除用


@app.patch("/api/annotations/{aid}")
def edit_annotation(aid: str, body: CommentIn, uid: Uid):
    _own_annotation(aid, uid)
    db.update_annotation(aid, body.comment, body.align.model_dump() if body.align else None)
    return {"ok": True}


@app.delete("/api/annotations/{aid}")
def remove_annotation(aid: str, uid: Uid):
    _own_annotation(aid, uid)
    db.delete_annotation(aid)
    return {"ok": True}


# ---------------- 論文筆記（docs/notes-design.md）----------------
# 筆記是私人的：不餵給 Wiki、問答
class NoteIn(BaseModel):
    markdown: str = Field(max_length=1_000_000)
    base_updated: float | None = None  # 前端上次讀到／存到的 updated；還沒有筆記 = null


@app.get("/api/papers/{pid}/note")
def get_note(pid: str, uid: Uid):
    _paper_or_404(pid, uid)
    return db.get_note(uid, pid) or {"markdown": "", "updated": None}


@app.put("/api/papers/{pid}/note")
def put_note(pid: str, uid: Uid, body: NoteIn):
    _paper_or_404(pid, uid, write=True)
    ok, out = db.save_note(uid, pid, body.markdown, body.base_updated)
    return out if ok else JSONResponse(out, status_code=409)  # 另一個分頁先存了：回伺服器那份讓前端處理


@app.post("/api/papers/{pid}/note/draft")
async def note_draft(pid: str, uid: Uid):
    p = _paper_or_404(pid, uid) | {"id": pid}
    msgs = features.note_draft_messages(p, db.list_annotations(pid), db.cache_get(pid, prompts.kind("summary")))
    if not msgs:
        raise HTTPException(400, "這篇還沒有標註，先畫幾處重點再擬稿")  # 不當成草稿串回去，不然會被插進筆記
    return sse(llm.stream_chat(msgs, task="note", max_tokens=3000))


# ---------------- Workspace ----------------
class NameIn(BaseModel):
    name: str = Field(min_length=1)


class PaperRefIn(BaseModel):
    paper_id: str


@app.get("/api/workspaces")
def workspaces(uid: Uid):
    return db.list_workspaces(uid)


@app.post("/api/workspaces")
def create_workspace(body: NameIn, uid: Uid):
    return db.get_workspace(uid, db.add_workspace(uid, body.name.strip()))


@app.patch("/api/workspaces/{wid}")
def rename_workspace(wid: str, body: NameIn, uid: Uid):
    _ws_or_404(wid, uid)
    db.rename_workspace(wid, body.name.strip())
    return _ws_or_404(wid, uid)


@app.delete("/api/workspaces/{wid}")
def delete_workspace(wid: str, uid: Uid):
    _ws_or_404(wid, uid)
    db.delete_workspace(wid)
    return {"ok": True}


@app.post("/api/workspaces/{wid}/papers")
async def add_to_workspace(wid: str, body: PaperRefIn, uid: Uid):  # async：背景任務要在事件迴圈裡建立
    _ws_or_404(wid, uid)
    _paper_or_404(body.paper_id, uid, write=True)
    db.add_to_workspace(wid, body.paper_id)
    _auto_wiki(uid, wid)
    return {"ok": True}


@app.delete("/api/workspaces/{wid}/papers/{pid}")
def remove_from_workspace(wid: str, pid: str, uid: Uid):
    _ws_or_404(wid, uid)
    db.remove_from_workspace(wid, pid)
    return {"ok": True}


# ---------------- Workspace wiki（docs/wiki.md）----------------
# 正在跑的更新：wid → 已推出的進度（None = 結束）。更新是背景任務，不綁瀏覽器連線：
# 重新整理或離開頁面不會中斷，再打開 Wiki 會接回同一個進度。
_wiki_jobs: dict[str, list] = {}  # shortcut: in-process state, breaks with multiple uvicorn workers


async def _wiki_job(wid: str, uid: str) -> None:
    llm.background.set(True)
    steps = _wiki_jobs[wid]
    try:
        while True:
            async for step in features.update_wiki(wid):
                steps.append(step)
            # 跑的期間又加了論文、且自動整理仍開著 → 接著再跑一輪
            if not (db.wiki_pending(wid) and db.wiki_rules(wid).get("auto")):
                break
    except Exception as e:  # 已整理好的論文已寫入 wiki_ingested，再按一次只做剩下的
        logging.getLogger("lantern.wiki").error("workspace %s: %s: %s", wid, type(e).__name__, e, exc_info=True, extra={"task": "wiki"})
        steps.append({"error": llm.explain(e)})
    finally:
        steps.append(None)
        _wiki_jobs.pop(wid, None)


def _start_wiki(wid: str, uid: str) -> list:
    """沒在跑就啟動背景更新；回傳該任務的進度串列。"""
    if wid not in _wiki_jobs:
        _wiki_jobs[wid] = []
        task = asyncio.create_task(_wiki_job(wid, uid))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
    return _wiki_jobs[wid]


def _auto_wiki(uid: str, wid: str) -> None:
    if db.wiki_rules(wid).get("auto"):
        _start_wiki(wid, uid)


@app.get("/api/workspaces/{wid}/wiki")
def wiki(wid: str, uid: Uid):
    _ws_or_404(wid, uid)
    return {"pages": db.wiki_pages(wid), "pending": len(db.wiki_pending(wid)), "running": wid in _wiki_jobs}


@app.get("/api/workspaces/{wid}/wiki/{slug}")
def wiki_page(wid: str, slug: str, uid: Uid):
    _ws_or_404(wid, uid)
    page = db.wiki_page(wid, slug)
    if not page:
        raise HTTPException(404, "wiki page not found")
    return page


class WikiPageIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    markdown: str = Field(max_length=200_000)
    base: float  # 讀到這一頁時的 updated


@app.put("/api/workspaces/{wid}/wiki/{slug}")
def put_wiki_page(wid: str, slug: str, uid: Uid, body: WikiPageIn):
    """使用者改一頁。只改標題不算改內容，之後更新 Wiki 照樣會整理它。"""
    old = wiki_page(wid, slug, uid)
    known = {p["id"] for p in db.list_papers(uid, wid)}
    cited = set(re.findall(r"\[\[paper:([\w-]+)", body.markdown)) & known  # 只收這個 workspace 的論文
    ok = db.wiki_save(wid, slug, body.title.strip() or old["title"], body.markdown, sorted({*old["sources"], *cited}),
                      mine=bool(old["edited"]) or body.markdown != old["markdown"], base=body.base)
    page = db.wiki_page(wid, slug)
    if not ok:  # 別的分頁或 Wiki 更新先存了：回伺服器那份，讓前端把你寫的留著
        return JSONResponse(page or {"detail": "這一頁剛被刪掉了"}, status_code=409)
    return page


@app.delete("/api/workspaces/{wid}/wiki/{slug}")
def delete_wiki_page(wid: str, slug: str, uid: Uid):
    wiki_page(wid, slug, uid)
    if slug == "index":
        raise HTTPException(400, "首頁不能刪")
    db.wiki_delete(wid, slug)
    return {"ok": True}


@app.get("/api/workspaces/{wid}/wiki/{slug}/versions")
def wiki_page_versions(wid: str, slug: str, uid: Uid):
    wiki_page(wid, slug, uid)
    return db.wiki_versions(wid, slug)


@app.post("/api/workspaces/{wid}/wiki/{slug}/versions/{vid}/restore")
def restore_wiki_page(wid: str, slug: str, vid: int, uid: Uid):
    """換回以前的內容；換回 AI 寫的那份，之後更新 Wiki 就會再整理這一頁。"""
    page = wiki_page(wid, slug, uid)
    v = next((v for v in db.wiki_versions(wid, slug) if v["id"] == vid), None)
    if not v:
        raise HTTPException(404, "version not found")
    db.wiki_save(wid, slug, v["title"], v["markdown"], page["sources"], mine=v["mine"])
    return db.wiki_page(wid, slug)


class ReviseIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=600)


@app.post("/api/workspaces/{wid}/wiki/{slug}/revise")
async def revise_wiki_page(wid: str, slug: str, uid: Uid, body: ReviseIn):
    """請 AI 改一頁：只回改好的內容，使用者按「採用」才存。"""
    page = wiki_page(wid, slug, uid)
    return sse(llm.stream_chat(await features.wiki_revise_messages(page, body.instruction.strip()), task="wiki", max_tokens=6000))


class WikiRulesIn(BaseModel):
    length: Literal["short", "mid", "long"] = "mid"
    parts: list[Literal["def", "use", "compare", "debate", "limit", "ideas"]] = Field(default_factory=lambda: [*prompts.WIKI_PARTS_DEFAULT], min_length=1)
    note: str = Field("", max_length=600)
    auto: bool = False  # 加入論文就在背景更新 Wiki


@app.get("/api/workspaces/{wid}/wiki-rules")
def get_wiki_rules(wid: str, uid: Uid):
    _ws_or_404(wid, uid)
    return WikiRulesIn(**db.wiki_rules(wid)).model_dump()


@app.put("/api/workspaces/{wid}/wiki-rules")
def put_wiki_rules(wid: str, uid: Uid, body: WikiRulesIn):
    _ws_or_404(wid, uid)
    db.set_wiki_rules(wid, body.model_dump())
    return body.model_dump()


@app.post("/api/workspaces/{wid}/wiki/update")
async def wiki_update(wid: str, uid: Uid):
    """開始更新；已經在跑就接上同一個進度（不會跑第二份）。"""
    _ws_or_404(wid, uid)
    steps = _start_wiki(wid, uid)

    async def follow() -> AsyncIterator[str]:
        i = 0
        while True:
            while i >= len(steps):
                await asyncio.sleep(0.3)
            step, i = steps[i], i + 1
            if step is None:
                return
            yield {"error": step["error"]} if "error" in step else json.dumps(step, ensure_ascii=False)  # 錯誤 _wiki_job 記過了

    return sse(follow())


class AskIn(BaseModel):
    question: str
    papers: list[str] | None = None  # 只看這幾篇；None＝這個 workspace 的全部


class QaIn(BaseModel):
    question: str
    answer: str


@app.post("/api/workspaces/{wid}/ask")
async def wiki_ask(wid: str, uid: Uid, body: AskIn):
    _ws_or_404(wid, uid)
    if not db.wiki_pages(wid):
        raise HTTPException(400, "先按更新 Wiki")
    only = None
    if body.papers is not None:
        known = {p["id"] for p in db.list_papers(uid, wid)}
        only = [p for p in dict.fromkeys(body.papers) if p in known]
        if not only:
            raise HTTPException(400, "選的論文已經不在這個研究主題裡")
    history = db.list_wiki_messages(wid)
    again = bool(history) and [history[-1][k] for k in ("role", "content", "papers")] == ["user", body.question, only]  # 同 chat()
    msgs = await features.wiki_ask_messages(wid, history[:-1] if again else history, body.question, only)
    if not again:
        db.add_wiki_message(wid, "user", body.question, only)
    return sse(llm.stream_chat(msgs, task="wiki"), on_done=lambda t: db.add_wiki_message(wid, "assistant", t))


@app.get("/api/workspaces/{wid}/ask")
def wiki_ask_history(wid: str, uid: Uid):
    _ws_or_404(wid, uid)
    return db.list_wiki_messages(wid)


@app.delete("/api/workspaces/{wid}/ask")
def wiki_ask_clear(wid: str, uid: Uid):
    _ws_or_404(wid, uid)
    db.clear_wiki_messages(wid)
    return {"ok": True}


@app.delete("/api/workspaces/{wid}/ask/{mid}")
def wiki_ask_delete(wid: str, mid: int, uid: Uid):
    """刪單一題（問題 id 來自 GET /ask），連同它的回答。"""
    _ws_or_404(wid, uid)
    if not db.delete_wiki_exchange(wid, mid):
        raise HTTPException(404, "question not found")
    return {"ok": True}


@app.post("/api/workspaces/{wid}/ask/save")
async def wiki_ask_save(wid: str, uid: Uid, body: QaIn):
    _ws_or_404(wid, uid)
    page = await features.wiki_qa_page(body.question, body.answer)
    cited = set(re.findall(r"\[\[paper:([\w-]+)", body.answer))
    sources = sorted(cited & {p["id"] for p in db.list_papers(uid, wid)})  # 只收這個 workspace 的論文
    slug = f"qa-{db.new_id()}"
    db.wiki_save(wid, slug, page["title"], page["markdown"], sources)
    return {"slug": slug, "title": page["title"]}


@app.get("/api/papers/{pid}/wiki")
def paper_wiki(pid: str, uid: Uid):
    _paper_or_404(pid, uid)
    return db.wiki_backlinks(uid, pid)


@app.get("/api/health")
async def health(request: Request, uid: str | None = Cookie(None)):
    """未登入時僅回傳輕量狀態（不呼叫外部模型，避免未授權燒費）；已登入才實測各模型角色。"""
    try:
        resolved_uid = await auth.current_user(request, uid)
    except HTTPException:
        resolved_uid = None
    if not resolved_uid:
        eff = settings.resolve(include_user=False)
        return {"ok": True, "llm_configured": eff["llm_configured"]}
    return await llm.check_all()


# 最後一道：就算回答裡混進惡意內容，瀏覽器也不執行外來程式、不把資料送出去。
# 程式只准從自己這裡載入（都收在 frontend/vendor/）；外部只剩網路字體，連不到也不影響使用
_CSP = "; ".join([
    "default-src 'none'", "script-src 'self'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com", "font-src 'self' data: https://fonts.gstatic.com",
    "img-src 'self' data: blob:", "connect-src 'self'", "worker-src 'self' blob:", "base-uri 'none'", "form-action 'self'", "frame-ancestors 'none'"])
_SAFE_HEADERS = {"Content-Security-Policy": _CSP, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}


class _FrontendFiles(StaticFiles):
    """前端檔案每次都跟伺服器確認版本（有 ETag，沒改就回 304 不重傳），
    否則瀏覽器會拿快取裡的舊 CSS / JS，改版後要強制重新整理才看得到。"""

    async def get_response(self, path, scope):
        if scope["path"].startswith("/api/"):  # 打錯的 API 回 JSON，不回 404.html
            raise HTTPException(404)
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        resp.headers.update(_SAFE_HEADERS)
        return resp


# 前端靜態檔：放最後，才不會蓋掉 /api 路由
app.mount("/", _FrontendFiles(directory=config.ROOT / "frontend", html=True), name="frontend")
