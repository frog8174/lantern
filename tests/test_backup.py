"""自動備份與還原（docs/backup.md）：備份要真的還原得回來才算數。"""
from __future__ import annotations

import asyncio
import shutil
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta

import pytest

from backend import backup, config, db


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BACKUP_DIR", str(tmp_path / "backup"))
    with db.conn() as c:
        c.execute("DELETE FROM app_config WHERE key IN ('site', 'backup')")
    yield tmp_path / "backup"


def test_backup_and_restore_round_trip(client, pdfs, out, allow_duplicates):
    pid = client.post("/api/papers", files={"file": ("b.pdf", pdfs["numeric"].read_bytes(), "application/pdf")}).json()["id"]
    client.put(f"/api/papers/{pid}/note", json={"markdown": "備份前的筆記"})
    r = backup.run()
    assert r["missing"] == 0 and r["new_pdfs"] == r["papers"] >= 1 and backup.run()["new_pdfs"] == 0  # 第二次只補新的
    assert [p.name for p in backup.files()] == [f"lantern-{date.today()}.db"] and not list(out.glob("*.tmp"))
    assert not (out / ".secret_key").exists()  # 金鑰不放在一起

    client.delete(f"/api/papers/{pid}")  # 出事：論文、筆記、檔案都沒了
    assert client.get(f"/api/papers/{pid}").status_code == 404 and not (config.DATA_DIR / "pdfs" / f"{pid}.pdf").exists()
    done = backup.restore(r["name"])  # 站還開著就還原
    assert done["pdfs_back"] == 1 and done["missing"] == 0
    assert client.get(f"/api/papers/{pid}/note").json()["markdown"] == "備份前的筆記"
    assert client.get(f"/api/papers/{pid}/pdf").status_code == 200
    backup.restore(done["before"])  # 反悔
    assert client.get(f"/api/papers/{pid}").status_code == 404


def test_keeps_two_weeks_and_monthly(client, papers, out):
    backup.run()
    good = backup.files()[0].read_bytes()
    for n in range(1, 260):
        (out / f"lantern-{date.today() - timedelta(days=n)}.db").write_bytes(good)
    (out / "pdfs" / "gone.pdf").write_bytes(b"x")
    backup.run()
    have = [p.stem.removeprefix("lantern-") for p in backup.files()]
    assert have[:14] == [str(date.today() - timedelta(days=n)) for n in range(14)]
    older = have[14:]
    assert all(d.endswith("-01") for d in older) and 4 <= len(older) <= 6
    assert not (out / "pdfs" / "gone.pdf").exists() and (out / "pdfs" / f"{papers['numeric']['id']}.pdf").exists()


def test_refuses_dangerous_folders(client, papers, out, monkeypatch):
    backup.run()
    (out / "site").write_text("someone-else")
    with pytest.raises(RuntimeError, match="另一個站"):
        backup.run()
    monkeypatch.setattr(config, "BACKUP_DIR", str(config.DATA_DIR))
    with pytest.raises(RuntimeError, match="同一個資料夾"):
        backup.run()
    assert (config.DATA_DIR / "pdfs" / f"{papers['numeric']['id']}.pdf").exists()


def test_empty_site_does_not_overwrite_good_backups(client, papers, out, monkeypatch, tmp_path):
    name = backup.run()["name"]
    empty = tmp_path / "new.db"
    monkeypatch.setattr(db, "DB_PATH", empty)
    db.init()
    with pytest.raises(RuntimeError, match="先還原"):
        backup.run()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "newdata")
    (tmp_path / "newdata").mkdir()
    r = backup.restore(name)  # 全新的磁碟也還原得回來
    assert r["missing"] == 0 and r["pdfs_back"] == r["papers"]
    assert sqlite3.connect(empty).execute("SELECT COUNT(*) FROM papers").fetchone()[0] == r["papers"]


def test_next_to_the_data_works_too(client, papers, monkeypatch, out):
    """最省事的放法：BACKUP_DIR 在資料夾裡面。"""
    monkeypatch.setattr(config, "BACKUP_DIR", str(config.DATA_DIR / "backup"))
    r = backup.run()
    assert r["missing"] == 0 and backup.restore(r["name"])["missing"] == 0
    shutil.rmtree(config.DATA_DIR / "backup")


def test_due_and_status(client, papers, out):
    assert not backup.due(datetime.now().replace(hour=max(config.BACKUP_HOUR - 1, 0))) or config.BACKUP_HOUR == 0
    assert backup.due(datetime.now().replace(hour=23)) and backup.status()["late"]
    backup.run()
    assert not backup.due(datetime.now().replace(hour=23))
    s = backup.status()
    assert s["count"] == 1 and s["late"] is False and s["same_disk"] is True and backup.disk()["free"] > 0
    db.set_state("backup", s | {"last": 0})
    assert backup.status()["late"]


def test_database_work_stays_off_the_nas(client, papers, out, monkeypatch):
    """NFS 上不開 SQLite（只有不用鎖的唯讀例外），做一半的檔也不留在資料磁碟。"""
    opened, real = [], sqlite3.connect
    monkeypatch.setattr(backup.sqlite3, "connect", lambda p, *a, **k: (opened.append(str(p)), real(p, *a, **k))[1])
    backup.restore(backup.run()["name"])
    on_nas = [p for p in opened if out.name in p.replace("\\", "/").split("/")]
    assert on_nas and all("immutable=1" in p for p in on_nas)
    assert not list(config.DATA_DIR.glob(".backup-*.tmp"))


def test_a_dead_nas_only_stops_the_backup(client, papers, out, monkeypatch):
    stuck, calls = threading.Event(), []
    monkeypatch.setattr(backup, "due", lambda now: (calls.append(1), stuck.wait(20), False)[2])  # NAS 沒回應：卡在讀檔
    monkeypatch.setattr(backup, "STUCK", .2)
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    real_sleep = asyncio.sleep

    async def run():
        monkeypatch.setattr(backup.asyncio, "sleep", lambda s: real_sleep(.05))
        job = asyncio.create_task(backup.loop())
        t = time.monotonic()
        await real_sleep(.9)
        late = time.monotonic() - t
        job.cancel()
        stuck.set()
        return late
    assert asyncio.run(run()) < 2 and len(calls) == 1  # 站沒卡住，也沒有越卡越多條
    monkeypatch.setattr(config, "BACKUP_DIR", "//no-such-nas/backup")
    assert "沒有回應" in client.get("/api/console/pulse").json()["upkeep"]["backup"]["error"]
