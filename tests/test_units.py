"""單元測試：純函式，不打 API。"""
from __future__ import annotations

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


def test_find_text_rects(pdfs):
    rects = pdf_parse.find_text_rects(str(pdfs["numeric"]), 0, "Prior work on reading assistants")
    assert rects and all(0 <= v <= 1 for r in rects for v in r)


@pytest.mark.parametrize("text, ok", [
    ("We propose a new method for reading.", True),
    ("12", False),
    ("$x^2$", False),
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
