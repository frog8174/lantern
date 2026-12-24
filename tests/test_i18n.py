"""英文介面（frontend/i18n.js、en.js）：每一句中文都有英文，沒有多的，夾著的值對得上。"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FRONT = ROOT / "frontend"
ZH = re.compile("[\u3400-\u9fff\u3001-\u303f\uff01-\uff5e]")  # 全形空白（\u3000）只是排版，不算

# 不是介面文字，本來就該是中文：語言切換鈕自己的名稱、拆「中文（原文）」標題用的標點、舊紀錄的格式、排版用的全形空白
BARE = {"中", "中文", "切換成中文", "［", "，", "＋", "{0}（{1}）"}


def read(name: str) -> str:
    return (FRONT / name).read_text(encoding="utf-8")


def table(name: str, var: str) -> dict[str, str]:
    """en.js 裡的物件。寫法就是 JSON，只多了註解和最後的逗號。"""
    body = re.search(rf"const {var} = (\{{.*?\n\}});", read(name), re.S)[1]
    return json.loads(re.sub(r",(\s*\})", r"\1", re.sub(r"^\s*//.*$", "", body, flags=re.M)))


# ---- 讀 JS：找出 T("…")、T`…`，和沒有包起來的中文 ----
def _string(s: str, i: int) -> int:
    q, i = s[i], i + 1
    while s[i] != q:
        i += 2 if s[i] == "\\" else 1
    return i + 1


def _regex(s: str, i: int) -> int:
    i, box = i + 1, False
    while s[i] != "/" or box:
        if s[i] == "\\":
            i += 1
        elif s[i] in "[]":
            box = s[i] == "["
        i += 1
    return i + 1


def _starts_regex(s: str, i: int) -> bool:
    before = s[:i].rstrip()
    return not before or before[-1] in "(,=:[!&|?{};+-*%~^<>" or bool(re.search(r"\b(return|typeof|case)$", before[-12:]))


def _scan(s: str, keys: dict, bare: list, line: int = 1) -> None:
    i = 0
    while i < len(s):
        c, at = s[i], line + s.count("\n", 0, i)
        tagged = re.search(r"(?<![\w$.])T\(?$", s[max(0, i - 3):i])
        if s.startswith("//", i):
            i = s.find("\n", i) if "\n" in s[i:] else len(s)
        elif s.startswith("/*", i):
            i = s.index("*/", i) + 2
        elif c == "/" and _starts_regex(s, i):
            i = _regex(s, i)
        elif c in "\"'":
            j = _string(s, i)
            text = s[i + 1:j - 1]
            if tagged:
                keys.setdefault(text, at)
            elif ZH.search(text):
                bare.append((at, text))
            i = j
        elif c == "`":
            key, n, i = "", 0, i + 1
            while s[i] != "`":
                if s[i] == "\\":
                    key, i = key + s[i:i + 2], i + 2
                elif s.startswith("${", i):
                    j = _close(s, i + 2)
                    _scan(s[i + 2:j], keys, bare, line + s.count("\n", 0, i))
                    key, n, i = f"{key}{{{n}}}", n + 1, j + 1
                else:
                    key, i = key + s[i], i + 1
            i += 1
            if tagged:
                keys.setdefault(key.replace("\\n", "\n").replace("\\`", "`"), at)
            elif ZH.search(key):
                bare.append((at, key))
        else:
            i += 1


def _close(s: str, i: int) -> int:
    """${ 之後對應的 }。"""
    depth = 0
    while True:
        c = s[i]
        if c in "\"'":
            i = _string(s, i)
        elif c == "`":
            i += 1
            while s[i] != "`":
                i = i + 2 if s[i] == "\\" else _close(s, i + 2) + 1 if s.startswith("${", i) else i + 1
            i += 1
        elif c == "/" and _starts_regex(s, i):
            i = _regex(s, i)
        elif c == "}" and not depth:
            return i
        else:
            depth += {"{": 1, "}": -1}.get(c, 0)
            i += 1


class _Page(HTMLParser):
    """HTML 裡的中文：文字，和使用者看得到的屬性。data-ctx 會接在後面（i18n.js）。"""
    VOID = {"meta", "link", "input", "img", "br", "hr", "path", "use", "rect", "circle"}

    def __init__(self):
        super().__init__()
        self.keys, self.stack = {}, []

    def add(self, text: str) -> None:
        ctx = next((c for _, c in reversed(self.stack) if c), None)
        if ZH.search(text):
            self.keys[text.strip() + (f"#{ctx}" if ctx else "")] = self.getpos()[0]

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        self.stack.append((tag, d.get("data-ctx")))
        for a in ("title", "aria-label", "placeholder", "alt"):
            self.add(d.get(a) or "")
        if tag in self.VOID:
            self.stack.pop()

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        while self.stack and self.stack.pop()[0] != tag:
            pass

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] not in ("script", "style"):
            self.add(data)


def used(html: str, js: str) -> tuple[dict, list]:
    page, keys, bare = _Page(), {}, []
    page.feed(read(html))
    if html == "index.html":
        page.feed(read("404.html"))  # 共用同一份英文
    _scan(read(js), keys, bare)
    return {k: v for k, v in (keys | page.keys).items() if ZH.search(k) and k not in BARE}, bare


APPS = {"閱讀頁": ("index.html", "app.js", "en.js", "EN"), "後台": ("console/index.html", "console/console.js", "console/en.js", "EN_CONSOLE")}


@pytest.mark.parametrize("html, js, words, var", APPS.values(), ids=APPS)
def test_every_sentence_has_english(html, js, words, var):
    keys, bare = used(html, js)
    en = table(words, var) | table("en.js", "EN")
    assert [f"{js}:{at} {text[:50]}" for at, text in bare if text not in BARE] == []  # 要包成 T("…") 或 T`…`
    assert [f"{at} {k}" for k, at in keys.items() if k not in en and k.split("#")[0] not in en] == []  # 要加進 en.js


def test_no_leftovers_and_values_match():
    everything = {}
    for html, js, *_ in APPS.values():
        everything |= used(html, js)[0]
    for _, _, words, var in APPS.values():
        for k, v in table(words, var).items():
            assert k in everything or k in BARE, f"沒有地方用到：{k}"
            assert set(re.findall(r"\{(\d)", v)) == set(re.findall(r"\{(\d)\}", k)), k
            assert not ZH.search(v), f"英文裡還有中文或全形標點：{v}"
            assert " · " not in v


def _messages() -> set[str]:
    """後端會讓使用者看到的訊息。f-string 的 {…} 換成 {0}、{1}。"""
    out = set()
    for f in ("main", "console", "features", "llm", "settings"):  # 備份、通知的在後台顯示，常常是狀態而不是錯誤，不逐句檢查
        src = (ROOT / f"backend/{f}.py").read_text(encoding="utf-8")
        for m in re.findall(r'(?:HTTPException\(\d+, |raise \w+\(|"msg": |\["note"\] = )f?"([^"]*)"', src):
            n = iter(range(9))
            text = re.sub(r"\{(?:[^{}]|\{[^{}]*\})*\}", lambda _: f"{{{next(n)}}}", m)
            if ZH.search(text):
                out.add(text)
    return out


def test_every_server_message_has_english():
    en = table("en.js", "EN") | table("en.js", "EN_SERVER") | table("console/en.js", "EN_CONSOLE_SERVER")
    startup = {t for t in _messages() if "AUTH_MODE=oidc" in t}  # 開不起來時印在終端機的
    assert sorted(_messages() - en.keys() - startup) == []


def test_pages_that_hide_until_translated_do_get_translated():
    """style.css 會先藏起英文介面，i18n.js 換好字才顯示：用了樣式卻沒放 i18n.js 的頁會整頁空白。"""
    for f in FRONT.rglob("*.html"):
        html = f.read_text(encoding="utf-8")
        assert "i18n.js" in html and html.index("en.js") < html.index("i18n.js") and "boot.js" in html, f.name


def test_no_text_hides_in_the_style_sheets():
    """CSS 的 content 換不了語言：要顯示的字由程式給（data-tag）。"""
    for f in FRONT.rglob("*.css"):
        if "vendor" not in f.parts:
            assert not [x for x in re.findall(r"content:([^;}]+)", f.read_text(encoding="utf-8")) if ZH.search(x)], f.name


def test_the_scanner_sees_what_it_should():
    keys, bare = {}, []
    _scan('x = T("甲"); y = `<b>${T`共 ${n + `${"}"}`} 篇`}</b>`; // 註解\nz = a ? "乙" : /丙"/.test(s); w = `丁${1}`; fooT("戊")', keys, bare)
    assert keys == {"甲": 1, "共 {0} 篇": 1} and bare == [(2, "乙"), (2, "丁{0}"), (2, "戊")]
