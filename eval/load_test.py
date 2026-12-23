"""很多人同時用時會怎樣：上傳、看論文、存筆記、發問。結果和說明在 docs/evaluation.md。

自己開一個 Lantern 和一個假模型（每次回答固定跑 8 秒），用全新的暫存資料，跑完就關。
    uv run python -m eval.load_test --pdfs 放PDF的資料夾 --runs 3
    uv run python -m eval.load_test --pdfs … --code 另一個版本的程式資料夾 --name 0.5.2     # 和舊版比
結果寫到 eval/results/load-<name>.json。數字只適合同一台電腦上互相比較。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import StreamingResponse

ROOT = Path(__file__).resolve().parents[1]
PEOPLE = 30


# ---------- 假模型 ----------
def fake_model(port: int, secs: float) -> None:
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def chat():
        async def gen():
            for _i in range(40):
                await asyncio.sleep(secs / 40)
                yield 'data: {"id":"x","object":"chat.completion.chunk","created":0,"model":"fake","choices":[{"index":0,"delta":{"content":"字"},"finish_reason":null}]}\n\n'
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _up(url: str) -> None:
    async with httpx.AsyncClient() as c:
        for _ in range(150):
            try:
                await c.get(url)
                return
            except httpx.HTTPError:
                await asyncio.sleep(.2)
    raise SystemExit(f"沒有起來：{url}")


# ---------- 一輪 ----------
dropped: list[int] = []


async def _watched(base: str, job):
    """跑 job 的同時一直問 /api/livez，回傳 (結果, 花幾秒, 期間最久等幾秒)；被斷線的次數記在 dropped。"""
    waits, done = [], asyncio.Event()

    async def pulse():
        async with httpx.AsyncClient(base_url=base, timeout=180) as c:
            while not done.is_set():
                t = time.perf_counter()
                try:
                    await c.get("/api/livez")
                except httpx.HTTPError:  # 站停太久，連閒置的連線都被切掉
                    dropped.append(1)
                waits.append(time.perf_counter() - t)
                await asyncio.sleep(.02)
    w, t = asyncio.create_task(pulse()), time.perf_counter()
    out = await job
    took = time.perf_counter() - t
    done.set()
    await w
    return out, took, max(waits)


async def one_run(base: str, pdfs: list[bytes]) -> dict:
    out = {}
    dropped.clear()

    async def login(i: int) -> httpx.AsyncClient:
        c = httpx.AsyncClient(base_url=base, timeout=300, limits=httpx.Limits(keepalive_expiry=1))
        (await c.post("/api/auth/login", json={"user_id": f"u{i:02}"})).raise_for_status()
        return c
    cs = [await login(i) for i in range(1, PEOPLE + 1)]

    async def upload(c: httpx.AsyncClient, data: bytes) -> str:
        r = await c.post("/api/papers", files={"file": ("p.pdf", data, "application/pdf")})
        return r.raise_for_status().json()["id"]

    first, waits = None, []
    for data in pdfs:
        pid, _, w = await _watched(base, upload(cs[0], data))
        first = first or pid
        waits.append(w)
    out["one_upload_others_wait"] = max(waits)
    small = min(pdfs, key=len)
    ids, took, w = await _watched(base, asyncio.gather(*(upload(c, small) for c in cs[1:])))
    ids = [first, *ids]
    out |= {"uploads_others_wait": w, "uploads_total": took}

    async def ask(c: httpx.AsyncClient, pid: str, q: str) -> float | None:
        t, seen = time.perf_counter(), None
        async with c.stream("POST", f"/api/papers/{pid}/chat", json={"question": q}) as r:
            async for line in r.aiter_lines():
                if seen is None and '"t"' in line:
                    seen = time.perf_counter() - t
        return seen

    # 剛上傳完，背景正在抓書目：4 個人、接著 12 個人同時問
    for n in (4, 12):
        got = await asyncio.gather(*(ask(c, p, f"問題 {n}-{i}") for i, (c, p) in enumerate(list(zip(cs, ids))[:n])))
        ok = sorted(x for x in got if x is not None) or [float("nan")]
        out |= {f"ask{n}_median": statistics.median(ok), f"ask{n}_max": ok[-1], f"ask{n}_unanswered": got.count(None)}

    async def read(c: httpx.AsyncClient, pid: str):
        ts, bad = [], 0
        for _ in range(6):
            for path in ("/api/papers", f"/api/papers/{pid}", f"/api/papers/{pid}/annotations", f"/api/papers/{pid}/pdf", f"/api/papers/{pid}/thumb.png"):
                t = time.perf_counter()
                r = await c.get(path, headers={"Range": "bytes=0-262143"} if path.endswith("/pdf") else {})
                ts.append(time.perf_counter() - t)
                bad += r.status_code >= 400
            await asyncio.sleep(.3)
        return ts, bad
    got = await asyncio.gather(*(read(c, p) for c, p in zip(cs, ids)))
    ts = sorted(t for x, _ in got for t in x)
    out |= {"read_p95": ts[int(len(ts) * .95)], "read_errors": sum(b for _, b in got), "read_requests": len(ts)}

    async def note(c: httpx.AsyncClient, pid: str):
        ts, bad, was = [], 0, None
        for i in range(15):
            t = time.perf_counter()
            try:
                r = await c.put(f"/api/papers/{pid}/note", json={"markdown": "x" * 4000 + str(i), "base_updated": was})
                bad += r.status_code >= 500
                was = r.json()["updated"] if r.status_code == 200 else was
                await c.post("/api/me/reading", json={"paper_id": pid, "day": time.strftime("%Y-%m-%d"), "spans": [{"page": 0, "tr": False, "secs": 5}]})
            except httpx.HTTPError:
                bad += 1
            ts.append(time.perf_counter() - t)
        return ts, bad
    got = await asyncio.gather(*(note(c, p) for c, p in zip(cs, ids)))
    ts = sorted(t for x, _ in got for t in x)
    out |= {"save_p95": ts[int(len(ts) * .95)], "save_max": ts[-1], "save_errors": sum(b for _, b in got), "saves": len(ts)}
    out["dropped"] = len(dropped)
    for c in cs:
        await c.aclose()
    return {k: round(v, 3) for k, v in out.items()}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--code", type=Path, default=ROOT)
    ap.add_argument("--name", default="now")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--secs", type=float, default=8)
    a = ap.parse_args()
    pdfs = [p.read_bytes() for p in sorted(a.pdfs.glob("*.pdf"))]
    runs = []
    for k in range(a.runs):
        mp, ap_ = _port(), _port()
        with tempfile.TemporaryDirectory(prefix="lantern-load-", ignore_cleanup_errors=True) as data:
            env = os.environ | {
                "LANTERN_NO_DOTENV": "1", "AUTH_MODE": "dev", "TEST_USERS": ",".join(f"u{i:02}" for i in range(1, PEOPLE + 1)),
                "LLM_BASE_URL": f"http://127.0.0.1:{mp}/v1", "LLM_API_KEY": "x", "LLM_MODEL": "fake", "LLM_CONTEXT_TOKENS": "60000",
                "LLM_CONCURRENCY": "4", "SEMANTIC_SCHOLAR_LOOKUP": "false", "ALLOW_PRIVATE_URLS": "true", "LOG_LEVEL": "ERROR",
                "DATA_DIR": data, "PYTHONIOENCODING": "utf-8"}
            procs = [subprocess.Popen([sys.executable, "-c", f"from eval.load_test import fake_model; fake_model({mp}, {a.secs})"], cwd=ROOT),
                     subprocess.Popen([sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(ap_), "--log-level", "error"],
                                      cwd=a.code, env=env, stdout=subprocess.DEVNULL)]
            try:
                await _up(f"http://127.0.0.1:{mp}/")
                await _up(f"http://127.0.0.1:{ap_}/api/livez")
                runs.append(await one_run(f"http://127.0.0.1:{ap_}", pdfs))
                print(f"第 {k + 1} 輪", json.dumps(runs[-1], ensure_ascii=False), flush=True)
            finally:
                for p in procs:
                    p.terminate()
                    p.wait(10)
    mid = {k: round(statistics.median(r[k] for r in runs), 3) for k in runs[0]}
    out = {"name": a.name, "date": time.strftime("%Y-%m-%d"), "machine": f"{platform.system()}, {os.cpu_count()} 核", "people": PEOPLE,
           "model_secs": a.secs, "pdf_mb": [round(len(p) / 1e6, 1) for p in pdfs], "median": mid, "runs": runs}
    path = ROOT / "eval/results" / f"load-{a.name}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print("中間值", json.dumps(mid, ensure_ascii=False), "\n寫到", path)


if __name__ == "__main__":
    asyncio.run(main())
