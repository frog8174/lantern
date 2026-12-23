"""文字看得清楚：色票裡每一種字色，在它會出現的每一種底色上都至少 4.5:1（WCAG 2.2 的 1.4.3）。"""
from __future__ import annotations

import re

import pytest

from backend import config

CSS = (config.ROOT / "frontend/style.css").read_text(encoding="utf-8")


def tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{6})", block))


LIGHT = tokens(CSS[CSS.index(":root {"):CSS.index("@media")])
DARK = [LIGHT | tokens(m[0]) for m in re.finditer(r"--desk: #1C1B19.*?\n(?:\s*--[^\n]*\n)*", CSS)]
SHEET = tokens(CSS[CSS.index(".wpage, .qa.assistant, .nbpreview"):].split("}")[0])


def luminance(h: str) -> float:
    v = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in v)
    return .2126 * r + .7152 * g + .0722 * b


def ratio(a: str, b: str) -> float:
    x, y = sorted((luminance(a), luminance(b)), reverse=True)
    return (x + .05) / (y + .05)


@pytest.mark.parametrize("name, t", [("light", LIGHT), *((f"dark{i}", d) for i, d in enumerate(DARK))])
def test_text_on_desk_and_panels(name, t):
    lamp = t["lamp-ink"] if name == "light" else t["lamp"]
    for ink in (t["ink"], t["ink-2"], t["ink-3"], lamp):
        for bg in (t["desk"], t["panel"], t["leaf"]):
            assert ratio(ink, bg) >= 4.5, f"{name}: {ink} 在 {bg} 只有 {ratio(ink, bg):.2f}"


def test_text_on_paper():
    assert len(DARK) == 2  # 跟隨系統、手動選深色各寫一次，兩份要一樣
    assert DARK[0] == DARK[1]
    for t in (LIGHT, DARK[0]):
        for ink in (t["sheet-ink"], SHEET["ink-2"], SHEET["ink-3"]):
            for bg in (t["sheet"], SHEET["leaf"]):
                assert ratio(ink, bg) >= 4.5, f"紙上 {ink} 在 {bg} 只有 {ratio(ink, bg):.2f}"
