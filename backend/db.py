"""SQLite 儲存：單一檔案 data/app.db，個人使用夠用了。

資料表：
- papers      ：論文本身（檔名、標題、解析結果 JSON）
- chunks      ：切好的段落 + 向量（給檢索）
- cache       ：LLM 產出的快取（摘要、自動標註、整頁翻譯），避免重複花算力。別種語言的存成「種類@語言」（prompts.kind）
- annotations ：使用者的螢光筆與註解
- messages    ：每篇論文的聊天紀錄
- users / workspaces / workspace_papers：使用者、各自的 workspace、論文 ↔ workspace（多對多）
- wiki_pages / wiki_ingested / wiki_messages：workspace 的 LLM wiki 頁面、已整理過的論文、wiki 問答紀錄（規格見 docs/wiki.md）
- wiki_edited / wiki_versions / wiki_rules：使用者改過哪些頁、換掉的舊內容、每個 workspace 的整理方式
- reading     ：每人每天在每一頁讀了幾秒，只有本人看得到（docs/usage.md）
- notes       ：使用者自己寫的論文筆記，每人每篇一份（規格見 docs/notes-design.md）
- events      ：WARNING 以上的日誌（backend/log.py 寫入，見 docs/logging.md）
- issue_state ：後台標成「處理好了」的問題，until＝處理到哪個時間（docs/admin.md）
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta

from . import config

DB_PATH = config.DATA_DIR / "app.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
  id TEXT PRIMARY KEY, user_id TEXT, filename TEXT, title TEXT, created REAL, meta TEXT, tags TEXT DEFAULT '[]',
  note TEXT DEFAULT '', starred INTEGER DEFAULT 0, sha256 TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
  paper_id TEXT, idx INTEGER, page INTEGER, text TEXT, bbox TEXT, emb BLOB,
  PRIMARY KEY (paper_id, idx)
);
CREATE TABLE IF NOT EXISTS cache (
  paper_id TEXT, kind TEXT, key TEXT, value TEXT, PRIMARY KEY (paper_id, kind, key)
);
CREATE TABLE IF NOT EXISTS annotations (
  id TEXT PRIMARY KEY, paper_id TEXT, page INTEGER, rects TEXT, color TEXT,
  text TEXT, comment TEXT, kind TEXT, created REAL, align TEXT DEFAULT 'null'
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, paper_id TEXT, role TEXT, content TEXT, created REAL
);
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT, created REAL, settings TEXT DEFAULT '{}');
CREATE TABLE IF NOT EXISTS llm_usage (
  ts REAL, user_id TEXT, paper_id TEXT, task TEXT, model TEXT,
  input INTEGER, output INTEGER, cache_write INTEGER, cache_read INTEGER, cost REAL
);
CREATE INDEX IF NOT EXISTS llm_usage_ts ON llm_usage(ts);
CREATE TABLE IF NOT EXISTS workspaces (id TEXT PRIMARY KEY, user_id TEXT, name TEXT, created REAL);
CREATE TABLE IF NOT EXISTS workspace_papers (
  workspace_id TEXT, paper_id TEXT, added REAL, PRIMARY KEY (workspace_id, paper_id)
);
CREATE TABLE IF NOT EXISTS wiki_pages (
  workspace_id TEXT, slug TEXT, title TEXT, markdown TEXT, sources TEXT, updated REAL,
  PRIMARY KEY (workspace_id, slug)
);
CREATE TABLE IF NOT EXISTS wiki_ingested (
  workspace_id TEXT, paper_id TEXT, ingested REAL, PRIMARY KEY (workspace_id, paper_id)
);
CREATE TABLE IF NOT EXISTS wiki_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT, role TEXT, content TEXT, created REAL
);
-- 這三張另開，不加欄位在 wiki_pages／workspaces 上：退回 0.5.0 時舊程式照樣能寫入
CREATE TABLE IF NOT EXISTS wiki_edited (workspace_id TEXT, slug TEXT, edited REAL, PRIMARY KEY (workspace_id, slug));
CREATE TABLE IF NOT EXISTS wiki_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT, slug TEXT, title TEXT, markdown TEXT, mine INTEGER, saved REAL
);
CREATE INDEX IF NOT EXISTS wiki_versions_page ON wiki_versions(workspace_id, slug);
CREATE TABLE IF NOT EXISTS wiki_rules (workspace_id TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS reading (
  user_id TEXT, paper_id TEXT, day TEXT, page INTEGER, tr INTEGER, secs REAL,
  PRIMARY KEY (user_id, day, paper_id, page, tr)
);
CREATE TABLE IF NOT EXISTS notes (
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL, paper_id TEXT NOT NULL, markdown TEXT DEFAULT '', created REAL, updated REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS notes_paper ON notes(user_id, paper_id);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, level TEXT, source TEXT,
  user_id TEXT, paper_id TEXT, task TEXT, message TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
CREATE TABLE IF NOT EXISTS issue_state (key TEXT PRIMARY KEY, until REAL);
CREATE TABLE IF NOT EXISTS llm_calls (
  ts REAL, user_id TEXT, paper_id TEXT, task TEXT, model TEXT, result TEXT, background INTEGER,
  queued REAL, first REAL, text REAL, gap REAL, secs REAL
);
CREATE INDEX IF NOT EXISTS llm_calls_ts ON llm_calls(ts);
CREATE TABLE IF NOT EXISTS app_config (
  key TEXT PRIMARY KEY, value TEXT, updated REAL
);
"""


_writing = threading.Lock()


class _Conn(sqlite3.Connection):
    """要寫之前先在程式裡排隊。SQLite 等鎖的方式是睡一下再搶，很多人同時存檔時會有人一直搶不到，
    5 秒後 database is locked。讀不用排。"""
    queued = False

    def _line_up(self, sql: str) -> None:
        if not self.queued and sql.split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE", "BEGIN"):
            self.queued = _writing.acquire(timeout=5)  # 排不到就照 SQLite 原本的方式等

    def execute(self, sql, *args):
        self._line_up(sql)
        return super().execute(sql, *args)

    def executemany(self, sql, *args):
        self._line_up(sql)
        return super().executemany(sql, *args)


@contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=5.0, factory=_Conn)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    try:
        yield c
        c.commit()
    finally:
        c.close()
        if c.queued:
            _writing.release()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        # 舊資料庫升級：users 加上 settings 欄（JSON 物件）
        ucols = {r["name"] for r in c.execute("PRAGMA table_info(users)")}
        if "settings" not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN settings TEXT DEFAULT '{}'")
        if "email" not in ucols:  # Keycloak 登入帶回的 email
            c.execute("ALTER TABLE users ADD COLUMN email TEXT DEFAULT ''")
        if "password_hash" not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN password_hash TEXT DEFAULT ''")
        if "role" not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
        if "disabled" not in ucols:
            c.execute("ALTER TABLE users ADD COLUMN disabled INTEGER DEFAULT 0")
        # papers 加上備註、星號（docs/paper-cards.md）
        cols = {r["name"] for r in c.execute("PRAGMA table_info(papers)")}
        if "note" not in cols:
            c.execute("ALTER TABLE papers ADD COLUMN note TEXT DEFAULT ''")
        if "starred" not in cols:
            c.execute("ALTER TABLE papers ADD COLUMN starred INTEGER DEFAULT 0")
        if "sha256" not in cols:  # 重複偵測用；舊論文沒有，靠 DOI／標題比對
            c.execute("ALTER TABLE papers ADD COLUMN sha256 TEXT")
        if "ctx" not in {r["name"] for r in c.execute("PRAGMA table_info(messages)")}:
            c.execute("ALTER TABLE messages ADD COLUMN ctx TEXT DEFAULT ''")
        if "papers" not in {r["name"] for r in c.execute("PRAGMA table_info(wiki_messages)")}:  # 這一題只看哪幾篇；NULL＝全部
            c.execute("ALTER TABLE wiki_messages ADD COLUMN papers TEXT")
        # 0.5.1：「加入論文後自動整理 Wiki」從使用者設定搬到各個 workspace；整篇自動翻譯拿掉
        for r in c.execute("SELECT id, settings FROM users WHERE settings LIKE '%\"auto_%'").fetchall():
            s = json.loads(r["settings"])
            if s.pop("auto_wiki", False):
                c.execute("INSERT OR IGNORE INTO wiki_rules SELECT id, ? FROM workspaces WHERE user_id=?", (json.dumps({"auto": True}), r["id"]))
            s.pop("auto_translate", None)
            c.execute("UPDATE users SET settings=? WHERE id=?", (json.dumps(s, ensure_ascii=False), r["id"]))
        # annotations 加上中英對齊結果（譯文裡對應的那段，docs/reader.md）
        if "align" not in {r["name"] for r in c.execute("PRAGMA table_info(annotations)")}:
            c.execute("ALTER TABLE annotations ADD COLUMN align TEXT DEFAULT 'null'")
        for t in ("events", "llm_calls"):
            c.execute(f"DELETE FROM {t} WHERE ts<?", (time.time() - config.EVENTS_KEEP_DAYS * 86400,))
        # 測試使用者：只在 dev 模式建立，避免正式環境出現預設帳號
        if config.AUTH_MODE == "dev":
            c.executemany("INSERT OR IGNORE INTO users (id, name, created) VALUES (?,?,?)",
                          [(u, u, time.time()) for u in config.TEST_USERS])


def get_user(uid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT id, name, email FROM users WHERE id=? AND COALESCE(disabled, 0)=0", (uid,)).fetchone()
    return dict(r) if r else None


def get_user_meta(uid: str) -> dict | None:
    with conn() as c:
        r = c.execute(
            "SELECT id, name, email, COALESCE(role, 'user') AS role, COALESCE(disabled, 0) AS disabled, "
            "COALESCE(password_hash, '') AS password_hash, created FROM users WHERE id=?",
            (uid,),
        ).fetchone()
    return dict(r) if r else None


def add_usage(uid, pid, task, model, inp, out, cache_write, cache_read, cost) -> None:
    with conn() as c:
        c.execute("INSERT INTO llm_usage VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (time.time(), uid, pid, task, model, inp, out, cache_write, cache_read, cost))


def add_call(ts, *rest) -> None:
    """一次模型呼叫花的時間（docs/timeouts.md）。和用量分開存：llm_usage 要永久保留，也只有成功的。"""
    with conn() as c:
        c.execute("INSERT INTO llm_calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (ts, *rest))
        c.execute("DELETE FROM llm_calls WHERE ts<?", (ts - config.EVENTS_KEEP_DAYS * 86400,))


def calls(days: int, task: str | None = None, bad: bool = False) -> dict:
    """後台「紀錄」：每個功能平常等多久、最近 200 次呼叫各花在哪。bad＝只看沒回應、排太久、失敗的。"""
    lo, bads = time.time() - days * 86400, ("silent", "busy", "error")
    with conn() as c:
        rows = c.execute("SELECT task, result, queued, first, gap FROM llm_calls WHERE ts>=?", (lo,)).fetchall()
        recent = c.execute(f"SELECT l.*, {_WHO} who, p.title FROM llm_calls l LEFT JOIN users u ON u.id=l.user_id "
                           "LEFT JOIN papers p ON p.id=l.paper_id WHERE l.ts>=? AND (? IS NULL OR l.task=?) "
                           f"AND (? OR l.result IN {bads}) ORDER BY l.ts DESC LIMIT 200", (lo, task, task, not bad)).fetchall()

    def at(xs: list, q: float) -> float | None:  # 第 q 分位；沒有資料回 None
        xs = sorted(x for x in xs if x is not None)
        return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else None
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["task"], []).append(r)
    return {"days": days, "recent": [dict(r) for r in recent], "tasks": sorted(({
        "task": t, "calls": len(rs), "queued": at([r["queued"] for r in rs], .95), "first": at([r["first"] for r in rs], .5),
        "first95": at([r["first"] for r in rs], .95), "gap": max((r["gap"] or 0 for r in rs), default=0),
        **{k: sum(r["result"] == k for r in rs) for k in (*bads, "stopped")}} for t, rs in by.items()), key=lambda x: -x["calls"])}


def add_event(ts, level, source, user_id, paper_id, task, message, detail) -> None:
    with conn() as c:
        c.execute("INSERT INTO events (ts, level, source, user_id, paper_id, task, message, detail) "
                  "VALUES (?,?,?,?,?,?,?,?)", (ts, level, source, user_id, paper_id, task, message, detail))
        c.execute("DELETE FROM events WHERE ts<?", (ts - config.EVENTS_KEEP_DAYS * 86400,))  # Pod 長期不重啟也會清


def list_events(days: int, user_id: str | None = None, paper_id: str | None = None, level: str | None = None,
                limit: int = 200) -> list[dict]:
    """管理者看的事件（新的在前）。user_id 也比對 email、名稱；paper_title 在論文刪掉後是空字串。"""
    sql = ("SELECT e.*, COALESCE(NULLIF(u.email,''), u.name, e.user_id, '') AS \"user\", COALESCE(p.title, '') AS paper_title "
           "FROM events e LEFT JOIN users u ON u.id=e.user_id LEFT JOIN papers p ON p.id=e.paper_id WHERE e.ts>=?")
    args: list = [time.time() - days * 86400]
    if user_id:
        sql += " AND (e.user_id=? OR u.email=? OR u.name=?)"
        args += [user_id] * 3
    if paper_id:
        sql += " AND e.paper_id=?"
        args.append(paper_id)
    if level:
        sql += " AND e.level=?"
        args.append(level)
    with conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY e.ts DESC, e.id DESC LIMIT ?", (*args, limit))]


_KIND = "substr(kind, 1, instr(kind || '@', '@') - 1)"  # 「summary@日本語」→ summary


def paper_stats(pid: str) -> dict:
    """論文診斷：檢索段數（有幾段有向量）、快取了哪些產出、最近 20 次模型呼叫。"""
    with conn() as c:
        chunks, embedded = c.execute("SELECT COUNT(*), COUNT(emb) FROM chunks WHERE paper_id=?", (pid,)).fetchone()
        kinds = {r[0]: r[1] for r in c.execute(f"SELECT {_KIND}, COUNT(DISTINCT key) FROM cache WHERE paper_id=? GROUP BY 1", (pid,))}
        usage = [dict(r) for r in c.execute("SELECT ts, task, model, cost FROM llm_usage WHERE paper_id=? "
                                            "ORDER BY ts DESC LIMIT 20", (pid,))]
    return {"chunks": chunks, "chunks_embedded": embedded, "usage": usage,
            "cache": {"summary": "summary" in kinds, "translated_pages": kinds.get("block_translation", 0), "kinds": kinds}}


# 以 token 為主（各家主控台都先看 token）；花費是依價目表的估算，自架模型為 $0
_TOKENS = "SUM(IFNULL(input,0)+IFNULL(output,0)+IFNULL(cache_write,0)+IFNULL(cache_read,0))"
_USAGE_SUMS = (f"COUNT(*) calls, {_TOKENS} tokens, SUM(cost) cost, SUM(input) input, "
               "SUM(output) output, SUM(cache_write) cache_write, SUM(cache_read) cache_read")
_WHO = "COALESCE(NULLIF(u.name,''), NULLIF(u.email,''), l.user_id, '（背景）')"


def window(days: int, hours: int = 24) -> list[float]:
    """後台的期間切段，回傳每段開頭（舊的在前，最後一段還沒過完）。1 天＝最近 24 個整點；更長＝含今天的日曆天，每 hours 小時一段。
    同一個期間在每一頁都從同一刻起算，總數才會一致。"""
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    if days <= 1:
        return [(now - timedelta(hours=i)).timestamp() for i in range(23, -1, -1)]
    first = now.replace(hour=0) - timedelta(days=days - 1)
    starts = [(first + timedelta(hours=h)).timestamp() for h in range(0, days * 24, hours)]
    return [t for t in starts if t <= time.time()]


def _before(starts: list[float], days: int) -> tuple[float, float]:
    """前一個期間：一樣長、也只算到同樣的進度（今天才過一半，就不拿來跟完整的一天比）。"""
    span = days * 86400
    return starts[0] - span, time.time() - span


def _series(starts: list[float], rows, keys: tuple[str, ...]) -> list[dict]:
    """rows 是每 15 分鐘一列的加總（q＝開頭）；併進各段，沒資料的段補 0。15 分鐘：半小時、45 分的時區也切得準。"""
    out = [{"t": t, **{k: 0 for k in keys}} for t in starts]
    for r in rows:
        slot = out[max(0, bisect_right(starts, r["q"]) - 1)]
        for k in keys:
            slot[k] += r[k] or 0
    return out


def usage_report(days: int, t: float | None = None, **pick: str | None) -> dict:
    """管理者看的全站用量。t＝只看從這一刻開始的那一段；pick＝task / model / user / paper 篩選。
    每個排行不套用自己那一項的篩選，才能直接換看別的功能或模型。"""
    starts = window(days)
    col = {"task": "l.task", "model": "l.model", "user": "l.user_id", "paper": "l.paper_id"}
    on = {k: v for k, v in pick.items() if v is not None}
    at = starts.index(t) if t in starts else None
    lo, hi = (starts[0], 9e12) if at is None else (t, starts[at + 1] if at + 1 < len(starts) else 9e12)

    def where(skip: str = "", span: tuple[float, float] = (lo, hi)) -> tuple[str, list]:
        use = [k for k in on if k != skip]
        return (" WHERE l.ts>=? AND l.ts<?" + "".join(f" AND IFNULL({col[k]},'')=?" for k in use), [*span, *(on[k] for k in use)])

    join = " FROM llm_usage l LEFT JOIN users u ON u.id=l.user_id LEFT JOIN papers p ON p.id=l.paper_id"
    with conn() as c:
        def q(head: str, tail: str = "", **kw) -> list[dict]:
            w, args = where(**kw)
            return [dict(r) for r in c.execute(f"SELECT {head}{_USAGE_SUMS}{join}{w}{tail}", args)]
        first = c.execute("SELECT MIN(ts) FROM llm_usage").fetchone()[0]
        prev = _before(starts, days)
        return {
            "days": days,
            "total": q("")[0],
            # 紀錄不夠長就不比，免得把「還沒開始記」當成「沒人用」
            "previous": q("", span=prev)[0] if at is None and first and first <= prev[0] else None,
            "series": _series(starts, q("CAST(l.ts/900 AS INT)*900 q, ", " GROUP BY q", span=(starts[0], 9e12)),
                              ("calls", "tokens", "cost")),
            "by_task": q("l.task, ", " GROUP BY l.task ORDER BY tokens DESC", skip="task"),
            "by_model": q("l.model, ", " GROUP BY l.model ORDER BY tokens DESC", skip="model"),
            "by_user": q(f"IFNULL(l.user_id,'') id, {_WHO} who, ", " GROUP BY l.user_id ORDER BY tokens DESC", skip="user"),
            "top_papers": q("l.paper_id id, COALESCE(p.title, '') title, ",
                            " AND l.paper_id IS NOT NULL GROUP BY l.paper_id ORDER BY tokens DESC LIMIT 12", skip="paper"),
        }


def pulse(days: int, since: float | None = None) -> dict:
    """後台總覽：流量（功能 → 模型）、失敗、每個功能最後一次成功與失敗。since＝上次讀取的時間，recent 是那之後的新呼叫。"""
    starts = window(days, 6 if days <= 7 else 24)
    lo, now = starts[0], time.time()
    with conn() as c:
        def rows(sql: str, *args) -> list[dict]:
            return [dict(r) for r in c.execute(sql, args)]

        def total(a: float, b: float) -> dict:
            t = rows(f"SELECT COUNT(*) calls, IFNULL({_TOKENS},0) tokens, IFNULL(SUM(cost),0) cost, COUNT(DISTINCT user_id) users "
                     "FROM llm_usage WHERE ts>=? AND ts<?", a, b)[0]
            return t | {"errors": c.execute("SELECT COUNT(*) FROM events WHERE level='ERROR' AND ts>=? AND ts<?", (a, b)).fetchone()[0]}

        prev = _before(starts, days)
        first = c.execute("SELECT MIN(ts) FROM llm_usage").fetchone()[0]
        calls = rows("SELECT CAST(ts/900 AS INT)*900 q, COUNT(*) calls, 0 errors FROM llm_usage WHERE ts>=? GROUP BY q", lo)
        errors = rows("SELECT CAST(ts/900 AS INT)*900 q, 0 calls, COUNT(*) errors FROM events WHERE level='ERROR' AND ts>=? GROUP BY q", lo)
        ok = dict(c.execute("SELECT task, MAX(ts) FROM llm_usage GROUP BY task").fetchall())
        return {
            "now": now, "days": days, "since": lo,
            "total": total(lo, now + 1),
            # 錯誤只留 EVENTS_KEEP_DAYS 天，更早的期間比不了
            "previous": total(*prev) if first and first <= prev[0] else None,
            "previous_errors": now - prev[0] <= config.EVENTS_KEEP_DAYS * 86400,
            "series": _series(starts, calls + errors, ("calls", "errors")),
            "flow": rows(f"SELECT task, model, COUNT(*) calls, {_TOKENS} tokens FROM llm_usage WHERE ts>=? "
                         "GROUP BY task, model ORDER BY calls DESC", lo),
            # since_ok＝最後一次成功之後失敗幾次：大於 0 就是還沒恢復
            "failed": [r | {"last_ok": ok.get(r["task"]), "since_ok": c.execute(
                "SELECT COUNT(*) FROM events WHERE level='ERROR' AND task=? AND ts>?", (r["task"], ok.get(r["task"]) or 0)).fetchone()[0]} for r in rows(
                "SELECT task, COUNT(*) count, MAX(ts) last FROM events WHERE level='ERROR' AND task IS NOT NULL AND ts>=? "
                "GROUP BY task ORDER BY count DESC", lo)],
            "recent": rows("SELECT task, model, COUNT(*) calls FROM llm_usage WHERE ts>? GROUP BY task, model", since) if since else [],
        }


# 同一件事每次的編號、頁碼不同，比對時拿掉才會併成一件；4xx、5xx 狀態碼要留著，429 和 500 是兩件事
_NOISE = re.compile(r"\breq_\w+|\bp\.\d+|\b0x[0-9a-f]+|\b[0-9a-f]{8,}(?:-[0-9a-f]+)*\b|(?<![\w.-])(?![45]\d\d\b)\d+", re.I)


def issues(since: float = 0) -> list[dict]:
    """事件併成「一件一件的問題」（新的在前）：相同的錯誤算一件，使用者回報各自一件。
    open＝還沒處理；標成處理好之後又發生，會自己變回 open，again 是之後又發生幾次。since＝只看這之後的（通知用）。"""
    with conn() as c:
        until = dict(c.execute("SELECT key, until FROM issue_state").fetchall())
        ok = dict(c.execute("SELECT task, MAX(ts) FROM llm_usage GROUP BY task").fetchall())
        rows = c.execute(f"SELECT l.id, l.ts, l.level, l.source, l.user_id, l.paper_id, l.task, l.message, {_WHO} who, "
                         "p.title FROM events l LEFT JOIN users u ON u.id=l.user_id LEFT JOIN papers p ON p.id=l.paper_id "
                         "WHERE l.ts>? ORDER BY l.ts DESC, l.id DESC", (since,)).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            report = r["level"] == "REPORT"
            key = f"r{r['id']}" if report else hashlib.sha1(
                "|".join((r["level"], r["source"] or "", r["task"] or "", _NOISE.sub("#", r["message"] or ""))).encode()).hexdigest()[:12]
            g = out.setdefault(key, {"key": key, "id": r["id"], "level": r["level"], "source": r["source"], "task": r["task"],
                                     "message": r["message"], "count": 0, "again": 0, "last": r["ts"], "times": [], "users": {}, "papers": {},
                                     "handled": until.get(key), "last_ok": ok.get(r["task"]), "related": []})
            g["count"] += 1
            g["first"] = r["ts"]
            g["again"] += bool(g["handled"]) and r["ts"] > g["handled"]
            g["times"].append(r["ts"])
            if r["user_id"]:
                g["users"].setdefault(r["user_id"], {"id": r["user_id"], "name": r["who"], "times": []})["times"].append(r["ts"])
            if r["paper_id"]:
                g["papers"].setdefault(r["paper_id"], {"id": r["paper_id"], "title": r["title"] or ""})
        found = list(out.values())
        for g in found:
            g["open"] = g["level"] != "WARNING" and g["last"] > (g["handled"] or 0)
            g["detail"] = c.execute("SELECT detail FROM events WHERE id=?", (g.pop("id"),)).fetchone()[0]
        for g in found:  # 回報前後兩小時內，同一個人遇到的錯誤：多半就是原因
            if g["level"] == "REPORT" and g["users"]:
                uid = next(iter(g["users"]))
                g["related"] = [o["key"] for o in found if o["level"] != "REPORT" and uid in o["users"]
                                and any(abs(t - g["last"]) <= 7200 for t in o["users"][uid]["times"])]
        for g in found:
            g["users"] = [{"id": u["id"], "name": u["name"], "count": len(u["times"])} for u in g["users"].values()]
            g["papers"] = list(g["papers"].values())
    return found


def set_issue(key: str, until: float | None) -> None:
    """處理好了＝記下看到的最後一次發生時間；None＝放回待處理。"""
    with conn() as c:
        if until is None:
            c.execute("DELETE FROM issue_state WHERE key=?", (key,))
        else:
            c.execute("INSERT OR REPLACE INTO issue_state (key, until) VALUES (?,?)", (key, until))


def console_find(text: str) -> dict:
    """後台的「找人或論文」：名稱、email、標題、檔名或 id 的一部分。"""
    like = "%" + re.sub(r"([\\%_])", r"\\\1", text.strip()) + "%"
    with conn() as c:
        return {
            "users": [dict(r) for r in c.execute(
                "SELECT id, name, IFNULL(email,'') email FROM users WHERE id LIKE :q ESCAPE '\\' OR name LIKE :q ESCAPE '\\' "
                "OR email LIKE :q ESCAPE '\\' ORDER BY name LIMIT 6", {"q": like})],
            "papers": [dict(r) for r in c.execute(
                f"SELECT l.id, l.title, l.filename, {_WHO} who FROM papers l LEFT JOIN users u ON u.id=l.user_id "
                "WHERE l.id LIKE :q ESCAPE '\\' OR l.title LIKE :q ESCAPE '\\' OR l.filename LIKE :q ESCAPE '\\' "
                "ORDER BY l.created DESC LIMIT 6", {"q": like})],
        }


def usage_rows(days: int) -> list[tuple]:
    """最近 days 天的每一筆呼叫（新的在前），給匯出 CSV；期間與用量頁相同，欄位順序同 main.USAGE_COLS。"""
    with conn() as c:
        return [tuple(r) for r in c.execute(
            "SELECT l.ts, COALESCE(NULLIF(u.email,''), u.name, l.user_id, ''), l.user_id, l.paper_id, p.title, "
            "l.task, l.model, l.input, l.output, l.cache_write, l.cache_read, l.cost FROM llm_usage l "
            "LEFT JOIN users u ON u.id=l.user_id LEFT JOIN papers p ON p.id=l.paper_id "
            "WHERE l.ts>=? ORDER BY l.ts DESC", (window(days)[0],))]


def get_settings(uid: str) -> dict:
    with conn() as c:
        r = c.execute("SELECT settings FROM users WHERE id=?", (uid,)).fetchone()
    return json.loads(r["settings"] or "{}") if r else {}


def set_settings(uid: str, settings: dict) -> None:
    with conn() as c:
        c.execute("UPDATE users SET settings=? WHERE id=?", (json.dumps(settings, ensure_ascii=False), uid))


def get_state(key: str) -> dict:
    """程式自己記的小東西（這個站的代號、通知送到哪一則），和系統設定放同一張表。"""
    with conn() as c:
        r = c.execute("SELECT value FROM app_config WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"] or "{}") if r else {}


def set_state(key: str, value: dict) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO app_config (key, value, updated) VALUES (?,?,?)", (key, json.dumps(value, ensure_ascii=False), time.time()))


def get_system_config() -> dict:
    with conn() as c:
        r = c.execute("SELECT value FROM app_config WHERE key='system'").fetchone()
    return json.loads(r["value"] or "{}") if r else {}


def set_system_config(cfg: dict) -> None:
    with conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO app_config (key, value, updated) VALUES ('system', ?, ?)",
            (json.dumps(cfg, ensure_ascii=False), time.time()),
        )


def user_usage_report(uid: str, days: int) -> dict:
    """個人最近 days 天的用量統計。"""
    since = time.time() - days * 86400
    sums = _USAGE_SUMS
    with conn() as c:
        def q(sql):
            return [dict(r) for r in c.execute(sql, (uid, since))]
        return {
            "days": days,
            "total": q(f"SELECT {sums} FROM llm_usage WHERE user_id=? AND ts>=?")[0],
            "by_task": q(f"SELECT task, {sums} FROM llm_usage WHERE user_id=? AND ts>=? GROUP BY task ORDER BY tokens DESC, calls DESC"),
            "by_model": q(f"SELECT model, {sums} FROM llm_usage WHERE user_id=? AND ts>=? GROUP BY model ORDER BY tokens DESC, calls DESC"),
            "top_papers": q(f"SELECT COALESCE(p.title, l.paper_id) title, {sums} FROM llm_usage l "
                            "LEFT JOIN papers p ON p.id=l.paper_id WHERE l.user_id=? AND l.ts>=? AND l.paper_id IS NOT NULL "
                            "GROUP BY l.paper_id ORDER BY tokens DESC, calls DESC LIMIT 10"),
            "daily": q(f"SELECT date(ts, 'unixepoch', 'localtime') day, {sums} FROM llm_usage "
                       "WHERE user_id=? AND ts>=? GROUP BY day ORDER BY day"),
            "daily_model": q(f"SELECT date(ts, 'unixepoch', 'localtime') day, model, {_TOKENS} tokens FROM llm_usage "
                             "WHERE user_id=? AND ts>=? GROUP BY day, model ORDER BY day"),
        }


def upsert_user(uid: str, name: str, email: str) -> None:
    """OIDC 登入：第一次進來就建一筆；之後每次登入同步名稱與 email。"""
    with conn() as c:
        c.execute("INSERT INTO users (id, name, created, email) VALUES (?,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET name=excluded.name, email=excluded.email",
                  (uid, name, time.time(), email))


def list_users() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT id, name FROM users ORDER BY created, id")]


def ensure_local_user(uid: str, name: str) -> None:
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO users (id, name, created, role) VALUES (?,?,?,'admin')",
            (uid, name, time.time()),
        )


def password_user_count() -> int:
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM users WHERE COALESCE(password_hash, '') != ''").fetchone()[0]


def get_user_by_login(login: str) -> dict | None:
    key = (login or "").strip()
    if not key:
        return None
    with conn() as c:
        r = c.execute(
            "SELECT id, name, email, COALESCE(role, 'user') AS role, COALESCE(disabled, 0) AS disabled, "
            "COALESCE(password_hash, '') AS password_hash "
            "FROM users WHERE id=? OR (email != '' AND LOWER(email)=LOWER(?)) LIMIT 1",
            (key, key),
        ).fetchone()
    return dict(r) if r else None


def create_password_user(uid: str, name: str, email: str, password_hash: str, role: str = "user") -> dict:
    now = time.time()
    with conn() as c:
        c.execute(
            "INSERT INTO users (id, name, email, password_hash, role, disabled, created) VALUES (?,?,?,?,?,0,?)",
            (uid, name, email, password_hash, role, now),
        )
    return {"id": uid, "name": name, "email": email}


def update_user_admin(uid: str, *, name: str | None = None, email: str | None = None,
                      role: str | None = None, disabled: bool | None = None,
                      password_hash: str | None = None) -> dict | None:
    updates, args = [], []
    if name is not None:
        updates.append("name=?")
        args.append(name)
    if email is not None:
        updates.append("email=?")
        args.append(email)
    if role is not None:
        updates.append("role=?")
        args.append(role)
    if disabled is not None:
        updates.append("disabled=?")
        args.append(int(disabled))
    if password_hash is not None:
        updates.append("password_hash=?")
        args.append(password_hash)
    if not updates:
        return get_user_meta(uid)
    with conn() as c:
        cur = c.execute(f"UPDATE users SET {', '.join(updates)} WHERE id=?", (*args, uid))
        if not cur.rowcount:
            return None
    return get_user_meta(uid)


def delete_user_data(uid: str) -> list[str]:
    """刪除使用者及其所有論文、workspace 與筆記，回傳需自磁碟清除的 paper_id 清單。"""
    with conn() as c:
        pids = [r[0] for r in c.execute("SELECT id FROM papers WHERE user_id=?", (uid,)).fetchall()]
        wids = [r[0] for r in c.execute("SELECT id FROM workspaces WHERE user_id=?", (uid,)).fetchall()]
        for pid in pids:
            for t in ("papers", "chunks", "cache", "annotations", "messages", "notes"):
                col = "id" if t == "papers" else "paper_id"
                c.execute(f"DELETE FROM {t} WHERE {col}=?", (pid,))
            c.execute("DELETE FROM workspace_papers WHERE paper_id=?", (pid,))
            c.execute("DELETE FROM wiki_ingested WHERE paper_id=?", (pid,))
        for wid in wids:
            for t in WS_TABLES:
                c.execute(f"DELETE FROM {t} WHERE workspace_id=?", (wid,))
            c.execute("DELETE FROM workspaces WHERE id=?", (wid,))
        c.execute("DELETE FROM notes WHERE user_id=?", (uid,))
        c.execute("DELETE FROM reading WHERE user_id=?", (uid,))
        c.execute("UPDATE llm_calls SET user_id=NULL, paper_id=NULL WHERE user_id=?", (uid,))
        c.execute("DELETE FROM users WHERE id=?", (uid,))
    return pids


def console_users_list(admin_env: set[str]) -> list[dict]:
    since = window(30)[0]
    with conn() as c:
        rows = c.execute(
            "SELECT u.id, u.name, COALESCE(u.email, '') AS email, COALESCE(u.role, 'user') AS role, "
            "COALESCE(u.disabled, 0) AS disabled, COALESCE(u.password_hash, '') != '' AS has_password, "
            "COALESCE(u.settings, '{}') AS settings, u.created, "
            "(SELECT COUNT(*) FROM papers p WHERE p.user_id=u.id) AS papers_count, "
            "(SELECT COUNT(*) FROM llm_usage l WHERE l.user_id=u.id AND l.ts>=?) AS calls_30d, "
            "(SELECT COALESCE(SUM(l.cost), 0.0) FROM llm_usage l WHERE l.user_id=u.id AND l.ts>=?) AS cost_30d, "
            f"(SELECT COALESCE({_TOKENS}, 0) FROM llm_usage l WHERE l.user_id=u.id AND l.ts>=?) AS tokens_30d, "
            "(SELECT MAX(l.ts) FROM llm_usage l WHERE l.user_id=u.id) AS last_used "
            "FROM users u ORDER BY u.created, u.id",
            (since, since, since),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        st = json.loads(d.pop("settings") or "{}")
        env_admin = bool({d["id"].lower(), d["email"].lower()} & admin_env)
        out.append({
            **d,
            "disabled": bool(d["disabled"]),
            "has_password": bool(d["has_password"]),
            "env_admin": env_admin,
            "effective_admin": env_admin or d["role"] == "admin",
            "using_custom_llm": bool((st.get("llm") or {}).get("enabled")),
        })
    return out


def console_overview_stats() -> dict:
    since = time.time() - 7 * 86400
    with conn() as c:
        users_count = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        papers_count = c.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        workspaces_count = c.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0]
        events_7d = c.execute("SELECT COUNT(*) FROM events WHERE ts>=?", (since,)).fetchone()[0]
    return {
        "users_count": users_count,
        "papers_count": papers_count,
        "workspaces_count": workspaces_count,
        "events_7d": events_7d,
    }


def new_id() -> str:
    return uuid.uuid4().hex[:12]


# ---------- papers ----------
def add_paper(uid: str, pid: str, filename: str, title: str, meta: dict, sha256: str | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO papers (id, user_id, filename, title, created, meta, sha256) VALUES (?,?,?,?,?,?,?)",
                  (pid, uid, filename, title, time.time(), json.dumps(meta, ensure_ascii=False), sha256))


def reparsed(pid: str, meta: dict) -> None:
    """重新解析過：換掉解析出來的內容。跟舊文字、舊的參考文獻編號綁在一起的快取要丟掉；翻譯和摘要留著，重做要花錢。"""
    with conn() as c:
        c.execute("UPDATE papers SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), pid))
        c.execute(f"DELETE FROM cache WHERE paper_id=? AND {_KIND} IN ('digest', 'reference', 'cite_reason')", (pid,))


def norm_title(t: str | None) -> str:
    """比對重複用：不分大小寫、去掉空白與標點。「Untitled」（抓不到標題）不算。"""
    t = re.sub(r"[\W_]+", "", (t or "").casefold())
    return "" if t == "untitled" else t


def find_duplicate(uid: str, sha256: str | None = None, doi: str | None = None, title: str | None = None) -> str | None:
    """使用者庫裡相同檔案（sha256）、相同 DOI（書目快取）或相同正規化標題的論文 id。"""
    doi, title = (doi or "").lower(), norm_title(title)
    with conn() as c:
        rows = c.execute("SELECT p.id, p.title, p.sha256, "
                         "(SELECT k.value FROM cache k WHERE k.paper_id = p.id AND k.kind = 'bib') AS bib "
                         "FROM papers p WHERE p.user_id=? ORDER BY p.created", (uid,)).fetchall()
    for r in rows:
        bib = json.loads(r["bib"] or "null") or {}
        if (sha256 and r["sha256"] == sha256) or (title and norm_title(r["title"]) == title) \
                or (doi and (bib.get("doi") or "").lower() == doi):
            return r["id"]
    return None


def get_paper(pid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if not r:
        return None
    return {**dict(r), "meta": json.loads(r["meta"]), "tags": json.loads(r["tags"] or "[]")}


def list_papers(uid: str, workspace: str | None = None, tr: str = "block_translation") -> list[dict]:
    # tr_done / tr_total：已有對照翻譯快取的頁數 / 總頁數（給卡片上的進度圈）；tr＝哪種語言的翻譯（prompts.kind）
    # year / byline：有書目快取才有，否則 null
    # added：加入研究主題的時間（全部論文 = 上傳時間）
    sql = ("SELECT p.id, p.filename, p.title, p.created, p.tags, p.note, p.starred, "
           + ("w.added" if workspace else "p.created") + " AS added, "
           "json_extract(p.meta, '$.num_pages') AS tr_total, "
           "(SELECT COUNT(*) FROM cache k WHERE k.paper_id = p.id AND k.kind = ?) AS tr_done, "
           "(SELECT k.value FROM cache k WHERE k.paper_id = p.id AND k.kind = 'bib') AS bib "
           "FROM papers p ")
    args: tuple = (tr, uid)
    if workspace:
        sql += "JOIN workspace_papers w ON w.paper_id = p.id AND w.workspace_id = ? "
        args = (tr, workspace, uid)
    with conn() as c:
        # 研究主題裡依加入時間：既有論文（例如重複上傳）加進來也排最前面
        rows = c.execute(sql + "WHERE p.user_id=? ORDER BY added DESC", args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        bib = json.loads(d.pop("bib") or "null") or {}
        out.append({**d, "tags": json.loads(r["tags"] or "[]"), "note": r["note"] or "", "starred": bool(r["starred"]),
                    "year": bib.get("year"), "byline": byline(bib)})
    return out


def byline(bib: dict) -> str | None:
    """卡片上的一行出處：「Chen, Giuffrida, Tsaftaris，ICCVW 2023」；沒有書目資料回 None。"""
    fams = [a.get("family") for a in bib.get("authors") or [] if a.get("family")]
    who = (", ".join(fams) if len(fams) <= 3 else f"{fams[0]} 等") if fams else ""
    venue = bib.get("venue") or ("arXiv" if bib.get("arxiv") else "")
    abbr = re.search(r"\(([A-Z][\w-]{1,15})\)", venue)  # 「…Workshops (ICCVW)」取括號裡的縮寫
    venue = abbr.group(1) if abbr else venue[:40]
    where = " ".join(str(x) for x in (venue, bib.get("year")) if x)
    return "，".join(x for x in (who, where) if x) or None


def update_paper(pid: str, tags: list[str], note: str, starred: bool) -> None:
    with conn() as c:
        c.execute("UPDATE papers SET tags=?, note=?, starred=? WHERE id=?",
                  (json.dumps(tags, ensure_ascii=False), note, int(starred), pid))


def search_chunks(uid: str, q: str, limit: int = 40) -> list[dict]:
    """全文搜尋：在該使用者所有論文的段落裡找關鍵字（英文不分大小寫）。"""
    with conn() as c:
        rows = c.execute(
            "SELECT k.paper_id, k.page, k.text, p.title FROM chunks k JOIN papers p ON p.id = k.paper_id "
            "WHERE p.user_id = ? AND k.text LIKE ? ESCAPE '\\' ORDER BY p.created DESC, k.idx LIMIT ?",
            (uid, "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%", limit),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_paper(pid: str) -> None:
    with conn() as c:
        for t in ("papers", "chunks", "cache", "annotations", "messages", "notes"):
            col = "id" if t == "papers" else "paper_id"
            c.execute(f"DELETE FROM {t} WHERE {col}=?", (pid,))
        c.execute("DELETE FROM workspace_papers WHERE paper_id=?", (pid,))
        c.execute("DELETE FROM wiki_ingested WHERE paper_id=?", (pid,))  # shortcut: 頁面保留，內容可能提到已刪的論文


# ---------- 論文筆記（docs/notes-design.md）----------
def get_note(uid: str, pid: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT markdown, updated FROM notes WHERE user_id=? AND paper_id=?", (uid, pid)).fetchone()
    return dict(r) if r else None


def save_note(uid: str, pid: str, markdown: str, base_updated: float | None) -> tuple[bool, dict]:
    """樂觀並行：base_updated 要等於資料庫裡的 updated（還沒有筆記 = None）才寫入。
    回傳 (成功?, 成功時新的 {updated}、衝突時伺服器那份 {markdown, updated})。"""
    now = time.time()
    with conn() as c:
        if base_updated is None:
            try:
                c.execute("INSERT INTO notes (id, user_id, paper_id, markdown, created, updated) VALUES (?,?,?,?,?,?)",
                          (uuid.uuid4().hex, uid, pid, markdown, now, now))
                return True, {"updated": now}
            except sqlite3.IntegrityError:  # 別的分頁已經先建了
                pass
        else:
            # 條件式 UPDATE：比對和寫入在同一句，兩個請求同時到也只有一個成功
            now = max(now, base_updated + 1e-3)
            if c.execute("UPDATE notes SET markdown=?, updated=? WHERE user_id=? AND paper_id=? AND updated=?",
                         (markdown, now, uid, pid, base_updated)).rowcount:
                return True, {"updated": now}
        r = c.execute("SELECT markdown, updated FROM notes WHERE user_id=? AND paper_id=?", (uid, pid)).fetchone()
    return False, dict(r) if r else {"markdown": "", "updated": None}


# ---------- workspaces ----------
WS_TABLES = ("workspace_papers", "wiki_pages", "wiki_ingested", "wiki_messages", "wiki_edited", "wiki_versions", "wiki_rules")
_WS = ("SELECT w.id, w.name, w.created, COUNT(wp.paper_id) AS count FROM workspaces w "
       "LEFT JOIN workspace_papers wp ON wp.workspace_id = w.id ")


def list_workspaces(uid: str) -> list[dict]:
    """首頁卡片用：每個研究主題另附 recent（最新加入的 3 篇 id）、updated（最後加入時間）、tags（最常見 2 個標籤）。"""
    with conn() as c:
        rows = c.execute(_WS + "WHERE w.user_id=? GROUP BY w.id ORDER BY w.created DESC", (uid,)).fetchall()
        members = c.execute("SELECT wp.workspace_id AS wid, p.id, p.tags, wp.added FROM workspace_papers wp "
                            "JOIN workspaces w ON w.id = wp.workspace_id JOIN papers p ON p.id = wp.paper_id "
                            "WHERE w.user_id=? ORDER BY wp.added DESC", (uid,)).fetchall()
    out = [{**dict(r), "recent": [], "updated": None, "tags": []} for r in rows]
    by, tagc = {w["id"]: w for w in out}, {}
    for m in members:
        w = by[m["wid"]]
        if len(w["recent"]) < 3:
            w["recent"].append(m["id"])
        w["updated"] = w["updated"] or m["added"]
        tagc.setdefault(m["wid"], Counter()).update(json.loads(m["tags"] or "[]"))
    for wid, cnt in tagc.items():
        by[wid]["tags"] = [t for t, _ in cnt.most_common(2)]
    return out


def get_workspace(uid: str, wid: str) -> dict | None:
    with conn() as c:
        r = c.execute(_WS + "WHERE w.user_id=? AND w.id=? GROUP BY w.id", (uid, wid)).fetchone()
    return dict(r) if r else None


def add_workspace(uid: str, name: str) -> str:
    wid = new_id()
    with conn() as c:
        c.execute("INSERT INTO workspaces VALUES (?,?,?,?)", (wid, uid, name, time.time()))
    return wid


def rename_workspace(wid: str, name: str) -> None:
    with conn() as c:
        c.execute("UPDATE workspaces SET name=? WHERE id=?", (name, wid))


def delete_workspace(wid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM workspaces WHERE id=?", (wid,))
        for t in WS_TABLES:
            c.execute(f"DELETE FROM {t} WHERE workspace_id=?", (wid,))


def add_to_workspace(wid: str, pid: str) -> None:
    with conn() as c:
        c.execute("INSERT OR IGNORE INTO workspace_papers VALUES (?,?,?)", (wid, pid, time.time()))


def remove_from_workspace(wid: str, pid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM workspace_papers WHERE workspace_id=? AND paper_id=?", (wid, pid))


# ---------- workspace wiki ----------
def wiki_pages(wid: str) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT p.slug, p.title, p.updated, e.edited FROM wiki_pages p LEFT JOIN wiki_edited e USING (workspace_id, slug) "
                         "WHERE workspace_id=? ORDER BY slug != 'index', title", (wid,)).fetchall()
    return [dict(r) for r in rows]


def wiki_page(wid: str, slug: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT p.slug, p.title, p.markdown, p.sources, p.updated, e.edited FROM wiki_pages p "
                      "LEFT JOIN wiki_edited e USING (workspace_id, slug) WHERE workspace_id=? AND slug=?", (wid, slug)).fetchone()
    return {**dict(r), "sources": json.loads(r["sources"] or "[]")} if r else None


WIKI_KEEP = 20  # 每頁留幾份舊內容；最近一份 AI 寫的另外留著，改再多次都換得回去


def wiki_save(wid: str, slug: str, title: str, markdown: str, sources: list[str], mine: bool = False, base: float | None = None) -> bool:
    """存一頁，被換掉的內容留在 wiki_versions。
    mine：這份內容是使用者的（之後更新 Wiki 不會重寫它）。base：讀到時的 updated；這段期間有人改過就不存，回 False。"""
    with conn() as c:
        c.execute("BEGIN IMMEDIATE")  # 比對和寫入之間不能被別人插進來
        old = c.execute("SELECT p.title, p.markdown, p.updated, e.edited FROM wiki_pages p LEFT JOIN wiki_edited e USING (workspace_id, slug) "
                        "WHERE workspace_id=? AND slug=?", (wid, slug)).fetchone()
        if base is not None and (not old or old["updated"] != base):
            return False
        now = max(time.time(), (old["updated"] if old else 0) + 1e-3)
        if old and old["markdown"] != markdown:
            c.execute("INSERT INTO wiki_versions (workspace_id, slug, title, markdown, mine, saved) VALUES (?,?,?,?,?,?)",
                      (wid, slug, old["title"], old["markdown"], int(bool(old["edited"])), old["edited"] or old["updated"]))
            c.execute("DELETE FROM wiki_versions WHERE workspace_id=? AND slug=? AND id NOT IN "
                      "(SELECT id FROM wiki_versions WHERE workspace_id=? AND slug=? ORDER BY id DESC LIMIT ?) AND id IS NOT "
                      "(SELECT MAX(id) FROM wiki_versions WHERE workspace_id=? AND slug=? AND NOT mine)", (wid, slug, wid, slug, WIKI_KEEP, wid, slug))
        c.execute("INSERT OR REPLACE INTO wiki_pages (workspace_id, slug, title, markdown, sources, updated) VALUES (?,?,?,?,?,?)",
                  (wid, slug, title, markdown, json.dumps(sources), now))
        if mine:
            c.execute("INSERT OR REPLACE INTO wiki_edited VALUES (?,?,?)", (wid, slug, now))
        else:
            c.execute("DELETE FROM wiki_edited WHERE workspace_id=? AND slug=?", (wid, slug))
    return True


def wiki_delete(wid: str, slug: str) -> None:
    with conn() as c:
        for t in ("wiki_pages", "wiki_edited", "wiki_versions"):
            c.execute(f"DELETE FROM {t} WHERE workspace_id=? AND slug=?", (wid, slug))


def wiki_versions(wid: str, slug: str) -> list[dict]:
    """這一頁以前的內容，新的在前。"""
    with conn() as c:
        rows = c.execute("SELECT id, title, markdown, mine, saved FROM wiki_versions WHERE workspace_id=? AND slug=? ORDER BY id DESC",
                         (wid, slug)).fetchall()
    return [{**dict(r), "mine": bool(r["mine"])} for r in rows]


def wiki_rules(wid: str) -> dict:
    """這個 workspace 的整理方式：{length, parts, note, auto}，沒設過就是空的。"""
    with conn() as c:
        r = c.execute("SELECT value FROM wiki_rules WHERE workspace_id=?", (wid,)).fetchone()
    return json.loads(r["value"]) if r else {}


def set_wiki_rules(wid: str, rules: dict) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO wiki_rules VALUES (?,?)", (wid, json.dumps(rules, ensure_ascii=False)))


def wiki_pending(wid: str) -> list[str]:
    """workspace 裡還沒整理進 wiki 的論文（舊到新）。"""
    with conn() as c:
        rows = c.execute("SELECT wp.paper_id FROM workspace_papers wp LEFT JOIN wiki_ingested i "
                         "ON i.workspace_id = wp.workspace_id AND i.paper_id = wp.paper_id "
                         "WHERE wp.workspace_id=? AND i.paper_id IS NULL ORDER BY wp.added", (wid,)).fetchall()
    return [r["paper_id"] for r in rows]


def wiki_mark_ingested(wid: str, pid: str) -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO wiki_ingested VALUES (?,?,?)", (wid, pid, time.time()))


def wiki_backlinks(uid: str, pid: str) -> list[dict]:
    """使用者自己的 workspace 中，sources 含這篇的 wiki 頁（論文頁排最前）。"""
    with conn() as c:
        rows = c.execute("SELECT w.id AS workspace_id, w.name AS workspace_name, p.slug, p.title "
                         "FROM wiki_pages p JOIN workspaces w ON w.id = p.workspace_id "
                         "WHERE w.user_id=? AND EXISTS (SELECT 1 FROM json_each(p.sources) WHERE value=?) "
                         "ORDER BY p.slug != ?, w.name, p.title", (uid, pid, f"paper-{pid}")).fetchall()
    return [dict(r) for r in rows]


def add_wiki_message(wid: str, role: str, content: str, papers: list[str] | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO wiki_messages (workspace_id, role, content, created, papers) VALUES (?,?,?,?,?)",
                  (wid, role, content, time.time(), json.dumps(papers) if papers else None))


def list_wiki_messages(wid: str, limit: int = 50) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT id, role, content, papers FROM wiki_messages WHERE workspace_id=? ORDER BY id DESC LIMIT ?",
                         (wid, limit)).fetchall()
    return [{**dict(r), "papers": json.loads(r["papers"]) if r["papers"] else None} for r in reversed(rows)]


def delete_wiki_exchange(wid: str, mid: int) -> bool:
    """刪一題問答：這則問題，加上它到下一個問題之前的回答。"""
    with conn() as c:
        if not c.execute("SELECT 1 FROM wiki_messages WHERE id=? AND workspace_id=? AND role='user'", (mid, wid)).fetchone():
            return False
        nxt = c.execute("SELECT MIN(id) FROM wiki_messages WHERE workspace_id=? AND role='user' AND id>?", (wid, mid)).fetchone()[0]
        c.execute("DELETE FROM wiki_messages WHERE workspace_id=? AND id>=? AND id<?", (wid, mid, nxt or 2**62))
    return True


def clear_wiki_messages(wid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM wiki_messages WHERE workspace_id=?", (wid,))


# ---------- 閱讀時間（docs/usage.md）：只有本人看得到，後台沒有任何地方會列出來 ----------
READ_PAGE_MIN = 10  # 停不到 10 秒是翻過去，不算讀了這一頁
READ_DAY_MIN = 60  # 一天讀滿 1 分鐘才算閱讀日
READ_COMPARE_MIN = 5  # 原文、開譯文各要讀過 5 頁才比較，太少沒有意義


def add_reading(uid: str, pid: str, day: str, spans: list[tuple[int, bool, float]]) -> None:
    """spans：[(頁, 有沒有開譯文, 秒數)]，同一天同一頁累加。"""
    with conn() as c:
        c.executemany("INSERT INTO reading (user_id, paper_id, day, page, tr, secs) VALUES (?,?,?,?,?,?) "
                      "ON CONFLICT DO UPDATE SET secs = MIN(secs + excluded.secs, 86400)",
                      [(uid, pid, day, page, int(tr), secs) for page, tr, secs in spans])


def reading_report(uid: str, days: int, today: date) -> dict:
    """個人最近 days 天的閱讀時間。日期是使用者當地的日子（前端回報時帶上）。刪掉的論文時間仍算在總數裡，歸到「未分類」。"""
    lo, prev = (today - timedelta(days=days - 1)).isoformat(), (today - timedelta(days=days * 2 - 1)).isoformat()
    with conn() as c:
        daily = {r["day"]: round(r["s"]) for r in c.execute("SELECT day, SUM(secs) s FROM reading WHERE user_id=? GROUP BY day ORDER BY day", (uid,))}
        rows = c.execute("SELECT paper_id, page, tr, SUM(secs) s FROM reading WHERE user_id=? AND day>=? AND day<=? GROUP BY paper_id, page, tr",
                         (uid, lo, today.isoformat())).fetchall()
        homes: dict[str, list[tuple[str, str]]] = {}
        for r in c.execute("SELECT wp.paper_id, w.id, w.name FROM workspace_papers wp JOIN workspaces w ON w.id=wp.workspace_id WHERE w.user_id=?", (uid,)):
            homes.setdefault(r["paper_id"], []).append((r["id"], r["name"]))
    pages: dict[tuple, float] = Counter()
    by_mode: dict[int, list[float]] = {0: [], 1: []}
    topics: dict[tuple[str, str], float] = Counter()
    for r in rows:
        pages[(r["paper_id"], r["page"])] += r["s"]
        if r["s"] >= READ_PAGE_MIN:
            by_mode[r["tr"]].append(r["s"])
        for home in (where := homes.get(r["paper_id"]) or [("", "未分類")]):
            topics[home] += r["s"] / len(where)  # 放在好幾個主題的論文平分，加起來才等於總時間
    read = [s for s in pages.values() if s >= READ_PAGE_MIN]

    def mean(x: list[float]) -> float:
        return sum(x) / len(x) if x else 0

    enough = min(map(len, by_mode.values())) >= READ_COMPARE_MIN
    on = {date.fromisoformat(d) for d, s in daily.items() if s >= READ_DAY_MIN}
    best = run = 0
    for d in sorted(on):
        run = run + 1 if d - timedelta(days=1) in on else 1
        best = max(best, run)
    last = today if today in on else today - timedelta(days=1)  # 今天還沒讀，昨天的連續不算斷
    streak = 0
    while last - timedelta(days=streak) in on:
        streak += 1
    return {
        "total": sum(s for d, s in daily.items() if lo <= d <= today.isoformat()),
        # 紀錄不夠長就不比，免得把「還沒開始記」當成「沒讀」
        "prev": sum(s for d, s in daily.items() if prev <= d < lo) if daily and min(daily) <= prev else 0,
        "papers": len({p for p, _ in pages}), "pages": len(read),
        "per_page": {"all": mean(read), "orig": mean(by_mode[0]) if enough else 0, "tr": mean(by_mode[1]) if enough else 0},
        "streak": streak, "best": best, "active": len(on), "daily": daily,
        "topics": [{"name": n, "s": round(s)} for (_, n), s in topics.most_common()],
    }


# ---------- chunks ----------
def save_chunks(pid: str, chunks: list[dict]) -> None:
    with conn() as c:
        c.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))  # 重建索引時段數可能變少
        c.executemany(
            "INSERT OR REPLACE INTO chunks VALUES (?,?,?,?,?,?)",
            [(pid, i, ch["page"], ch["text"], json.dumps(ch["bbox"]), ch.get("emb")) for i, ch in enumerate(chunks)],
        )


def load_chunks(pid: str) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT * FROM chunks WHERE paper_id=? ORDER BY idx", (pid,)).fetchall()
    return [{"idx": r["idx"], "page": r["page"], "text": r["text"],
             "bbox": json.loads(r["bbox"]), "emb": r["emb"]} for r in rows]


# ---------- cache ----------
def cache_get(pid: str, kind: str, key: str = ""):
    with conn() as c:
        r = c.execute("SELECT value FROM cache WHERE paper_id=? AND kind=? AND key=?", (pid, kind, key)).fetchone()
    return json.loads(r["value"]) if r else None


def cache_set(pid: str, kind: str, value, key: str = "") -> None:
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?)",
                  (pid, kind, key, json.dumps(value, ensure_ascii=False)))


# ---------- annotations ----------
def add_annotation(pid: str, a: dict) -> dict:
    a = {"id": new_id(), "created": time.time(), "comment": "", "kind": "user", "align": None, **a}
    with conn() as c:
        c.execute("INSERT INTO annotations (id, paper_id, page, rects, color, text, comment, kind, created, align)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (a["id"], pid, a["page"], json.dumps(a["rects"]), a.get("color", "yellow"),
                   a.get("text", ""), a["comment"], a["kind"], a["created"], json.dumps(a["align"], ensure_ascii=False)))
    return a


def list_annotations(pid: str) -> list[dict]:
    with conn() as c:
        rows = c.execute("SELECT * FROM annotations WHERE paper_id=? ORDER BY page, created", (pid,)).fetchall()
    return [{**dict(r), "rects": json.loads(r["rects"]), "align": json.loads(r["align"] or "null")} for r in rows]


def annotation_paper(aid: str) -> str | None:
    with conn() as c:
        r = c.execute("SELECT paper_id FROM annotations WHERE id=?", (aid,)).fetchone()
    return r["paper_id"] if r else None


def update_annotation(aid: str, comment: str | None = None, align: dict | None = None) -> None:
    with conn() as c:
        if comment is not None:
            c.execute("UPDATE annotations SET comment=? WHERE id=?", (comment, aid))
        if align is not None:
            c.execute("UPDATE annotations SET align=? WHERE id=?", (json.dumps(align, ensure_ascii=False), aid))


def delete_annotation(aid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM annotations WHERE id=?", (aid,))


# ---------- messages ----------
def add_message(pid: str, role: str, content: str, ctx: str = "") -> int:
    """ctx：這題附給模型的段落（docs/chat-rag.md），前端不顯示。"""
    with conn() as c:
        return c.execute("INSERT INTO messages (paper_id, role, content, created, ctx) VALUES (?,?,?,?,?)",
                         (pid, role, content, time.time(), ctx)).lastrowid


def set_message_ctx(mid: int, ctx: str) -> None:
    with conn() as c:
        c.execute("UPDATE messages SET ctx=? WHERE id=?", (ctx, mid))


def list_messages(pid: str, limit: int = 50, ctx: bool = False) -> list[dict]:
    with conn() as c:
        rows = c.execute(f"SELECT id, role, content{', ctx' if ctx else ''} FROM messages WHERE paper_id=? "
                         "ORDER BY id DESC LIMIT ?", (pid, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def clear_messages(pid: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM messages WHERE paper_id=?", (pid,))
