"""單元測試：純函式，不打 API。"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from backend import features, llm, pdf_parse, reading, retrieval


# ---------------- <think> 過濾 ----------------
@pytest.mark.parametrize("chunks, expected", [
    (["<thi", "nk>想一想</th", "ink>\n\n答案"], "答案"),        # 標籤被切在串流片段中間
    (["沒有思考", "的回答"], "沒有思考的回答"),
    (["a < b 而且 <", "tag> 不是 think"], "a < b 而且 <tag> 不是 think"),  # 像標籤但不是
])
def test_think_stripper(chunks, expected):
    s = llm._ThinkStripper()
    out = "".join(s.feed(c) for c in chunks) + s.flush()
    assert out == expected


# ---------------- 模型回的 JSON ----------------
def _read(monkeypatch, text):
    monkeypatch.setattr(llm, "complete", lambda *a, **k: asyncio.sleep(0, text))
    monkeypatch.setattr(llm.config, "LLM_MOCK", False)
    return asyncio.run(llm.complete_json([]))


@pytest.mark.parametrize("text", [
    '{"title": "SAM"}',
    '```json\n{"title": "SAM"}\n```',
    '整理好了：\n{"title": "SAM"}',
    '{"title": "SAM"}\n\n以上依據 [3] 和 {附錄}。',  # 後面多寫一句，裡面又有括號
    '{"title": "SAM"}\n{"title": "SAM 2"}',             # 寫了兩份：用第一份
])
def test_json_reply_with_words_around_it(monkeypatch, text):
    assert _read(monkeypatch, text) == {"title": "SAM"}


def test_json_reply_keeps_a_code_block_inside_a_value(monkeypatch):
    page = {"title": "SAM", "markdown": "用法：\n```python\nrun()\n```"}
    assert _read(monkeypatch, json.dumps(page, ensure_ascii=False)) == page


def test_json_reply_cut_off_is_an_error_not_a_piece_of_it(monkeypatch):
    with pytest.raises(json.JSONDecodeError):  # 不能把裡面完整的那一小塊當成整份
        _read(monkeypatch, '{"concepts": [{"slug": "sam"}, {"slug": "ma')


# ---------------- API 參數相容 ----------------
def test_build_auto_sends_no_reasoning_params():
    p = llm._build("m", [], True, (), {})
    assert "extra_body" not in p and "reasoning_effort" not in p  # auto：交給模型自己的預設
    assert "max_tokens" in p and "temperature" in p


@pytest.mark.parametrize("level,host,top,extra", [
    ("off", "localhost", {"reasoning_effort": "none"}, {"chat_template_kwargs": {"enable_thinking": False}}),  # 自架 vLLM
    ("off", "api.openai.com", {"reasoning_effort": "none"}, {}),  # 雲端不送 chat_template_kwargs
    ("high", "generativelanguage.googleapis.com", {"reasoning_effort": "high"}, {}),
    ("off", "api.deepseek.com", {}, {"thinking": {"type": "disabled"}}),
    ("medium", "api.deepseek.com", {"reasoning_effort": "high"}, {"thinking": {"type": "enabled"}}),  # 只有 low / high
    ("low", "openrouter.ai", {}, {"reasoning": {"effort": "low"}}),
    ("off", "openrouter.ai", {}, {"reasoning": {"effort": "none"}}),
    ("auto", "api.openai.com", {}, {}),
])
def test_reasoning_params_per_provider(level, host, top, extra):
    assert llm._reasoning_params(level, host) == (top, extra)


def test_next_adjustment_follows_error_message():
    err = Exception("Unsupported parameter: 'reasoning_effort' is not supported with this model.")
    assert llm._next_adj(llm._ADJUSTMENTS, (), err) == "no_reasoning"
    assert llm._next_adj(llm._ADJUSTMENTS, (), Exception("bad request")) == "no_template_kwargs"  # 沒點名就照順序
    assert llm._next_adj(("a_only",), ("a_only",), err) is None


def test_claude_reasoning_params():
    on = llm._build_claude_params("m", "", [], "high", ())
    assert on["output_config"] == {"effort": "high"} and "thinking" not in on
    off = llm._build_claude_params("m", "", [], "off", ())
    assert off["thinking"] == {"type": "disabled"} and "output_config" not in off
    auto = llm._build_claude_params("m", "", [], "auto", ())
    assert "thinking" not in auto and "output_config" not in auto
    assert "thinking" not in llm._build_claude_params("m", "", [], "off", ("no_thinking",))


def test_build_adjustments():
    p = llm._build("m", [], True, ("no_template_kwargs", "max_completion_tokens", "no_temperature"),
                   {"max_tokens": 123}, reasoning="off")
    assert "extra_body" not in p and "temperature" not in p and "max_tokens" not in p
    assert p["max_completion_tokens"] == 123


# ---------------- PDF 解析 ----------------
def test_parse_numeric(pdfs):
    p = pdf_parse.parse_pdf(str(pdfs["numeric"]))
    assert p.title == "Sparse Lantern Networks for Document Reading"
    assert p.abstract.startswith("We present sparse lantern networks")
    assert [o["title"] for o in p.outline][:3] == ["1 Introduction", "2 Method", "3 Conclusion"]
    assert set(p.references) == {"1", "2", "3", "4"}
    assert "Attention is all you need" in p.references["4"]
    assert p.scanned_pages == []


def test_parse_author_year(pdfs):
    p = pdf_parse.parse_pdf(str(pdfs["authoryear"]))
    assert p.title == "Contextual Lanterns for Reading"
    assert len(p.references) == 4  # 懸掛縮排切出 4 筆，續行有接回去
    k = pdf_parse.match_author_year(p.references, "Peters", "2018b")
    assert "Dissecting contextual word embeddings" in p.references[k]
    k = pdf_parse.match_author_year(p.references, "Peters", "2018a")
    assert "Deep contextualized" in p.references[k]
    assert pdf_parse.match_author_year(p.references, "Nobody", "2018") is None


def _pdf(path, *pages):
    """pages：每頁一串 (x, y, 文字)，照這個順序畫。"""
    import pymupdf
    doc = pymupdf.open()
    for items in pages:
        page = doc.new_page(width=612, height=792)
        for x, y, text in items:
            page.insert_text((x, y), text, fontsize=9)
    doc.save(path)
    return pdf_parse.parse_pdf(str(path))


def test_two_columns_are_read_one_after_the_other(tmp_path):
    """真的論文 157 頁裡有 103 頁左右欄交錯，一句話會接到另一欄去。"""
    p = _pdf(tmp_path / "a.pdf", [(60, 100 + 40 * i, f"left {i} is one line of the running text in it") for i in range(4)]
             + [(330, 95 + 40 * i, f"right {i} is one line of the running text in it") for i in range(4)])
    assert re.findall(r"\w+ \d", p.pages[0]) == [f"left {i}" for i in range(4)] + [f"right {i}" for i in range(4)]


def test_figure_labels_are_read_by_position(tmp_path):
    names, heights = ["Satellites", "Aircraft", "Drones", "Phenopoles"], ["50 km", "4000 m", "200 m", "Ground"]
    p = _pdf(tmp_path / "f.pdf", [(60, 100 + 60 * i, n) for i, n in enumerate(names)] + [(330, 100 + 60 * i, h) for i, h in enumerate(heights)])
    assert p.pages[0].split("\n") == [x for pair in zip(names, heights) for x in pair]


def test_table_rows_keep_their_cells(tmp_path):
    """黏成一串時，「short SOGO F1567 3 medium …」的 3 會被當成 medium 的（評測時真的答錯）。"""
    rows = [("short", "SOGO F1567", "3"), ("medium", "Phaltulen", "5"), ("long", "Puccini", "7")]
    p = _pdf(tmp_path / "t.pdf", [(60 + 120 * j, 100 + 11 * i, c) for i, r in enumerate(rows) for j, c in enumerate(r)])
    assert "short | SOGO F1567 | 3\nmedium | Phaltulen | 5\nlong | Puccini | 7" in p.pages[0]
    [chunk] = retrieval.make_chunks(p.blocks)
    assert "short | SOGO F1567 | 3\nmedium" in chunk["text"]
    long = "\n".join(f"row {i} | value {i}" for i in range(200))        # 太長切開時，列還是完整的
    assert [r for part in retrieval._pieces(long) for r in part.splitlines()] == long.splitlines()
    p = _pdf(tmp_path / "s.pdf", [(60, 100, "Plants grow"), (180, 100, "in the field"), (60, 111, "and we measure them every day with"), (60, 122, "a camera on a drone.")])
    assert "|" not in p.pages[0]                                        # 左右對齊、隔得開的內文不是表格


@pytest.mark.parametrize("head, lines, first, last", [
    ("References", [f"{i}. Author{i}, A. et al. (20{i:02d}) Some title" for i in range(1, 9)], "Author1, A. et al. (2001) Some title", "8"),
    ("7. References", [f"[{i}] Author{i}, A. Some title, 20{i:02d}." for i in range(1, 9)], "Author1, A. Some title, 2001.", "8"),
    ("[ 参 考 文 献 ]", [f"[{i}] Author{i}, A. Some title, 20{i:02d}." for i in range(1, 9)], "Author1, A. Some title, 2001.", "8"),
])
def test_reference_styles(tmp_path, head, lines, first, last):
    font = {"fontname": "china-s"} if "参" in head else {}
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 80), head, fontsize=11, **font)
    for i, t in enumerate(lines):
        page.insert_text((60, 120 + 30 * i), t, fontsize=8)
    doc.save(tmp_path / "r.pdf")
    refs = pdf_parse.parse_pdf(str(tmp_path / "r.pdf")).references
    assert refs["1"] == first and list(refs)[-1] == last and len(refs) == len(lines)


def test_reference_heading_stuck_to_the_first_one():
    assert pdf_parse._after_ref_head("References 1. Acreche, M.M. et al. (2008)") == "1. Acreche, M.M. et al. (2008)"
    assert pdf_parse._is_ref_head("References and Notes") and pdf_parse._is_ref_head("參考文獻")
    assert not pdf_parse._is_ref_head("References to earlier work are given in Table 1.")


def test_references_with_indented_first_lines(tmp_path):
    """Frontiers 的版面：每筆第一行縮排、續行貼齊左緣，和一般的懸掛縮排相反。"""
    items = [(60, 80, "References")]
    for i in range(6):
        items += [(66, 120 + 40 * i, f"{'ABCDEF'[i]}mith, A., and Lee, K. (201{i}). A long title that"), (60, 130 + 40 * i, "continues on the next line. Journal 1, 2.")]
    refs = _pdf(tmp_path / "f.pdf", items).references
    assert len(refs) == 6 and refs["1"] == "Amith, A., and Lee, K. (2010). A long title that continues on the next line. Journal 1, 2."


def test_abstract_heading_variants():
    b = lambda *t: [pdf_parse.Block(0, x, [0, 0, 1, 1], 10) for x in t]
    assert pdf_parse._abstract(b("Title", "A B S T R A C T", "We study plants.")) == "We study plants."
    assert pdf_parse._abstract(b("标题", "摘　要：传统方法")) == "传统方法"
    assert pdf_parse._abstract(b("Abstraction is hard", "x")) == ""


def test_reindex_refreshes_old_papers(papers, monkeypatch):
    """解析方式改過之後，舊論文跑一次 reindex 就會更新；標題、翻譯留著，跟舊編號綁在一起的快取丟掉。"""
    import asyncio

    from backend import db, reindex
    pid = papers["numeric"]["id"]
    meta = db.get_paper(pid)["meta"]
    with db.conn() as c:
        import json
        c.execute("UPDATE papers SET meta=? WHERE id=?", (json.dumps({**meta, "title": "My title", "pages": ["old"], "references": {}}), pid))
    db.cache_set(pid, "digest", "old")
    db.cache_set(pid, "page_translation", "keep", "0")
    asyncio.run(reindex.main())
    new = db.get_paper(pid)["meta"]
    assert new["pages"] == meta["pages"] and new["references"] == meta["references"] and new["title"] == "My title"
    assert db.cache_get(pid, "digest") is None and db.cache_get(pid, "page_translation", "0") == "keep"
    db.reparsed(pid, meta)


def test_scanned_detection(pdfs):
    assert pdf_parse.parse_pdf(str(pdfs["scanned"])).scanned_pages == [0, 1, 2]


def test_find_figures(pdfs):
    figs = {(f["kind"], f["num"]): f for f in pdf_parse.find_figures(str(pdfs["numeric"]))}
    assert set(figs) == {("figure", "1"), ("table", "1")}
    x0, y0, x1, y1 = figs[("figure", "1")]["bbox"]
    assert x0 < 120 / 612 and x1 > 500 / 612  # 圖說比圖窄，三個方塊仍要全部框進來
    assert y0 < 230 / 792 and y1 > 330 / 792  # 圖在上、圖說在下
    _, ty0, _, ty1 = figs[("table", "1")]["bbox"]
    assert ty0 < 400 / 792 and 500 / 792 < ty1 < 520 / 792  # 到最後一條框線為止，不多吃


def test_page_blocks_and_render(pdfs):
    blocks = pdf_parse.page_blocks(str(pdfs["numeric"]), 0)
    assert blocks and all(0 <= v <= 1 for b in blocks for v in b.bbox)
    png = pdf_parse.render_page_png(str(pdfs["numeric"]), 1, 72, [0.1, 0.1, 0.5, 0.5])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"


def _cells(path, items) -> dict[str, list[float]]:
    """把字放在指定的位置，看對照翻譯拆成哪幾塊：{文字: 框（pt）}。"""
    _pdf(path, items)
    return {b.text: [b.bbox[0] * 612, b.bbox[1] * 792, b.bbox[2] * 612, b.bbox[3] * 792] for b in pdf_parse.page_blocks(str(path), 0)}


def test_translation_takes_a_table_cell_by_cell(tmp_path):
    """整塊一起翻，譯文只能攤成一串字蓋回去，欄和列都不見了。"""
    rows = [("Model", "Backbone", "Score"), ("Base model", "ResNet-50", "89.4"), ("Leaf only", "ResNet-101", "87.6"), ("ours", "ViT", "91.0"), ("ours, larger", "ViT-L", "91.8")]
    got = _cells(tmp_path / "t.pdf", [(60 + 120 * j, 100 + 11 * i, c) for i, r in enumerate(rows) for j, c in enumerate(r)])
    assert set(got) == {c for r in rows for c in r}
    for i, r in enumerate(rows):
        for j, c in enumerate(r):
            assert abs(got[c][0] - (60 + 120 * j)) < 2 and got[c][1] < 100 + 11 * i < got[c][3]  # 在自己的位置
    assert all(got[a[0]][3] <= got[b[0]][1] + .5 for a, b in zip(rows, rows[1:]))  # 蓋上去不會切到上下兩列的字


def test_wrapped_table_headers_are_one_label_each(tmp_path):
    """表頭換成兩三行很常見：「Leaf ↵ dry ↵ mass」一行一行翻，會變成「葉片 dry 質量」。"""
    heads = [["Leaf", "dry", "mass"], ["No. pixels", "MaskRCNN", "ResNet50"], ["Leaf", "area"]]
    rows = [("Baseline", "61.2", "1.0"), ("ours", "73.4", "0.9"), ("ours + crop", "74.0", "0.8")]
    got = _cells(tmp_path / "h.pdf", [(60 + 120 * j, 100 + 11 * i, t) for j, h in enumerate(heads) for i, t in enumerate(h)]
                 + [(60 + 120 * j, 145 + 11 * i, c) for i, r in enumerate(rows) for j, c in enumerate(r)])
    assert {"Leaf dry mass", "Leaf area", "No. pixels"} <= set(got)
    assert {c for r in rows for c in r} <= set(got)  # 小寫開頭的列名，旁邊只有數字也是另一列


def test_boxes_of_a_flow_chart_are_separate_labels(tmp_path):
    """同一排的方塊在 PDF 裡常是同一塊字；方塊裡換行的字要接起來翻，不然「for」後面接誰都不知道。"""
    got = _cells(tmp_path / "f.pdf", [(60, 100, "Image"), (150, 95, "CNN meta-architecture for"), (168, 106, "object detection"),
                                      (320, 100, "Detection results"), (450, 95, "Object quantity"), (450, 106, "and 2D location"),
                                      (60, 200, "Fully connected"), (75, 211, "layers"), (320, 206, "Classifier")])
    assert set(got) == {"Image", "CNN meta-architecture for object detection", "Detection results", "Object quantity and 2D location",
                        "Fully connected layers", "Classifier"}
    assert got["Fully connected layers"][3] - got["Fully connected layers"][1] > 18  # 框住兩行


def test_a_table_is_cut_out_of_the_text_around_it(tmp_path):
    """圖說、表格、下一段內文常在 PDF 的同一塊。整塊當成內文，表格就攤平；整塊當成表格，圖說就一行一行翻。"""
    import pymupdf
    items = [(60, 100, "Table 2"), (60, 111, "Statistical significance test and confidence interval for the proposed"), (60, 122, "model and the baseline model."),
             *((60 + 130 * j, 133 + 11 * i, t) for i, r in enumerate([("Comparison", "t-statistic", "Interval"), ("Baseline", "7.9", "[9.2, 19.1]"), ("Larger baseline", "15.4", "[9.6, 13.7]")]) for j, t in enumerate(r)),
             (60, 166, "However, it should be noted that all of the following states should be"), (60, 177, "used as appropriate in every trial.")]
    got = _cells(tmp_path / "m.pdf", items)
    assert len(pymupdf.open(tmp_path / "m.pdf")[0].get_text("blocks")) == 1  # 真的是同一塊
    assert set(got) == {"Table 2 Statistical significance test and confidence interval for the proposed model and the baseline model.",
                        "Comparison", "t-statistic", "Interval", "Baseline", "7.9", "[9.2, 19.1]", "Larger baseline", "15.4", "[9.6, 13.7]",
                        "However, it should be noted that all of the following states should be used as appropriate in every trial."}
    got = _cells(tmp_path / "h1.pdf", [*items[:3], (60, 133, "Modality"), (180, 133, "Accuracy"), (300, 133, "Recall")])  # 只有表頭和圖說同一塊
    assert set(got) == {" ".join(t for *_, t in items[:3]), "Modality", "Accuracy", "Recall"}


def test_a_long_cell_beside_a_short_one(tmp_path):
    """一列只有一格換行、而且隔得不寬：接續的那幾行都縮在右邊那一欄，內文不會這樣。"""
    got = _cells(tmp_path / "w.pdf", [(60, 100, "Fixed area and high cost"), (175, 100, "Individual"), (175, 111, "plants and"), (175, 122, "plots")])
    assert set(got) == {"Fixed area and high cost", "Individual plants and plots"}
    got = _cells(tmp_path / "u.pdf", [(60, 100, "Source code"), (60, 111, "https://github.com/org/models/tree/"), (60, 122, "main/research")])
    assert set(got) == {"Source code", "https://github.com/org/models/tree/ main/research"}  # 網址是小寫開頭，但不是接著表頭說
    # 很窄的欄只隔 0.9 個字；旁邊的德文第二行是大寫開頭，也不能當成另一列
    got = _cells(tmp_path / "v.pdf", [(60, 100, "VG"), (82, 100, "Leaf: spots on upper"), (82, 109, "side"), (190, 100, "Blatt: Flecken auf der"), (190, 109, "Oberseite")])
    assert {"VG", "Leaf: spots on upper side"} <= set(got)
    # 上一列最右邊那格的第二行，和下一列的第一格黏在同一塊
    got = _cells(tmp_path / "x.pdf", [(330, 100, "Xiong et al. [17], Duan et al. [125], Madec et al."), (330, 111, "[163] and others."), (60, 122, "Indirect yield")])
    assert "Indirect yield" in got


def test_references_with_hanging_numbers_stay_whole(tmp_path):
    """編號凸出去的文獻，第二行也離編號很遠，但那是下一行，不是同一列的另一格。"""
    got = _cells(tmp_path / "r.pdf", [(60, 100, "1."), (85, 100, "Sadras, V.O. et al. (2011) Genetic gain in yield and associated"), (85, 111, "changes in phenotype, trait plasticity and competitive ability of"),
                                      (85, 122, "South Australian wheat varieties. Crop Pasture Sci. 62, 533-549")])
    assert [t[:10] for t in got] == ["1. Sadras,"]


def test_every_numbered_item_is_its_own_paragraph(tmp_path):
    """表單、條列常是一整塊：併成一段翻，編號就全部擠在一起。"""
    got = _cells(tmp_path / "i.pdf", [(66, 100, "1."), (94, 100, "Subject of the Technical Questionnaire"), (66, 111, "1.1"), (94, 111, "Genus"),
                                      (66, 122, "1.2"), (94, 122, "Collect the images of every plant in the greenhouse"), (66, 133, "and label them by hand.")])
    assert set(got) == {"1.", "Subject of the Technical Questionnaire", "1.1", "Genus", "1.2 Collect the images of every plant in the greenhouse and label them by hand."}
    got = _cells(tmp_path / "c.pdf", [(60, 100, "tasks. One famous example is the Segment Anything Model (SAM)"), (60, 111, "[31]."), (92, 111, "SAM is trained on a huge dataset with 11 million images"),
                                      (60, 122, "and it can be used for many tasks.")])
    assert len(got) == 1  # 引用剛好在行首，上一行又寫滿了：不是編號


def test_what_is_not_a_table_stays_whole(tmp_path):
    got = _cells(tmp_path / "s.pdf", [(60, 100, "Plants grow"), (140, 100, "in the field"), (60, 111, "and we measure them every day with"), (60, 122, "a camera on a drone.")])
    assert set(got) == {"Plants grow in the field and we measure them every day with a camera on a drone."}  # 左右對齊、隔得開的內文
    broken = [(59, 245, "[32] Makerere"), (122, 245, "Artificial"), (163, 245, "Intelligence"), (215, 245, "(AI)"), (239, 245, "Lab."), (279, 245, "Cas-"),
              (79, 256, "sava"), (111, 256, "leaf"), (141, 256, "disease"), (183, 256, "classification"), (246, 256, "[data"), (280, 256, "set].")]
    got = _cells(tmp_path / "j.pdf", [(79, 234, "thing. arXiv preprint arXiv:2304.02643, 2023. 2, 3"), *broken, (79, 267, "https://www.kaggle.com/competitions/"), (79, 278, "cassava-leaf-disease-classification. 4")])
    assert len(got) == 1  # 連兩行都被拉開的文獻，空隙上下對不起來
    got = _cells(tmp_path / "l.pdf", [(60, 100, "1."), (75, 100, "Collect the images of every plant in"), (75, 111, "the greenhouse and label them.")])
    assert set(got) == {"1. Collect the images of every plant in the greenhouse and label them."}  # 編號不是格子
    lines = ["Every plant is", "imaged once a day", "by a camera that", "moves on a rail.", "The images are then", "sent to the server"]
    got = _cells(tmp_path / "n.pdf", [(60, 100 + 11 * i, t) for i, t in enumerate(lines)])
    assert set(got) == {" ".join(lines)}  # 很窄的一欄還是一段文章


def test_chinese_paragraph_stays_whole(tmp_path):
    """中文沒有空格，一整行不能算成一個字。"""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    lines = ["本研究以兩種分割模型比較不同溫室的影像，", "先取出每一片葉子，再由人工逐張核對結果，", "最後計算每一株的葉面積。"]
    for i, t in enumerate(lines):
        page.insert_text((60, 100 + 13 * i), t, fontsize=10, fontname="china-t")
    doc.save(tmp_path / "zh.pdf")
    [b] = pdf_parse.page_blocks(str(tmp_path / "zh.pdf"), 0)
    assert not b.cell and b.text.startswith("本研究") and b.text.endswith("葉面積。")


def test_labels_keep_the_colours_they_were_printed_in(tmp_path):
    """譯文要像原本就印在那裡：深色表頭的白字、彩色方塊裡的字，底色和字色都照原圖。白底黑字的不用記。"""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.draw_rect(pymupdf.Rect(50, 85, 300, 110), color=None, fill=(0, 0, .4))
    page.insert_text((60, 100), "Table header", fontsize=10, color=(1, 1, 1))
    page.insert_text((60, 140), "Plain cell", fontsize=10)
    page.insert_text((60, 180), "Red label", fontsize=10, color=(1, 0, 0))
    doc.save(tmp_path / "c.pdf")
    got = {b.text: (b.bg, b.fg) for b in pdf_parse.page_blocks(str(tmp_path / "c.pdf"), 0)}
    assert got == {"Table header": ("#000066", "#ffffff"), "Plain cell": ("", ""), "Red label": ("", "#ff0000")}


def test_a_caption_does_not_hide_the_line_of_its_table(tmp_path):
    """圖說的譯文有底色，再加 2px 的邊；貼著表格的上線時要讓開，不然表格少一條線。"""
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((60, 100), "Table 3. Comparison of the classification performance of all the models", fontsize=10)
    page.draw_line((60, 103.5), (420, 103.5), width=.6)
    page.insert_text((60, 300), "The same sentence without any line right below it, for comparison only", fontsize=10)
    doc.save(tmp_path / "k.pdf")
    near, far = [b.bbox[3] * page.rect.height for b in pdf_parse.page_blocks(str(tmp_path / "k.pdf"), 0)]
    assert near <= 103.5 - 1.5 and far > 302


def test_a_legend_keeps_one_label_per_line(tmp_path):
    got = _cells(tmp_path / "g.pdf", [(60, 100, "train loss"), (60, 112, "val loss"), (60, 124, "test loss")])
    assert set(got) == {"train loss", "val loss", "test loss"}


def test_find_text_rects(pdfs):
    rects = pdf_parse.find_text_rects(str(pdfs["numeric"]), 0, "Prior work on reading assistants")
    assert rects and all(0 <= v <= 1 for r in rects for v in r)


@pytest.mark.parametrize("text, ok", [
    ("We propose a new method for reading.", True),
    ("12", False),
    ("$x^2$", False),
    ("Discussion", True), ("Weed (0)", True), ("Age", True), ("manual", True),  # 標題、格子、標籤常常只有一個字
    ("(ˆyi −yi),", False), ("TP + FP", False), ("DINOv2-LoRA", False), ("mean (std)", True),
    ("CNN", False), ("AlexNet", False), ("ResNet50", False), ("89.4 cm", False), ("sin x", False), ("AP50", False),  # 名稱、單位、公式
])
def test_translatable(text, ok):
    assert features._translatable(text) is ok


def test_citing_contexts(pdfs):
    p = pdf_parse.parse_pdf(str(pdfs["numeric"]))
    paper = {"meta": {"pages": p.pages}}
    one = features.citing_contexts(paper, "1", p.references["1"])
    assert one and one[0].startswith("[p.1]") and "[1]" in one[0]
    three = features.citing_contexts(paper, "3", p.references["3"])  # 落在 [2, 3] 裡
    assert three and "[2, 3]" in three[0]
    assert features.citing_contexts(paper, "4", p.references["4"]) == []  # 正文沒引用 [4]


def test_references_are_skipped_up_to_the_appendix():
    texts = ["3 Results\nGood.", "References\nTilman, D. Global food.", "A. Steensland and M. Zeigler, Global Agricultural Productivity Report, 2018, https://example.org/report.",
             "A Proofs\nWe prove it."]
    assert [c["text"][:9] for c in retrieval.not_refs([{"text": t} for t in texts])] == ["3 Results", "A Proofs\n"]


def test_headings_start_a_new_chunk():
    """上一節的最後一句不能跟下一節的標題黏在一起，不然讀上一節時會漏掉它（評測時真的漏了）。"""
    b = lambda t: pdf_parse.Block(0, t, [0, 0, 1, 1], 10)
    blocks = [b("Mask R-CNN"), b("We trained for 2000 iterations. " * 15), b("No augmentation was employed."), b("Results in brief are good."), b("Results"), b("AP is 60.3.")]
    outline = [{"level": 1, "title": t, "page": 0} for t in ("Mask R-CNN", "Results")]
    chunks = [{**c, "idx": i} for i, c in enumerate(retrieval.make_chunks(blocks, outline))]
    assert [c["text"].split("\n")[0] for c in chunks] == ["Mask R-CNN", "Results in brief are good.", "Results"]
    parts = reading.sections({"meta": {"outline": outline}}, chunks)
    assert "No augmentation" in reading.text_of(parts[0]) and parts[-1]["title"] == "Results" and "AP is 60.3" in reading.text_of(parts[-1])
