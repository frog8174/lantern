"""很多人同時寫 SQLite 時，哪種做法有效（docs/evaluation.md）。每個人各自開連線，和網站的做法一樣。
    uv run python -m eval.db_bench
"""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path

PEOPLE, EACH = 30, 30


def run(name: str, line: bool = False, keep: bool = False, sync: str = "FULL") -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        p, lock, took, bad = Path(d) / "a.db", threading.Lock(), [], []
        c = sqlite3.connect(p)
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT, n INT)")
        c.commit()
        c.close()
        held = sqlite3.connect(p) if keep else None
        if held:
            held.execute("SELECT COUNT(*) FROM t").fetchone()

        def person(k: int) -> None:
            for i in range(EACH):
                t = time.perf_counter()
                try:
                    with lock if line else nullcontext():
                        c = sqlite3.connect(p, timeout=5)
                        c.execute(f"PRAGMA synchronous={sync}")
                        c.execute("INSERT INTO t VALUES (?,?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(k), "x" * 4000, i))
                        c.commit()
                        c.close()
                except sqlite3.OperationalError as e:
                    bad.append(e)
                took.append(time.perf_counter() - t)
        people = [threading.Thread(target=person, args=(k,)) for k in range(PEOPLE)]
        [x.start() for x in people]
        [x.join() for x in people]
        if held:
            held.close()
        print(f"| {name} | {max(took):.2f} 秒 | {len(bad)} |", flush=True)


if __name__ == "__main__":
    print(f"{PEOPLE} 人各寫 {EACH} 次\n| 做法 | 最久 | 失敗 |\n|---|---|---|")
    for _ in range(3):
        run("原本")
        run("留一條連線不關", keep=True)
        run("放寬同步（斷電可能丟最後幾筆）", sync="NORMAL")
        run("在程式裡排隊（現在的做法）", line=True)
