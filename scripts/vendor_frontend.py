"""把前端用到的外部程式收進 frontend/vendor/，網站不必連外網也打得開（docs/deploy.md「沒有外網」）。

用法（升級時改下面的版本再重跑；需要 Node.js）：
    python scripts/vendor_frontend.py
跑完要提交 frontend/vendor/ 的變動，並實際打開論文、公式、筆記各看一次。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "frontend" / "vendor"
PACKAGES = {
    "pdfjs-dist": "3.11.174", "marked": "12.0.2", "dompurify": "3.5.1", "katex": "0.16.47",
    # 筆記編輯器：打包成一個檔，全頁只會有一份 @codemirror/state（兩份會直接報錯）
    "@codemirror/state": "6.7.6", "@codemirror/view": "6.43.15", "@codemirror/language": "6.13.1", "@codemirror/commands": "6.11.1",
    "@codemirror/autocomplete": "6.20.4", "@codemirror/lang-markdown": "6.5.2", "@lezer/highlight": "1.2.5",
}
ESBUILD = "0.28.2"
FILES = {  # 套件裡的檔案 → vendor/ 裡的位置
    "pdfjs-dist/build/pdf.min.js": "pdf.min.js", "pdfjs-dist/build/pdf.worker.min.js": "pdf.worker.min.js",
    "marked/marked.min.js": "marked.min.js", "dompurify/dist/purify.min.js": "purify.min.js",
    "katex/dist/katex.min.js": "katex/katex.min.js", "katex/dist/contrib/auto-render.min.js": "katex/auto-render.min.js",
}
# 只匯出 app.js 的 nbMountCM() 用到的名字，沒用到的不會打包進去
ENTRY = """
export { EditorState, StateField, StateEffect, Transaction, Compartment } from "@codemirror/state";
export { EditorView, Decoration, WidgetType, keymap, placeholder } from "@codemirror/view";
export { syntaxTree, syntaxHighlighting, HighlightStyle } from "@codemirror/language";
export { history, historyKeymap, defaultKeymap } from "@codemirror/commands";
export { autocompletion } from "@codemirror/autocomplete";
export { markdown, markdownLanguage } from "@codemirror/lang-markdown";
export { tags } from "@lezer/highlight";
"""


def main() -> None:
    npm = shutil.which("npm") or "npm"
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "package.json").write_text(json.dumps({"private": True, "dependencies": PACKAGES}), encoding="utf-8")
        subprocess.run([npm, "install", "--no-audit", "--no-fund", "--omit=optional"], cwd=t, check=True)
        mods = t / "node_modules"
        (OUT / "katex" / "fonts").mkdir(parents=True, exist_ok=True)
        for src, dst in FILES.items():
            text = (mods / src).read_text(encoding="utf-8")
            (OUT / dst).write_text(re.sub(r"\n//# sourceMappingURL=.*", "", text), encoding="utf-8", newline="\n")
        # KaTeX 的 CSS 列了 woff2、woff、ttf 三種格式，瀏覽器都認得 woff2，只留它
        css = (mods / "katex/dist/katex.min.css").read_text(encoding="utf-8")
        css = re.sub(r',url\(fonts/[^)]+\.(?:woff|ttf)\) format\("(?:woff|truetype)"\)', "", css)
        (OUT / "katex" / "katex.min.css").write_text(css, encoding="utf-8", newline="\n")
        for f in (mods / "katex/dist/fonts").glob("*.woff2"):
            shutil.copy(f, OUT / "katex" / "fonts" / f.name)
        (t / "entry.js").write_text(ENTRY, encoding="utf-8")
        subprocess.run([shutil.which("npx") or "npx", "--yes", f"esbuild@{ESBUILD}", "entry.js", "--bundle", "--minify", "--format=esm", "--legal-comments=eof",
                        f"--outfile={OUT / 'codemirror.js'}"], cwd=t, check=True)
        got = {n: json.loads((mods / n / "package.json").read_text(encoding="utf-8")) for n in PACKAGES}
        rows = "".join(f"| {n} | {p['version']} | {p.get('license', '')} |\n" for n, p in got.items())
        (OUT / "VERSIONS.md").write_text(
            "由 `python scripts/vendor_frontend.py` 產生，不要手改。\n\n| 套件 | 版本 | 授權 |\n|---|---|---|\n" + rows,
            encoding="utf-8", newline="\n")
        # 授權文字要跟著檔案走：直接用到的，加上打包進 codemirror.js 的
        used = sorted({mods / n for n in PACKAGES} | {p for g in ("@codemirror/*", "@lezer/*", "@marijn/*", "style-mod", "crelt", "w3c-keyname") for p in mods.glob(g)})
        texts = [f"===== {p.relative_to(mods).as_posix()} =====\n\n{next(iter(sorted(p.glob('LICEN[SC]E*')))).read_text(encoding='utf-8').strip()}\n" for p in used]
        (OUT / "LICENSES.txt").write_text("\n".join(texts), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
