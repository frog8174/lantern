"""聊天怎麼讀論文（backend/reading.py、features.chat_stream，docs/chat-rag.md）：小節、總量、再找一次、引用檢查。"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from backend import config, db, features, llm, pdf_parse, reading, retrieval

PID = "reading-paper"
FILL = "Filler sentence about plants and leaves in the field. "


def chunk(i, page, text):
    return {"idx": i, "page": page, "text": text, "bbox": [[0, i / 100, 1, i / 100 + .01]], "emb": None}


CHUNKS = [chunk(0, 0, "A Lantern Paper Abstract " + FILL * 8), chunk(1, 0, "1 Introduction " + FILL * 8), chunk(2, 1, "2 Method " + FILL * 8),
          chunk(3, 1, "We train for 200 epochs with a batch size of 32. " + FILL * 6), chunk(4, 2, "The learning rate is 0.001. " + FILL * 6),
          chunk(5, 2, "3 Results Accuracy reaches 91.5% on 1,280 images. " + FILL * 6), chunk(6, 3, "References [1] Someone 2020 0.001 " + FILL)]
PAPER = {"id": PID, "meta": {"title": "Lantern", "abstract": "", "num_pages": 4, "pages": [" ".join(c["text"] for c in CHUNKS if c["page"] == p) + FILL * 200 for p in range(4)],
                             "outline": [{"level": 1, "title": t, "page": p} for t, p in (("1 Introduction", 0), ("2 Method", 1), ("3 Results", 2), ("Not in the text", 2))]}}


@pytest.fixture
def paper(monkeypatch):
    db.init()  # 這個檔單獨跑時還沒有資料表
    monkeypatch.setattr(features, "_ctx_tokens", lambda: 200_000)  # 測試設定刻意很小
    monkeypatch.setattr(db, "load_chunks", lambda pid: [dict(c) for c in CHUNKS])

    async def search(pid, query, k=6, ranked=False):
        return [CHUNKS[int(i)] for i in query.split()[0].split(",") if i.isdigit()]
    monkeypatch.setattr(retrieval, "search", search)

    async def plan(history, question, zh=False):
        return {"query": question, "scope": "global" if "貢獻" in question else "local"}
    monkeypatch.setattr(features, "plan_question", plan)

    async def missing(paper, question, absent):
        return absent
    monkeypatch.setattr(features, "_missing", missing)
    return PAPER


def test_sections_follow_outline_without_gaps(paper):
    s = reading.sections(paper, CHUNKS)
    assert [x["title"] for x in s] == ["開頭", "1 Introduction", "2 Method", "3 Results"]
    assert [c["idx"] for x in s for c in x["chunks"]] == [0, 1, 2, 3, 4, 5]  # 不漏、不重複，參考文獻不算
    assert reading.label(s[2]) == "2 Method（第 2–3 頁）"
    only_title = [chunk(0, 0, "1 Introduction"), *CHUNKS[2:]]  # 只有標題的小節併進下一節
    assert [x["title"] for x in reading.sections(paper, only_title)] == ["1 Introduction，2 Method", "3 Results"]
    long = {**PAPER, "meta": {**PAPER["meta"], "outline": []}}  # 沒有目錄：照長度切，還是不漏
    many = [chunk(i, i // 4, FILL * 14) for i in range(60)]
    parts = reading.sections(long, many)
    assert len(parts) > 3 and [c["idx"] for x in parts for c in x["chunks"]] == list(range(60))
    assert all(reading.tokens(reading.text_of(x)) <= reading.SECTION * 1.1 for x in parts)


def test_hit_brings_the_whole_section_within_budget(paper):
    [m] = asyncio.run(reading.look(paper, "3"))
    text = reading.text_of(m)
    assert "2 Method" in text and "200 epochs" in text and "[p.3]\nThe learning rate" in text  # 命中一段，讀到整節，換頁有標
    assert [x["title"] for x in asyncio.run(reading.look(paper, "5,3"))] == ["2 Method", "3 Results"]  # 照閱讀順序
    assert len(asyncio.run(reading.look(paper, "5,3", budget=10))) == 1       # 超過總量就只留最相關的
    assert asyncio.run(reading.look(paper, "3", sent=text)) == []             # 還在對話裡的不重送


def test_whole_paper_only_for_whole_paper_questions(paper):
    ctx = lambda q, h=(): asyncio.run(features.chat_messages(paper, list(h), q, None))[1]
    assert ctx("主要貢獻？") == features.FULL
    first = ctx("3 訓練幾輪？")
    assert first.startswith("相關小節") and "200 epochs" in first and "Accuracy" not in first
    turn = lambda q, c: [{"role": "user", "content": q, "ctx": c}, {"role": "assistant", "content": "答"}]
    msgs, _ = asyncio.run(features.chat_messages(paper, turn("a", first) + turn("b", "x") + turn("c", "y"), "5 準確率？", None))
    assert "200 epochs" not in msgs[3]["content"] and msgs[3]["content"] == "a"  # 第三題以前的只留問答


def _stream(monkeypatch, replies, asked):
    async def fake(msgs, **kw):
        asked.append(msgs)
        for x in replies[len(asked) - 1]:
            yield x
    monkeypatch.setattr(llm, "stream_chat", fake)


def test_looks_again_when_not_enough(paper, monkeypatch):
    asked, kept = [], []
    _stream(monkeypatch, [["@", "找：", "5 accuracy"], ["準確率是", " 91.5% [p.3]"]], asked)

    async def run():
        return [x async for x in features.chat_stream(paper, [], "3 準確率？", None, kept.append)]
    assert "".join(asyncio.run(run())) == "準確率是 91.5% [p.3]"              # 內部指令不會顯示給使用者
    assert "91.5%" in asked[1][-1]["content"] and "200 epochs" in asked[1][-1]["content"]
    assert reading.receipt(paper, [kept[-1]], "")["read"]["parts"] == ["2 Method（第 2–3 頁）", "3 Results（第 3 頁）"]


def test_follow_up_says_what_it_refers_to(paper, monkeypatch):
    async def plan(history, question, zh=False):
        return {"query": "3 accuracy of GrabCut", "scope": "local"}
    monkeypatch.setattr(features, "plan_question", plan)
    ask = lambda h: asyncio.run(features.chat_messages(paper, h, "它的準確度如何？", None))[0][-1]["content"]
    assert ask([{"role": "user", "content": "GrabCut 怎麼設定？", "ctx": ""}, {"role": "assistant", "content": "…"}]).endswith(
        "這題問的是：3 accuracy of GrabCut）\n\n問題：它的準確度如何？")
    assert "這題問的是" not in ask([])


def test_receipt_lists_everything_the_model_could_see(paper):
    """第二題答案用的常是第一題讀過、還留著的小節；只列新讀的會讓人以為沒讀到。"""
    q = lambda i, page=None, h=(): asyncio.run(features.chat_messages(paper, list(h), f"{i} ?", page))[1]
    a = q(5)
    b = q(1, 3, [{"role": "user", "content": "q", "ctx": a}, {"role": "assistant", "content": "a"}])
    assert reading.receipt(paper, [a, b], "")["read"]["parts"] == ["1 Introduction（第 1 頁）", "3 Results（第 3 頁）", "正在看的整頁（第 4 頁）"]
    assert reading.receipt(paper, [a, reading.WHOLE_MARK], "")["read"]["whole"]
    assert reading.receipt(paper, [None, ""], "")["read"]["parts"] == []  # 舊對話沒有記錄


def test_asks_again_in_the_middle_of_an_answer(paper, monkeypatch):
    """評測時一百題有一題：先答了一大段，最後才要求再找。指令不能給使用者看到，剩下的要接著答完。"""
    asked = []
    _stream(monkeypatch, [["訓練 200 個 epoch。\n\n", "準確率：", "@", "找 5 accuracy"], ["91.5% [p.3]"]], asked)
    out = asyncio.run(_collect(paper))
    assert "@" not in out and out.startswith("訓練 200 個 epoch。") and out.endswith("91.5% [p.3]")
    assert [m["role"] for m in asked[1][-3:]] == ["user", "assistant", "user"]       # 帶著已經寫的部分接下去
    assert "91.5%" in asked[1][-3]["content"] and "準確率：" in asked[1][-2]["content"]
    _stream(monkeypatch, [["寫信給 a", "@", "b.c"]], [])                             # 一般的 @ 照常顯示
    assert asyncio.run(_collect(paper)) == "寫信給 a@b.c"
    _stream(monkeypatch, [["沒做比較。\n", "@accuracy ", "5 numbers"], ["91.5%"]], asked := [])  # 漏寫「找」也不能露出來
    assert "@" not in asyncio.run(_collect(paper)) and len(asked) == 2
    for code in ("@article{a,\n year=2020}", "x\n@dataclass\nclass A: pass"):                  # BibTeX、程式碼不是指令
        _stream(monkeypatch, [[code[i:i + 3] for i in range(0, len(code), 3)]], [])
        assert asyncio.run(_collect(paper)) == code


def test_page_being_read_is_attached_once(paper):
    """正在看的那頁整頁附上，下一題不重複附。"""
    _, ctx = asyncio.run(features.chat_messages(paper, [], "3 這頁在說什麼？", 1))
    assert "=== 第 2 頁 ===" in ctx
    _, again = asyncio.run(features.chat_messages(
        paper, [{"role": "user", "content": "q", "ctx": ctx}, {"role": "assistant", "content": "a"}], "3 還有呢？", 1))
    assert "=== 第 2 頁 ===" not in again


def test_searches_once_before_saying_it_is_not_there(paper, monkeypatch):
    """評測時有一題：原文寫了沒做資料增強，模型沒再找就說「沒有提到」。"""
    asked = []
    _stream(monkeypatch, [["訓練 200 個 epoch。", "5 論文沒有", "提到準確率", "。所以無法回答。"], ["準確率 91.5% [p.3]。"]], asked)
    assert asyncio.run(_collect(paper)) == "訓練 200 個 epoch。\n\n準確率 91.5% [p.3]。"
    assert len(asked) == 2 and "91.5%" in asked[1][-3]["content"]           # 用那句話去找，找到的補給模型
    _stream(monkeypatch, [["5 沒有提到"], ["還是沒有提到準確率。"]], asked := [])   # 找過了還是沒有：照實說，不會一直找
    assert asyncio.run(_collect(paper)) == "還是沒有提到準確率。" and len(asked) == 2
    _stream(monkeypatch, [["x 沒有提到"], ["讀過的小節沒有提到。"]], asked := [])    # 沒有別的可以補：只再問一次
    assert asyncio.run(_collect(paper)) == "讀過的小節沒有提到。" and "已經找過了" in asked[1][-1]["content"]
    _stream(monkeypatch, [["結果：\n4. ", "論文沒有提到。"], ["準確率 91.5%。"]], asked := [])   # 編號和那句話一起扣住，不會留下空的「4.」
    assert asyncio.run(_collect(paper)) == "結果：\n準確率 91.5%。"
    _stream(monkeypatch, [["200 個，", "作者尚未提供模型"]], asked := [])           # 一般的「沒有」不受影響，最後半句也不會漏
    assert asyncio.run(_collect(paper)) == "200 個，作者尚未提供模型" and len(asked) == 1


def test_chat_answers_without_thinking_unless_told(paper, monkeypatch):
    seen = []

    async def fake(client, model, msgs, *, reasoning, **kw):
        seen.append(reasoning)
        yield "200 個 epoch。"
    monkeypatch.setattr(llm, "_stream", fake)
    monkeypatch.setattr(config, "LLM_MOCK", False)
    for level in ("auto", "high"):
        monkeypatch.setattr(llm, "current_cfg", lambda cfg=None, c={**llm.current_cfg(), "reasoning": level, "task_reasoning": {}}: c)
        asyncio.run(_collect(paper))
    assert seen == ["off", "high"]


def test_stops_looking(paper, monkeypatch):
    asked = []
    _stream(monkeypatch, [["@找 3 same thing"], ["@找 again"]], asked)     # 找到的都讀過了，模型還是要找

    async def run():
        return [x async for x in features.chat_stream(paper, [], "3 用了幾張 GPU？", None)]
    out = "".join(asyncio.run(run()))
    assert len(asked) == 2 and "@找" not in out and "沒有提到" in out


def test_blank_answer_is_retried_then_reported(paper, monkeypatch):
    run = lambda: asyncio.run(_collect(paper))
    asked = []
    _stream(monkeypatch, [["  "], ["200 個 epoch"]], asked)
    assert run() == "200 個 epoch"
    _stream(monkeypatch, [[], []], asked := [])
    with pytest.raises(RuntimeError, match="沒有給出回答"):
        run()


async def _collect(paper):
    return "".join([x async for x in features.chat_stream(paper, [], "3 訓練幾輪？", None)])


def test_check_flags_numbers_that_are_not_on_the_page(paper):
    say = "訓練 200 個 epoch [p.2]。準確率 91.5% [p.2]，共 1280 張 [p.3]。學習率 0.75 [p.3][p.4]。分成 3 類 [p.1]。"
    d = reading.check(paper, say)
    assert [(x["i"], x["page"], x["nums"], x["on"]) for x in d] == [(1, 2, ["91.5"], [3]), (3, 3, ["0.75"], []), (4, 4, ["0.75"], [])]


def test_check_reads_grouped_and_ranged_citations(paper):
    """一成的回答會寫 [p.1, p.3] 或 [p.2–3]；拆開的順序要和前端的連結一樣，待查才會標對位置。"""
    say = "共 1280 張 [p.1, p.2–3]。學習率 0.001 [p.2-3]。準確率 91.5% [p.1、2]。訓練 200 個 epoch [p. 3]。"
    assert [(x["i"], x["page"], x["nums"]) for x in reading.check(paper, say)] == [(3, 1, ["91.5"]), (4, 2, ["91.5"]), (5, 3, ["200"])]


EPOCHS = "We train for 200 epochs with a batch size of 32."


def test_locate_points_at_the_sentence_in_its_paragraph(paper):
    """沒設定排序模型：數字對得上就亮到那一句。"""
    assert asyncio.run(reading.locate(paper, 1, "訓練了 200 個 epoch")) == (CHUNKS[3]["bbox"], EPOCHS)
    assert asyncio.run(reading.locate(paper, 1, "沒有數字也沒有向量")) == ([], "")


def test_locate_prefers_the_reranker_and_survives_its_outage(paper, monkeypatch):
    """實測 117 個引用：用重新排序亮對 96%，只用向量 86%。段和句一起問，只連一次。"""
    asked = []

    async def rerank(query, docs):
        asked.append(len(docs))
        return [.9 if "batch size" in d else .1 for d in docs]

    async def down(query, docs):
        raise ConnectionError

    async def small(query, docs):
        if len(docs) > 2:
            raise httpx.HTTPStatusError("too many documents", request=None, response=None)
        return [.1, .9]
    monkeypatch.setattr(llm, "rerank", rerank)
    assert asyncio.run(reading.locate(paper, 1, "批次大小怎麼設")) == (CHUNKS[3]["bbox"], EPOCHS)
    assert len(asked) == 1
    monkeypatch.setattr(llm, "rerank", small)  # 一次收不了這麼多段的服務：只問段落，亮整段
    assert asyncio.run(reading.locate(paper, 1, "批次大小怎麼設")) == (CHUNKS[3]["bbox"], "")
    monkeypatch.setattr(llm, "rerank", down)
    assert asyncio.run(reading.locate(paper, 1, "訓練了 200 個 epoch")) == (CHUNKS[3]["bbox"], EPOCHS)


def test_locate_lights_only_the_paragraph_when_no_sentence_stands_out(paper, monkeypatch):
    """答案綜合好幾句時，每句的分數都很低：不要硬挑一句。"""
    async def rerank(query, docs):
        return [.9 if d == CHUNKS[3]["text"] else .1 for d in docs]
    monkeypatch.setattr(llm, "rerank", rerank)
    assert asyncio.run(reading.locate(paper, 1, "整體的訓練設定")) == (CHUNKS[3]["bbox"], "")


def test_a_heading_is_never_the_evidence():
    """實測挑錯的一半是挑到標題。表格一列算一句，斷在半句的換欄接回來。"""
    text = "Methodology\nWe train on leaves and\nstems of 12 plants. It works, e.g. on wheat.\nBase SAM | 74.3 | 15.1\n[7]\n結果很好，可以用。"
    assert reading._lines(text) == ["We train on leaves and stems of 12 plants.", "It works, e.g. on wheat.", "Base SAM | 74.3 | 15.1", "結果很好，可以用。"]


def test_chat_endpoint_says_what_it_read(papers, client):
    from tests.conftest import sse
    pid = papers["numeric"]["id"]
    client.delete(f"/api/papers/{pid}/chat")
    text, _, err = sse(client, "POST", f"/api/papers/{pid}/chat", {"question": "What is the lantern encoder?", "page": 0})
    assert err is None and text
    user, bot = client.get(f"/api/papers/{pid}/chat").json()
    assert "ctx" not in user and "read" not in user
    assert bot["content"] == text and bot["read"]["pages"] == papers["numeric"]["num_pages"] and isinstance(bot["doubt"], list)
    assert client.post(f"/api/papers/{pid}/locate", json={"page": 0, "text": "lantern encoder"}).status_code == 200
    client.delete(f"/api/papers/{pid}/chat")


def test_locate_endpoint_puts_the_sentence_on_the_page(papers, client, monkeypatch):
    """句子的位置要落在亮起來的那一段裡；頁面上找不到那句（掃描檔）就只亮整段。"""
    pid, word = papers["numeric"]["id"], "它怎麼做"
    line = next(t for c in db.load_chunks(pid) if c["page"] == 0 for t in reading._lines(c["text"]) if len(t) > 40)

    async def rerank(query, docs):
        return [.9 if line in d else .1 for d in docs]
    monkeypatch.setattr(llm, "rerank", rerank)
    out = client.post(f"/api/papers/{pid}/locate", json={"page": 0, "text": word}).json()
    assert out["line"] and all(any(b[0] - .01 <= r[0] and r[2] <= b[2] + .01 and b[1] - .01 <= r[1] and r[3] <= b[3] + .01 for b in out["rects"]) for r in out["line"])
    monkeypatch.setattr(pdf_parse, "find_text_rects", lambda *a: [])
    out = client.post(f"/api/papers/{pid}/locate", json={"page": 0, "text": word}).json()
    assert out["rects"] and out["line"] == []


def test_small_context_models_stay_within_their_window(paper, monkeypatch):
    monkeypatch.setattr(features, "_ctx_tokens", lambda: 600)
    _, ctx = asyncio.run(features.chat_messages(paper, [], "3 訓練幾輪？", None))
    assert "200 epochs" in ctx and reading.tokens(ctx) < 600 * .6


def test_long_paper_is_read_from_start_to_end(paper, monkeypatch):
    """以前太長的論文只讀前 3 頁和最後 3 頁，中間整段沒讀，也不說。"""
    monkeypatch.setattr(reading, "WHOLE", 100)
    monkeypatch.setattr(features, "PART", 300)
    db.cache_set(PID, "digest", "")
    seen = []

    async def complete(msgs, **kw):
        seen.append(msgs[-1]["content"])
        return "重點 [p.1]"
    monkeypatch.setattr(llm, "complete", complete)
    body = asyncio.run(features.summary_messages(paper))[-1]["content"]
    assert len(seen) > 1 and all(any(c["text"] in s for s in seen) for c in CHUNKS[:6])  # 每一段都讀過
    assert body.count("重點 [p.1]") == len(seen)
    n = len(seen)
    _, ctx = asyncio.run(features.chat_messages(paper, [], "5 主要貢獻？", None))
    assert "各部分的重點" in ctx and "91.5%" in ctx and len(seen) == n  # 做過就不重做，另外附相關小節

    db.cache_set(PID, "digest", "")
    monkeypatch.setattr(llm, "complete", lambda *a, **k: asyncio.sleep(0, " "))
    with pytest.raises(RuntimeError):
        asyncio.run(features.summary_messages(paper))
    assert not db.cache_get(PID, "digest")  # 缺一塊的不能存


@pytest.mark.parametrize("answer", [
    "A precisão é 73,9 e a do outro é 84,4 [p.1].",  # 葡萄牙文、德文的小數
    "Es erreicht $73{,}9$ statt $84{,}4$ [p.1].",  # LaTeX 裡的小數逗號
    "Im Mittel 34.900 Pixel, also 28,4 % [p.1].", "En moyenne 34 900 pixels [p.1].",  # 德文、法文的千分位
    "الدقة ٧٣٫٩ مقابل ٨٤٫٤ [p.1].", "精度は73.9で、34,900画素 [p.1]。", "सटीकता ७३.९ है। [p.1]",
])
def test_numbers_in_other_languages_are_not_doubted(answer):
    paper = {"meta": {"pages": ["AP50 was 73.9 against 84.4, a mean of 34,900 pixels (28.4 %)."]}}
    assert reading.check(paper, answer) == []


def test_wrong_numbers_are_still_doubted_in_other_languages():
    paper = {"meta": {"pages": ["AP50 was 73.9.", "It has 34,900 pixels."]}}
    assert [d["nums"] for d in reading.check(paper, "A precisão é 73,8 [p.1]. 精度は99.9です [p.1]。")] == [["73.8"], ["99.9"]]
    assert reading.check(paper, "Es sind 34.900 Pixel [p.1].") == [{"i": 0, "page": 1, "nums": ["34.900"], "on": [2]}]


def test_korean_is_not_counted_as_chinese():
    assert not reading.is_zh({"meta": {"pages": ["한국어로 쓴 논문입니다. 잎의 수를 셉니다."]}})
    assert reading.is_zh({"meta": {"pages": ["這是一篇中文論文，計算葉片的數量。"]}})
