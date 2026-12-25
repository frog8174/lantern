"""簡轉繁：簡體要換乾淨，正確的繁體一個字都不能動（docs/prompts.md）。"""
from __future__ import annotations

import asyncio
import random
import re

import pytest

from backend import config, db, llm, prompts, zh
from tests.conftest import sse  # noqa: F401  （確保測試環境變數先載入）

SIMPLE = "这个方法不需要任何训练数据，后续会加入干燥处理的叶片图像，在平台里复制实验。头发与发展随着时间变化。"
TRAD = "這個方法不需要任何訓練數據，後續會加入乾燥處理的葉片圖像，在平台裡複製實驗。頭髮與發展隨著時間變化。"


def test_simplified_becomes_traditional():
    assert zh.convert(SIMPLE) == TRAD
    assert zh.convert("這篇综述的定位，影響复杂性狀的環境") == "這篇綜述的定位，影響複雜性狀的環境"  # 混進來的一兩個字


@pytest.mark.parametrize("text", [
    "皇后區的平台上，若干公里內只有一台相機；游標移到分布圖上面，注意復原與複雜度，了解范先生的看法。",
    "台灣的研究借用這個注意力機制，占了一半；朱老師布置的作業吃力不討好。",
    "`code` $x^2$ [[paper:abc#p3]] <<4>> English only",
])
def test_correct_traditional_is_never_touched(text):
    assert zh.convert(text) == text


def test_the_docs_survive():
    """拿整份中文文件當樣本：除了刻意寫的簡體和錯字的例子，其他都不能變。"""
    text = "\n".join(f.read_text(encoding="utf-8") for f in sorted((config.ROOT / "docs").glob("*.md")))
    lines = [ln for ln in text.splitlines() if not any(c in zh._SURE for c in ln) and not zh._WRONG.search(ln)]
    assert len(lines) > 1000
    assert [ln for ln in lines if zh.convert(ln) != ln] == []


def test_streaming_gives_the_same_text():
    rnd, text = random.Random(3), (SIMPLE + "，见 Table 2 的结果\n" + TRAD) * 6
    s, out, i = zh.Stream(), [], 0
    while i < len(text):
        n = rnd.randint(1, 5)
        out.append(s.feed(text[i:i + n]))
        i += n
        assert len(s._buf) <= zh._HOLD + 5
    assert "".join(out) + s.end() == zh.convert(text)


def test_a_search_request_keeps_the_papers_own_characters():
    assert zh.convert("@找 兰花花朵器官分割\n这是回答") == "@找 兰花花朵器官分割\n這是回答"


def test_only_prose_tasks_are_converted(monkeypatch):
    db.init()  # 這個檔單獨跑時還沒有資料表

    async def fake(*a, **k):
        for piece in re.findall(".{1,3}", SIMPLE):
            yield piece
    monkeypatch.setattr(llm, "_stream", fake)

    def ask(code):
        return asyncio.run(llm.complete([{"role": "system", "content": prompts.system(code)}, {"role": "user", "content": "x"}], task="chat"))
    changed = {code for code in prompts.TASKS if ask(code) == TRAD}
    assert changed == {c for c, (rules, _) in prompts.TASKS.items() if "lang" in rules.split()}
    assert not changed & {"highlight", "outline", "bib", "ocr", "align", "plan", "keywords", "search"}  # 要照原文的
    monkeypatch.setattr(llm, "current_cfg", lambda cfg=None, real=llm.current_cfg: {**real(cfg), "target_lang": "简体中文"})
    assert ask("chat") == SIMPLE  # 目標語言是簡體就不換


def test_words_the_model_keeps_getting_wrong():
    """qwen4 寫「馬鈴薯」時常多一個「鈴」、少一個「薯」：182 萬字的譯文裡有 34 處，都是這個詞，有一句每次都錯。"""
    out = zh.Stream()
    assert "".join([*(out.feed(p) for p in ("此", "新型", "馬", "鈴", "鈴", "薯", "資料", "集", "，在葉片", "馬", "鈴", "鈴", "資料集上")), out.end()]) == "此新型馬鈴薯資料集，在葉片馬鈴薯資料集上"
    assert zh.convert("馬鈴薯、風鈴鈴聲") == "馬鈴薯、風鈴鈴聲"
    assert zh.convert("捲積神經網路把影像捲起來") == "卷積神經網路把影像捲起來"  # 454 處有 246 處寫成「捲積」
