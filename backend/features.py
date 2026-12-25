"""每個功能 = 一段提示詞（prompts.py）+ 要給模型看的上下文（這裡）。

Moonlight 的「Context-aware」其實就是：不只丟你選的那句話，
還附上論文標題、摘要、所在頁面的前後文，模型才知道這個術語在這篇裡的意思。
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import re
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter
from contextlib import aclosing
from typing import AsyncIterator

import httpx

from . import config, crypto, db, lang, llm, prompts, reading, retrieval
from .pdf_parse import find_text_rects


def _ctx_tokens() -> int:
    return llm.current_cfg()["context_tokens"]


_est_tokens = reading.tokens


def _pages_text(paper: dict, pages: range) -> str:
    out = []
    for p in pages:
        if 0 <= p < len(paper["meta"]["pages"]):
            out.append(f"=== 第 {p + 1} 頁 ===\n{paper['meta']['pages'][p]}")
    return "\n\n".join(out)


def _header(paper: dict) -> str:
    m = paper["meta"]
    return f"論文標題：{m['title']}\n摘要：{m['abstract'] or '（未偵測到）'}"


def full_text_fits(paper: dict) -> bool:
    total = sum(_est_tokens(p) for p in paper["meta"]["pages"])
    return total < _ctx_tokens() * 0.6  # 留 40% 給問題與回答


def _room() -> int:
    """這個模型一次最多放多少論文內容；上下文小的模型（自架 8k、32k）也要留位置給問題與回答。"""
    return int(_ctx_tokens() * 0.6)


def _whole_ok(paper: dict) -> bool:
    return sum(_est_tokens(p) for p in paper["meta"]["pages"]) <= min(reading.WHOLE, _room())


def local_context(paper: dict, page: int) -> str:
    """選字解釋用：標題 + 摘要 + 所在頁與前後一頁。"""
    return _header(paper) + "\n\n" + _pages_text(paper, range(page - 1, page + 2))


# ---------------- 選字：解釋 / 翻譯 ----------------
def _history_block(history: str) -> str:
    """接續對話時附上先前的問答；太長只留最後一段（最近的對話最相關）。"""
    return f"\n\n先前針對這段的對話（請接續）：\n{history[-6000:]}" if history.strip() else ""


def explain_messages(paper: dict, selection: str, page: int, question: str = "", history: str = "") -> list:
    ask = f"使用者的提問：{question}" if question else "請解釋這段。"
    return [
        {"role": "system", "content": prompts.system("explain")},
        {"role": "user", "content":
            f"{_fence(paper, local_context(paper, page))}\n\n"
            f"使用者在第 {page + 1} 頁選取了這段：\n{_fence(paper, selection)}{_history_block(history)}\n\n{ask}"},
    ]


def translate_messages(paper: dict, selection: str) -> list:
    """選取的段落或整頁都用這個。"""
    return [
        {"role": "system", "content": prompts.system("translate")},
        {"role": "user", "content": f"背景，不用翻：這是論文 {_fence(paper, paper['meta']['title'])}\n\n要翻譯的段落：\n{_fence(paper, selection)}"},
    ]


# ---------------- 對照翻譯：逐段翻譯，疊回原文位置 ----------------
_MARK_RE = re.compile(r"<<([^<>]+)>>")


def _bare(mark: str) -> str:
    """比對標記用：模型會把連字（ﬁ）拆開、改大小寫和標點。"""
    return re.sub(r"\W+", "", unicodedata.normalize("NFKC", mark)).casefold()


def _translatable(text: str) -> bool:
    """頁碼、公式、名稱（CNN、AlexNet、DINOv2-LoRA）、單位不翻，保留原文：至少要有一個普通的字。"""
    return bool(re.search(r"(?<![A-Za-z])(?:[A-Z][a-z]{2,}|[a-z]{4,})(?![A-Za-z])", text))


_AGAIN_RE = re.compile(r"(\S{2,20}?)\1{3,}|([一-鿿])\2{2,}")
_LOOP_RE = re.compile(r"([^\W\d_]\S{0,19}?)\1{19,}$")


def _stuck(tr: str, text: str) -> bool:
    """模型卡住，一直重複同幾個字。原文本來就這樣的（目錄的點點）不算。"""
    return bool(_AGAIN_RE.search(tr)) and not _AGAIN_RE.search(text)


def _from_next_door(tr: str, text: str) -> bool:
    """譯文裡有不是出自自己原文的年份、數值，或原文有、譯文一個都沒有：模型併掉一段之後錯位了，寫的是隔壁那段。"""
    tr, text = (re.sub(r"\[[\d\s,،、;；–-]+\]", " ", t) for t in (tr, text))  # 文獻編號的逗號會被當成千分位
    said, own = reading._claimed(tr), reading._printed(text)
    return not all(reading._there(n, own) for n in said) if said else bool(own)


_ASIDE_RE = re.compile(r"""\([^()]*\)|（[^（）]*）|\[[^\[\]]*\]|「[^「」]*」|"[^"]*"|“[^“”]*”|«[^«»]*»|https?://\S+|\S+@\S+""")
_LONE_RE = re.compile(r"(?<![A-Za-zÀ-ɏ./_])(?<![\x00-ɏ]-)(?<![A-Za-z] )[a-z]{4,}(?![A-Za-zÀ-ɏ/_-]|\.\w| [A-Za-z])")
_ENGLISH_RE = re.compile(r"\b(?:respectively|could|would|should|which|however|therefore|those|their|another|many)\b", re.I)


def _mixed(tr: str) -> bool:
    """譯文裡夾著沒翻的英文字（「改進could增進」），或韓文、中文裡冒出假名。括號和引號裡附的原文、好幾個字連成的名稱不算。"""
    tr = _ASIDE_RE.sub(" ", tr)
    letters = [c for c in tr if c.isalpha()]
    other = [c for c in letters if c > "ɏ"]
    kana, hangul = (sum(a <= c <= z for c in other) for a, z in ("ぁヺ", "가힣"))
    if kana and (hangul or kana < len(other) * .1):  # 日文不會有韓文字，假名至少占一成
        return True
    # 德文、西文用的也是這些字母，只能認英文才有的字
    return bool(_ENGLISH_RE.search(tr) or len(other) > len(letters) * .2 and _LONE_RE.search(tr))


async def stream_block_translation(paper: dict, blocks: list[dict]) -> AsyncIterator[dict]:
    """把一頁的文字區塊分批翻譯，每翻完一段就 yield {"i": 區塊序號, "tr": 譯文}。已經有譯文的不再翻。

    要模型照 <<標記>> 逐段輸出（比要它輸出 JSON 穩定：譯文裡有引號、反斜線也不會壞），
    邊串流邊切：看到下一個標記就代表上一段翻完了。
    """
    # 標記 → 哪幾塊。段落的標記是編號；格子和標籤用自己的字，因為又短又多，模型併掉兩格之後，後面全部錯一位也看不出來
    # （真的發生過：68 格的表錯了 34 格）。一樣的標籤只翻一次
    todo: dict[str, list[int]] = {}
    for i, b in enumerate(blocks):
        if not b.get("tr") and _translatable(b["text"]):
            todo.setdefault(re.sub(r"<[^<>]*>|[<>]", "", b["text"]).strip() or str(i) if b.get("cell") else str(i), []).append(i)
    text = lambda tag: blocks[todo[tag][0]]["text"]
    cell = lambda tag: bool(blocks[todo[tag][0]].get("cell"))
    batches, size = [], 0
    for tag in sorted(todo, key=cell):  # 段落和標籤分開送；每批約 2500 字元，譯文才不會超過 max_tokens
        if not batches or size + len(text(tag)) > 2500 or cell(tag) != cell(batches[-1][0]):
            batches.append([])
            size = 0
        batches[-1].append(tag)
        size += len(text(tag))

    # 標籤太短，看不出是哪個領域的字（「Instance」有三分之一翻成「執行緒」）：連同這一頁的圖說一起給
    captions = " ".join(b["text"] for b in blocks if not b.get("cell") and re.match(r"(?:fig|tab)(?:ure|le|\.)?\s*\d", b["text"], re.I))[:600]
    queue: asyncio.Queue = asyncio.Queue()
    english = lang.code(llm.current_cfg()["target_lang"]) == "en"
    again: set[str] = set()  # 有寫、但不能用的（卡住、夾著英文）：只重問它自己，而且溫度調高，不然多半又卡在同一個地方

    async def ask(tags: list[str], **kw) -> AsyncIterator[str]:
        src = "\n\n".join(f"<<{t}>> {text(t)}" for t in tags)
        about = f"\n背景，不用翻：這些字出自 {_fence(paper, captions)}" if captions and cell(tags[0]) else ""
        tail, fresh = "", 0
        async with aclosing(llm.stream_chat([
            {"role": "system", "content": prompts.system("blocks")},
            {"role": "user", "content": f"背景，不用翻：這是論文 {_fence(paper, paper['meta']['title'])}{about}\n\n要翻譯的段落：\n{_fence(paper, src)}"},
        ], task="translate", max_tokens=4096, **kw)) as stream:
            async for piece in stream:
                yield piece
                tail, fresh = (tail + piece)[-400:], fresh + len(piece)
                if fresh > 40:  # 每 40 個字看一次
                    fresh = 0
                    if _LOOP_RE.search(tail):  # 「鈴鈴鈴鈴…」：不等它寫到字數上限
                        return

    async def put(tag: str, tr: str, alone: bool = False) -> bool:
        if cell(tag) and (m := re.search(r"\s*[(（\[]([^()（）\[\]]+)[)）\]]\s*$", tr)) and _bare(m[1]) == _bare(tag):
            tr = tr[:m.start()]  # 「백본(Backbone)」：格子裡放不下附的原文，字會縮到看不清楚
        if not tr.strip() or not alone and _from_next_door(tr, text(tag)):  # 只有標記沒有內容、錯位，都算漏
            return False
        if _stuck(tr, text(tag)):
            again.add(tag)
            return False
        for i in todo[tag]:
            await queue.put({"i": i, "tr": tr.strip()})
        if not alone and not cell(tag) and not english and _mixed(tr):  # 先給看，重問有結果才換掉
            again.add(tag)
            return False
        return True

    async def one(tag: str) -> None:
        """只送一段：不可能併錯，沒寫標記也知道是哪一段。卡住就再問，最多三次。"""
        for _ in range(3):
            said, i, mark = "".join([x async for x in ask([tag], **({"temperature": .8} if tag in again else {}))]).strip(), todo[tag][0], ""
            # 沒照標記寫的時候，常常自己加一行標題，或把標記寫壞（「>>17 」）
            out = "" if _MARK_RE.search(said) else re.sub(rf"^(?:#+ [^\n]*\n+|[<>]+\s*{i}\s*>*\s*|{i}\s*>+\s*)", "", said)
            for m in _MARK_RE.finditer(said):  # 標記偶爾寫兩次，或寫完又自己改一份：留最後那份
                mark, out = m[1], _MARK_RE.split(said[m.end():])[0].strip() or out
            # 標籤還會只回翻好的標記（「<<健康植株 (0.98)>>」）
            if await put(tag, mark if not out and cell(tag) and _bare(mark) != _bare(tag) else out, alone=True) or tag not in again:
                return

    async def several(batch: list[str]) -> list[str]:
        """整批問一次，收到一段就送出一段。回傳漏掉的。"""
        tags, buf, got = {_bare(t): t for t in batch}, "", set()

        async def take(mark: str, tr: str) -> None:
            if (t := tags.get(_bare(mark))) and await put(t, tr):  # 標記是模型寫的，不是這一批的不收
                got.add(t)
        async for piece in ask(batch):
            buf += piece
            marks = list(_MARK_RE.finditer(buf))
            if len(marks) >= 2:  # 倒數第二個標記之前的段落都完整了
                for a, b in zip(marks, marks[1:]):
                    await take(a.group(1), buf[a.end(): b.start()])
                buf = buf[marks[-1].start():]
        last = ""
        if m := _MARK_RE.match(buf.strip()):
            await take(m[1], buf.strip()[m.end():])
            last = tags.get(_bare(m[1]), "")
        if _LOOP_RE.search(buf) and last in batch:  # 卡在這一段就停了，後面的還沒輪到：再整批問
            at = batch.index(last) + 1
            return [t for t in batch[:at] if t not in got] + (await several(batch[at:]) if batch[at:] else [])
        return [t for t in batch if t not in got]

    async def run(batch: list[str]):
        try:
            if config.LLM_MOCK:
                for t in batch:
                    await put(t, f"（MOCK 譯文）{text(t)[:60]}", alone=True)
                return
            # 模型偶爾把兩段併成一段、提早停，或整批不照格式寫（中文很少，其他語言約 1.5%）：漏掉的重翻
            lost = await several(batch)
            if len(lost) > 3 and cell(lost[0]):
                lost = await several(lost)  # 標籤一次就是幾十個，先再整批問一次
            # 剩下的單獨問。漏掉的段落連同前面那段，因為可能併在那裡
            await asyncio.gather(*(one(t) for t, after in zip(batch, [*batch[1:], None]) if t in lost or after in lost and after not in again and not cell(t)))
        except Exception as e:
            await queue.put({"error": llm.explain(e)})
        finally:
            queue.put_nowait(None)

    # 各批同時送：vLLM 會把並行請求合併計算，比一批接一批快
    tasks = [asyncio.create_task(run(b)) for b in batches]
    done = 0
    try:
        while done < len(tasks):
            item = await queue.get()
            if item is None:
                done += 1
            else:
                yield item
    finally:  # 使用者離開這一頁：還在翻的也停，把模型的位子讓出來
        for t in tasks:
            t.cancel()


# ---------------- 圖片 / 公式截圖解釋（需要視覺模型）----------------
async def align_span(src: str, dst: str, quote: str) -> str:
    """quote 是 src 裡的一段；回傳 dst 裡意思對應的那段，必須是 dst 的子字串，否則回空字串（呼叫端改標整段）。"""
    if config.LLM_MOCK:
        return dst[: max(1, len(dst) // 3)]
    msgs = [
        {"role": "system", "content": prompts.system("align")},
        {"role": "user", "content": f"A：\n{src}\n\nB：\n{dst}\n\n引文：\n{quote}"},
    ]
    try:
        out = await llm.complete(msgs, task="align", temperature=0.0)
    except Exception:
        return ""
    out = out.strip().strip("\"'「」“”")
    return out if out and out in dst else ""


def image_messages(paper: dict, image_data_url: str, page: int, question: str, history: str = "") -> list:
    ask = f"使用者的提問：{question}" if question else "請解釋這張圖或公式。"
    return [
        {"role": "system", "content": prompts.system("vision")},
        {"role": "user", "content": [
            {"type": "text", "text": f"{_fence(paper, local_context(paper, page))}\n\n使用者框選了第 {page + 1} 頁的這個區域。"
                                     f"{_history_block(history)}\n\n{ask}"},
            {"type": "image_url", "image_url": {"url": image_data_url}},
        ]},
    ]


# ---------------- 聊天：看問題決定讀哪裡（docs/chat-rag.md、reading.py）----------------
FULL = reading.WHOLE_MARK


def _expand(paper: dict, ctx: str) -> str:
    return "整篇論文：\n\n" + _pages_text(paper, range(paper["meta"]["num_pages"])) if ctx == FULL else ctx


def _fence(paper: dict, text: str) -> str:
    """把論文內容圈起來，模型才分得出哪些是要求、哪些是內文。代碼由伺服器的密鑰算出來：
    寫論文的人猜不到；同一篇每次一樣，模型服務的快取才用得上。"""
    tag = "資料-" + hmac.new(crypto.session_secret().encode(), paper["id"].encode(), "sha256").hexdigest()[:8]
    # 內文裡假的標籤：翻譯時會害模型漏掉前半頁（實測 7/8）。data- 是英文提示詞的寫法（english.py）
    text = re.sub(r"</?資料-[^<>\n]*>?|</?data-[0-9a-f]{8}>?", "", text)
    return f"<{tag}>\n{text}\n</{tag}>"


def _turn(paper: dict, ctx: str, question: str) -> str:
    if not ctx:
        return question
    text, hint, rest = _expand(paper, ctx).partition("（依前面的對話，這題問的是：")
    return f"{_fence(paper, text.strip())}\n\n{hint}{rest}\n\n問題：{question}"


async def plan_question(history: list[dict], question: str, zh: bool = False) -> dict:
    """追問改寫＋分流：{"query": 補完主詞的英文檢索句, "scope": "local" | "global"}。失敗就用原句、當 local。"""
    recent = "\n".join(f"{'使用者' if m['role'] == 'user' else '助理'}：{m['content'][:400]}" for m in history[-4:])
    try:
        out = await llm.complete_json([
            {"role": "system", "content": prompts.system("plan", qlang="中文（用論文的字體）" if zh else "英文")},
            {"role": "user", "content": f"最近的對話：\n{recent or '（無）'}\n\n新問題：{question}"}], task="query", max_tokens=300)
    except Exception as e:
        logging.getLogger("lantern.chat").warning("plan failed: %s: %s", type(e).__name__, e)
        out = None
    if not isinstance(out, dict) or not isinstance(out.get("query"), str) or not out["query"].strip():
        return {"query": question, "scope": "local"}
    return {"query": out["query"], "scope": "global" if out.get("scope") == "global" else "local"}


KEEP = 2  # 最近幾題附的原文留在對話裡；更早的只留問答，內容才不會越積越多


async def new_context(paper: dict, history: list[dict], question: str, page: int | None,
                      strategy: str | None = None) -> str:
    """這一題要附上的內容（存進 messages.ctx）。問整篇就讀整篇（太長就讀逐章重點），問細節就讀相關的完整小節。"""
    sent = "\n".join((m.get("ctx") or "") for m in [m for m in history if m["role"] == "user"][-KEEP:])
    if FULL in sent:
        return ""  # 整篇還在前面
    if (strategy or config.CHAT_CONTEXT) == "full" and full_text_fits(paper):
        return FULL
    budget = min(reading.BUDGET, _room() // 2)
    if sum(reading.tokens(t) for t in paper["meta"]["pages"]) <= budget:
        return FULL
    plan = await plan_question(history, question, zh=reading.is_zh(paper))
    parts = []
    if plan["scope"] == "global":
        if _whole_ok(paper):
            return FULL
        digest = await _digest(paper)
        if digest not in sent:
            parts.append("從頭到尾各部分的重點：\n" + digest)
    found = await reading.look(paper, plan["query"], sent, budget)
    if found:
        parts.append("相關小節：\n" + reading.render(found))
    here = _pages_text(paper, range(page, page + 1)) if page is not None else ""
    if here and here not in sent:  # 使用者正在看的那頁也附上
        parts.append("使用者目前所在頁面：\n" + here)
    if history and plan["query"] != question:  # 「它的準確度如何」：把判斷出來的「它」也告訴作答的模型，不然常猜錯
        parts.append(f"（依前面的對話，這題問的是：{plan['query']}）")
    return "\n\n".join(parts)


LOOKS = 2  # 附的小節不夠時，最多再找幾次
# 「@」剛好是最後一個字時，還不知道是不是指令。模型偶爾漏寫「找」：一行開頭的「@ 幾個字」也算，但 BibTeX 和程式碼（@article{、@dataclass）不算
_MORE = re.compile(r"@(?:\Z|(?:找|find\b)\s*[:：]?\s*([^\n]*))|(?<=\n)@(?![\w.]*[{(\n])([^\n]+)")
_NO_MORE = "\n（已經找過了，沒有更多相關小節。用現有內容回答；真的沒有，就說讀過的小節沒有提到。這次不要再寫 @找。）"
_GO_ON = "（系統已經補上相關小節。接著寫還沒答完的部分，不要重複已經寫過的。）"
_STOP = re.compile(r"[。！？।॥؟۔\n]|(?<!\d)[.!?]\s")  # 「4. 」是編號，不是句尾
_ABSENT = re.compile(r"(?:[沒没]有?|未)(?:有|能|曾|明確|明确|直接|具體|具体|進一步|进一步|特別|特别)*"
                     r"(?:提到|提及|說明|说明|交代|給出|给出|寫到|写到|寫明|写明|記載|记载|報告|报告)"
                     r"|\bnot (?:mention|report|specif|stat|provid|includ|describ)"
                     # 其他語言：照模型實際的寫法整理的（22 種語言各問三題，docs/languages.md）
                     r"|触れ[^。]{0,8}(?:ない|ません)|(?:言及|記載|記述|説明|報告)[^。]{0,12}(?:ない|ません|ありません|なし)"
                     r"|(?:언급|명시|보고|기재|설명|정보)[^.\n]{0,14}(?:없|않)"
                     r"|\bn(?:o|on|ão) (?:se |è |sono |viene |vengono |é |são |está |están )?(?:\*\*)?(?:menc|menz|espec|specif|inform|report|relat|indic|proporc|fornisc|conti?en|describ|descriv|descrev)"
                     r"|\bn(?:e |['’])[\w ]{0,14}(?:mention|précis|indiqu|rapport|contien|fourni)[\w ]*(?:pas|aucun)|n['’]est pas (?:mention|précis|indiqu)"
                     r"|\b(?:erwähn|enthal|nenn|lief)\w* (?:\*\*)?(?:kein|nicht)|\bnicht (?:erwähn|genannt|angegeb|beschrieb|berichtet)"
                     r"|\b(?:niet|geen)\b[^.\n]{0,40}(?:vermeld|genoemd|beschreven|informatie)|\bvermeld\w* (?:\*\*)?(?:geen|niet)"
                     r"|\bnie (?:wspom|poda|zawier|mention|okreś|opis)|\bbrak (?:informacji|wzmianki)|żadnej wzmianki"
                     r"|\bне (?:упом|указ|сообщ|привод|содерж|опис|згад|зазнач|вказ|навед|міст)|\bнет (?:упомин|информац|сведен|данн)|\bнема[єе]? (?:згад|інформац)"
                     r"|(?:bilgi|söz|bahis)[^.\n]{0,24}(?:veril|edil)m(?:e[mdzy]|iyor)|(?:belirtil|bahsedil|veril)m(?:e[mdzy]|iyor)|yer alm(?:a[mdzy]|ıyor)"
                     r"|(?:لا|لم) (?:ت|ي)ذكر|لا توجد (?:أي )?(?:معلومات|إشارة)|غير مذكور|اشاره[\u200c ]?(?:ای)?[^.\n]{0,120}(?:نشده|نمی)|ذکر نشده"
                     r"|(?:אינ\w*|לא|אין) (?:מוזכר|מזכיר|מצוין|צוין)|उल्लेख (?:नहीं|नही)|(?:जानकारी|उल्लेख)[^।\n]{0,20}नहीं|উল্লেখ (?:করা হয়নি|নেই)|কোনো (?:তথ্য|উল্লেখ)"
                     r"|\btidak (?:menyebut|disebut|dilapor|dijelas|mencantum|ada\*{0,2} (?:informasi|keterangan))|không (?:đề cập|nêu|nhắc|có (?:bất kỳ )?thông tin)|ไม่(?:ได้|มี)?(?:การ)?(?:กล่าวถึง|ระบุ)", re.I)


def _gate(text: str, done: bool) -> tuple[str, str, str]:
    """還沒再找過時，一句一句放行。回傳（可以顯示的, 句子還沒完先留著的, 說「沒提到」的那句）。"""
    at = 0
    for end in [*(m.end() for m in _STOP.finditer(text)), *([len(text)] if done else [])]:
        if _ABSENT.search(text, at, end):
            return text[:at], "", text[at:end]
        at = end
    return text[:at], text[at:], ""


async def _missing(paper: dict, question: str, absent: str) -> str:
    """說沒提到的是什麼：只拿缺的那部分去找。整題一起找，會一直找到已經讀過的地方。"""
    qlang = "中文（用論文的字體）" if reading.is_zh(paper) else "英文"
    try:
        return await llm.complete([
            {"role": "system", "content": prompts.system("keywords", qlang=qlang)},
            {"role": "user", "content": f"問題：{question}\n\n回答裡說沒提到的那句：「{absent.strip()}」"}],
            task="query", max_tokens=60, temperature=0.0) or question
    except Exception as e:
        logging.getLogger("lantern.chat").warning("missing failed: %s: %s", type(e).__name__, e)
        return question


async def _then_end(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """串流結束時多給一個空字串，最後半句才有機會檢查。"""
    async with aclosing(stream):
        async for piece in stream:
            if piece:
                yield piece
    yield ""


async def chat_stream(paper: dict, history: list[dict], question: str, page: int | None,
                      save=lambda ctx: None) -> AsyncIterator[str]:
    """回答一題。模型說附的內容不夠時，照它說的再找，最多 LOOKS 次；save(ctx) 記下這題實際附了什麼。
    還沒再找過就說「沒提到」的，那句先不給看，找過一次再答。"""
    msgs, ctx = await chat_messages(paper, history, question, page)
    save(ctx)
    base = msgs[:-1]
    whole = ctx == FULL or any((m.get("ctx") or "") == FULL for m in [m for m in history if m["role"] == "user"][-KEEP:])
    left = 0 if whole else LOOKS
    if left:
        base[0] = {**base[0], "content": prompts.system("chat", more=True)}
    msgs = [*base, msgs[-1]]
    said, blank = "", False  # said：使用者已經看到的部分
    while True:
        held, before, absent = "", said, ""
        async with aclosing(_then_end(llm.stream_chat(msgs, task="chat", quick=True))) as stream:
            async for piece in stream:
                held += piece
                m = _MORE.search((said[-1:] or "\n") + held, 1)  # 要求再找的那一行不管寫在哪裡，都不給使用者看到
                show, held = (held[:m.start() - 1], held[m.start() - 1:]) if m else (held, "")
                if left == LOOKS:
                    show, wait, absent = _gate(show, done=bool(m) or not piece)
                    held = wait + held
                show = show if said else show.lstrip()
                if show:
                    said += show
                    yield show
                if absent:
                    break
        ask = m and (m.group(1) if m.group(1) is not None else m.group(2))
        if absent:
            query = await _missing(paper, question, absent)
        elif ask is not None:
            query = ask
        else:
            if held:  # 句尾剛好是一般的「@」
                yield held
            if held or said != before:
                return
            if blank:
                raise RuntimeError("模型沒有給出回答，請再問一次")
            blank = True  # 評測時一百題有一題是空白：再問一次，還是空白就說清楚
            continue
        if said and not said.endswith("\n"):
            said += "\n\n"
            yield "\n\n"
        if not left:  # 說了不能再找還是要找
            yield lang.NOT_FOUND.get(lang.code(llm.current_cfg()["target_lang"])) or lang.NOT_FOUND["en"]
            return
        left -= 1
        more = await reading.look(paper, query, "\n".join([ctx, *(m["content"] for m in base[1:])]),
                                  min(reading.BUDGET, _room() // 2))
        if more:
            ctx = "\n\n".join(x for x in (ctx, "再找到的小節：\n" + reading.render(more)) if x)
            save(ctx)
        else:
            left = 0
        msgs = [*base, {"role": "user", "content": _turn(paper, ctx, question)}]
        if said:
            msgs += [{"role": "assistant", "content": said}, {"role": "user", "content": _GO_ON}]
        if not left:
            msgs[-1]["content"] += _NO_MORE


def _ready() -> str:
    """對話開頭假裝模型應了一聲。用中文寫的話，其他語言的回答會被帶成中文。"""
    return "好的，請問。" if lang.chinese(llm.current_cfg()["target_lang"]) else "OK."


async def chat_messages(paper: dict, history: list[dict], question: str, page: int | None,
                        strategy: str | None = None) -> tuple[list, str]:
    """history 每則 user 訊息帶著當時附的 ctx；回傳 (要送的訊息, 這題的 ctx)。
    只有最近 KEEP 題附的原文留著，更早的只留問答：內容越多，模型越容易漏看。"""
    ctx = await new_context(paper, history, question, page, strategy)
    asked = [i for i, m in enumerate(history) if m["role"] == "user"]
    keep = set(asked[-KEEP:])
    msgs = [{"role": "system", "content": prompts.system("chat")},
            {"role": "user", "content": _fence(paper, _header(paper)) + "\n\n（接下來每個問題會附上相關內容）"},
            {"role": "assistant", "content": _ready()}]
    msgs += [{"role": m["role"], "content": _turn(paper, m.get("ctx") or "", m["content"]) if i in keep else m["content"]}
             for i, m in enumerate(history)]
    msgs.append({"role": "user", "content": _turn(paper, ctx, question)})
    return msgs, ctx


# ---------------- 摘要 ----------------
PART = 12_000  # 逐章摘要時，一份大約這麼多 token


async def _digest(paper: dict) -> str:
    """太長、一次讀不好的論文：從頭到尾分份摘要，每個重點帶頁碼。做一次就存起來，摘要、Wiki、問整篇的問題共用。
    shortcut: 重點全部接在一起；上下文只有 8k 的模型讀上百頁的論文可能還是放不下，遇到時再多摘要一層"""
    kind = prompts.kind("digest")
    cached = db.cache_get(paper["id"], kind)
    if cached:
        return cached
    limit, groups, size = min(PART, _room() // 2), [[]], 0
    for s in reading.sections(paper, db.load_chunks(paper["id"])):
        n = reading.tokens(reading.text_of(s))
        if groups[-1] and size + n > limit:
            groups.append([])
            size = 0
        groups[-1].append(s)
        size += n
    gate = asyncio.Semaphore(4)

    async def one(group: list[dict]) -> str:
        async with gate:
            text = await llm.complete([{"role": "system", "content": prompts.system("digest")},
                                       {"role": "user", "content": _fence(paper, f"{_header(paper)}\n\n{reading.render(group)}")}],
                                      task="summary", max_tokens=1500, quick=True)
        if not text.strip():
            raise RuntimeError("模型沒有給出回答，請再試一次")  # 不能把缺一塊的重點存起來
        return f"【{reading.label(group[0])} 起】\n{text.strip()}"
    out = "\n\n".join(await asyncio.gather(*(one(g) for g in groups if g)))
    db.cache_set(paper["id"], kind, out)
    return out


async def _paper_body(paper: dict) -> str:
    """要通讀整篇的工作（摘要、Wiki）用的內容：放得下就全文，太長就用逐章重點，不會漏掉中間。"""
    if _whole_ok(paper):
        return _pages_text(paper, range(paper["meta"]["num_pages"]))
    return "（論文較長，以下是從頭到尾各部分的重點）\n\n" + await _digest(paper)


async def summary_messages(paper: dict) -> list:
    body = await _paper_body(paper)
    return [
        {"role": "system", "content": prompts.system("summary")},
        {"role": "user", "content": _fence(paper, f"{_header(paper)}\n\n{body}")},
    ]


# ---------------- 論文筆記：AI 從標註擬初稿（docs/notes-design.md 4.9）----------------
_NOTE_KIND = {"user": "螢光筆", "comment": "註解", "explain": "AI 解釋"}


def note_draft_messages(paper: dict, annots: list[dict], summary: str | None) -> list | None:
    """素材 = 標註、註解、AI 解釋（＋有快取的摘要）。一則素材都沒有回 None。"""
    lines, used, budget, cut = [], 0, _ctx_tokens() * 0.5, False
    for a in sorted(annots, key=lambda a: (a["page"], a["created"])):  # 超過預算就依頁碼順序截斷
        kind = _NOTE_KIND.get(a["kind"]) or ("自動標註" if a["kind"].startswith("auto:") else None)
        if not kind:
            continue
        line = f"- [[paper:{paper['id']}#p{a['page'] + 1}@{a['id']}]]（{kind}）原文：{a['text'][:600]}"
        if (a.get("comment") or "").strip():
            line += f"\n  {'AI 的解釋' if a['kind'] == 'explain' else '我的備註'}：{a['comment'][:800]}"
        if lines and used + _est_tokens(line) > budget:
            cut = True
            break
        lines.append(line)
        used += _est_tokens(line)
    if not lines:
        return None
    material = "\n".join(lines) + ("\n（素材太多，後面幾頁的已省略）" if cut else "")
    if summary:
        material += f"\n\n論文摘要（參考用）：\n{summary[:3000]}"
    return [
        {"role": "system", "content": prompts.system("note")},
        {"role": "user", "content": f"{_fence(paper, _header(paper))}\n\n使用者讀這篇時留下的標註與備註：\n{_fence(paper, material)}"
            + ("\n\n最後一行註明：素材太多，後面幾頁的標註沒有納入。" if cut else "")},
    ]


# ---------------- Workspace wiki（規格見 docs/wiki.md）----------------
_WIKI = {"id": "wiki"}  # wiki 頁的內容也來自論文，一樣要圈起來


def _wiki_slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


async def _wiki_source(paper: dict) -> str:
    """論文取材：有快取的摘要就用（短又精），沒有就取全文或逐章重點。"""
    summary = db.cache_get(paper["id"], prompts.kind("summary"))
    return f"論文 id：{paper['id']}\n" + _fence(paper, _header(paper) + "\n\n" + (f"摘要筆記：\n{summary}" if summary else await _paper_body(paper)))


def _strip_fence(text: str) -> str:
    m = re.fullmatch(r"\s*```(?:markdown|md)?\s*\n(.*?)```\s*", text, re.S)
    return (m.group(1) if m else text).strip()


async def _wiki_plan(source: str, pages: list[dict], rules: dict) -> dict:
    existing = "\n".join(f"- {p['slug']}：{p['title']}" for p in pages) or "（還沒有）"
    data = await llm.complete_json([{"role": "system", "content": prompts.wiki("wiki_plan", rules)},
                                    {"role": "user", "content": f"{source}\n\n現有 wiki 頁面：\n{_fence(_WIKI, existing)}"}], task="wiki", max_tokens=4000)
    return data if isinstance(data, dict) else {}


async def _wiki_concept(old: dict | None, slug: str, title: str, note: str, source: str, rules: dict) -> str:
    now = _fence(_WIKI, old["markdown"]) if old else "（新頁面，還沒有內容）"
    prompt = f"概念頁 [[{slug}]]（{title}）目前內容：\n{now}\n\n新論文：\n{source}\n\n這篇對此概念的重點：\n{_fence(_WIKI, note)}"
    return _strip_fence(await llm.complete([{"role": "system", "content": prompts.wiki("wiki_page", rules)},
                                            {"role": "user", "content": prompt}], task="wiki", max_tokens=4000))


async def _wiki_index(pages: list[dict]) -> str:
    listing = "\n".join(f"- [[{p['slug']}]]：{p['title']}\n  {p['markdown'][:300]}" for p in pages)
    return _strip_fence(await llm.complete([{"role": "system", "content": prompts.system("wiki_index")},
                                            {"role": "user", "content": f"wiki 現有頁面（含開頭內容）：\n{_fence(_WIKI, listing)}"}],
                                           task="wiki", max_tokens=3000))


def _add_to_mine(wid: str, slug: str, pid: str, name: str, note: str) -> None:
    """使用者改過（或剛剛動過）的概念頁：他寫的一個字都不動，新論文的重點接在最後面。"""
    page = db.wiki_page(wid, slug)
    if not page or pid in page["sources"] or not note.strip():  # 頁面剛被刪掉，或上次中斷前已經補過
        return
    had = any(f"\n## {h}\n" in page["markdown"] for _, h in lang.WIKI.values())  # 換過語言的話，標題可能是別種
    head = "" if had else f"\n\n## {lang.wiki(llm.current_cfg()['target_lang'])[1]}"
    md = f"{page['markdown'].rstrip()}{head}\n\n**{name}**\n\n{note.strip()}\n"
    if not db.wiki_save(wid, slug, page["title"], md, sorted({*page["sources"], pid}), mine=bool(page["edited"]), base=page["updated"]):
        _add_to_mine(wid, slug, pid, name, note)  # 剛好又被存了一次：拿最新的再補


async def update_wiki(wid: str) -> AsyncIterator[dict]:
    """增量整理：每篇未整理的論文 → 規劃 → 論文頁 + 概念頁；全部做完重寫 index。
    每篇做完就記 wiki_ingested，中斷後重跑只做剩下的。使用者改過的頁不重寫。yield 進度 {"msg", "done", "total"}。"""
    todo, rules = db.wiki_pending(wid), db.wiki_rules(wid)
    total = len(todo)
    if not total:
        yield {"msg": "沒有需要整理的新論文", "done": 0, "total": 0}
        return
    for i, pid in enumerate(todo):
        paper = db.get_paper(pid)
        name = paper["meta"]["title"] or paper["filename"]
        yield {"msg": f"規劃：{name}", "done": i, "total": total}
        source = await _wiki_source(paper)
        plan = await _wiki_plan(source, db.wiki_pages(wid), rules)
        pp = plan.get("paper_page") if isinstance(plan.get("paper_page"), dict) else {}
        if not (db.wiki_page(wid, f"paper-{pid}") or {}).get("edited"):
            db.wiki_save(wid, f"paper-{pid}", str(pp.get("title") or name), str(pp.get("markdown") or ""), [pid])
        for con in plan.get("concepts") or []:
            if not isinstance(con, dict):
                continue
            slug = _wiki_slug(str(con.get("slug") or con.get("title") or ""))
            if not slug or slug == "index" or slug.startswith("paper-"):
                continue
            old = db.wiki_page(wid, slug)
            title = (old or {}).get("title") or str(con.get("title") or slug)
            yield {"msg": f"更新概念頁：{title}", "done": i, "total": total}
            note = str(con.get("note") or "")
            if old and old["edited"]:
                _add_to_mine(wid, slug, pid, name, note)
                continue
            md = await _wiki_concept(old, slug, title, note, source, rules)
            if not db.wiki_save(wid, slug, title, md, sorted(set((old or {}).get("sources", [])) | {pid}), base=old and old["updated"]):
                _add_to_mine(wid, slug, pid, name, note)  # 模型在寫的時候，使用者改了這一頁
        db.wiki_mark_ingested(wid, pid)
        yield {"msg": f"完成：{name}", "done": i + 1, "total": total}
    yield {"msg": "重寫首頁", "done": total, "total": total}
    pages = [db.wiki_page(wid, p["slug"]) for p in db.wiki_pages(wid) if p["slug"] != "index"]
    sources = sorted({s for p in pages for s in p["sources"]})
    home = db.wiki_page(wid, "index")
    if not (home and home["edited"]):
        db.wiki_save(wid, "index", home["title"] if home else lang.wiki(llm.current_cfg()["target_lang"])[0], await _wiki_index(pages), sources, base=home and home["updated"])
    yield {"msg": "Wiki 已更新", "done": total, "total": total}


async def wiki_revise_messages(page: dict, instruction: str) -> list:
    """請 AI 改一頁：附上目前內容，和來源論文裡相關的原文（補內容時才有得引用）。"""
    top = [x for pid in page["sources"][:5] if page["slug"] != "index" and (x := db.get_paper(pid))]  # shortcut: 只讀前 5 篇來源；一頁常常引用更多時改成依引用次數挑
    excerpts = await _excerpts(top, f"{page['title']} {instruction}")
    body = f"頁名：{page['title']}\n\n目前內容：\n{page['markdown']}\n\n原文段落（引用時照前面的標記寫）：\n\n" + ("\n\n".join(excerpts) or "（無）")
    return [{"role": "system", "content": prompts.system("wiki_revise")},
            {"role": "user", "content": f"wiki 頁：\n{_fence(_WIKI, body)}\n\n使用者的要求：{instruction}"}]


async def _excerpts(papers: list[dict], query: str) -> list[str]:
    """這幾篇論文裡和 query 有關的段落，前面帶出處標記。"""
    share = min(reading.WHOLE, _room()) // 2 // max(1, len(papers))
    found = await asyncio.gather(*(reading.look(x, query, budget=share) for x in papers))
    return [f"[[paper:{x['id']}#p{c['page'] + 1}]] {c['text']}" for x, secs in zip(papers, found) for s in secs for c in s["chunks"]]


async def wiki_ask_messages(wid: str, history: list[dict], question: str, only: list[str] | None = None) -> list:
    """Wiki 問答：先查 wiki（不多就全帶，多就請 LLM 挑 ≤6 頁），再從挑中頁面的來源論文讀相關小節。
    only＝這一題只看這幾篇：混有其他論文的頁面整頁不給，模型就看不到。"""
    pages = [db.wiki_page(wid, p["slug"]) for p in db.wiki_pages(wid)]
    if only:
        pages = [p for p in pages if p["slug"] != "index" and p["sources"] and set(p["sources"]) <= set(only)]
        history = [m for i, m in enumerate(history) if _same_papers(history, i, only)]  # 別的範圍問出來的回答也不給
    if sum(_est_tokens(p["markdown"]) for p in pages) >= min(reading.WHOLE, _room()) // 2:
        listing = "\n".join(f"- {p['slug']}：{p['title']}\n  {p['markdown'][:300]}" for p in pages)
        data = await llm.complete_json([{"role": "system", "content": prompts.system("wiki_pick")},
                                        {"role": "user", "content": f"wiki 頁面：\n{_fence(_WIKI, listing)}\n\n問題：{question}"}],
                                       task="wiki", max_tokens=400)
        want = data.get("slugs") if isinstance(data, dict) else None
        picked = [p for p in pages if p["slug"] in (want or [])][:6]
        pages = picked or pages[:6]  # 模型沒挑出能用的就退回前幾頁（index 排第一）
    # 首頁的來源是全部論文，不算；被越多挑中的頁面引用，越可能是這題要讀的
    votes = Counter(s for p in pages if p["slug"] != "index" for s in p["sources"])
    # 使用者指定的每一篇都讀，順序也照他選的
    top = [x for pid in (only[:ASK_PAPERS] if only else [pid for pid, _ in votes.most_common(5)]) if (x := db.get_paper(pid))]
    excerpts = await _excerpts(top, question)
    wiki = "\n\n".join(f"=== [[{p['slug']}]] {p['title']} ===\n{p['markdown']}" for p in pages)
    context = f"Wiki 頁面：\n\n{wiki}\n\n原文段落（引用時照前面的標記寫）：\n\n" + ("\n\n".join(excerpts) or "（無）")
    msgs = [{"role": "system", "content": prompts.system("wiki_ask")},
            {"role": "user", "content": f"以下是 wiki 內容，之後的問題都以此為準：\n\n{_fence(_WIKI, context)}"},
            {"role": "assistant", "content": _ready()}]
    if only:
        names = _fence(_WIKI, "\n".join(f"- {x['meta']['title'] or x['filename']}" for pid in only if (x := db.get_paper(pid))))
        question = f"（這一題只看這幾篇論文，不要提其他論文：\n{names}\n）\n{question}"
    return msgs + [{"role": m["role"], "content": m["content"]} for m in history[-10:]] + [{"role": "user", "content": question}]


ASK_PAPERS = 8  # 問答一次最多讀幾篇指定論文的原文


def _same_papers(history: list[dict], i: int, only: list[str]) -> bool:
    """第 i 則所屬的那一題，範圍有沒有超出這次選的論文。"""
    asked = next((m for m in reversed(history[:i + 1]) if m["role"] == "user"), None)
    return bool(asked and asked.get("papers") and set(asked["papers"]) <= set(only))


async def wiki_qa_page(question: str, answer: str) -> dict:
    """把一則問答整理成 wiki 頁：回 {title, markdown}。"""
    data = await llm.complete_json([{"role": "system", "content": prompts.system("wiki_save")},
                                    {"role": "user", "content": f"問題：{question}\n\n回答：\n{_fence(_WIKI, answer)}"}], task="wiki", max_tokens=4000)
    data = data if isinstance(data, dict) else {}
    return {"title": str(data.get("title") or question[:40]),
            "markdown": _strip_fence(str(data.get("markdown") or answer))}


# ---------------- 自動標註 ----------------
HL_COLORS = {"novelty": "purple", "method": "blue", "result": "green"}


async def auto_highlight(paper: dict, pdf_path: str) -> list[dict]:
    """每 2 頁問一次模型：哪些句子是新穎性 / 方法 / 結果。要求「逐字照抄」，
    再用 PyMuPDF 在原頁搜尋那句話的位置，就能畫在 PDF 上。"""
    pages = paper["meta"]["pages"]
    ref_page = _reference_start_page(paper)
    windows = [range(i, min(i + 2, ref_page)) for i in range(0, ref_page, 2)]

    async def one(win: range):
        text = _pages_text(paper, win)
        try:
            data = await llm.complete_json([{"role": "system", "content": prompts.system("highlight")},
                                            {"role": "user", "content": _fence(paper, text)}], task="highlight", max_tokens=1200)
        except Exception:
            return []
        out = []
        for cat, items in (data or {}).items():
            if cat not in HL_COLORS or not isinstance(items, list):
                continue
            for it in items:
                if not isinstance(it, dict) or not it.get("text"):
                    continue
                p = int(it.get("page", win.start + 1)) - 1
                tried = [p] + [q for q in win if q != p]
                for q in tried:  # 模型頁碼可能抓錯，同窗口內每頁都試
                    rects = find_text_rects(pdf_path, q, it["text"])
                    if rects:
                        out.append({"page": q, "rects": rects, "text": it["text"],
                                    "color": HL_COLORS[cat], "kind": f"auto:{cat}"})
                        break
        return out

    sem = asyncio.Semaphore(4)  # 同時最多 4 個請求，避免把 vLLM 打爆

    async def guarded(win):
        async with sem:
            return await one(win)

    results = await asyncio.gather(*(guarded(w) for w in windows))
    return [h for r in results for h in r]


def _reference_start_page(paper: dict) -> int:
    for item in paper["meta"]["outline"]:
        if re.match(r"^\s*(\d+\.?\s*)?(references|bibliography)\s*$", item["title"], re.I):
            return max(1, item["page"] + 1)
    return paper["meta"]["num_pages"]


# ---------------- 沒有目錄時，請 AI 產生大綱 ----------------
async def ai_outline(paper: dict) -> list[dict]:
    heads = []  # 標題都是自成一行的短句：整頁都看得到，又不必送全文。前 600 字只涵蓋頁首，模型會自己編章節名
    for p, txt in enumerate(paper["meta"]["pages"]):
        short = [t for line in txt.splitlines() if len(t := line.strip()) <= 100 and len(re.findall(r"[^\W\d_]", t)) >= 2]
        heads.append(f"=== 第 {p + 1} 頁 ===\n" + "\n".join(short[:60]))
    data = await llm.complete_json([{"role": "system", "content": prompts.system("outline")},
                                    {"role": "user", "content": _fence(paper, "\n\n".join(heads))}], task="outline")
    items = data.get("outline", []) if isinstance(data, dict) else []
    return [{"level": int(i.get("level", 1)), "title": str(i.get("title", "")), "page": int(i.get("page", 1)) - 1}
            for i in items if isinstance(i, dict)]


# ---------------- 智慧引用 ----------------
async def lookup_reference(paper: dict, num: str) -> dict:
    ref = paper["meta"]["references"].get(num)
    out = {"num": num, "raw": ref, "paper": None}
    if not ref or not llm.current_cfg()["s2_lookup"]:
        return out
    # 參考文獻格式五花八門，粗略抓出「標題」再丟 Semantic Scholar 搜尋
    title_guess = _guess_ref_title(ref)
    try:
        r = await s2_get("/graph/v1/paper/search", params={
            "query": title_guess, "limit": 1, "fields": S2_FIELDS})
        if r.status_code == 200 and r.json().get("data"):
            out["paper"] = r.json()["data"][0]
        elif r.status_code == 429:
            out["note"] = "Semantic Scholar 限流中，稍後再試（或在 .env 設 SEMANTIC_SCHOLAR_API_KEY）"
    except httpx.HTTPError:
        pass  # 沒網路就只回原文
    return out


S2_FIELDS = "title,abstract,year,authors,venue,citationCount,url,externalIds"


# ---------------- 引用原因：作者為什麼引用這篇、值不值得讀 ----------------
def citing_contexts(paper: dict, num: str, ref: str, limit: int = 5) -> list[str]:
    """在正文裡找出引用這筆參考文獻的句子（含頁碼）。
    編號式找 [12]、[3, 12]、[10–14]；作者-年份式找「第一作者姓氏 … 年份」。"""
    year = re.search(r"\b(19|20)\d{2}[a-z]?\b", ref or "")
    surname = re.match(r"\s*([A-Z][\w'’-]+)", ref or "")
    out = []
    for p, text in enumerate(paper["meta"]["pages"]):
        # 到參考文獻標題就停：清單本身不算「引用它的句子」
        end = re.search(r"(?:^|\n)\s*(?:references|bibliography|參考文獻)\s*(?:\n|$)", text, re.I)
        if end:
            text = text[:end.start()]
        for sent in re.split(r"(?<=[.!?])\s+", text):
            hit = False
            for m in re.finditer(r"\[([\d,\s–-]+)\]", sent):
                for part in m.group(1).split(","):
                    a, _, b = part.strip().replace("–", "-").partition("-")
                    if a.isdigit() and (a == num or (b.isdigit() and int(a) <= int(num) <= int(b))):
                        hit = True
            if not hit and year and surname and surname.group(1) in sent and year.group(0) in sent:
                hit = True
            if hit:
                out.append(f"[p.{p + 1}] {sent.strip()[:400]}")
                if len(out) >= limit:
                    return out
        if end:
            break
    return out


def cite_reason_messages(paper: dict, num: str, ref: str) -> list:
    ctx = "\n".join(citing_contexts(paper, num, ref)) or "（正文中找不到明確的引用句）"
    return [
        {"role": "system", "content": prompts.system("cite")},
        {"role": "user", "content": _fence(paper, f"{_header(paper)}\n\n被引用的參考文獻：{ref}\n\n本文引用它的句子：\n{ctx}")},
    ]


async def suggested_questions(paper: dict) -> list[str]:
    """聊天視窗一開始的建議問題。失敗就回固定的三題（不快取），不影響聊天本身。"""
    try:
        data = await llm.complete_json([{"role": "system", "content": prompts.system("suggest")},
                                        {"role": "user", "content": _fence(paper, _header(paper))}], task="suggest", max_tokens=400)
        qs = [str(q) for q in (data.get("questions") or [])][:3]
        if qs:
            return qs
    except Exception:
        pass
    return []


# ---------------- 相關論文推薦（Semantic Scholar Recommendations）----------------
class S2Error(Exception):
    pass


def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code == 429:
        raise S2Error("Semantic Scholar 限流中，稍後再試（或在 .env 設 SEMANTIC_SCHOLAR_API_KEY）")
    if r.status_code >= 400:
        raise S2Error(f"Semantic Scholar 回應 HTTP {r.status_code}")
    return r


async def s2_paper_id(paper: dict) -> str | None:
    """找出這篇在 Semantic Scholar 的 paperId：arXiv 匯入的用編號查，其他用標題比對。結果快取。"""
    cached = db.cache_get(paper["id"], "s2id")
    if cached:
        return cached
    m = re.match(r"arXiv-(\d{4}\.\d{4,5})", paper["filename"] or "")
    if m:
        r = await s2_get(f"/graph/v1/paper/arXiv:{m.group(1)}", params={"fields": "paperId"})
    else:
        r = await s2_get("/graph/v1/paper/search/match",
                         params={"query": paper["meta"]["title"], "fields": "paperId"})
    if r.status_code == 404:
        return None
    data = _check(r).json()
    sid = data.get("paperId") or (data.get("data") or [{}])[0].get("paperId")
    if sid:
        db.cache_set(paper["id"], "s2id", sid)
    return sid


async def recommend(seed_ids: list[str], limit: int = 15) -> list[dict]:
    """一篇 → forpaper 端點；多篇（整個論文庫）→ 以它們為正例的推薦。"""
    if len(seed_ids) == 1:
        r = await s2_get(f"/recommendations/v1/papers/forpaper/{seed_ids[0]}",
                         params={"fields": S2_FIELDS, "limit": limit, "from": "all-cs"})
    else:
        r = await s2_get("/recommendations/v1/papers/", method="POST",
                         params={"fields": S2_FIELDS, "limit": limit},
                         json={"positivePaperIds": seed_ids[:100]})
    return _check(r).json().get("recommendedPapers", [])


async def s2_get(path: str, **kw) -> httpx.Response:
    """呼叫 Semantic Scholar API。有 key 就帶上（額度高很多）。"""
    s2_key = llm.current_cfg()["s2_api_key"]
    headers = {"x-api-key": s2_key} if s2_key else {}
    async with httpx.AsyncClient(timeout=12, base_url="https://api.semanticscholar.org") as client:
        return await client.request(kw.pop("method", "GET"), path, headers=headers, **kw)


def _guess_ref_title(ref: str) -> str:
    q = re.search(r"[“\"](.+?)[”\"]", ref)  # IEEE 風格常把標題放引號裡
    if q:
        return q.group(1)
    parts = [p.strip() for p in re.split(r"\.\s+", ref) if len(p.strip()) > 15]
    return parts[1] if len(parts) > 1 else ref[:150]


# ---------------- 書目資料（複製引用，docs/paper-cards.md）----------------
BIB_KEYS = ("title", "authors", "year", "venue", "volume", "issue", "pages", "doi", "url", "arxiv")
MOCK_BIB = {"title": "MOCK Paper Title", "authors": [{"given": "Ada", "family": "Lovelace"},
            {"given": "Alan", "family": "Turing"}], "year": 2024, "venue": "Mock Conference",
            "volume": None, "issue": None, "pages": None, "doi": None, "url": None, "arxiv": None}


def _name(full: str) -> dict:
    given, _, family = (full or "").strip().rpartition(" ")
    return {"given": given or None, "family": family}


def _bib(**kw) -> dict:
    """補齊所有欄位；空字串當 null，year 轉成整數。"""
    b = {k: (kw.get(k) or None) for k in BIB_KEYS}
    b["authors"] = [{"given": a.get("given") or None, "family": a["family"]}
                    for a in (b["authors"] or []) if isinstance(a, dict) and a.get("family")]
    y = re.search(r"\d{4}", str(b["year"] or ""))
    b["year"] = int(y.group(0)) if y else None
    return b


async def _bib_arxiv(aid: str) -> dict | None:
    async with httpx.AsyncClient(timeout=12) as client:
        r = await client.get("https://export.arxiv.org/api/query", params={"id_list": aid})
    if r.status_code != 200:
        return None
    ns = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
    e = ET.fromstring(r.text).find("a:entry", ns)
    if e is None or "/abs/" not in e.findtext("a:id", "", ns):  # 查無此號時 arXiv 回一筆 Error entry
        return None
    return _bib(title=" ".join(e.findtext("a:title", "", ns).split()),
                authors=[_name(a.findtext("a:name", "", ns)) for a in e.findall("a:author", ns)],
                year=e.findtext("a:published", "", ns)[:4], doi=e.findtext("x:doi", None, ns),
                url=f"https://arxiv.org/abs/{aid}", arxiv=aid)


async def _bib_s2(title: str) -> dict | None:
    r = await s2_get("/graph/v1/paper/search/match", params={
        "query": title, "fields": "title,authors,year,venue,externalIds,journal,url"})
    if r.status_code != 200:  # 404 找不到、429 限流 → 換下一個來源
        return None
    d = (r.json().get("data") or [{}])[0]
    if not d.get("title"):
        return None
    j, ids = d.get("journal") or {}, d.get("externalIds") or {}
    return _bib(title=d["title"], authors=[_name(a.get("name")) for a in d.get("authors") or []],
                year=d.get("year"), venue=d.get("venue") or j.get("name"), volume=j.get("volume"),
                pages=(j.get("pages") or "").strip(), doi=ids.get("DOI"), url=d.get("url"),
                arxiv=ids.get("ArXiv"))


async def _bib_llm(paper: dict) -> dict:
    first = (paper["meta"]["pages"] or [""])[0][:4000]
    data = await llm.complete_json([{"role": "system", "content": prompts.system("bib")},
                                    {"role": "user", "content": _fence(paper, first)}], task="cite", max_tokens=800)
    data = data if isinstance(data, dict) else {}
    return _bib(**{k: v for k, v in data.items() if k in BIB_KEYS and k != "arxiv"})


async def fetch_bib(paper: dict) -> dict:
    """順序：arXiv 匯入的 → arXiv API；否則標題查 Semantic Scholar；都失敗 → LLM 讀第一頁。"""
    if config.LLM_MOCK:  # 測試、離線開發：不打網路
        return dict(MOCK_BIB)
    m = re.match(r"arXiv-(\d{4}\.\d{4,5})", paper["filename"] or "")
    try:
        if m:
            b = await _bib_arxiv(m.group(1))
            if b:
                return b
        if llm.current_cfg()["s2_lookup"] and paper["meta"]["title"]:
            b = await _bib_s2(paper["meta"]["title"])
            if b:
                return b
    except (httpx.HTTPError, ET.ParseError):
        pass  # 沒網路 / 回應壞掉 → 交給 LLM
    return await _bib_llm(paper)
