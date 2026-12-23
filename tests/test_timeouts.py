"""等多久、排隊、記錄（docs/timeouts.md）。模型用假的串流，時間縮到零點幾秒。"""
import asyncio
import json
import logging
import threading
import time
from types import SimpleNamespace as N

import pytest

from backend import config, db, features, llm, main

CFG = {"concurrency": 4, "reasoning": "auto", "provider": "openai"}


class Reply:
    """假的串流回應：數字＝停幾秒，None＝思考中的空片段，字串＝看得到的字。"""
    def __init__(self, steps):
        self.steps = steps

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def __aiter__(self):
        for s in self.steps:
            if isinstance(s, float):
                await asyncio.sleep(s)
            else:
                yield N(model="m", usage=None, choices=[N(delta=N(content=s))])


@pytest.fixture
def model(monkeypatch):
    """設定模型怎麼回；回傳 (設定函式, 每次呼叫的記錄)。"""
    rows = []
    monkeypatch.setattr(config, "LLM_FIRST_TIMEOUT", .3)
    monkeypatch.setattr(config, "LLM_IDLE_TIMEOUT", .15)
    monkeypatch.setattr(config, "LLM_QUEUE_TIMEOUT", .3)
    monkeypatch.setattr(db, "add_call", lambda *row: rows.append(dict(zip(
        ("ts", "user", "paper", "task", "model", "result", "background", "queued", "first", "text", "gap", "secs"), row))))

    def reply(*steps):
        async def create(*_, **__):
            return Reply(steps)
        monkeypatch.setattr(llm, "_create", create)
    return reply, rows


async def ask(got=None, cfg=CFG, **kw):
    got = [] if got is None else got
    async for t in llm._stream(None, "m", [], task="chat", cfg=cfg, **kw):
        got.append(t)
    return got


def test_silent_model_is_stopped_and_seat_released(model):
    reply, rows = model
    reply(5.0, "太晚了")

    async def go():
        one = CFG | {"concurrency": 1}
        with pytest.raises(llm.ModelSilent, match="回應逾時"):
            await ask(cfg=one)
        reply("好")
        assert await ask(cfg=one) == ["好"]  # 只有一個位子，讓出來才輪得到
    asyncio.run(go())
    assert [r["result"] for r in rows] == ["silent", "ok"]
    assert rows[0]["first"] is None and .25 < rows[0]["secs"] < 2


def test_thinking_counts_as_alive_and_half_answer_is_kept(model):
    reply, rows = model
    reply(.2, None, .2, None, .2, "想好了")  # 思考共 0.6 秒，超過 0.3，但一直有動靜
    assert asyncio.run(ask()) == ["想好了"]
    assert rows[0]["first"] < .3 < rows[0]["text"]
    reply("寫到一半", 5.0, "後半")
    got = []
    with pytest.raises(llm.ModelSilent):
        asyncio.run(ask(got))
    assert got == ["寫到一半"] and rows[1]["result"] == "silent"


def test_helper_calls_do_not_use_up_the_wait(model, monkeypatch):
    """改寫查詢整次有自己的上限，寫到一半停住也算；正式回答不受影響。"""
    monkeypatch.setattr(config, "LLM_HELPER_TIMEOUT", .1)
    model[0]("一", .07, "二", .07, "三")

    async def run(task):
        return [t async for t in llm._stream(None, "m", [], task=task, cfg=CFG)]
    with pytest.raises(llm.ModelSilent):
        asyncio.run(run("query"))
    assert asyncio.run(run("chat")) == ["一", "二", "三"]


def test_slow_thinkers_get_longer(model):
    reply, _ = model
    reply(.5, "想很久")
    assert asyncio.run(ask(reasoning="high")) == ["想很久"]


def test_background_leaves_half_the_seats(model):
    reply, rows = model
    reply(.1, "好", .1)

    async def go():
        async def back():
            llm.background.set(True)
            await ask()
        jobs = [asyncio.create_task(back()) for _ in range(6)]
        await asyncio.sleep(.02)
        t = time.monotonic()
        await ask()
        assert time.monotonic() - t < .28  # 不用等前面 6 個
        await asyncio.gather(*jobs)
    asyncio.run(go())
    front = next(r for r in rows if not r["background"])
    assert front["queued"] < .05 and sum(r["background"] for r in rows) == 6
    assert max(r["queued"] for r in rows) > .3  # 背景一次兩個，第三批等了兩輪


def test_background_lets_people_in_line_go_first(model):
    """位子全滿、人和背景都在等：人先。"""
    reply, rows = model
    reply("好", .08)

    async def go():
        async def back():
            llm.background.set(True)
            await ask()
        people = [asyncio.create_task(ask()) for _ in range(4)]
        await asyncio.sleep(.02)
        jobs = [asyncio.create_task(back()) for _ in range(2)]
        await asyncio.sleep(.02)
        people += [asyncio.create_task(ask()) for _ in range(6)]
        await asyncio.gather(*people, *jobs)
    asyncio.run(go())
    order = [r["background"] for r in rows]
    assert order[-2:] == [True, True] and llm._line == 0


def test_queue_tells_the_page_then_gives_up(model):
    reply, rows = model
    said = []

    async def go(beats):
        reply("佔著", *([.06, "佔著"] * beats))
        one = CFG | {"concurrency": 1}
        busy = asyncio.create_task(ask(cfg=one))
        await asyncio.sleep(.02)
        llm.progress.set(said.append)
        try:
            return await ask(cfg=one)
        finally:
            await busy
    asyncio.run(go(2))
    assert said == [{"wait": "queue"}, {"wait": "model"}]
    with pytest.raises(llm.ModelSilent, match="排隊逾時"):
        asyncio.run(go(8))
    assert "busy" in [r["result"] for r in rows]


def test_stop_and_error_are_told_apart(model, monkeypatch):
    reply, rows = model

    async def go():
        reply("一", .1, "二", .1, "三")
        job = asyncio.create_task(ask())
        await asyncio.sleep(.05)
        job.cancel()  # 使用者按停止
        with pytest.raises(asyncio.CancelledError):
            await job

        async def broken(*_, **__):
            raise RuntimeError("壞了")
        monkeypatch.setattr(llm, "_create", broken)
        with pytest.raises(RuntimeError):
            await ask()
    asyncio.run(go())
    assert [r["result"] for r in rows] == ["stopped", "error"]


def test_every_call_is_logged_without_content(model, caplog):
    model[0]("祕密的內容")
    with caplog.at_level(logging.INFO, "lantern.model"):
        asyncio.run(ask())
    rec = next(r for r in caplog.records if r.name == "lantern.model")
    line = main.log.JsonFormatter().format(rec)
    out = json.loads(line)
    assert out["task"] == "chat" and out["result"] == "ok" and {"queued", "first", "text", "secs"} <= out.keys()
    assert "祕密" not in line


def test_leaving_a_page_stops_its_translation(monkeypatch):
    live = []

    async def forever(*_, **__):
        live.append(1)
        try:
            await asyncio.sleep(9)
            yield ""
        finally:
            live.pop()
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", forever)

    async def go():
        gen = features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": "some words " * 9}] * 3)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(anext(gen), .1)
        await gen.aclose()
        await asyncio.sleep(.02)
    asyncio.run(go())
    assert not live


def test_parsing_does_not_block_the_site(monkeypatch):
    monkeypatch.setattr(main, "parse_pdf", lambda _: time.sleep(.4))

    async def go():
        job, ticks = asyncio.create_task(main._parse(__file__)), 0
        while not job.done():
            await asyncio.sleep(.02)
            ticks += 1
        assert ticks > 5
    asyncio.run(go())


def test_many_people_saving_at_once_take_turns(client):
    """30 個人各存 15 次：沒有人失敗，也沒有人一直搶不到。"""
    slow, bad = [], []

    def save(k):
        for i in range(15):
            t = time.monotonic()
            try:
                db.set_state(f"_t{k}", {"i": i, "x": "x" * 4000})
            except Exception as e:
                bad.append(e)
            slow.append(time.monotonic() - t)
    people = [threading.Thread(target=save, args=(k,)) for k in range(30)]
    [p.start() for p in people]
    [p.join() for p in people]
    with db.conn() as c:
        c.execute("DELETE FROM app_config WHERE key LIKE '\\_t%' ESCAPE '\\'")
    assert not bad and max(slow) < 2
    assert db._writing.acquire(blocking=False)  # 全部讓出來了
    db._writing.release()


def test_retry_does_not_repeat_the_question(client, papers, monkeypatch):
    pid = papers["text"]["id"] if "text" in papers else next(iter(papers.values()))["id"]
    client.delete(f"/api/papers/{pid}/chat")
    ok = features.chat_stream

    async def silent(*_, **__):
        raise llm.ModelSilent("回應逾時")
        yield ""
    monkeypatch.setattr(features, "chat_stream", silent)
    r = client.post(f"/api/papers/{pid}/chat", json={"question": "同一個問題"})
    assert '"error": "回應逾時"' in r.text  # 直接給使用者看，沒有英文代碼
    monkeypatch.setattr(features, "chat_stream", ok)
    client.post(f"/api/papers/{pid}/chat", json={"question": "同一個問題"})
    roles = [m["role"] for m in client.get(f"/api/papers/{pid}/chat").json()]
    assert roles == ["user", "assistant"]
    client.delete(f"/api/papers/{pid}/chat")


def test_console_shows_where_the_time_went(client, bob, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    now = time.time()
    for i, (result, first) in enumerate([("ok", 1.0), ("ok", 3.0), ("silent", None), ("stopped", .5)]):
        db.add_call(now - i, "alice", None, "_probe", "m", result, False, .2, first, first, .1, 5.0)
    d = client.get("/api/console/calls?days=1").json()
    row = next(t for t in d["tasks"] if t["task"] == "_probe")
    assert (row["calls"], row["silent"], row["stopped"], row["error"]) == (4, 1, 1, 0) and row["first95"] == 3.0
    bad = client.get("/api/console/calls?days=1&task=_probe&bad=true").json()["recent"]
    assert [r["result"] for r in bad] == ["silent"] and bad[0]["who"]
    assert bob.get("/api/console/calls").status_code == 403  # 一般使用者看不到
    with db.conn() as c:
        c.execute("DELETE FROM llm_calls WHERE task='_probe'")


def test_page_says_little_but_the_log_keeps_the_details(client, papers, model, monkeypatch):
    """畫面只有「回應逾時」；卡在哪、等多久、哪個模型都留在後台。"""
    monkeypatch.setattr(config, "ADMIN_USERS", {"alice"})
    monkeypatch.setattr(config, "LLM_HELPER_TIMEOUT", .1)
    model[0]("寫到一半", 5.0)
    pid = next(iter(papers.values()))["id"]
    r = client.post(f"/api/papers/{pid}/explain", json={"text": "accuracy", "page": 0})
    assert '"error": "回應逾時"' in r.text
    found = next(i for i in client.get("/api/console/issues").json() if i["message"].endswith("回應逾時") and i["task"] == "explain")
    for part in ("卡在：寫到一半（上限 0.15 秒）", "模型：strict-model", "推理強度：", "排隊：0.0 秒", "第一個回應：0.0 秒"):
        assert part in found["detail"], found["detail"]
    with db.conn() as c:
        c.execute("DELETE FROM events WHERE message LIKE '%回應逾時'")
