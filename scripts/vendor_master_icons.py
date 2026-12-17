"""從 @master/icons 挑出介面用到的 SVG 圖示，依光學尺寸（16/20, soft）包進 frontend/index.html 的 <symbol> sprite。

用法（升級時重跑）：
    npm pack @master/icons && tar -xzf master-icons-*.tgz
    python scripts/vendor_master_icons.py package

F2 馬燈品牌標誌（#i-lantern）為 Lantern 專屬設計，重跑時會原樣保留。
"""
import json
import re
import sys
from pathlib import Path

# (symbol_id, size, corner, icon_name)
# 20/soft：閱讀器與筆記工具列圖示（~18px）；16/soft：.mui .icon（14-16px）與卡片精簡按鈕
ICONS = [
    ("i-explain", 20, "soft", "search"),
    ("i-pen", 20, "soft", "highlighter"),
    ("i-globe", 20, "soft", "globe"),
    ("i-comment", 20, "soft", "message"),
    ("i-copy", 20, "soft", "copy"),
    ("i-close", 20, "soft", "x"),
    ("i-send", 20, "soft", "send"),
    ("i-chat", 20, "soft", "message"),
    ("i-home", 20, "soft", "home"),
    ("i-quote", 20, "soft", "quote"),
    ("i-spark", 20, "soft", "sparkles"),
    ("i-crop", 20, "soft", "crop"),
    ("i-dock-bottom", 20, "soft", "panel-bottom"),
    ("i-dock-right", 20, "soft", "panel-right"),
    ("i-hide", 20, "soft", "chevrons-right"),
    ("i-panel", 20, "soft", "panel-right"),
    ("i-popout", 20, "soft", "external-link"),
    ("i-theme-auto", 20, "soft", "contrast"),
    ("i-theme-light", 20, "soft", "sun"),
    ("i-theme-dark", 20, "soft", "moon"),
    ("i-pin", 20, "soft", "pin"),
    ("i-link", 20, "soft", "link"),
    ("i-ul", 20, "soft", "list"),
    ("i-ol", 20, "soft", "list-ordered"),
    ("i-math", 20, "soft", "sigma"),
    ("i-mathblock", 20, "soft", "function-square"),
    ("i-code", 20, "soft", "code"),
    ("i-cite", 20, "soft", "bookmark"),
    ("i-expand", 20, "soft", "maximize"),
    ("i-collapse", 20, "soft", "minimize"),
    ("i-back", 16, "soft", "chevron-left"),
    ("i-close-16", 16, "soft", "x"),
    ("i-send-16", 16, "soft", "send"),
    ("i-copy-16", 16, "soft", "copy"),
    ("i-pen-16", 16, "soft", "highlighter"),
    ("i-quote-16", 16, "soft", "quote"),
    ("i-minus-16", 16, "soft", "minus"),
    ("i-plus-16", 16, "soft", "plus"),
    ("i-warning-16", 16, "soft", "alert-triangle"),
    ("i-chevron-down-16", 16, "soft", "chevron-down"),
]

KEEP_ATTRS = ("fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-miterlimit")
HTML = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
LANTERN_SYMBOL = (
    '  <!-- Lantern 標誌（與 img/logo.svg 同形）：燈體 currentColor、玻璃是燈光色 -->\n'
    '  <symbol id="i-lantern" viewBox="0 0 32 32"><circle cx="16" cy="3.6" r="2.3" fill="none" stroke="currentColor" stroke-width="2"/>'
    '<path d="M10.5 9.6h11l-1.6-3.1h-7.8z" fill="currentColor"/><rect x="9.5" y="9.4" width="13" height="2.2" rx=".6" fill="currentColor"/>'
    '<path d="M11.4 12.6h9.2c.9 1.6 1.4 3.4 1.4 5.2s-.5 3.6-1.4 5.2h-9.2c-.9-1.6-1.4-3.4-1.4-5.2s.5-3.6 1.4-5.2z" style="fill: var(--lamp)"/>'
    '<path d="M10.6 12.2v11.2M21.4 12.2v11.2M16 12.2v2M16 21.4v2" fill="none" stroke="currentColor" stroke-width="2"/>'
    '<path d="M16 14.6c1.6 1.6 2 3.2 0 5.6-2-2.4-1.6-4 0-5.6z" fill="currentColor"/>'
    '<rect x="8.6" y="23.4" width="14.8" height="2.4" rx=".6" fill="currentColor"/><path d="M9.6 25.8h12.8l1.2 3.4H8.4z" fill="currentColor"/></symbol>'
)


def parse_svg(svg_path: Path) -> tuple[str, str, str]:
    raw = re.sub(r"<!--[\s\S]*?-->", "", svg_path.read_text(encoding="utf-8")).strip()
    m = re.match(r"<svg\b([^>]*)>([\s\S]*)</svg>$", raw)
    assert m, f"unexpected svg format: {svg_path}"
    attrs_str, inner = m.group(1), m.group(2).strip()
    attrs = dict(re.findall(r'([a-zA-Z-]+)="([^"]*)"', attrs_str))
    vb = attrs.get("viewBox", "0 0 24 24")
    g_attrs = " ".join(f'{k}="{attrs[k]}"' for k in KEEP_ATTRS if k in attrs)
    return vb, g_attrs, inner


def build_sprite(pkg: Path) -> tuple[str, str]:
    version = json.loads((pkg / "package.json").read_text(encoding="utf-8"))["version"]
    lines = [
        f"<!-- 圖示：@master/icons {version}（MIT）光學尺寸（16/20, soft），由 scripts/vendor_master_icons.py 產生 -->",
        '<svg id="iconSprite" width="0" height="0" style="position:absolute" aria-hidden="true">',
    ]
    for sym_id, size, corner, name in ICONS:
        svg_path = pkg / "icons" / str(size) / corner / f"{name}.svg"
        assert svg_path.exists(), f"missing icon: {svg_path}"
        vb, g_attrs, inner = parse_svg(svg_path)
        lines.append(f'  <symbol id="{sym_id}" viewBox="{vb}"><g {g_attrs}>{inner}</g></symbol>')
    lines.append(LANTERN_SYMBOL)
    lines.append("</svg>")
    return "\n".join(lines), version


def main(pkg: Path) -> None:
    sprite, version = build_sprite(pkg)
    html = HTML.read_text(encoding="utf-8")
    pattern = r"<!-- 圖示：[\s\S]*?<svg\b[^>]*>[\s\S]*?</svg>"
    assert re.search(pattern, html), "cannot locate icon sprite block in frontend/index.html"
    updated = re.sub(pattern, sprite, html, count=1)
    HTML.write_text(updated, encoding="utf-8")
    print(f"updated {HTML} with {len(ICONS)} @master/icons {version} symbols + i-lantern")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
