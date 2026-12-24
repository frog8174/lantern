"""展示頁的資料會公開：不能有私人內容，用到的檔案要都在，每種語言都要有一整套。"""
import json
import re
from pathlib import Path

import pytest

DEMO = Path(__file__).parent.parent / "demo"
COMMON = json.loads((DEMO / "data.json").read_text(encoding="utf-8"))
LANGS = json.loads(COMMON["GET /api/me/llm"]["body"])["langs"]
HAN = re.compile("[\u3400-\u9fff]")


def test_recording_is_safe_and_complete():
    for f in (DEMO / "data.json", *(DEMO / "lang").glob("*.json")):
        raw = f.read_text(encoding="utf-8")
        assert '"wait"' not in raw.replace("\\", ""), "錄到「排隊中」"
        assert not re.search(r"base_url|api_key|localhost|127\.0\.0\.1|sk-[A-Za-z0-9]{8}|@example", raw, re.I), f.name
        for key, hit in json.loads(raw).items():
            assert "body" in hit or (DEMO / hit["file"]).stat().st_size, key
    assert {f.stem for f in (DEMO / "lang").glob("*.json")} == LANGS.keys()


@pytest.mark.parametrize("code", LANGS)
def test_every_language_has_answers_a_summary_and_translations(code):
    data = COMMON | json.loads((DEMO / "lang" / f"{code}.json").read_text(encoding="utf-8"))
    said = lambda body: "".join(json.loads(x[6:]).get("t", "") for x in body.split("\n\n") if x.startswith("data: {"))  # noqa: E731
    chats = {json.loads(k.split(" ", 2)[2])["question"]: said(v["body"]) for k, v in data.items() if k.startswith("POST") and "/chat " in k}
    assert chats.keys() == set(json.loads(next(v for k, v in data.items() if k.endswith("/suggestions"))["body"])) and len(chats) == 3
    out = [*chats.values(), said(next(v for k, v in data.items() if k.endswith("/summary"))["body"])]
    assert all(len(t) > 200 and re.search(r"\[p\.\d+\]", t) for t in out)
    pages = {json.loads(k.split(" ", 2)[2])["page"]: v["body"] for k, v in data.items() if "/translate-blocks " in k}
    assert sorted(pages) == ([] if code == "en" else list(range(6)))  # 論文就是英文
    assert len([k for k in data if "/align-map?" in k]) == len(pages)  # 點一句要亮得出來
    for body in pages.values():
        first, *rest = [json.loads(json.loads(x[6:])["t"]) for x in body.split("\n\n") if x.startswith("data: {")]  # 每一筆自己是一份 JSON，前端一筆一筆讀
        done = {x["i"] for x in rest if x["tr"]} | {i for i, b in enumerate(first["blocks"]) if b.get("tr")}  # 翻過的頁一次給完
        assert len(done) > 3 and not [b["text"][:40] for i, b in enumerate(first["blocks"]) if i not in done and len(b["text"]) > 60]  # 沒有漏掉的段落
    if code not in ("zh-TW", "ja"):
        assert not any(HAN.search(t) for t in (*out, *pages.values()))


def test_index_still_has_the_line_build_sh_looks_for():
    html = (DEMO.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert html.count('<script src="boot.js"') == 1
