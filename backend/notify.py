"""出事時傳訊息給管理者（docs/notify.md）：NOTIFY_URL 是 Slack 格式的 webhook。

    python -m backend.notify        傳一則測試訊息

每分鐘看一次 events 表。同樣的錯誤併成一件，6 小時內只說一次；標成處理好之後又發生會再說。
訊息只有「哪個功能、哪種錯誤、幾次」和後台連結：論文內容、使用者和回報的文字不送到外面的服務。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter

import httpx

from . import config, db

log = logging.getLogger("lantern.notify")
REPEAT = 6 * 3600
MAX_LINES = 5
_KIND = re.compile(r"\b[A-Z]\w*(?:Error|Exception|Timeout)\b")
_last: dict = {}  # 給後台看：{"ok": 上次成功的時間, "error": 這次失敗的原因}


def _name(i: dict) -> str:
    """哪個功能、哪種錯誤。後台連訊息內容都比對；這裡放寬，模型壞掉時才不會每種訊息各說一次。"""
    if i["level"] == "REPORT":
        return "有人回報問題"
    kind = _KIND.search(i["message"] or "")
    where = {"lantern.backup": "備份或磁碟"}.get(i["source"]) or i["task"] or i["source"] or "其他"
    return f"{where}：{kind[0]}" if kind else where


def pending(state: dict, now: float) -> tuple[dict[str, int], dict]:
    """這次要說的 {哪件事: 幾次}（新的在前），和說完之後要記下的狀態。"""
    after = state.get("after", now)  # 第一次打開通知：以前的不補說
    said = {k: t for k, t in state.get("said", {}).items() if now - t < REPEAT}
    fresh, top = Counter(), after
    for i in db.issues(since=after):
        top, name = max(top, i["last"]), _name(i)
        if i["level"] == "REPORT" or i["level"] == "ERROR" and name not in said:
            fresh[name] += i["count"]
    return fresh, {"after": top, "said": said | {n: now for n in fresh}}


def forget(key: str) -> None:
    """後台標成處理好了：之後又發生就要再說，不等 6 小時。"""
    state, i = db.get_state("notify"), next((i for i in db.issues() if i["key"] == key), None)
    if i and state.get("said", {}).pop(_name(i), None):
        db.set_state("notify", state)


async def send(text: str) -> None:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(config.NOTIFY_URL, json={"text": text})
    if r.status_code >= 300:  # 不寫網址：webhook 網址本身就是密碼
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:80]}")


def message(items: dict[str, int]) -> str:
    lines = [f"• {name}{f'，{n} 次' if n > 1 else ''}" for name, n in items.items()]
    more = [f"…還有 {len(lines) - MAX_LINES} 件"] if len(lines) > MAX_LINES else []
    return "\n".join([f"Lantern 有 {len(lines)} 件事要看", *lines[:MAX_LINES], *more, f"{config.PUBLIC_BASE_URL}/console/#issues"])


async def check() -> int:
    """看一次、有事就送。送不出去就不記，下一分鐘再試。"""
    state = db.get_state("notify")
    items, after = await asyncio.to_thread(pending, state, time.time())
    if items:
        try:
            await send(message(items))
        except Exception as e:
            if not _last.get("error"):  # 只在變成送不出去的那一次記，不要每分鐘一筆
                log.warning("notify failed: %s", type(e).__name__)
            _last["error"] = f"{type(e).__name__}: {e}"[:120] if isinstance(e, RuntimeError) else type(e).__name__
            return 0
        _last.update(ok=time.time(), error=None)
    if after != state:
        db.set_state("notify", after)
    return len(items)


async def loop() -> None:
    while config.NOTIFY_URL:
        try:
            await check()
        except Exception as e:
            log.warning("notify check failed: %s: %s", type(e).__name__, e)
        await asyncio.sleep(60)


def status() -> dict:
    return {"on": bool(config.NOTIFY_URL), **_last}


if __name__ == "__main__":
    if not config.NOTIFY_URL:
        raise SystemExit("沒有設定 NOTIFY_URL（docs/notify.md）")
    asyncio.run(send(f"Lantern 測試訊息：通知設定好了。\n{config.PUBLIC_BASE_URL}/console/"))
    print("送出了，去頻道看一下。")
