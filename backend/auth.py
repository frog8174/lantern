"""認證與權限依賴：由 main.py 與 console.py 共用。"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Annotated

from fastapi import Cookie, Depends, HTTPException, Request
from fastapi.responses import Response

from . import config, db, llm

USAGE_COLS = [
    "time", "user", "user_id", "paper_id", "paper_title", "task", "model",
    "input", "output", "cache_write", "cache_read", "cost_usd",
]


async def current_user(request: Request, uid: str | None = Cookie(None)) -> str:
    """依 AUTH_MODE 解析目前登入使用者，並設定 llm.usage_ctx。"""
    mode = config.AUTH_MODE
    if mode == "local":
        db.ensure_local_user(config.LOCAL_USER_ID, config.LOCAL_USER_NAME)
        uid = config.LOCAL_USER_ID
    elif mode in ("oidc", "password"):
        uid = request.session.get("uid")
    if not uid or not db.get_user(uid):
        raise HTTPException(401, "not logged in")
    llm.usage_ctx.set((uid, None))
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
