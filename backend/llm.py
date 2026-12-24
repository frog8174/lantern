"""LLM 抽象層：所有模型呼叫都經過這裡。

支援動態讀取「環境變數 → 系統設定 → 使用者 BYOK」後的設定，並快取 SDK client：
- stream_chat  ：串流回傳文字片段（給前端逐字顯示）
- complete     ：一次拿完整回覆
- complete_json：要求模型回 JSON 並解析
- embed        ：把文字轉成向量（給語意檢索用）
- check_all    ：測試各角色（文字 / 視覺 / OCR / Embedding / 任務專屬模型）連線
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
import weakref
from contextlib import aclosing, asynccontextmanager, nullcontext
from contextvars import ContextVar
from typing import AsyncIterator, Awaitable, Callable

import anthropic
import httpx
import openai
from openai import AsyncOpenAI

from . import config, db, settings, zh

usage_ctx: ContextVar[tuple[str | None, str | None]] = ContextVar("usage_ctx", default=(None, None))
background: ContextVar[bool] = ContextVar("background", default=False)  # 沒有人在等的工作（書目、Wiki 更新）
progress: ContextVar[Callable[[dict], None] | None] = ContextVar("progress", default=None)  # 排隊時告訴畫面，main.sse 設定

_oai_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], AsyncOpenAI]] = weakref.WeakKeyDictionary()
_oai_sync: dict[tuple[str, str], AsyncOpenAI] = {}
_ant_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], anthropic.AsyncAnthropic]] = weakref.WeakKeyDictionary()
_ant_sync: dict[tuple[str, str], anthropic.AsyncAnthropic] = {}
_sem_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[int, bool], asyncio.Semaphore]] = weakref.WeakKeyDictionary()
_sem_sync: dict[tuple[int, bool], asyncio.Semaphore] = {}


def _bucket(by_loop: weakref.WeakKeyDictionary, sync_fallback: dict) -> dict:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return sync_fallback
    d = by_loop.get(loop)
    if d is None:
        d = {}
        by_loop[loop] = d
    return d


def current_cfg(cfg: dict | None = None) -> dict:
    if cfg is not None:
        return cfg
    uid, _ = usage_ctx.get()
    return settings.resolve(uid)


def _oai(base_url: str, api_key: str) -> AsyncOpenAI:
    clients = _bucket(_oai_by_loop, _oai_sync)
    key = (base_url or "", api_key or "EMPTY")
    client = clients.get(key)
    if client is None:
        if len(clients) >= 32:
            clients.clear()
        client = AsyncOpenAI(base_url=key[0], api_key=key[1], max_retries=1)  # 連不上、5xx 再試一次；等太久由 _Watch 管
        clients[key] = client
    return client


def _slots(cfg: dict, back: bool = False) -> asyncio.Semaphore:
    sems = _bucket(_sem_by_loop, _sem_sync)
    n = max(1, int(cfg.get("concurrency") or config.LLM_CONCURRENCY))
    return sems.setdefault((n, back), asyncio.Semaphore(max(1, n // 2) if back else n))


# ---------- 等多久、記下來（docs/timeouts.md）----------
class ModelSilent(Exception):
    """模型太久沒有動靜，或排隊太久。畫面上只說逾時；detail 是具體的經過，只進紀錄（backend/log.py）。"""

    def __init__(self, say: str, call: dict | None = None, stage: str = "", limit: float = 0):
        super().__init__(say)
        sec = lambda k: f"{call[k]:.1f} 秒" if k in call else "沒有"  # noqa: E731
        self.detail = "" if call is None else "\n".join((
            f"卡在：{stage}（上限 {limit:g} 秒）", f"模型：{call['model']}", f"推理強度：{call.get('reasoning', '')}",
            f"背景工作：{'是' if call['background'] else '不是'}", f"排隊：{sec('queued')}", f"第一個回應：{sec('first')}",
            f"看得到字：{sec('text')}", f"最長停頓：{sec('gap')}"))


def explain(e: Exception) -> str:
    """給使用者看的錯誤原因。"""
    if isinstance(e, ModelSilent):
        return str(e)
    if isinstance(e, (openai.APIConnectionError, anthropic.APIConnectionError)):
        return "連不上模型"
    return f"{type(e).__name__}: {e}"


_line = 0  # 正在排隊的人（不含背景工作）


@asynccontextmanager
async def _seat(cfg: dict, call: dict):
    """等一個位子。沒有人在等的工作先過自己的門（最多用一半）；有人在排隊時先讓他們。"""
    global _line
    began, seats = time.monotonic(), _slots(cfg)
    if call["background"]:
        async with _slots(cfg, True):
            while _line or seats.locked():  # 不進隊伍：進去了，後到的人反而要等它
                await asyncio.sleep(.2)
            async with seats:
                call["queued"] = time.monotonic() - began
                yield
        return
    tell = progress.get() if seats.locked() else None
    if tell:
        tell({"wait": "queue"})
    _line += 1
    try:
        async with asyncio.timeout(config.LLM_QUEUE_TIMEOUT):
            await seats.acquire()
    except TimeoutError:
        call |= {"result": "busy", "queued": time.monotonic() - began}
        raise ModelSilent("排隊逾時", call, "排隊", config.LLM_QUEUE_TIMEOUT) from None
    finally:
        _line -= 1
        call["queued"] = time.monotonic() - began
    try:
        if tell:
            tell({"wait": "model"})
        yield
    finally:
        seats.release()


class _Watch:
    """看模型有沒有動靜，思考中也算。看得到字以前可以等 first 秒，之後等 LLM_IDLE_TIMEOUT 秒。"""

    def __init__(self, first: float, call: dict, total: float | None = None):
        self.first, self.call, self.total = first, call, total
        self.start = self.last = time.monotonic()

    async def wait(self, step: Awaitable):
        limit = config.LLM_IDLE_TIMEOUT if "text" in self.call else self.first
        end = self.last + limit if self.total is None else min(self.last + limit, self.start + self.total)
        try:
            async with asyncio.timeout(end - time.monotonic()):
                got = await step
        except TimeoutError:
            self.call["result"] = "silent"
            if "first" in self.call:
                self.call["gap"] = max(self.call.get("gap", 0), time.monotonic() - self.last)
            stage = "寫到一半" if "text" in self.call else "思考" if "first" in self.call else "等第一個回應"
            whole = self.total is not None and self.start + self.total <= self.last + limit
            raise ModelSilent("回應逾時", self.call, stage + ("，整次" if whole else ""), self.total if whole else limit) from None
        now = time.monotonic()
        if "first" in self.call:
            self.call["gap"] = max(self.call.get("gap", 0), now - self.last)
        self.call.setdefault("first", now - self.start)
        if got:
            self.call.setdefault("text", now - self.start)
        self.last = now
        return got


def _save_call(row: tuple) -> None:
    try:
        db.add_call(*row)
    except Exception:
        logging.getLogger("lantern.usage").warning("call record failed", exc_info=True)


def _log_call(call: dict, secs: float) -> None:
    """每次呼叫一行：等了多久、怎麼結束。只有時間，沒有內容。"""
    times = {k: round(call[k], 2) for k in ("queued", "first", "text", "gap") if k in call} | {"secs": round(secs, 2)}
    logging.getLogger("lantern.model").info("%s %s", call["task"], call["result"], extra={
        "task": call["task"], "data": {"model": call["model"], "result": call["result"], "background": call["background"], **times}})
    row = (time.time(), *usage_ctx.get(), call["task"], call["model"], call["result"], call["background"],
           *(times.get(k) for k in ("queued", "first", "text", "gap", "secs")))
    try:
        asyncio.get_running_loop().run_in_executor(None, _save_call, row)  # 寫資料庫不擋回答；被取消時也寫得到
    except RuntimeError:  # 程式正在關
        _save_call(row)


# ---- 參數相容 ----
# 各家「OpenAI 相容」API 收的參數不完全一樣：
#   - chat_template_kwargs 是 vLLM / SGLang 自架才有（關 Qwen、GLM 這類模型的思考），雲端服務會回 400
#   - reasoning_effort 只有推理模型收；非推理模型（gpt-4o…）、不能關思考的模型收到 "none" 會回 400
#   - OpenAI 新模型（o 系列、GPT-5…）不收 max_tokens，要改 max_completion_tokens
#   - 部分推理模型不收 temperature
#   - 部分相容層不收 stream_options
# 被拒（HTTP 400）時退讓重試：先拿掉錯誤訊息點名的參數，沒點名就照順序；成功的組合按「網址＋模型」記住。
_ADJUSTMENTS = ("no_template_kwargs", "no_reasoning", "max_completion_tokens", "no_temperature", "no_stream_usage")
_ADJ_HINTS = {"no_template_kwargs": "chat_template_kwargs", "no_reasoning": "reason", "max_completion_tokens": "max_tokens",
              "no_temperature": "temperature", "no_stream_usage": "stream_options",
              "no_output_config": "effort", "no_thinking": "thinking", "cap_8192": "max_tokens"}
_learned: dict[tuple[str, str], tuple[str, ...]] = {}
# 雲端服務不會有 chat_template_kwargs（那是自架推理伺服器的參數）
_CLOUD_HOSTS = ("openai.com", "googleapis.com", "deepseek.com", "openrouter.ai", "anthropic.com", "x.ai",
                "mistral.ai", "groq.com", "together.xyz", "fireworks.ai")


def _next_adj(steps: tuple[str, ...], adj: tuple[str, ...], err: Exception) -> str | None:
    left = [s for s in steps if s not in adj]
    msg = str(err).lower()
    return next((s for s in left if _ADJ_HINTS[s] in msg), left[0] if left else None)


def _reasoning_params(level: str, host: str) -> tuple[dict, dict]:
    """推理強度 → (請求參數, extra_body)。auto 什麼都不送，交給模型自己的預設。
    依各家文件（2026-12）：OpenAI / Gemini / Ollama / 新版 vLLM 收 reasoning_effort（"none" = 關，但不是每個模型都能關）；
    DeepSeek 用 thinking 開關、強度只有 low / high；OpenRouter 用統一的 reasoning 物件；
    自架 vLLM 的 Qwen、GLM 另外要 chat_template_kwargs.enable_thinking 才關得掉。"""
    if level in ("", "auto"):
        return {}, {}
    if "openrouter.ai" in host:
        return {}, {"reasoning": {"effort": "none" if level == "off" else level}}
    if "deepseek.com" in host:
        if level == "off":
            return {}, {"thinking": {"type": "disabled"}}
        return {"reasoning_effort": "low" if level == "low" else "high"}, {"thinking": {"type": "enabled"}}
    if level != "off":
        return {"reasoning_effort": level}, {}
    if any(h in host for h in _CLOUD_HOSTS):
        return {"reasoning_effort": "none"}, {}
    return {"reasoning_effort": "none"}, {"chat_template_kwargs": {"enable_thinking": False}}


def _build(model: str, messages: list, stream: bool, adj: tuple[str, ...], kw: dict,
           cfg: dict | None = None, reasoning: str = "auto", host: str = "") -> dict:
    p = dict(model=model, messages=messages, stream=stream, **kw)
    default_temp = cfg["temperature"] if cfg else config.LLM_TEMPERATURE
    default_max = cfg["max_tokens"] if cfg else config.LLM_MAX_TOKENS
    p["temperature"] = kw.get("temperature", default_temp)
    p["max_tokens"] = kw.get("max_tokens", default_max)
    if reasoning != "off":  # 呼叫端給的上限是「回答多長」；會思考的模型把思考也算進去，不放寬就可能只思考、沒有回答
        p["max_tokens"] = max(p["max_tokens"], default_max)
    top, extra = _reasoning_params(reasoning, host)
    if "no_reasoning" in adj:
        top, extra = {}, {k: v for k, v in extra.items() if k == "chat_template_kwargs"}
    if "no_template_kwargs" in adj:
        extra.pop("chat_template_kwargs", None)
    p.update(top)
    if extra:
        p["extra_body"] = extra
    if stream and "no_stream_usage" not in adj:
        p["stream_options"] = {"include_usage": True}
    if "max_completion_tokens" in adj:
        p["max_completion_tokens"] = p.pop("max_tokens")
    if "no_temperature" in adj:
        p.pop("temperature")
    return p


class _ThinkStripper:
    """串流過濾器：把 <think>…</think> 區塊吃掉，只留正式回答。"""

    def __init__(self) -> None:
        self.buf = ""
        self.inside = False
        self.trim = False  # 剛結束 </think>，吃掉接下來的換行

    def feed(self, text: str) -> str:
        out = self._feed(text)
        if self.trim:
            out = out.lstrip("\n")
            if out:
                self.trim = False
        return out

    def _feed(self, text: str) -> str:
        self.buf += text
        out = []
        while self.buf:
            if self.inside:
                end = self.buf.find("</think>")
                if end == -1:
                    self.buf = self.buf[-8:]
                    return "".join(out)
                self.buf = self.buf[end + len("</think>"):]
                self.inside = False
                self.trim = True
            else:
                start = self.buf.find("<think>")
                if start == -1:
                    keep = 0
                    for k in range(1, min(7, len(self.buf) + 1)):
                        if "<think>".startswith(self.buf[-k:]):
                            keep = k
                    out.append(self.buf[: len(self.buf) - keep])
                    self.buf = self.buf[len(self.buf) - keep:]
                    return "".join(out)
                out.append(self.buf[:start])
                self.buf = self.buf[start + len("<think>"):]
                self.inside = True
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest.lstrip("\n") if self.trim else rest


async def _create(client: AsyncOpenAI, model: str, messages: list, stream: bool,
                  cfg: dict | None = None, reasoning: str = "auto", **kw):
    host = (client.base_url.host or "").lower()
    key = (str(client.base_url), f"{model}|{reasoning}")
    adj = _learned.get(key, ())

    def build(a):
        return _build(model, messages, stream, a, kw, cfg=cfg, reasoning=reasoning, host=host)
    try:
        return await client.chat.completions.create(**build(adj))
    except openai.BadRequestError as e:
        last = e
        while step := _next_adj(_ADJUSTMENTS, adj, last):
            adj = adj + (step,)
            try:
                resp = await client.chat.completions.create(**build(adj))
            except openai.BadRequestError as e2:
                last = e2
                continue
            _learned[key] = adj
            return resp
        raise last


def route(task: str, cfg: dict | None = None) -> tuple[str, AsyncOpenAI, str]:
    """元件 → (服務商, OpenAI 相容 client, 模型)。
    task：config.TEXT_TASKS 之一、"vision"、"ocr"，或 "llm"（預設的主力模型）。"""
    c = current_cfg(cfg)
    if task == "vision":
        client = _oai(c["vlm_base_url"], c["vlm_api_key"])
        spec = c["vlm_model"] or c["model"]
    elif task == "ocr":
        client = _oai(c["ocr_base_url"], c["ocr_api_key"])
        spec = c["ocr_model"]
    else:
        client = _oai(c["base_url"], c["api_key"])
        spec = c["task_models"].get(task) or c["model"]
    # 只認這兩個前綴：Ollama 之類的模型名稱本身就有冒號（qwen3:8b）
    provider, _, name = spec.partition(":")
    if provider in ("openai", "anthropic") and name:
        return provider, client, name
    return c["provider"], client, spec


async def stream_chat(messages: list, *, task: str, cfg: dict | None = None, quick: bool = False, **kw) -> AsyncIterator[str]:
    """quick：推理強度是「自動」時不思考；使用者自己指定的強度照用。"""
    from . import prompts, stray  # prompts 要讀這裡的設定，放在上面會互相匯入
    if config.LLM_MOCK:
        for word in _mock_answer(messages).split(" "):
            yield word + " "
        return
    c = current_cfg(cfg)
    messages = prompts.finish(messages)
    provider, client, model = route(task, cfg=c)
    reasoning = c["task_reasoning"].get(task) or c["reasoning"]
    if quick and reasoning in ("", "auto"):
        reasoning = "off"
    try:
        # aclosing：呼叫端提早停下來時（聊天要再找一次），連線馬上關掉，不等垃圾回收
        async with aclosing(_stream(client, model, messages, provider=provider, reasoning=reasoning, task=task, cfg=c, **kw)) as out:
            fix = zh.Stream() if prompts.wants_traditional(messages) else None
            if prompts.for_reader(messages) and stray.watches(c["target_lang"]):
                out = stray.clean(out, c["target_lang"], stray.source(messages))
            async for text in out:
                if fix:
                    text = fix.feed(text)
                if text:
                    yield text
            if fix and (rest := fix.end()):
                yield rest
    except Exception as e:
        e.task = task  # 錯誤在別處才記錄；帶著功能名稱走，後台才知道是哪個功能壞了（backend/log.py）
        raise


async def _stream(client: AsyncOpenAI, model: str, messages: list, *,
                  provider: str | None = None, reasoning: str | None = None, task: str = "health",
                  cfg: dict | None = None, seat: bool = True, **kw) -> AsyncIterator[str]:
    """seat=False：不用再等位子。寫到一半要問一個詞（stray.py）時，外面那個請求已經占著了，再等會卡死。"""
    c = current_cfg(cfg)
    reasoning = reasoning or c["reasoning"]
    claude = (provider or c["provider"]) == "anthropic"
    # 想得久的模型不一定會說「還在想」：強度高、或 Claude 有思考時，第一個字放寬到至少 3 分鐘
    slow = reasoning in ("high", "xhigh", "max") or (claude and reasoning != "off")
    first = max(config.LLM_FIRST_TIMEOUT, 180) if slow else config.LLM_FIRST_TIMEOUT
    call = {"task": task, "model": model, "reasoning": reasoning, "background": background.get(), "result": "stopped"}
    began = time.monotonic()
    try:
        async with _seat(c, call) if seat else nullcontext():
            # 改寫查詢平常不到 1 秒，不行就用原句找。一題會改寫兩次，不能每次都讓使用者多等一輪
            watch = _Watch(first, call, config.LLM_HELPER_TIMEOUT if task == "query" else None)
            run = (_claude_stream(model, messages, reasoning, task, cfg=c) if claude
                   else _openai_stream(client, model, messages, reasoning, task, c, **kw))
            async with aclosing(run):
                while (text := await watch.wait(anext(run, None))) is not None:
                    if text:
                        yield text
        call["result"] = "ok"
    except GeneratorExit:  # 程式自己提早停：聊天要再找一次
        call["result"] = "cut"
        raise
    except Exception:
        if call["result"] == "stopped":  # 不是上面標過的等太久
            call["result"] = "error"
        raise
    finally:  # 使用者按停止、離開時是 CancelledError，維持 stopped
        _log_call(call, time.monotonic() - began)


async def _openai_stream(client: AsyncOpenAI, model: str, messages: list, reasoning: str, task: str, cfg: dict, **kw) -> AsyncIterator[str]:
    """有動靜但沒有字（思考中、空的片段）時給空字串，_Watch 才知道模型還在動。"""
    stripper = _ThinkStripper()
    usage_info = None
    used_model = model
    async with await _create(client, model, messages, stream=True, cfg=cfg, reasoning=reasoning, **kw) as resp:
        async for chunk in resp:
            if getattr(chunk, "model", None):
                used_model = chunk.model
            if getattr(chunk, "usage", None):
                usage_info = chunk.usage
            yield stripper.feed(chunk.choices[0].delta.content or "") if chunk.choices else ""
    tail = stripper.flush()
    if tail:
        yield tail
    if usage_info is not None:
        inp = getattr(usage_info, "prompt_tokens", 0) or 0
        out = getattr(usage_info, "completion_tokens", 0) or 0
        details = getattr(usage_info, "prompt_tokens_details", None)
        cached = (getattr(details, "cached_tokens", 0) or 0) if details else 0
        _record_tokens(task, used_model, max(0, inp - cached), out, 0, cached)


# ---------- Claude（LLM_PROVIDER=anthropic）----------
_FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
_CL_ADJ = ("no_thinking", "no_output_config", "cap_8192")
_cl_learned: dict[tuple[str, str], tuple[str, ...]] = {}


def _claude(cfg: dict | None = None) -> anthropic.AsyncAnthropic:
    clients = _bucket(_ant_by_loop, _ant_sync)
    c = current_cfg(cfg)
    api_key = c.get("anthropic_api_key") or ""
    base_url = c.get("anthropic_base_url") or ""
    key = (api_key, base_url)
    client = clients.get(key)
    if client is None:
        if len(clients) >= 16:
            clients.clear()
        kw: dict = {"max_retries": 1}
        if api_key:
            kw["api_key"] = api_key
        if base_url:
            kw["base_url"] = base_url
        client = anthropic.AsyncAnthropic(**kw)
        clients[key] = client
    return client


def _claude_block(part: dict) -> dict:
    if part.get("type") != "image_url":
        return part
    url = part["image_url"]["url"]
    m = re.match(r"data:(image/[\w.+-]+);base64,(.*)", url, re.S)
    src = {"type": "base64", "media_type": m.group(1), "data": m.group(2)} if m else {"type": "url", "url": url}
    return {"type": "image", "source": src}


def _to_claude(messages: list) -> tuple[str, list]:
    """system 訊息集中到頂層 system；圖片轉成 Claude 的 image 區塊；空白訊息丟掉。"""
    system, out = [], []
    for m in messages:
        c = m["content"]
        if m["role"] == "system":
            system.append(c)
            continue
        if isinstance(c, list):
            c = [_claude_block(p) for p in c]
        elif not c.strip():
            continue
        out.append({"role": m["role"], "content": c})
    users = [m for m in out if m["role"] == "user"]
    if len(users) > 1:
        for m in users[-2:]:
            if isinstance(m["content"], str):
                m["content"] = [{"type": "text", "text": m["content"], "cache_control": {"type": "ephemeral"}}]
    return "\n\n".join(system), out


# ---------- 用量記錄（docs/usage.md）----------
# 美元／百萬 token：(輸入, 輸出, 快取讀取)；快取寫入（5 分鐘）＝輸入 ×1.25。
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-sonnet-4-6": (3.0, 15.0, 0.30),
    "claude-haiku-4-5": (0.80, 4.0, 0.08),
    "gpt-4o": (2.50, 10.0, 1.25),
    "gpt-4o-mini": (0.15, 0.60, 0.075),
    "deepseek-chat": (0.27, 1.10, 0.07),
}


def cost_usd(model: str, inp: int, out: int, cache_write: int, cache_read: int) -> float:
    pin, pout, pread = PRICES.get(model, (0.0, 0.0, 0.0))
    if model == "claude-haiku-5-5" and inp + cache_write + cache_read > 100_000:
        pin, pout, pread = pin * 5, pout * 5, pread * 5
    return (inp * pin + cache_write * pin * 1.25 + cache_read * pread + out * pout) / 1e6


def _record_tokens(task: str, model: str, inp: int, out: int, cache_write: int, cache_read: int) -> None:
    uid, pid = usage_ctx.get()
    try:
        db.add_usage(uid, pid, task, model, inp, out, cache_write, cache_read,
                     cost_usd(model, inp, out, cache_write, cache_read))
    except Exception:
        logging.getLogger("lantern.usage").warning("usage record failed", exc_info=True, extra={"task": task})


def _record(task: str, model: str, u) -> None:
    w, r = u.cache_creation_input_tokens or 0, u.cache_read_input_tokens or 0
    _record_tokens(task, model, u.input_tokens, u.output_tokens, w, r)


def _build_claude_params(model: str, system: str, msgs: list, reasoning: str, adj: tuple[str, ...]) -> dict:
    """reasoning：auto 不送（模型預設）；off 送 thinking disabled（Opus 5.5 這類不能關的會 400，退讓成不送）；
    其餘送 output_config.effort。"""
    max_tok = 8192 if "cap_8192" in adj else 64000
    params: dict = dict(model=model, max_tokens=max_tok, messages=msgs)
    if reasoning == "off" and "no_thinking" not in adj:
        params["thinking"] = {"type": "disabled"}
    elif reasoning not in ("", "auto", "off") and "no_output_config" not in adj:
        params["output_config"] = {"effort": reasoning}
    if system:
        params["system"] = system
    if model in _FALLBACK_MODELS:
        params |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    return params


async def _claude_stream(model: str, messages: list, reasoning: str, task: str = "health",
                         cfg: dict | None = None) -> AsyncIterator[str]:
    system, msgs = _to_claude(messages)
    client = _claude(cfg)
    key = (str(client.base_url), f"{model}|{reasoning}")
    adj = _cl_learned.get(key, ())

    async def _run(use_adj: tuple[str, ...]):
        params = _build_claude_params(model, system, msgs, reasoning, use_adj)
        async with client.beta.messages.stream(**params) as stream:
            async for event in stream:
                yield event.text if event.type == "text" else ""  # 空字串＝有動靜（同 _openai_stream）
            final = await stream.get_final_message()
        _record(task, getattr(final, "model", None) or model, final.usage)
        if final.stop_reason == "refusal":
            cat = final.stop_details.category if final.stop_details else None
            raise RuntimeError(f"Claude 拒絕回答這個請求（類別：{cat or '未提供'}）")

    try:
        async for text in _run(adj):
            yield text
    except anthropic.BadRequestError as e:
        last = e
        while step := _next_adj(_CL_ADJ, adj, last):
            adj = adj + (step,)
            try:
                async for text in _run(adj):
                    yield text
                _cl_learned[key] = adj
                return
            except anthropic.BadRequestError as e2:
                last = e2
                continue
        raise last


async def complete(messages: list, **kw) -> str:
    parts = [t async for t in stream_chat(messages, **kw)]
    return "".join(parts).strip()


async def complete_json(messages: list, **kw):
    """要求模型輸出 JSON。小模型常會多包一層 ```json，這裡容錯處理。"""
    if config.LLM_MOCK:
        return _mock_json(messages)
    text = await complete(messages, temperature=0.1, **kw)
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start = min([i for i in (text.find("{"), text.find("[")) if i != -1], default=0)
    try:
        return json.loads(text[start:])
    except json.JSONDecodeError:
        end = max(text.rfind("}"), text.rfind("]"))
        return json.loads(text[start: end + 1])


async def ocr_image(image_data_url: str) -> str:
    """掃描頁 → 文字。走 OCR_* 設定（預設就是視覺模型）。"""
    if config.LLM_MOCK:
        return "（MOCK OCR）這是掃描頁面轉寫出來的假文字。Attention is all you need."
    from . import prompts  # prompts 要讀這裡的設定，放在上面會互相匯入
    c = current_cfg()
    messages = [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": image_data_url}},
        {"type": "text", "text": c["ocr_prompt"] or prompts.system("ocr")},
    ]}]
    parts = [t async for t in stream_chat(messages, task="ocr", cfg=c, temperature=0.0, max_tokens=4096)]
    return "".join(parts).strip()


async def embed(texts: list[str]) -> list[list[float]] | None:
    """回傳向量；沒設定 EMBED_MODEL 時回 None，呼叫端會改用 BM25。"""
    c = current_cfg()
    if not c["embed_model"] or config.LLM_MOCK:
        return None
    client = _oai(c["embed_base_url"], c["embed_api_key"])
    out: list[list[float]] = []
    for i in range(0, len(texts), 64):
        resp = await client.embeddings.create(model=c["embed_model"], input=texts[i: i + 64])
        out.extend(d.embedding for d in resp.data)
    return out


async def rerank(query: str, docs: list[str]) -> list[float] | None:
    """每段和問題的相關分數（跟 docs 同順序）；沒設定 RERANK_MODEL 時回 None。"""
    c = current_cfg()
    if not c["rerank_model"] or config.LLM_MOCK or not docs:
        return None
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(
            f"{c['rerank_base_url'].rstrip('/')}/rerank",
            headers={"Authorization": f"Bearer {c['rerank_api_key']}"},
            json={"model": c["rerank_model"], "query": query, "documents": docs},
        )
    r.raise_for_status()
    scores = [0.0] * len(docs)
    for x in r.json()["results"]:
        scores[x["index"]] = x["relevance_score"]
    return scores


# ---------- 連線檢查（/api/health、/api/me/llm/test、/api/console/test-llm）----------
def _test_image() -> str:
    """32×32 白圖。太小（例如 1×1）的圖有些視覺模型會直接拒收。"""
    import pymupdf
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 32, 32), False)
    pix.clear_with(255)
    return "data:image/png;base64," + base64.b64encode(pix.tobytes("png")).decode()


async def check(role: str, cfg: dict | None = None) -> dict:
    """實際打一次 API，確認網址、key、模型名稱都對；視覺 / OCR 會附一張圖。"""
    c = current_cfg(cfg)
    if role == "embed":
        provider, client, model = "openai", _oai(c["embed_base_url"], c["embed_api_key"]), c["embed_model"]
    else:
        provider, client, model = route("vision" if role == "vlm" else role, cfg=c)
    claude = provider == "anthropic"
    info = {
        "base_url": str(_claude(c).base_url if claude else client.base_url),
        "model": f"{provider}:{model}" if provider != c["provider"] else model,
    }
    t0 = time.monotonic()
    try:
        if role == "embed":
            resp = await client.embeddings.create(model=model, input=["ping"])
            return info | {"ok": True, "ms": round((time.monotonic() - t0) * 1000), "dim": len(resp.data[0].embedding)}
        content: list | str = "只回覆 OK 兩個字"
        if role in ("vlm", "ocr"):
            content = [
                {"type": "image_url", "image_url": {"url": _test_image()}},
                {"type": "text", "text": "這張圖是什麼顏色？只回答顏色。"},
            ]
        parts = [
            t async for t in _stream(
                client, model, [{"role": "user", "content": content}],
                provider=provider, cfg=c, max_tokens=16,
            )
        ]
        info = info | {"ok": True, "ms": round((time.monotonic() - t0) * 1000), "reply": "".join(parts).strip()[:40]}
        adj = _learned.get((str(client.base_url), f"{model}|{c['reasoning']}"))
        return info | ({"adjusted": list(adj)} if adj else {})
    except Exception as e:
        return info | {"ok": False, "error": f"{type(e).__name__}: {e}"[:300]}


async def check_all(cfg: dict | None = None) -> dict:
    """對有效設定的所有啟用角色各測一次連線。"""
    if config.LLM_MOCK:
        return {"ok": True, "mock": True}
    c = current_cfg(cfg)
    roles = ["llm", "vlm"]
    vlm_id = (c["vlm_base_url"], c["vlm_model"] or c["model"])
    if c["ocr_enabled"] and (c["ocr_base_url"], c["ocr_model"]) != vlm_id:
        roles.append("ocr")
    if c["embed_model"]:
        roles.append("embed")
    default = route("llm", cfg=c)[::2]
    extra: dict[tuple, str] = {}
    for t in config.TEXT_TASKS:
        key = route(t, cfg=c)[::2]
        if key != default:
            extra.setdefault(key, t)
    roles += list(extra.values())
    results = dict(zip(roles, await asyncio.gather(*(check(r, cfg=c) for r in roles))))
    results["tasks"] = {t: "{}:{}".format(*route(t, cfg=c)[::2]) for t in config.TEXT_TASKS}
    if "ocr" not in results and c["ocr_enabled"]:
        results["ocr"] = {"same_as": "vlm"}
    if "embed" not in results:
        results["embed"] = {"skipped": "沒設 EMBED_MODEL，檢索用 BM25"}
    return {"ok": results["llm"]["ok"], "all_ok": all(r.get("ok", True) for r in results.values()), **results}


# ---------- 假資料（LLM_MOCK=true 時使用）----------
def _mock_answer(messages: list) -> str:
    return "（MOCK 模式）這是一段假的回答，用來測試前端串流顯示。引用範例 [p.1]。"


def _mock_json(messages: list):
    prompt = json.dumps(messages, ensure_ascii=False)
    if "paper_page" in prompt:
        return {"paper_page": {"title": "MOCK 論文頁", "markdown": "（MOCK）論文頁 [[mock-concept]]"},
                "concepts": [{"slug": "mock-concept", "title": "Mock Concept", "note": "MOCK 重點"}]}
    if "qa_page" in prompt:
        return {"title": "MOCK 問答", "markdown": "# MOCK 問答\n（MOCK）整理後的問答"}
    if "novelty" in prompt:
        return {"novelty": [], "method": [], "result": []}
    return {"outline": []}
