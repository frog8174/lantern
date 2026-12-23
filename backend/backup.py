"""每天自動備份到 BACKUP_DIR，和還原（docs/backup.md）。

    python -m backend.backup                 現在備份一次
    python -m backend.backup list            列出有哪些
    python -m backend.backup restore <檔名>   還原成那一份（不用停站；原本的先另存一份）

BACKUP_DIR 裡面：lantern-<日期>.db（每天一份完整資料庫）、pdfs/（論文，只補新的）、site（是哪個站的備份）。
金鑰 .secret_key 不放進來：備份外流時，裡面存的模型金鑰才解不開。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import config, db

log = logging.getLogger("lantern.backup")
STUCK = 1800  # 半小時還沒做完，當作備份的位置沒有回應
KEEP_DAILY, KEEP_MONTHLY = 14, 6  # 最近 14 天每天一份，再往前每個月留第一份，留 6 個月
_NAME = re.compile(r"lantern-(\d{4}-\d{2})-\d{2}\.db")


def _dir() -> Path:
    if not config.BACKUP_DIR:
        raise RuntimeError("沒有設定 BACKUP_DIR")
    out = Path(config.BACKUP_DIR)
    (out / "pdfs").mkdir(parents=True, exist_ok=True)
    if out.samefile(config.DATA_DIR):  # 清舊檔時會刪到正在用的論文
        raise RuntimeError("BACKUP_DIR 不能和 DATA_DIR 是同一個資料夾")
    # 兩個站放在同一個資料夾，會互相刪掉對方的論文
    site, mine = out / "site", db.get_state("site").get("id")
    if not mine:
        # 新裝的站接上舊備份（準備還原）：沿用備份的代號
        mine = site.read_text().strip() if site.exists() and not _paper_ids(db.DB_PATH) else uuid.uuid4().hex
        db.set_state("site", {"id": mine})
    if not site.exists():
        site.write_text(mine)
    elif site.read_text().strip() != mine:
        raise RuntimeError(f"{out} 裡是另一個站的備份，請換一個資料夾")
    return out


def files() -> list[Path]:
    """每天的那幾份，新的在前。"""
    return sorted((p for p in Path(config.BACKUP_DIR).glob("lantern-*.db") if _NAME.fullmatch(p.name)), reverse=True) if config.BACKUP_DIR else []


def _open(path: Path) -> sqlite3.Connection:
    """唯讀打開。備份檔不會再變，加 immutable 就不用鎖：NFS 的檔案鎖不可靠。"""
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro{'' if path == db.DB_PATH else '&immutable=1'}", uri=True)


def _paper_ids(path: Path) -> set[str]:
    c = _open(path)
    try:
        return {r[0] for r in c.execute("SELECT id FROM papers")}
    finally:
        c.close()


def _tmp(to: Path) -> Path:
    """每次不同名：手動備份和排程同時跑，不會寫到同一個檔。"""
    return to.with_name(f"{to.name}.{uuid.uuid4().hex[:8]}.tmp")


def _copy(src: Path, dst: Path) -> None:
    tmp = _tmp(dst)
    with open(src, "rb") as a, open(tmp, "wb") as b:  # 不帶權限和時間：NAS 常常不給改
        shutil.copyfileobj(a, b, 1 << 20)
        b.flush()
        os.fsync(b.fileno())  # 真的寫到 NAS 上才算數；中途斷線會在這裡報錯
    if tmp.stat().st_size != src.stat().st_size:
        raise RuntimeError(f"{dst.name} 沒有寫完整")
    os.replace(tmp, dst)


def snapshot(to: Path) -> set[str]:
    """用 SQLite 的備份功能複製一份（有人在用也沒關係），檢查沒壞才放上去；回傳裡面有哪些論文。
    先在自己的磁碟上做好再複製過去：SQLite 不建議直接在 NFS 上操作資料庫。"""
    tmp = config.DATA_DIR / f".backup-{uuid.uuid4().hex[:8]}.tmp"
    src, dst = sqlite3.connect(db.DB_PATH, timeout=30), sqlite3.connect(tmp)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")  # 收成單獨一個檔，搬走也完整
        if (found := dst.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
            raise RuntimeError(f"備份出來的資料庫檢查不過：{found[:200]}")
        ids = {r[0] for r in dst.execute("SELECT id FROM papers")}
        dst.close()
        _copy(tmp, to)
    finally:
        src.close()
        dst.close()
        tmp.unlink(missing_ok=True)
    return ids


def _prune(out: Path) -> None:
    keep, months = set(files()[:KEEP_DAILY]), {}
    for p in sorted(files()):  # 每個月最早的那份
        months.setdefault(_NAME.fullmatch(p.name)[1], p)
    keep |= {months[m] for m in sorted(months)[-KEEP_MONTHLY:]}
    for p in files():
        if p not in keep:
            p.unlink()
    wanted = set().union(*(_paper_ids(p) for p in [*keep, *out.glob("before-restore-*.db")]))
    for p in (out / "pdfs").glob("*.pdf"):  # 留著的備份都沒有這篇了，論文檔才刪
        if p.stem not in wanted:
            p.unlink()
    for p in (*out.glob("*.tmp"), *(out / "pdfs").glob("*.tmp"), *config.DATA_DIR.glob(".backup-*.tmp")):  # 做到一半被中斷留下的
        if time.time() - p.stat().st_mtime > 86400:
            p.unlink()


def run() -> dict:
    """備份一次。先資料庫再論文檔：資料庫裡有的論文，檔案一定已經存好了。"""
    t, out = time.time(), _dir()
    if not _paper_ids(db.DB_PATH) and (old := next(iter(files()), None)) and (n := len(_paper_ids(old))):
        # 剛重裝、還沒還原：這時照常備份，兩個星期後好的那幾份就被空的擠掉了
        raise RuntimeError(f"現在一篇論文都沒有，但上一份備份有 {n} 篇。先還原：python -m backend.backup restore {old.name}")
    need = db.DB_PATH.stat().st_size * 1.2
    for where, name in ((out, "備份的位置"), (config.DATA_DIR, "資料磁碟")):  # 做的時候資料磁碟也要放得下一份
        if shutil.disk_usage(where).free < need:
            raise RuntimeError(f"{name}剩不到 {need / 1e6:.0f} MB")
    to = out / f"lantern-{datetime.now():%Y-%m-%d}.db"
    ids, copied = snapshot(to), 0
    for src in sorted((config.DATA_DIR / "pdfs").glob("*.pdf")):
        dst = out / "pdfs" / src.name
        if src.stem in ids and not (dst.exists() and dst.stat().st_size == src.stat().st_size):
            _copy(src, dst)
            copied += 1
    lost = sorted(i for i in ids if not (out / "pdfs" / f"{i}.pdf").exists())
    if lost:
        log.warning("%d papers have no pdf to back up", len(lost))
    _prune(out)
    done = {"name": to.name, "papers": len(ids), "new_pdfs": copied, "missing": len(lost), "secs": round(time.time() - t, 1)}
    db.set_state("backup", {"last": time.time(), "count": len(files()), "error": None,
                            "same_disk": os.stat(out).st_dev == os.stat(config.DATA_DIR).st_dev})
    log.info("backup done: %s", done)
    return done


def restore(name: str) -> dict:
    """把資料庫換成那一份，缺的論文檔補回來。SQLite 會一次換完，正在用的人不會看到一半。"""
    out = _dir()
    src = out / Path(name).name
    if not src.exists():
        raise SystemExit(f"找不到 {src.name}。有：{'、'.join(p.name for p in files()) or '（沒有備份）'}")
    ids = _paper_ids(src)  # 打不開就停在這裡，還沒動到任何東西
    before = out / f"before-restore-{datetime.now():%Y%m%d-%H%M%S-%f}.db"
    if db.DB_PATH.exists():
        snapshot(before)
    a, b = _open(src), sqlite3.connect(db.DB_PATH, timeout=30)
    try:
        a.backup(b)
    finally:
        a.close()
        b.close()
    db.init()  # 舊版的備份補上新欄位
    pdfs, back = config.DATA_DIR / "pdfs", 0
    pdfs.mkdir(parents=True, exist_ok=True)
    for i in ids:
        if not (pdfs / f"{i}.pdf").exists() and (out / "pdfs" / f"{i}.pdf").exists():
            _copy(out / "pdfs" / f"{i}.pdf", pdfs / f"{i}.pdf")
            back += 1
    return {"name": src.name, "papers": len(ids), "pdfs_back": back,
            "missing": sum(not (pdfs / f"{i}.pdf").exists() for i in ids), "before": before.name if before.exists() else None}


def status() -> dict:
    """給後台看。只讀資料庫裡記的，不碰備份的位置：NAS 沒回應時，網頁不能跟著卡住。"""
    if not config.BACKUP_DIR:
        return {"on": False}
    s = {"last": None, "count": 0, "error": None, "same_disk": False} | db.get_state("backup")
    return {"on": True, **s, "late": not s["last"] or time.time() - s["last"] > 36 * 3600}


def due(now: datetime) -> bool:
    return now.hour >= config.BACKUP_HOUR and not (Path(config.BACKUP_DIR) / f"lantern-{now:%Y-%m-%d}.db").exists()


def disk() -> dict:
    d = shutil.disk_usage(config.DATA_DIR)
    return {"free": d.free, "total": d.total, "low": d.free < min(d.total * .05, 2e9)}


def _today() -> None:
    if due(datetime.now()):
        run()


async def loop() -> None:
    """每 10 分鐘看一次：磁碟快滿了先說；今天還沒備份就備份。失敗記成錯誤（後台看得到、有設通知會收到），一小時後再試。
    會碰到備份位置的都在另一條執行緒，而且一次只有一條：NAS 沒回應時只有它卡住，站照常。"""
    warned, job = 0.0, None
    while True:
        wait = 600
        try:
            if disk()["low"] and time.time() - warned > 86400:
                warned = time.time()
                log.error("data disk almost full")
            if config.BACKUP_DIR:
                job = job or asyncio.ensure_future(asyncio.to_thread(_today))
                if not (await asyncio.wait({job}, timeout=STUCK))[0]:
                    raise TimeoutError("備份的位置沒有回應")
                done, job = job, None
                done.result()
        except Exception as e:
            why, wait = f"{type(e).__name__}: {e}"[:200], 3600
            db.set_state("backup", db.get_state("backup") | {"error": why})
            log.error("backup failed: %s", why, exc_info=True)
        await asyncio.sleep(wait)


def main(args: list[str]) -> None:
    if args[:1] == ["list"]:
        for p in files():
            print(f"{p.name}  {p.stat().st_size / 1e6:.1f} MB  {len(_paper_ids(p))} 篇論文")
        print(f"共 {len(files())} 份")
    elif args[:1] == ["restore"] and len(args) == 2:
        r = restore(args[1])
        print(f"已還原成 {r['name']}：{r['papers']} 篇論文，補回 {r['pdfs_back']} 個論文檔，還缺 {r['missing']} 個。")
        if r["before"]:
            print(f"還原前的樣子存在 {r['before']}，要反悔就再 restore 它。")
    elif not args:
        r = run()
        print(f"備份好了：{r['name']}，{r['papers']} 篇論文，新增 {r['new_pdfs']} 個論文檔，{r['secs']} 秒。")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
