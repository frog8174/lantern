"""回答和翻譯的語言（docs/languages.md）：怎麼決定、各語言分開存。"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from backend import config, db, features, lang, llm, main, settings
from tests.conftest import sse

JA, KO = lang.LANGS["ja"], lang.LANGS["ko"]


@pytest.mark.parametrize("header, want", [
    ("zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7", lang.ZH_TW),
    ("en-US,en;q=0.9,zh-TW;q=0.8,zh;q=0.7", lang.ZH_TW),  # 英文版 Windows：論文就是英文，翻成英文沒有用
    ("en-US,en;q=0.9", "English"),
    ("ja", JA), ("zh-CN,zh;q=0.9", "简体中文"), ("zh-Hant-HK", lang.ZH_TW), ("zh", "简体中文"),
    ("en;q=0.5,de-AT;q=0.9,fr;q=0.8", "Deutsch"),  # 看 q，不看先後
    ("sv-SE,sv;q=0.9,en;q=0.8", "English"),  # 沒有瑞典文：退到下一個
    ("", ""), ("*", ""), ("tlh", ""), ("de;q=abc", ""),
])
def test_browser_language(header, want):
    assert lang.from_header(header) == want


def test_every_language_has_its_own_sentence():
    assert lang.NOT_FOUND.keys() == lang.LANGS.keys() and len(set(lang.NOT_FOUND.values())) == len(lang.LANGS) == 23
    assert lang.WIKI.keys() == lang.LANGS.keys() and lang.WRITE.keys() | {"zh-TW"} == lang.LANGS.keys()
    assert [lang.code(n) for n in ("繁體中文", "台灣中文", "日本語", "Klingon")] == ["zh-TW", "zh-TW", "ja", ""]
    assert [lang.wiki(n)[0] for n in ("Deutsch", "Klingon", "粵語")] == ["Startseite", "Home", "首頁"]


@pytest.fixture
def clean():
    old_sys, old_user = db.get_system_config(), db.get_settings("alice")
    yield
    db.set_system_config(old_sys)
    db.set_settings("alice", old_user)


def test_who_decides(client, clean, monkeypatch):
    """自己選的 > 後台設的 > .env > 瀏覽器 > 繁體中文。"""
    def now(**headers):
        return client.get("/api/me/llm", headers=headers).json()
    db.set_system_config({k: v for k, v in db.get_system_config().items() if k != "target_lang"})
    db.set_settings("alice", {})
    assert now()["target_lang"] == lang.ZH_TW and not now()["lang_picked"]
    ko = {"Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8"}
    assert now(**ko)["target_lang"] == KO
    assert client.get("/api/console/config", headers=ko).status_code in (200, 403)
    monkeypatch.setattr(config, "TARGET_LANG", "Français")
    assert now(**ko)["target_lang"] == "Français"
    db.set_system_config({**db.get_system_config(), "target_lang": "Deutsch"})
    assert now(**ko)["target_lang"] == "Deutsch"
    assert client.put("/api/me/llm", json={"target_lang": JA}, headers=ko).json()["lang_picked"]
    assert now(**ko)["target_lang"] == JA
    client.put("/api/me/llm", json={"target_lang": ""})  # 改回「自動」
    assert now(**ko)["target_lang"] == "Deutsch"
    assert client.put("/api/me/llm", json={"target_lang": "x" * 61}).status_code == 422
    assert settings.resolve(None)["target_lang"] == "Deutsch"


def test_each_language_keeps_its_own_pages(papers, client, clean):
    """換語言不會看到舊語言的翻譯；換回來也不用重翻。"""
    pid = papers["numeric"]["id"]

    def pick(name):
        assert client.put("/api/me/llm", json={"target_lang": name}).status_code == 200

    def done():
        return next(p for p in client.get("/api/papers").json() if p["id"] == pid)["tr_done"]

    def kinds():
        with db.conn() as c:
            return {r[0] for r in c.execute("SELECT kind FROM cache WHERE paper_id=? AND key='0'", (pid,))}
    pick(lang.ZH_TW)
    sse(client, "POST", f"/api/papers/{pid}/translate-blocks", {"page": 0})
    zh = done()
    assert zh and "block_translation" in kinds()
    pick(JA)
    assert done() == 0 and f"block_translation@{JA}" not in kinds()
    _, _, err = sse(client, "POST", f"/api/papers/{pid}/translate-blocks", {"page": 0})
    assert err is None and done() == 1 and f"block_translation@{JA}" in kinds()
    sse(client, "GET", f"/api/papers/{pid}/summary?refresh=true")
    assert db.cache_get(pid, f"summary@{JA}") and client.get(f"/api/papers/{pid}").json()["summary"]
    assert db.paper_stats(pid)["cache"]["translated_pages"] == zh  # 同一頁翻成兩種語言只算一頁
    old = db.cache_get(pid, "summary")  # 其他測試可能寫過；假模型每次都回一樣的字，要放不同的才看得出拿到哪一份
    db.cache_set(pid, "summary", "中文的摘要")
    pick(lang.ZH_TW)
    assert done() == zh and client.get(f"/api/papers/{pid}").json()["summary"] == "中文的摘要" != db.cache_get(pid, f"summary@{JA}")
    db.cache_set(pid, "summary", old or "")


def test_reparsed_drops_every_language(papers, client):
    pid = papers["numeric"]["id"]
    for k in ("cite_reason", f"cite_reason@{JA}", f"digest@{KO}", f"summary@{KO}"):
        db.cache_set(pid, k, "old", "z")
    db.reparsed(pid, db.get_paper(pid)["meta"])
    assert [bool(db.cache_get(pid, k, "z")) for k in ("cite_reason", f"cite_reason@{JA}", f"digest@{KO}", f"summary@{KO}")] == [False, False, False, True]


@pytest.mark.parametrize("first, again", [
    ("<<0>> A\n\n<<1>> B and C\n\n<<3>> D", ["1", "2"]),  # 把 2 併進 1：兩段都重翻
    ("<<0>> A\n\n<<1>> B", ["1", "2", "3"]),  # 提早停
    ("<<0>> A\n\n<<1>> B\n\n<<2>>\n\n<<3>> D", ["1", "2"]),  # 有標記沒內容
    ("## 自己加的標題\n\nA B C D", ["0", "1", "2", "3"]),  # 整批不寫標記
    ("<<0>> A\n\n<<1>> B\n\n<<2>> C\n\n<<3>> D\n\n<<99>> X", []),
])
def test_skipped_paragraphs_are_translated_again(monkeypatch, first, again):
    """真的 qwen4 在日文、阿拉伯文、俄文、印地文都漏過：漏的那段會一直是英文，還被當成翻完了存起來。"""
    asked = []

    async def stream(messages, **kw):
        ids = re.findall(r"<<(\d+)[^>]*>>", messages[-1]["content"])
        if len(ids) > 1:
            yield first
            return
        asked.append(ids[0])
        k = int(ids[0])
        yield {0: "## 標題\n\nA", 1: "<<1>> B", 2: ">>2 C", 3: "D"}[k]  # 單獨重翻時也可能不寫標記，或寫壞
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", stream)

    async def go():
        out = {}
        async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": f"some words {k}"} for k in range(4)]):
            out[x["i"]] = x["tr"]
        return out
    assert asyncio.run(go()) == {0: "A", 1: "B", 2: "C", 3: "D"} and asked == again


def _model(monkeypatch, answer):
    """假的模型：answer(這次要翻的 {標記: 原文}) 回傳整段回答。回傳一個清單，記下每次問了哪些原文。"""
    asked = []

    async def stream(messages, **kw):
        want = {k: t.strip() for k, t in re.findall(r"<<([^>]+)>>([^<]*)", messages[-1]["content"])}
        asked.append(sorted(want.values()))
        yield answer(want)
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", stream)
    return asked


def test_a_stuck_translation_is_asked_again(monkeypatch):
    """真的 qwen4 把「16 Plant Phenomics」翻成「植物體型體型體型體型體型…」。單獨再翻還是卡住，就留原文。"""
    asked = _model(monkeypatch, lambda want: "<<0>> 植物體型體型體型體型體型\n\n<<1>> 影像影像影像影像\n\n<<2>> 第三段" if len(want) > 1
                   else {"0": "<<0>> 植物表型體學", "1": "影像影像影像影像影像"}[min(want)[0]])

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": f"some words {k}"} for k in range(3)])}
    assert asyncio.run(go()) == {0: "植物表型體學", 2: "第三段"} and len(asked) == 5  # 第 1 段問了三次，都卡住就留原文
    assert not features._stuck("目錄 ........ 3", "Contents ........ 3")  # 原文本來就這樣
    assert features._stuck("總共 106 株馬鈴鈴鈴植株", "A total of 106 potato plants") and not features._stuck("人人都種，www 上有 1000 株", "Everyone")


def test_a_loop_is_cut_short_and_asked_again_hotter(monkeypatch):
    """真的 qwen4 翻「馬鈴薯」會一直寫「鈴鈴鈴…」到字數上限，同樣的溫度再問，12 次卡 10 次；調高就只卡 2 次。這裡的假模型卡住就不會自己停。"""
    asked = []

    async def stream(messages, temperature=None, **kw):
        want = re.findall(r"<<(\d+)>>", messages[-1]["content"])
        asked.append((want, temperature))
        for k in want:
            yield f"<<{k}>> 馬鈴" if k == "1" else f"<<{k}>> 第{k}段\n\n"
            while k == "1" and len(asked) < 4:
                yield "鈴"
                await asyncio.sleep(0)
            yield "薯" if k == "1" else ""
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", stream)

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": f"Potato plants {k}"} for k in "abcd"])}
    assert asyncio.run(asyncio.wait_for(go(), 20)) == {0: "第0段", 1: "馬鈴薯", 2: "第2段", 3: "第3段"}
    assert asked == [(["0", "1", "2", "3"], None), (["2", "3"], None), (["1"], .8), (["1"], .8)]  # 後面兩段還沒輪到，一起問；卡住的調高溫度，到不卡為止


def test_pages_translated_before_only_get_their_table_done(tmp_path, monkeypatch):
    """0.6.1 以前翻過的頁：段落沿用，只翻拆出來的格子。模型連不上時段落照樣看得到，下次打開再試。"""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 80), "We compare two models on the same set of images from the greenhouse.", fontsize=9)
    for i, r in enumerate([("Model", "Accuracy"), ("Baseline", "61.2"), ("Lantern", "73.4")]):
        for j, c in enumerate(r):
            page.insert_text((60 + 200 * j, 120 + 11 * i), c, fontsize=9)
    doc.save(tmp_path / "t.pdf")
    monkeypatch.setattr(main, "_pdf_path", lambda pid: str(tmp_path / "t.pdf"))
    para = "We compare two models on the same set of images from the greenhouse."
    old = [{"bbox": [0, 0, 1, 1], "text": para, "size": 9, "tr": "舊的段落"},
           {"bbox": [0, 0, 1, 1], "text": "Model | Accuracy\nBaseline | 61.2\nLantern | 73.4", "size": 9, "tr": "模型 | 準確率 基準 | 61.2 Lantern | 73.4"}]
    db.cache_set("tbl", "block_translation", old, "0")

    def open_page():
        async def go():
            return [json.loads(x) async for x in main._block_translation({"id": "tbl", "meta": {"title": "t"}}, 0)]
        return asyncio.run(go())

    def down(want):
        raise RuntimeError("model is off")
    _model(monkeypatch, down)
    first, *rest = open_page()
    assert rest == [] and {b["text"]: b.get("tr") for b in first["blocks"]} == {para: "舊的段落", "Model": None, "Accuracy": None, "Baseline": None, "Lantern": None}
    assert db.cache_get("tbl", "block_translation", "0") == old  # 沒翻成，舊的留著

    asked = _model(monkeypatch, lambda want: "\n\n".join(f"<<{k}>> 譯{t}" for k, t in want.items()))
    first, *rest = open_page()
    assert asked == [["Accuracy", "Baseline", "Lantern", "Model"]] and len(rest) == 4
    done = {b["text"]: b["tr"] for b in db.cache_get("tbl", "block_translation", "0")}
    assert done == {para: "舊的段落", "Model": "譯Model", "Accuracy": "譯Accuracy", "Baseline": "譯Baseline", "Lantern": "譯Lantern"}
    assert len(open_page()) == 1 and len(asked) == 1  # 再打開就不用問了


def test_labels_cannot_slip_by_one(monkeypatch):
    """真的 qwen4 翻一張 68 格的表：把兩格併成一格，後面 34 格全部錯一位，編號卻都對。標籤改用自己的字當標記。"""
    labels = ["Counting plant/plant", "organs in still images", "Object detection", "Image classi\ufb01cation", "Object detection"]
    alone = {"Counting plant/plant": "<<Counting plant/plant>> 植物計數", "organs in still images": "靜態影像裡的器官"}
    asked = _model(monkeypatch, lambda want: alone[min(want)] if len(want) == 1 else
                   "<<Counting plant/plant organs in still images>> 靜態影像中的植物計數\n\n<<object detection>> 物件偵測\n\n<<Image classification>> 影像分類")

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": t, "cell": 1} for t in labels])}
    assert asyncio.run(go()) == {0: "植物計數", 1: "靜態影像裡的器官", 2: "物件偵測", 3: "影像分類", 4: "物件偵測"}
    assert len(asked[0]) == 4 and sorted(asked[1:]) == [["Counting plant/plant"], ["organs in still images"]]  # 一樣的只問一次；併掉的各自重翻


def test_a_paragraph_that_slipped_is_asked_again(monkeypatch):
    """參考文獻被切成一截一截時，模型會併掉一截，再照順序往下編號：內容全部往前移一段。編號看不出來，年份看得出來。"""
    texts = ["Kirillov et al. present a model, 2023.", "annotations using domain adaptation, 2021.", "science and plant breeding, 2020.", "leaves in dense foliage, 2022.", "No year is given in this one."]

    def slips(want):
        if len(want) == 1:
            return f"譯：{min(want.values())}"
        return "\n\n".join(f"<<{n}>> 譯：{t}" for n, t in enumerate([texts[0], *texts[2:4]]))
    asked = _model(monkeypatch, slips)

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": t} for t in texts])}
    assert asyncio.run(go()) == {i: f"譯：{t}" for i, t in enumerate(texts)} and len(asked) == 6  # 第 0 段本來就對，但第 1 段可能併在它裡面


@pytest.mark.parametrize("tr, text, slipped", [
    ("準確率從 87.3 升到 89.4", "accuracy rose from 87.3 to 89.4", False),
    ("Genauigkeit von 87,3 auf 89,4", "accuracy rose from 87.3 to 89.4", False),  # 德文的小數
    ("ارتفعت الدقة من ٨٧٫٣ إلى ٨٩٫٤", "accuracy rose from 87.3 to 89.4", False),
    ("葉片分割，2017。", "Leafmask, in: ICCV, 2021. Mask r-cnn", True),
    ("以隱蔽場景來看，仍有困難", "Proceedings of ICCV, 2021. K. He", True),  # 原文有年份，譯文沒有
    ("我們提出十二個指標", "We propose twelve measures", False), ("共 12 株", "twelve plants", False),
    ("Coburn (2023). [2] Giannakis, Icarus (2023) 115797. [3] Leafmask, 2021.", "Coburn (2023). [2] I. Giannakis, A flexible crater", True),  # 把後面幾條也翻進來
    ("影像大小為 1824 × 768", "images of 1824 × 1216 pixels", True),  # 抄錯數字
    ("مشكلات تحليل الصور [1، 5، 11، 24]", "image analysis problems [1,5,11,24]", False),  # 文獻編號，不是 151124
])
def test_a_translation_has_its_own_numbers(tr, text, slipped):
    assert features._from_next_door(tr, text) is slipped


def test_labels_come_with_their_caption(monkeypatch):
    """只看到「Instance」時，真的 qwen4 有三分之一翻成「執行緒」。圖說一起給，就知道是哪個領域的字。段落不用給。"""
    sent = []

    async def stream(messages, **kw):
        sent.append(messages[-1]["content"])
        yield "\n\n".join(f"<<{m}>> 譯" for m in re.findall(r"<<([^<>]+)>>", messages[-1]["content"]))
    monkeypatch.setattr(config, "LLM_MOCK", False)
    monkeypatch.setattr(llm, "stream_chat", stream)
    blocks = [{"text": "FIGURE 2: Diagrams of instance segmentation."}, {"text": "We compare several models here."}, {"text": "Instance", "cell": 1}]

    async def go():
        return [x async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, blocks)]
    assert len(asyncio.run(go())) == 3
    [labels] = [m for m in sent if "<<Instance>>" in m]
    [body] = [m for m in sent if "<<1>>" in m]
    assert "Diagrams of instance segmentation" in labels and body.count("Diagrams of instance segmentation") == 1


def test_labels_whose_marks_were_translated(monkeypatch):
    """真的 qwen4 偶爾把標記也翻掉（<<植株 (0.98)>>），整批都對不回來：再整批問一次。44 個標籤一個一個問要 28 秒。單獨問的時候，標記裡就是譯文。"""
    words = {"Input image": "輸入影像", "Classifier": "分類器", "Feature map": "特徵圖", "Weed (0)": "雜草 (0)", "Healthy plant (0.98)": "健康植株 (0.98)"}

    def answer(want):
        if len(asked) == 1 or len(want) == 1:
            return "\n\n".join(f"<<{words[t]}>>" for t in want.values())
        return "\n\n".join(f"<<{k}>> {words[t]}" for k, t in want.items() if t != "Weed (0)")
    asked = _model(monkeypatch, answer)

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": t, "cell": 1} for t in words])}
    assert asyncio.run(go()) == dict(enumerate(words.values()))
    assert [len(a) for a in asked] == [5, 5, 1]  # 整批、再整批、最後只有漏掉的那個單獨問


@pytest.mark.parametrize("cell, out, tr", [
    (0, "<<0>> <<0>> 健康的植株", "健康的植株"),  # 展示頁韓文第 4 頁真的留下「<<2>>」
    (0, "## 標題\n\n<<0>> 健康的植株", "健康的植株"),
    (1, "<<Healthy plants>> <<健康的植株>>", "健康的植株"),
    (1, "<<Healthy plants>> 健康的植株 (healthy plants)", "健康的植株"),  # 格子裡放不下附的原文，字會縮到看不清楚
    (1, "<<Healthy plants>> 健康的植株（溫室）", "健康的植株（溫室）"),
    (0, "<<0>> 健全的植株 → 健康植物\n\n(修正版)\n\n<<0>> 健康的植株", "健康的植株"),  # 寫完又自己改一次，留最後那份
])
def test_marks_written_twice_do_not_show(monkeypatch, cell, out, tr):
    asked = _model(monkeypatch, lambda want: out if len(asked) > 1 else "")  # 整批問的時候漏掉，單獨再問一次

    async def go():
        return [x async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": "Healthy plants", **({"cell": 1} if cell else {})}])]
    assert asyncio.run(go()) == [{"i": 0, "tr": tr}]


@pytest.mark.parametrize("tr, mixed", [
    ("葉片分割技術的改進could增進與人工量測資料之間的關係。", True),
    ("対象のマスクに、corresponding な葉を割り当てる。", True),
    ("세그먼트 앤리thing 모델은 이미지의 모든 것을 찾는다.", True),
    ("수동 주석과closely 일치한다.", True),
    ("بالنسبة لـ Base SAM فإنmany من الأجسام يتم اكتشافها أيضًا.", True),
    ("mit r = 0,74 und r = 0,625 respectively. Die Ergebnisse stimmen überein.", True),
    ("取自第 2 週與第 3 週的影像-collection，包含 45 張影像。", True), ("零樣本的 zero-shot 方法與 fine-tuned 模型", False),
    ("小さな分類器を組み込むことも、性能向上 Another 方策となりうる。", True),
    ("이 방법을 그 기반として 사용할 수 있다.", True),  # 韓文夾著日文的假名
    ("K. He, G. Gkioxari, Mask R-CNN, IEEE コンピュータビジョンに関する国際会議, 2017.", False),
    ("用 labelme（一套標註軟體）標註，再做葉片分割（leaf segmentation）。", True),  # 名稱也會中：多問一次而已，第二次就照收
    ("這個方法叫做 Leaf only SAM，和 Mask R-CNN 比較（could improve the relationship）。", False),
    ("Dice–Sørensen 係數，見 https://doi.org/10.1016/j.atech，信箱 dominic.williams@hutton.ac.uk", False),
    ("Segment anythingモデルは「green pixels」と呼ばれる。", False),
    ("Das Ergebnis war besser, was die Methode als gut ausweist, und zwar in beiden Fällen.", False),
])
def test_words_of_another_language_left_in_a_translation(tr, mixed):
    assert features._mixed(tr) is mixed


def test_a_half_translated_paragraph_is_asked_again(monkeypatch):
    """真的 qwen4 偶爾夾一個沒翻的英文字：單獨再問一次。第二次還是有就照收，總比沒有好。格子不管，本來就短。"""
    texts = ["These plants were healthy.", "Improvements could lead to a better relationship.", "The results closely match the annotation."]
    said = lambda t, n: {texts[0]: "植株健康", texts[1]: "改進could提升", "mask": "mask"}.get(t) or ("結果closely相符" if n > 1 else "結果相符")  # noqa: E731
    asked = _model(monkeypatch, lambda want: "\n\n".join(f"<<{k}>> {said(t, len(want))}" for k, t in want.items()))

    async def go():
        return {x["i"]: x["tr"] async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [*({"text": t} for t in texts), {"text": "mask", "cell": 1}])}
    assert asyncio.run(go()) == {0: "植株健康", 1: "改進could提升", 2: "結果相符", 3: "mask"}
    assert sorted(asked[2:]) == [[t] for t in texts[1:]]  # 段落一批、格子一批，再來只問夾英文的那兩段；沒有漏段，前面那段不用跟著重問
    _model(monkeypatch, lambda want: "" if len(want) == 1 and "mask" not in want else "\n\n".join(f"<<{k}>> {said(t, 9)}" for k, t in want.items()))
    assert asyncio.run(go())[2] == "結果closely相符"  # 重問沒有結果：留著原本的


def test_english_as_the_target_is_not_a_mistake(monkeypatch):
    """把德文論文翻成英文：譯文當然有 which、could，不能每段都重問。"""
    cfg = llm.current_cfg
    monkeypatch.setattr(llm, "current_cfg", lambda *a: {**cfg(*a), "target_lang": "English"})
    asked = _model(monkeypatch, lambda want: "\n\n".join(f"<<{k}>> The results, which could improve, are shown here." for k in want))

    async def go():
        return [x async for x in features.stream_block_translation({"id": "p", "meta": {"title": "t"}}, [{"text": "Die Ergebnisse werden hier gezeigt."}, {"text": "Weitere Arbeiten sind geplant."}])]
    assert len(asyncio.run(go())) == 2 and len(asked) == 1
