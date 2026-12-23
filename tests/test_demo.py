"""展示頁的資料會公開：不能有私人內容，用到的檔案要都在。"""
import json
import re
from pathlib import Path

DEMO = Path(__file__).parent.parent / "demo"


def test_recording_is_safe_and_complete():
    raw = (DEMO / "data.json").read_text(encoding="utf-8")
    assert not re.search(r"base_url|api_key|localhost|127\.0\.0\.1|sk-[A-Za-z0-9]{8}|@example", raw, re.I)
    for key, hit in json.loads(raw).items():
        assert "body" in hit or (DEMO / hit["file"]).stat().st_size, key


def test_index_still_has_the_line_build_sh_looks_for():
    html = (DEMO.parent / "frontend" / "index.html").read_text(encoding="utf-8")
    assert html.count('<script src="boot.js"') == 1
