"""展示頁的資料會公開：不能有私人內容，用到的檔案要都在，每種語言都要有一整套。"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEMO = Path(__file__).parent.parent / "demo"
COMMON = json.loads((DEMO / "data.json").read_text(encoding="utf-8"))
LANGS = json.loads(COMMON["GET /api/me/llm"]["body"])["langs"]
HAN = re.compile("[\u3400-\u9fff]")
said = lambda body: "".join(json.loads(x[6:]).get("t", "") for x in body.split("\n\n") if x.startswith("data: {"))  # noqa: E731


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


# 只給 demo.js 要用的東西。沒有 Service Worker、Cache，也沒有 localStorage；/api/ 的請求漏接就會讀不到檔案而失敗
PAGE = r"""
const fs = require("fs"), on = {}, asked = [], soon = setImmediate, Req = Request;
Object.defineProperty(globalThis, "navigator", { value: { languages: ["zh-TW"] } });
Object.assign(globalThis, {
  window: globalThis, location: new URL("https://x.github.io/lantern/?lang=ja&fbclid=1"), history: { replaceState: (a, b, u) => { location = new URL(u, location); } },
  addEventListener: (name, f) => { on[name] = f; }, setTimeout: (f) => soon(f), Request: class extends Req { constructor(u, o) { super(new URL(u, location), o); } },
  UI: "zh", sendChat() {}, pickLang() {}, pdfjsLib: { getDocument: (o) => o }, document: { head: { insertAdjacentHTML() {} }, body: { insertAdjacentHTML() {} } },
  fetch: async (f, o) => { const part = o.headers?.get?.("range"); asked.push([f, part]); return part && asked.filter((x) => x[1]).length < 3 ? new Response("", { status: 503 }) : new Response(fs.readFileSync(f)); },  // 小段前兩次都失敗
});
(0, eval)(fs.readFileSync("demo.js", "utf8"));
(async () => {
  const P = "/api/papers/ea7437443423", get = async (u) => (await fetch(u)).json(), out = { url: location.href, lang: (await get("/api/me/llm")).target_lang };
  [out.question] = await get(`${P}/suggestions`);
  const ask = (signal) => fetch(`${P}/chat`, { method: "POST", body: JSON.stringify({ question: out.question, page: 0 }), signal });
  out.chat = await (await ask()).text();
  const stop = new AbortController(), reader = (await ask(stop.signal)).body.getReader(); await reader.read(); stop.abort(); out.stop = await reader.read().catch((e) => e.name);
  const img = { tagName: "IMG", src: `https://x.github.io${P}/thumb.png?big=1` }; await on.error({ target: img }); out.img = img.src;
  out.got = (await (await fetch(`${P}/pdf`, { headers: { Range: "bytes=0-9" } })).arrayBuffer()).byteLength; out.pdf = asked.at(-1);
  on.DOMContentLoaded(); out.open = pdfjsLib.getDocument({ url: "x" });
  await fetch("/api/me/llm", { method: "PUT", body: JSON.stringify({ target_lang: "Deutsch" }) }); out.picked = (await get("/api/me/llm")).target_lang;
  console.log(JSON.stringify(out));
})();
"""


@pytest.mark.skipif(not shutil.which("node"), reason="要有 node")
def test_the_page_answers_by_itself():
    """iPhone 上 LINE、Facebook、Threads 內建的瀏覽器沒有 Service Worker，展示頁不能靠它。"""
    out = json.loads(subprocess.run(["node", "-e", PAGE], cwd=DEMO, capture_output=True, encoding="utf-8", check=True, timeout=60).stdout)
    ja = json.loads((DEMO / "lang" / "ja.json").read_text(encoding="utf-8"))
    assert out["url"] == "https://x.github.io/lantern/" and out["lang"] == LANGS["ja"] and out["picked"] == LANGS["de"]
    assert said(out["chat"]) == said(next(v["body"] for k, v in ja.items() if "/chat " in k and out["question"] in k)) and out["chat"].endswith("[DONE]\n\n")
    assert out["stop"] == "AbortError"
    assert (DEMO / out["img"]).exists()
    assert out["pdf"] == ["files/ea7437443423-pdf.pdf", "bytes=0-9"] and out["got"] == (DEMO / out["pdf"][0]).stat().st_size
    assert out["open"]["url"] == "x" and out["open"]["disableStream"]  # 不然 Chrome 要等整份 PDF 下載完才畫得出第一頁


@pytest.mark.skipif(not shutil.which("sh"), reason="要有 sh")
def test_the_built_page_loads_the_demo_and_has_a_picture_for_shared_links(tmp_path):
    subprocess.run(["sh", "demo/build.sh", tmp_path.as_posix()], cwd=DEMO.parent, check=True, timeout=60)
    head = (tmp_path / "index.html").read_text(encoding="utf-8").split("</head>")[0]
    assert head.count('<script src="demo.js">') == 1 and head.index("demo.js") < head.index("boot.js")
    assert head.count('property="og:image"') == 1
    picture = re.search(r'property="og:image" content="https://frog8174\.github\.io/lantern/([^"]+)"', head)[1]  # 要寫完整網址，App 才抓得到
    assert 10_000 < (tmp_path / picture).stat().st_size < 300_000
