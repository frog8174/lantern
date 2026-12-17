"""從 @master/ui 編譯好的 dist/standalone.css 挑出主題 token 與用到的元件，打包成 frontend/vendor/master-ui.css。
（components/*.css 是 Master CSS 原始碼，含 @apply，瀏覽器不能直接用。）

用法（升級時重跑）：
    npm pack @master/ui@<版本> && tar xzf master-ui-*.tgz
    python scripts/vendor_master_ui.py package

圖表 behavior 另外複製到 frontend/vendor/。
元件規則包進 @scope (.mui)：只在 class="mui" 的區塊內生效，閱讀器既有的 .icon / .link / .tabs / .card 不受影響。
"""
import json
import re
import sys
from pathlib import Path

# standalone.css 每個 @layer components.ui 區塊是一個元件，用區塊裡第一個 class 認（check = checkbox 元件）
# category-stone = 分類色盤（chart 的系列色）
COMPONENTS = ["btn", "icon", "input", "select", "check", "segmented", "stat",
              "card", "accordion", "alert", "table", "badge", "chart", "breakdown", "category-stone",
              "switch", "choice", "dialog", "toast-region", "composer", "toolbar"]
# 圖表的 behavior（ES module，無外部依賴）：用量頁以 import() 載入，只畫線、面積、長條
BEHAVIORS = ["chart-core.js", "chart-cartesian.js", "toolbar.js"]
OUT = Path(__file__).resolve().parent.parent / "frontend" / "vendor" / "master-ui.css"


def top_level(css: str):
    """切成最外層的 (prelude, body)；body 為 None 表示以分號結尾的敘述。註解丟掉。"""
    out, i, start, depth, body_start = [], 0, 0, 0, 0
    prelude = ""
    while i < len(css):
        if css.startswith("/*", i):
            end = css.index("*/", i) + 2
            if depth == 0:
                start = end
            i = end
            continue
        c = css[i]
        if c in "\"'":  # 字串裡的大括號不算
            i = css.index(c, i + 1) + 1
            continue
        if c == "{":
            if depth == 0:
                prelude, body_start = css[start:i].strip(), i + 1
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                out.append((prelude, css[body_start:i]))
                start = i + 1
        elif c == ";" and depth == 0:
            out.append((css[start:i].strip(), None))
            start = i + 1
        i += 1
    assert depth == 0, "unbalanced braces"
    return out


def main(pkg: Path) -> None:
    version = json.loads((pkg / "package.json").read_text(encoding="utf-8"))["version"]
    parts = [f"/* @master/ui {version}（MIT）— 由 scripts/vendor_master_ui.py 產生，勿手改。元件：{', '.join(COMPONENTS)} */",
             "@layer theme, base, defaults, components, utilities;"]
    found = set()
    for prelude, body in top_level((pkg / "dist" / "standalone.css").read_text(encoding="utf-8")):
        if prelude == "@layer theme":
            parts.append(f"@layer theme{{{body}}}")
        elif prelude == "@layer components.ui":
            m = re.search(r"\.([a-z][a-z0-9-]*)", body)
            if m and m.group(1) in COMPONENTS:
                found.add(m.group(1))
                parts.append(f"@layer components.ui{{@scope (.mui){{{body}}}}}")
        elif prelude.startswith(("@keyframes", "@property")):
            parts.append(f"{prelude}{{{body}}}")
    assert found == set(COMPONENTS), f"standalone.css 找不到：{set(COMPONENTS) - found}"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(parts) + "\n", encoding="utf-8")
    for name in BEHAVIORS:
        src = (pkg / "behaviors" / name).read_text(encoding="utf-8")
        assert "\nimport " not in src, f"{name} 有外部 import，要一起複製"
        (OUT.parent / name).write_text(f"/* @master/ui {version}（MIT）behaviors/{name}，由 scripts/vendor_master_ui.py 複製 */\n" + src,
                                       encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB, @master/ui {version}) + {', '.join(BEHAVIORS)}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
