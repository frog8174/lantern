"""回答裡混進來的中文詞會換掉（backend/stray.py）。"""
from __future__ import annotations

import asyncio

import pytest

from backend import features, lang, llm, main, prompts, stray  # noqa: F401  （main 會建資料表）

KO, JA = lang.LANGS["ko"], lang.LANGS["ja"]


def run(pieces, name, monkeypatch, answers, source=""):
    """把 pieces 當成模型一段一段吐出來的字；answers：中文詞 → 模型說要換成什麼。回傳（使用者看到的, 問了哪些）。"""
    asked = []

    async def complete(messages, **kw):
        assert kw["seat"] is False and kw["task"] == "query"
        text = messages[-1]["content"]
        word = text[text.index("【") + 1:text.index("】")]
        asked.append((word, text))
        if isinstance(answers.get(word), Exception):
            raise answers[word]
        return answers.get(word, "")

    async def stream():
        for p in pieces:
            yield p
    monkeypatch.setattr(llm, "complete", complete)
    monkeypatch.setattr(llm, "current_cfg", lambda cfg=None, real=llm.current_cfg: {**real(cfg), "target_lang": name})

    async def go():
        return [x async for x in stray.clean(stream(), name, source)]
    return asyncio.run(go()), asked


def test_word_is_replaced_in_place(monkeypatch):
    out, asked = run(["수동 주석과 ", "很", "近", "하게 일치", "한다. 다음 문장."], KO, monkeypatch, {"很近": "비슷"})
    assert "".join(out) == "수동 주석과 비슷하게 일치한다. 다음 문장."
    assert asked == [("很近", "수동 주석과 【很近】하게 일치한다.")]  # 詞被切成兩段也只問一次；後面看到句尾就夠了
    assert out[0] == "수동 주석과 "  # 前面的字先送出去，不必等


@pytest.mark.parametrize("answer", ["", "비교\n설명", '비"교', "很近", "아" * 200, RuntimeError("down")])
def test_a_bad_answer_keeps_the_original(monkeypatch, answer):
    out, _ = run(["주석과 很近하게 일치한다."], KO, monkeypatch, {"很近": answer})
    assert "".join(out) == "주석과 很近하게 일치한다."


def test_words_from_the_paper_stay(monkeypatch):
    messages = [{"role": "system", "content": "這是論文的說明"}, {"role": "user", "content": features._fence({"id": "p"}, "葉片計數 is leaf counting") + " 論文"}]
    assert stray.source(messages).strip() == "葉片計數 is leaf counting"
    paper = {"id": "p", "meta": {"title": "Leaves", "abstract": "", "pages": ["One.", "Two."], "num_pages": 2, "references": {}}}
    speak = lambda cfg=None, real=llm.current_cfg: {**real(cfg), "target_lang": KO}  # noqa: E731
    monkeypatch.setattr(llm, "current_cfg", speak)
    for m in (features.cite_reason_messages(paper, "1", "Smith 2020"), features.explain_messages(paper, "One.", 0)):
        assert "Leaves" in stray.source(prompts.finish(m)) and not stray._HAN.search(stray.source(prompts.finish(m)))  # 「摘要：」是我們加的，不是論文裡的
    out, asked = run(["Leaf counting (葉片計數) uses 論文 here."], "English", monkeypatch, {"論文": "the paper"}, stray.source(messages))
    assert "".join(out) == "Leaf counting (葉片計數) uses the paper here." and [a[0] for a in asked] == ["論文"]


def test_japanese_keeps_its_own_kanji(monkeypatch):
    out, asked = run(["本論文は精度を、作为一种手法で示す。"], JA, monkeypatch, {"作为一种手法": "一つの手法"})
    assert "".join(out) == "本論文は精度を、一つの手法で示す。" and len(asked) == 1


def test_asks_again_without_context_when_the_word_comes_back(monkeypatch):
    replies = iter(["消融", "절제"])

    async def complete(messages, **kw):
        return next(replies)
    out, _ = run([""], KO, monkeypatch, {})
    monkeypatch.setattr(llm, "complete", complete)
    assert asyncio.run(stray._swap("단계별 ", "消融", " (표 2)", False)) == "절제"


def test_chinese_words_made_of_japanese_letters_are_noticed(monkeypatch):
    out, asked = run(["消融研究の結果では、分割の精度が上がる。"], JA, monkeypatch, {"消融研究": "アブレーション研究"})
    assert "".join(out) == "アブレーション研究の結果では、分割の精度が上がる。" and len(asked) == 1


def test_uses_the_english_term_when_the_word_keeps_coming_back(monkeypatch):
    """韓文的「消融」實測問兩次都照抄回來：論文裡夾英文術語，比留著中文好。"""
    async def complete(messages, **kw):
        return "ablation" if "into English" in messages[0]["content"] else "消融"
    monkeypatch.setattr(llm, "complete", complete)
    assert asyncio.run(stray._swap("보여 주는", "消融", " 연구", False)) == "ablation"


@pytest.mark.parametrize("answer", ["", "对比", "對比說明"])
def test_japanese_falls_back_to_its_own_letter_forms(monkeypatch, answer):
    out, _ = run(["先行研究との对比を示す。"], JA, monkeypatch, {"对比": answer})
    assert "".join(out) == "先行研究との対比を示す。"


def test_it_gives_up_when_everything_is_chinese(monkeypatch):
    text = "這是一句。" * 40
    out, asked = run([text], "English", monkeypatch, {"這是一句": "A sentence"})
    assert len(asked) == stray.LIMIT and "".join(out) == "A sentence。" * stray.LIMIT + "這是一句。" * (40 - stray.LIMIT)


def test_only_languages_without_chinese():
    assert stray.watches(KO) and stray.watches("English") and stray.watches(JA)
    assert not stray.watches(lang.ZH_TW) and not stray.watches("简体中文") and not stray.watches("粵語")


@pytest.mark.parametrize("name, before, after, new, want", [
    ("Español", "El fragmento del", " propuesto.", "artículo", "El fragmento del artículo propuesto."),
    ("Deutsch", "Die", "zeigt das.", "Studie", "Die Studie zeigt das."),
    (KO, "제시된", "에는 없다.", "논문", "제시된 논문에는 없다."),  # 韓文的助詞接在後面，不空
    ("ไทย", "ใน", "นี้.", "บทความ", "ในบทความนี้."),
])
def test_spaces_around_the_replacement(monkeypatch, name, before, after, new, want):
    out, _ = run([before + "论文" + after], name, monkeypatch, {"论文": new})
    assert "".join(out) == want


def test_reminder_goes_last_and_only_where_a_language_is_asked_for(monkeypatch):
    monkeypatch.setattr(llm, "current_cfg", lambda cfg=None, real=llm.current_cfg: {**real(cfg), "target_lang": KO})
    ask = lambda code, body="Q": prompts.finish([{"role": "system", "content": prompts.system(code)}, {"role": "user", "content": body}])[-1]["content"]  # noqa: E731
    assert ask("chat") == f"Q\n\n{lang.WRITE['ko']}" and prompts.for_reader([{"role": "system", "content": prompts.system("chat")}]) and ask("vision", [{"type": "text", "text": "Q"}])[-1]["text"].strip() == lang.WRITE["ko"]
    assert ask("align") == ask("plan") == ask("bib") == "Q"  # 逐字照抄、給程式看的，不提醒
    monkeypatch.setattr(llm, "current_cfg", lambda cfg=None, real=llm.current_cfg: {**real(cfg), "target_lang": "简体中文"})  # 簡體還是用中文寫的提示詞
    assert "中文在前" not in prompts.system("wiki_plan") and "- 一句話總結" in prompts.system("summary") and ask("chat").endswith(lang.WRITE["zh-CN"])
    monkeypatch.undo()
    assert "## 一句話總結\n" in prompts.system("summary") and ask("chat") == "Q" and "中文在前" in prompts.system("wiki_plan")  # 繁體中文的提示詞和以前一樣
