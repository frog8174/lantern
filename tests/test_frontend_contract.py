"""Step 3 & Step 4 契約測試：前端靜態頁、Console/BYOK 必要元素、去實驗室字樣、README 與 SVG 視覺規範。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.main import app

ROOT = Path(__file__).resolve().parent.parent


def test_frontend_contains_byok_and_console_elements(fake_server):
    with TestClient(app) as c:
        r = c.get("/")
        assert r.status_code == 200
        html = r.text
        console = c.get("/console/")
        assert console.status_code == 200
        for f in ("console.js", "console.css"):
            assert f in console.text and c.get(f"/console/{f}").status_code == 200
    for marker in ('href="/console/"', 'id="btnConsole"', 'id="setPreset"', 'id="setApiKey"', 'data-go="stats"', 'id="setBack"'):
        assert marker in html
    ids = re.findall(r'\bid="([^"]+)"', console.text)
    assert len(ids) == len(set(ids))
    js = (ROOT / "frontend/console/console.js").read_text(encoding="utf-8")
    assert not set(re.findall(r'ico\("([a-z]+)"\)', js)) - {i[2:] for i in ids if i.startswith("i-")}


def test_frontend_has_no_banned_middot():
    for rel in ("frontend/index.html", "frontend/app.js", "frontend/style.css", *(f"frontend/console/{f}" for f in ("index.html", "console.js", "console.css"))):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert " · " not in text


def test_readme_and_design_svgs():
    svgs = ["docs/assets/hero.svg", "docs/assets/reader-preview.svg", "docs/assets/architecture.svg"]
    for rel in svgs:
        path = ROOT / rel
        assert path.exists(), f"missing {rel}"
        tree = ET.parse(path)
        assert tree.getroot().tag.endswith("svg")
        text = path.read_text(encoding="utf-8")
        assert "◆" not in text and " · " not in text

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for f in (f for f in ("README.md", ".github/README.md") if (ROOT / f).exists()):  # 連結和圖都要在；後者只有私人版有
        text = (ROOT / f).read_text(encoding="utf-8")
        for link in re.findall(r"""\]\(([^)#\s]+)|src="([^"]+)\"""", text):
            rel = next(x for x in link if x)
            assert rel.startswith("http") or ((ROOT / f).parent / rel).exists(), f"{f}: {rel}"
    assert len(readme.splitlines()) <= 140
    assert len(re.findall(r"^## 快速開始", readme, re.M)) == 1
    assert "這個服務沒有登入機制" not in readme
    assert "◆" not in readme and " · " not in readme


def test_master_ui_dialogs_and_master_icons_contract():
    assert (ROOT / "scripts/vendor_master_icons.py").exists()

    html = (ROOT / "frontend/index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
    assert "@master/icons" in html

    dialogs = re.findall(r"<dialog\b[^>]*>", html)
    assert dialogs
    assert all('class="dialog' in d and 'class="dlg' not in d for d in dialogs)

    defined = dict(re.findall(r'<symbol id="(i-[a-z0-9-]+)"[^>]*>(.*?)</symbol>', html, re.S))
    assert "i-lantern" in defined
    for sym_id, body in defined.items():
        if sym_id != "i-lantern":
            assert "<g " in body, f"{sym_id} missing wrapper <g> stroke attributes"

    refs = set(re.findall(r'href="#(i-[a-z0-9-]+)"', html + "\n" + app_js))
    refs.update(f"i-theme-{t}" for t in ("auto", "light", "dark"))
    refs.update(f"i-{name}" for name in re.findall(r'\bicon\("([a-z0-9-]+)"\)', app_js))
    missing = sorted(r for r in refs if r not in defined)
    assert not missing, f"missing icon symbols: {missing}"


@pytest.mark.skipif(not shutil.which("node"), reason="要有 node")
def test_wiki_titles_put_chinese_first():
    js = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
    fn = js[js.index("function splitTitle"):]
    want = {
        "Genetic gain（遺傳增益）與育種方程式": ["遺傳增益與育種方程式", "Genetic gain"],
        "Coordinate attention（CA，坐標注意力）": ["坐標注意力", "Coordinate attention（CA）"],
        "遺傳增益（genetic gain）": ["遺傳增益", "genetic gain"],
        "GrabCut（花朵區域分割）": ["GrabCut", "花朵區域分割"],  # 專有名稱本身就是主標
        "DUS testing（Distinctness, Uniformity, Stability 測試）": ["DUS testing（Distinctness, Uniformity, Stability 測試）", ""],  # 拆不準就不拆
        "Generative adversarial network（GAN）與 Pix2PixHD": ["Generative adversarial network（GAN）與 Pix2PixHD", ""],
        "Mask R-CNN": ["Mask R-CNN", ""],
    }
    code = fn[:fn.index("\n}\n") + 3] + f"console.log(JSON.stringify({json.dumps(list(want))}.map(splitTitle)))"
    out = subprocess.run(["node", "-e", code], capture_output=True, encoding="utf-8", check=True).stdout
    assert json.loads(out) == list(want.values())
