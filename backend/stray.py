"""回答不是中文時，把混進來的中文詞換掉（docs/languages.md）。

提示詞換成英文以後很少發生，這是保險：小一點的模型、讀中文資料的時候，寫到一半還是會冒出「论文」「微调」。
串流時一看到就先停在那裡，請模型寫出那個位置該放的詞，再繼續往下送：使用者只看到短短停一下。
"""
from __future__ import annotations

import logging
import re
from typing import AsyncIterator

import opencc

from . import lang

_s2t, _t2jp = opencc.OpenCC("s2t"), opencc.OpenCC("t2jp")
_HAN = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]+")
_STOP = re.compile(r"[.!?。！？؟।॥\n]")
_ZH_ONLY = re.compile("消融|召回|数据|参数|泛化|骨干|特征|算法|基准|叶片")  # 每個字日文都有，合起來卻是中文的詞
AHEAD = 40   # 往後多看幾個字再換，模型才知道後面接什麼
LIMIT = 12   # 一則最多換幾次：整篇都是中文時不要一句一句問下去


def watches(name: str) -> bool:
    return not lang.chinese(name)


def source(messages: list) -> str:
    """送給模型的論文內容（圈起來的部分）。"""
    texts = [p.get("text", "") for m in messages for p in (m["content"] if isinstance(m["content"], list) else [{"text": m["content"]}])]
    return "\n".join(m[1] for t in texts for m in re.findall(r"<((?:資料|data)-[0-9a-f]{8})>(.*?)</\1>", t, re.S))


def _foreign(run: str, ja: bool) -> bool:
    """日文本來就有漢字：有日文字集裡沒有的字，或是中文才有的詞，才當成混進來的中文。"""
    if not ja or _ZH_ONLY.search(run):
        return True
    try:
        return not run.encode("cp932")
    except UnicodeEncodeError:
        return True


def _find(text: str, ja: bool, source: str):
    """第一個混進來的中文詞。論文裡就有的（中文論文的術語、人名）是原文，不算。"""
    return next((m for m in _HAN.finditer(text) if _foreign(m.group(), ja) and m.group() not in source), None)


async def _swap(before: str, run: str, after: str, ja: bool) -> str:
    from . import llm, prompts  # llm 會用到這個檔案，放在上面會互相匯入
    # 照抄回來就不帶前後文再問一次；還是不行就用英文，論文裡夾英文術語很正常
    for code, text in (("swap", f"{before[-200:]}【{run}】{after}"), ("swap", f"【{run}】"), *([] if ja and not _ZH_ONLY.search(run) else [("swap_en", run)])):
        try:
            new = await llm.complete([{"role": "system", "content": prompts.system(code)}, {"role": "user", "content": text}],
                                     task="query", max_tokens=60 + 3 * len(run), temperature=0.0, quick=True, seat=False)
        except Exception as e:
            logging.getLogger("lantern.stray").warning("swap failed: %s: %s", type(e).__name__, e)
            break
        new = new.strip().strip("【】\"'「」“”").strip()
        # 還是中文、把整句抄了一遍、會弄壞 JSON 或 Markdown 的都不要
        if new and not _find(new, ja, "") and len(new) <= 20 + 6 * len(run) and not re.search(r'[\n"\\{}【】]', new):
            return new
    return _t2jp.convert(_s2t.convert(run)) if ja else run  # 日文至少把字形換對：对比→対比


async def clean(stream: AsyncIterator[str], name: str, source: str) -> AsyncIterator[str]:
    ja, ko, spaced = lang.code(name) == "ja", lang.code(name) == "ko", lang.code(name) not in ("ja", "th")
    buf, said, left = "", "", LIMIT

    def ready(m) -> bool:  # 詞已經完整，而且後面看得夠遠
        rest = buf[m.end():]
        return len(rest) >= AHEAD or bool(_STOP.search(rest))

    async def flush(done: bool) -> AsyncIterator[str]:
        nonlocal buf, said, left
        while buf:
            m = _find(buf, ja, source) if left else None
            if not m:
                yield buf
                said, buf = (said + buf)[-200:], ""
                return
            if m.start():
                yield buf[:m.start()]
                said, buf = (said + buf[:m.start()])[-200:], buf[m.start():]
                continue
            if not (done or ready(m)):
                return
            end = _STOP.search(buf, m.end())
            new = await _swap(said, m.group(), buf[m.end(): min(end.end() if end else len(buf), m.end() + AHEAD)], ja)
            left -= 1
            if new != m.group() and spaced:  # 中文不空格，模型常常黏在前後的字上：「del论文 propuesto」。韓文的助詞本來就接在後面
                new = " " * (said[-1:].isalpha() and new[0].isalpha()) + new + " " * (not ko and new[-1].isalpha() and buf[m.end():][:1].isalpha())
            yield new
            said, buf = (said + new)[-200:], buf[m.end():]
    async for piece in stream:
        buf += piece
        async for out in flush(False):
            yield out
    async for out in flush(True):
        yield out
