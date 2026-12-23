"""日誌：stdout 一行一個 JSON（k8s 直接收、jq 好查）；WARNING 以上另存 events 表（docs/logging.md）。"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime

from . import config, db, llm

_plain = logging.Formatter()  # 只拿來排 traceback


def _task(record: logging.LogRecord) -> str | None:
    """哪個功能：extra={"task": …}，或 llm.stream_chat 標在例外上的（traceback 裡的，或當成參數寫進訊息的）。"""
    args = record.args if isinstance(record.args, tuple) else ()
    return next((t for x in (record, (record.exc_info or (None, None))[1], *args) if isinstance(t := getattr(x, "task", None), str)), None)


def _detail(record: logging.LogRecord) -> str | None:
    """具體的經過：traceback，或逾時的細節。畫面上只說「回應逾時」，要查就看這裡。"""
    if record.exc_info:
        return _plain.formatException(record.exc_info)
    args = record.args if isinstance(record.args, tuple) else ()
    return next((x.detail for x in args if isinstance(x, llm.ModelSilent)), None) or None


def _ctx(record: logging.LogRecord) -> tuple:
    return *llm.usage_ctx.get(), _task(record)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": datetime.fromtimestamp(record.created).astimezone().isoformat(timespec="milliseconds"),
               "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        out |= {k: v for k, v in zip(("user", "paper", "task"), _ctx(record)) if v}
        out |= getattr(record, "data", {})  # extra={"data": {…}}：數字各自一欄，jq 才好算
        if record.exc_info:
            out["exc"] = _plain.formatException(record.exc_info)
        elif detail := _detail(record):
            out["detail"] = detail
        return json.dumps(out, ensure_ascii=False)


class EventHandler(logging.Handler):
    """WARNING 以上寫進 events 表。db.add_event 只用 sqlite3、不寫 log，不會繞回自己。"""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            db.add_event(record.created, record.levelname, record.name, *_ctx(record), record.getMessage(), _detail(record))
        except Exception:  # 資料庫寫不進去不能讓原本的程式出錯
            self.handleError(record)


def _not_asgi_dup(record: logging.LogRecord) -> bool:
    # 500 已由 main.py 的 exception handler 記過（帶使用者、論文）；Starlette 會再丟給 uvicorn 記一次
    return not record.getMessage().startswith("Exception in ASGI application")


def setup() -> None:
    root = logging.getLogger()
    root.setLevel(logging.getLevelNamesMapping().get(config.LOG_LEVEL, logging.INFO))  # 打錯字就用 INFO，不要起不來
    if not any(isinstance(h, EventHandler) for h in root.handlers):  # 測試裡會重複呼叫
        out = logging.StreamHandler(sys.stdout)
        out.setFormatter(JsonFormatter())
        root.addHandler(out)
        root.addHandler(EventHandler())
    # uvicorn 啟動時自己掛了純文字 handler；拿掉改交給 root，access log 也變 JSON
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.error").addFilter(_not_asgi_dup)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # 每個模型請求一行 INFO，太吵
