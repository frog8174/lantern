"""認證與權限依賴：由 main.py 與 console.py 共用。"""
from __future__ import annotations

import csv
import io
import logging
import math
import time
from datetime import datetime
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request
from fastapi.responses import Response

from . import config, db, lang, llm

USAGE_COLS = [
    "time", "user", "user_id", "paper_id", "paper_title", "task", "model",
    "input", "output", "cache_write", "cache_read", "cost_usd",
]


async def current_user(request: Request, uid: str | None = Cookie(None)) -> str:
    """依 AUTH_MODE 解析目前登入使用者，並設定 llm.usage_ctx、lang.browser。"""
    mode = config.AUTH_MODE
    if mode == "local":
        db.ensure_local_user(config.LOCAL_USER_ID, config.LOCAL_USER_NAME)
        uid = config.LOCAL_USER_ID
    elif mode in ("oidc", "password"):
        uid = request.session.get("uid")
    if not uid or not db.get_user(uid):
        raise HTTPException(401, "not logged in")
    llm.usage_ctx.set((uid, None))
    lang.browser.set(lang.from_header(request.headers.get("accept-language", "")))
    return uid


def is_admin(u: dict | None) -> bool:
    if not u:
        return False
    if config.AUTH_MODE == "local":
        return True
    if {u["id"].lower(), (u.get("email") or "").lower()} & config.ADMIN_USERS:
        return True
    meta = db.get_user_meta(u["id"])
    return bool(meta and meta.get("role") == "admin")


def admin_or_403(uid: str = Depends(current_user)) -> str:
    if not is_admin(db.get_user(uid)):
        raise HTTPException(403, "admins only")
    return uid


def display_user(uid: str) -> str:
    u = db.get_user(uid) or {}
    return u.get("email") or u.get("name") or uid


# 猜密碼的限制：同一個來源猜同一個帳號 5 次、或任何來源合計猜同一個帳號 30 次，就等 15 分鐘。
# 第二條擋換 IP 的人；數字放寬是因為它也能被拿來把別人鎖在外面（已經登入的不受影響）。
# shortcut: 記在記憶體，重啟就歸零；多個程序各算各的，要跑多副本時改存資料庫
LOGIN_WINDOW = 15 * 60
_login_fails: dict[tuple[str, str], list[float]] = {}


def _login_keys(name: str, ip: str) -> list[tuple[tuple[str, str], int]]:
    return [((name, ip), 5), ((name, "*"), 30)]


def login_wait(name: str, ip: str) -> int:
    """還要等幾秒才能再試；0＝可以試。"""
    now, wait = time.time(), 0
    for key, limit in _login_keys(name, ip):
        recent = [t for t in _login_fails.get(key, []) if now - t < LOGIN_WINDOW]
        if len(recent) >= limit:
            wait = max(wait, math.ceil(recent[-limit] + LOGIN_WINDOW - now))
    return wait


def login_failed(name: str, ip: str) -> None:
    now = time.time()
    if len(_login_fails) > 10_000:  # 帳號名稱是對方填的，不能讓它無限長大
        for k in [k for k, v in _login_fails.items() if now - v[-1] >= LOGIN_WINDOW]:
            del _login_fails[k]
    for key, limit in _login_keys(name, ip):
        _login_fails[key] = (_login_fails.get(key, []) + [now])[-limit:]
        if len(_login_fails[key]) == limit:
            logging.getLogger("lantern.auth").warning("login throttled after %d failures", limit)  # 不記帳號：可能誤打成密碼


def login_ok(name: str, ip: str) -> None:
    for key, _ in _login_keys(name, ip):
        _login_fails.pop(key, None)


Uid = Annotated[str, Depends(current_user)]
AdminUid = Annotated[str, Depends(admin_or_403)]


def usage_csv_response(days: int) -> Response:
    days = max(1, min(days, 365))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(USAGE_COLS)
    for ts, *rest in db.usage_rows(days):
        w.writerow([datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")] +
                   ["'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v for v in rest])
    return Response(
        "\ufeff" + buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="lantern-usage-{days}d.csv"'},
    )
