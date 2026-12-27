"""聊天時論文要給模型看哪些部分（docs/chat-rag.md）。

小段落適合「找」，不適合「讀」：檢索用段落定位，找到後把所在的整個小節交給模型，前後文才完整。
總量有上限（內容越多，模型越容易漏看），而且每次都說得出讀了哪幾節、哪幾頁。
"""
from __future__ import annotations

import re
import unicodedata

import httpx

from . import db, llm, retrieval, sentalign

WHOLE_MARK = "@full"  # messages.ctx 的標記：這題附的是整篇論文（不存全文，組訊息時再展開）
WHOLE = 30_000    # 論文不超過這個 token 數，問整篇的問題就送整篇
BUDGET = 8_000    # 問細節：一次最多附這麼多
SECTION = 3_000   # 一個小節最多讀這麼多；更長就讀命中處附近
SHORT = 100       # 比這短的小節（常常只有標題）併進下一節
TOP = 6           # 最多幾個小節（總量還是看 BUDGET）
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_DENSE = re.compile(r"[\u0590-\u1cff\u2e80-\ud7ff\uf900-\ufaff]")  # 一個字母就快要一個 token 的文字：中日韓、阿拉伯、印度、泰文


def tokens(text: str) -> int:
    """估 token 數（qwen4 實測英文約 3.8 字元一個、中文約 1.5 字一個），寧可高估。"""
    dense = len(_DENSE.findall(text))
    return int(dense * .7 + (len(text) - dense) / 3.6) + 1


def is_zh(paper: dict) -> bool:
    text = "".join(paper["meta"]["pages"])
    return len(_HAN.findall(text)) > .2 * max(1, len(text))


def sections(paper: dict, chunks: list[dict]) -> list[dict]:
    """依目錄把段落切成小節：[{title, a, b, page, end}]，a..b 是 chunks 的範圍（不含 b），頁碼從 0 起。
    目錄對不到內文、或切完還是一大塊，就照長度切。不含參考文獻。"""
    body = retrieval.not_refs(chunks)
    if not body:
        return []
    keys, starts, at = [retrieval.key(c["text"]) for c in body], {}, 0
    for item in paper["meta"].get("outline") or []:
        k = retrieval.key(item["title"])[:60]
        if len(k) < 4:
            continue
        near = [i for i in range(at, len(body)) if abs(body[i]["page"] - item["page"]) <= 1 and k in keys[i]]
        # 標題開頭的那段優先：「Results」這種字，前面的內文裡也常出現
        i = next((i for i in near if keys[i].startswith(k)), near[0] if near else None)
        if i is not None:
            starts.setdefault(i, []).append(item["title"].strip())  # 兩個標題落在同一段：併成一節
            at = i
    out = []
    for a, b in zip(marks := [0, *sorted(i for i in starts if i)], [*marks[1:], len(body)]):
        name = starts.get(a) or ["開頭"]
        if out and sum(tokens(c["text"]) for c in body[out[-1]["a"]:a]) < SHORT:
            out[-1] = {**out[-1], "title": f"{out[-1]['title']}，{'，'.join(name)}", "b": b}
        else:
            out.append({"title": "，".join(name), "a": a, "b": b})
    parts = []
    for s in out:  # 太長又沒有子標題的，照長度切成幾份
        size, a = 0, s["a"]
        for i in range(s["a"], s["b"]):
            n = tokens(body[i]["text"])
            if size + n > SECTION and i > a:
                parts.append({**s, "a": a, "b": i})
                a, size = i, 0
            size += n
        parts.append({**s, "a": a, "b": s["b"]})
    for s in parts:
        s["page"], s["end"], s["chunks"] = body[s["a"]]["page"], body[s["b"] - 1]["page"], body[s["a"]:s["b"]]
    return parts


def label(s: dict) -> str:
    p, e = s["page"] + 1, s["end"] + 1
    return f"{s['title']}（第 {p} 頁）" if p == e else f"{s['title']}（第 {p}–{e} 頁）"


def text_of(s: dict) -> str:
    """一節的原文，換頁處標 [p.N]，模型才標得出正確頁碼。"""
    out, page = [], None
    for c in s["chunks"]:
        if c["page"] != page:
            page = c["page"]
            out.append(f"[p.{page + 1}]")
        out.append(c["text"])
    return "\n".join(out)


def _around(s: dict, idx: int, budget: int) -> dict:
    """一節裡以 idx 那段為中心、不超過 budget 的部分（至少那一段）。"""
    cs = s["chunks"]
    a = b = next(i for i, c in enumerate(cs) if c["idx"] == idx)
    while True:
        wider = [(x, y) for x, y in ((a, b + 1), (a - 1, b)) if x >= 0 and y < len(cs)
                 and sum(tokens(c["text"]) for c in cs[x:y + 1]) <= budget]
        if not wider:
            break
        a, b = wider[0]
    part = cs[a:b + 1]
    return {**s, "chunks": part, "page": part[0]["page"], "end": part[-1]["page"]}


async def look(paper: dict, query: str, sent: str = "", budget: int = BUDGET) -> list[dict]:
    """找到和 query 相關的小節，依閱讀順序回傳；sent 裡已經有的不重送。"""
    chunks = db.load_chunks(paper["id"])
    parts = sections(paper, chunks)
    hits = await retrieval.search(paper["id"], query, k=12, ranked=True)
    picked, used = {}, 0
    for h in hits:
        i = next((i for i, s in enumerate(parts) if any(c["idx"] == h["idx"] for c in s["chunks"])), None)
        if i is None or i in picked or len(picked) == TOP:
            continue
        s = parts[i]
        n = tokens(text_of(s))
        if n > budget:  # 上下文小的模型放不下整節：讀命中處附近
            s = _around(s, h["idx"], budget)
            n = tokens(text_of(s))
        if text_of(s) in sent or (picked and used + n > budget):
            continue
        picked[i], used = s, used + n
    return [picked[i] for i in sorted(picked)]


def render(found: list[dict]) -> str:
    return "\n\n".join(f"【{label(s)}】\n{text_of(s)}" for s in found)


# ---------- 引用：檢查與定位 ----------
_ONE = r"(?:p\.?\s*)?(\d+)(?:\s*[–-]\s*(?:p\.?\s*)?(\d+))?"
_GROUP = re.compile(rf"\[(?=p){_ONE}(?:\s*[,、，;；]\s*{_ONE})*\]", re.I)
_CITE = re.compile(r"\[p\.(\d+)(?:–(\d+))?\]")


def _tidy(answer: str) -> str:
    """[p.1, p.2–3] → [p.1][p.2–3]。前端 md() 用同樣的規則拆成連結，兩邊的順序要一致。"""
    return _GROUP.sub(lambda m: "".join(f"[p.{a}–{b}]" if b else f"[p.{a}]" for a, b in re.findall(_ONE, m.group(), re.I)), answer)


_NUM = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*")
_THOUSANDS = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+")


def _nums(text: str) -> set[str]:
    """值得核對的數字：小數、百分比、三位數以上。1、2 這種到處都有，對不出東西。
    寫法統一成 1234.5：「73,9」是德文、葡萄牙文的小數（LaTeX 寫成 73{,}9），「1,234」是千分位，阿拉伯、印度的數字符號換成 0–9。"""
    text = text.replace("{,}", ",").translate({0x66B: ".", 0x66C: ",", 0x66A: "%"})
    text = re.sub(r"[^\D0-9]", lambda m: str(unicodedata.digit(m.group())), text)
    out = set()
    for m in _NUM.finditer(text):
        n = m.group()
        n = n.replace(",", ".") if n.count(",") == 1 and "." not in n and not _THOUSANDS.fullmatch(n) else n.replace(",", "")
        if "." in n or len(n) >= 3 or text[m.end():m.end() + 2].strip()[:1] in ("%", "％"):
            out.add(n)
    return out


def _claimed(text: str) -> set[str]:
    """回答裡的數字。法文和很多中文期刊的千分位是空白：「34 900」要接起來。"""
    return _nums(re.sub(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u2009\u202f]\d{3})+(?!\d)", lambda m: re.sub(r"\s", "", m.group()), text))


def _printed(text: str) -> set[str]:
    """論文裡的數字。空白可能是千分位，也可能是表格的兩欄，兩種讀法都算有。"""
    return _nums(text) | _claimed(text)


def _there(n: str, have: set[str]) -> bool:
    """德文的千分位是句點：「34.900」也可能是 34900。"""
    return n in have or bool(re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3})+", n)) and n.replace(".", "") in have


def check(paper: dict, answer: str) -> list[dict]:
    """回答裡標了頁碼的句子，數字在那一頁找不到的列出來：[{i, page, nums, on}]。
    i＝第幾個引用（從 0 起），on＝這些數字其實在哪幾頁（空的＝整篇的文字都找不到，可能來自圖片，也可能是編的）。
    只核對數字：意思對不對程式判斷不了，不假裝可以。"""
    pages = [_printed(re.sub(r"(?<=\d)\s*,\s*(?=\d{3})", "", t)) for t in paper["meta"]["pages"]]
    answer, out, start, last = _tidy(answer), [], 0, ""
    for i, m in enumerate(_CITE.finditer(answer)):
        lead = answer[start:m.start()]
        cut = max((x.end() for x in re.finditer(r"[。！？।॥؟۔\n]|[.!?]\s", lead)), default=0)
        claim, p = _CITE.sub("", lead[cut:]), int(m.group(1)) - 1
        last = claim = claim if claim.strip(" ，、；") else last  # 連著標的 [p.3][p.5] 是同一句
        start = m.end()
        want = _claimed(claim)
        near = _CITE.findall(re.split(r"[^\[\]p.\d\s–]", answer[m.end():])[0])  # 同一句後面還標了別頁：合起來算
        have = set().union(*(s for a, b in [m.groups(), *near] for s in pages[max(0, int(a) - 1):int(b or a)]))
        lost = {n for n in want if not _there(n, have)}
        if lost:
            out.append({"i": i, "page": p + 1, "nums": sorted(lost), "on": [q + 1 for q, s in enumerate(pages) if all(_there(n, s) for n in lost)]})
    return out


SURE = .2  # 一句的分數（排序模型 0–1，數字全對再加 2）低於這個就只亮整段。換排序模型要重量：eval/locate_eval.py


def _lines(text: str) -> list[str]:
    """一段裡可以當依據的句子，表格一列算一句。標題、編號不算：挑錯的有一半是挑到它們。"""
    text = re.sub(r"\n(?=[a-z])", " ", text)  # 換欄時斷在半句的接回來
    out = [part[a:b] for part in text.split("\n") for a, b in sentalign.split_tr(part, [])]
    return [s for s in out if len(s) >= 25 or " | " in s or len(s) > 8 and s[-1] in ".。!?！？"]


async def locate(paper: dict, page: int, claim: str) -> tuple[list[list[float]], str]:
    """點引用時要亮出的地方：那一頁裡和這句話最像的段落（座標 0–1），和段落裡最像的那一句。
    沒有哪一句特別像就給空字串，只亮整段。論文是英文、回答是中文也比得出來。"""
    chunks = [c for c in db.load_chunks(paper["id"]) if c["page"] == page]
    if not chunks:
        return [], ""
    lines = [(i, s) for i, c in enumerate(chunks) for s in _lines(c["text"])]
    texts, want, sims = [c["text"] for c in chunks] + [s for _, s in lines], _claimed(claim), None
    score = [2.0 * sum(_there(n, s) for n in want) / len(want) if want else 0.0 for s in map(_printed, texts)]
    for docs in (texts, texts[:len(chunks)]):  # 段和句一起問，只連一次；有的服務一次收不了這麼多，就只問段
        try:  # 重新排序看得懂整句話，比向量準（實測亮對 96% 比 86%）
            sims = await llm.rerank(claim, docs)
        except httpx.HTTPStatusError:
            continue
        except Exception:  # 連不上就用向量，再不行只靠數字
            pass
        break
    if not sims:
        sims = await retrieval.similar(paper["id"], claim, chunks)
    for i, x in enumerate(sims if sims is not None else ()):
        score[i] += float(x)
    best = max(range(len(chunks)), key=score.__getitem__)
    if score[best] <= 0:
        return [], ""
    sure, line = max(((x, s) for x, (i, s) in zip(score[len(chunks):], lines) if i == best), key=lambda t: t[0], default=(0, ""))
    return chunks[best]["bbox"], line if sure >= SURE else ""


def receipt(paper: dict, ctxs: list[str], answer: str) -> dict:
    """給前端：這次讀了哪裡，以及對不上的引用。ctxs＝模型這一題看得到的全部，含前面幾題還留著的。"""
    text = "\n".join(c or "" for c in ctxs)
    parts = re.findall(r"^【(.+?（第 [\d–]+ 頁）)】$", text, re.M)
    parts += [f"正在看的整頁（第 {n} 頁）" for n in re.findall(r"^使用者目前所在頁面：\n=== 第 (\d+) 頁", text, re.M)]
    parts = sorted(dict.fromkeys(parts), key=lambda t: int(re.findall(r"（第 (\d+)", t)[-1]))
    if "從頭到尾各部分的重點：" in text:
        parts.insert(0, "全文各部分的重點")
    return {"read": {"whole": WHOLE_MARK in ctxs, "pages": paper["meta"]["num_pages"], "parts": parts}, "doubt": check(paper, answer)}
