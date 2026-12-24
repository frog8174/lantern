"""三層動態設定解析：環境變數（config.py）→ 系統設定（DB）→ 使用者 BYOK（DB）。"""
from __future__ import annotations

import ipaddress
import os
import socket
from urllib.parse import urlparse

from fastapi import HTTPException

from . import config, crypto, db, lang

FAST_TASKS = ("translate", "outline", "suggest", "align", "query")

PROVIDER_PRESETS: list[dict] = [
    {
        "id": "openai",
        "label": "OpenAI",
        "provider": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o",
        "fast_model": "gpt-4o-mini",
        "context_tokens": 128000,
        "needs_key": True,
    },
    {
        "id": "anthropic",
        "label": "Anthropic (Claude)",
        "provider": "anthropic",
        "base_url": "",
        "default_model": "claude-sonnet-4-6",
        "fast_model": "claude-haiku-4-5",
        "context_tokens": 200000,
        "needs_key": True,
    },
    {
        "id": "gemini",
        "label": "Google Gemini (OpenAI 相容)",
        "provider": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "default_model": "gemini-2.5-pro",
        "fast_model": "gemini-2.5-flash",
        "context_tokens": 1000000,
        "needs_key": True,
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "provider": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "anthropic/claude-sonnet-4",
        "fast_model": "google/gemini-2.5-flash",
        "context_tokens": 200000,
        "needs_key": True,
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "fast_model": "deepseek-chat",
        "context_tokens": 64000,
        "needs_key": True,
    },
    {
        "id": "ollama",
        "label": "Ollama (本機)",
        "provider": "openai",
        "base_url": "http://localhost:11434/v1",
        "default_model": "qwen3:8b",
        "fast_model": "",
        "context_tokens": 32768,
        "needs_key": False,
    },
    {
        "id": "vllm",
        "label": "vLLM (本機)",
        "provider": "openai",
        "base_url": "http://localhost:8000/v1",
        "default_model": "qwen3.5-9b",
        "fast_model": "",
        "context_tokens": 65536,
        "needs_key": False,
    },
    {
        "id": "custom",
        "label": "自訂 OpenAI 相容端點",
        "provider": "openai",
        "base_url": "",
        "default_model": "",
        "fast_model": "",
        "context_tokens": 65536,
        "needs_key": True,
    },
]


def _is_admin_uid(uid: str) -> bool:
    if config.AUTH_MODE == "local":
        return True
    u = db.get_user_meta(uid)
    if not u:
        return False
    return bool({u["id"].lower(), (u.get("email") or "").lower()} & config.ADMIN_USERS) or u.get("role") == "admin"


def _is_local_host(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1", "host.docker.internal") or host.endswith((".local", ".svc", ".cluster.local"))


def _env_layer() -> dict:
    """Layer 0：每次動態讀取 config.*，確保測試 monkeypatch 完全生效。"""
    vlm_base = config.VLM_BASE_URL if config.VLM_BASE_URL != config.LLM_BASE_URL else ""
    vlm_key = config.VLM_API_KEY if config.VLM_API_KEY != config.LLM_API_KEY else ""
    ocr_base = config.OCR_BASE_URL if config.OCR_BASE_URL != config.VLM_BASE_URL else ""
    ocr_key = config.OCR_API_KEY if config.OCR_API_KEY != config.VLM_API_KEY else ""
    base_vlm_model = config.VLM_MODEL or config.LLM_MODEL
    ocr_model = config.OCR_MODEL if config.OCR_MODEL != base_vlm_model else ""
    embed_base = config.EMBED_BASE_URL if config.EMBED_BASE_URL != config.LLM_BASE_URL else ""
    embed_key = config.EMBED_API_KEY if config.EMBED_API_KEY != config.LLM_API_KEY else ""
    rerank_key = config.RERANK_API_KEY if config.RERANK_API_KEY != config.EMBED_API_KEY else ""

    return {
        "preset": "",
        "provider": (config.LLM_PROVIDER or "openai").lower(),
        "base_url": config.LLM_BASE_URL,
        "api_key": config.LLM_API_KEY,
        "anthropic_api_key": os.environ.get("ANTHROPIC_API_KEY", ""),
        "anthropic_base_url": os.environ.get("ANTHROPIC_BASE_URL", ""),
        "model": config.LLM_MODEL,
        "fast_model": "",
        "temperature": config.LLM_TEMPERATURE,
        "max_tokens": config.LLM_MAX_TOKENS,
        "reasoning": config.LLM_REASONING,
        "context_tokens": config.LLM_CONTEXT_TOKENS,
        "concurrency": config.LLM_CONCURRENCY,
        "task_models": dict(config.TASK_MODELS),
        "task_reasoning": dict(config.TASK_REASONING),
        "vlm_base_url": vlm_base,
        "vlm_api_key": vlm_key,
        "vlm_model": config.VLM_MODEL,
        "ocr_enabled": config.OCR_ENABLED,
        "ocr_base_url": ocr_base,
        "ocr_api_key": ocr_key,
        "ocr_model": ocr_model,
        "ocr_prompt": config.OCR_PROMPT,
        "embed_base_url": embed_base,
        "embed_api_key": embed_key,
        "embed_model": config.EMBED_MODEL,
        "rerank_base_url": config.RERANK_BASE_URL,
        "rerank_api_key": rerank_key,
        "rerank_model": config.RERANK_MODEL,
        "align_embed_url": config.ALIGN_EMBED_URL,
        "align_embed_model": config.ALIGN_EMBED_MODEL,
        "align_embed_api_key": config.ALIGN_EMBED_API_KEY,
        "target_lang": config.TARGET_LANG,
        "s2_lookup": config.SEMANTIC_SCHOLAR_LOOKUP,
        "s2_api_key": config.SEMANTIC_SCHOLAR_API_KEY,
        "oidc_label": config.OIDC_LABEL,
        "allow_user_keys": config.ALLOW_USER_KEYS,
        "allow_signup": config.ALLOW_SIGNUP,
        "allow_private_urls": config.ALLOW_PRIVATE_URLS,
    }


_BOOL_FIELDS = {"ocr_enabled", "s2_lookup", "allow_user_keys", "allow_signup", "allow_private_urls"}
_INT_FIELDS = {"max_tokens", "context_tokens", "concurrency"}
_FLOAT_FIELDS = {"temperature"}
_CLEARABLE_STR = {"fast_model", "vlm_base_url", "vlm_model", "ocr_base_url", "ocr_model",
                  "embed_base_url", "embed_model", "rerank_base_url", "rerank_model", "align_embed_url"}


def _apply_layer(state: dict, layer: dict, *, is_draft: bool = False) -> None:
    if not layer:
        return
    # 若這層換了主 provider 或 model，清空上層的各任務 model（除非這層自己也帶了）
    if (layer.get("provider") or layer.get("model")) and "task_models" not in layer:
        state["task_models"] = {t: "" for t in config.TEXT_TASKS}
    # 舊版存的是 disable_thinking（Qwen 關思考）與 effort（只給 Claude）；沒有新欄位 reasoning 時照舊意思換算
    if "reasoning" not in layer:
        if layer.get("disable_thinking") is True:
            state["reasoning"] = "off"
        elif layer.get("effort") and (layer.get("provider") or state["provider"]) == "anthropic":
            state["reasoning"] = str(layer["effort"]).lower()

    for k, v in layer.items():
        if k in ("enabled", "task_models", "task_reasoning") or k.startswith("has_"):
            continue
        if k not in state:
            continue
        if k in crypto.SECRET_FIELDS:
            if v == "__CLEAR__":
                state[k] = ""
            elif is_draft:
                if v and "••••" not in str(v):
                    state[k] = str(v).strip()
            elif v:
                state[k] = str(v)
        elif k in _BOOL_FIELDS:
            if v is not None:
                state[k] = bool(v)
        elif k in _INT_FIELDS:
            if v not in (None, ""):
                try:
                    state[k] = max(1, int(v))
                except (TypeError, ValueError):
                    pass
        elif k in _FLOAT_FIELDS:
            if v not in (None, ""):
                try:
                    state[k] = float(v)
                except (TypeError, ValueError):
                    pass
        elif k in _CLEARABLE_STR:
            if v is not None:
                state[k] = str(v).strip()
        elif isinstance(v, str) and v.strip():
            state[k] = v.strip()

    if isinstance(layer.get("task_models"), dict):
        for t, m in layer["task_models"].items():
            if t in config.TEXT_TASKS:
                state["task_models"][t] = (m or "").strip()
    if isinstance(layer.get("task_reasoning"), dict):
        for t, lv in layer["task_reasoning"].items():
            if t in config.TEXT_TASKS and lv:
                state["task_reasoning"][t] = lv.strip().lower()
    state["provider"] = (state["provider"] or "openai").lower()


def resolve(uid: str | None = None, draft: dict | None = None, include_user: bool = True) -> dict:
    """依序疊加 Env → System DB → User BYOK → Draft，並做角色欄位繼承收斂。"""
    state = _env_layer()
    source = "env"

    sys_raw = db.get_system_config()
    if sys_raw:
        sys_cfg = crypto.runtime_view(sys_raw)
        _apply_layer(state, sys_cfg)
        if any(sys_cfg.get(k) for k in ("provider", "base_url", "model", "api_key", "anthropic_api_key")):
            source = "system"

    # 個人版（local）只有一份設定：管理後台的系統層，使用者層不參與
    if include_user and uid and config.AUTH_MODE != "local":
        us = db.get_settings(uid)
        if isinstance(us.get("target_lang"), str) and us["target_lang"].strip():
            state["target_lang"] = us["target_lang"].strip()
        if us.get("s2_api_key"):
            state["s2_api_key"] = crypto.decrypt(str(us["s2_api_key"]))
        ul = us.get("llm")
        can_byok = state["allow_user_keys"] or _is_admin_uid(uid)
        if can_byok and isinstance(ul, dict) and ul.get("enabled"):
            _apply_layer(state, crypto.runtime_view(ul))
            source = "user"

    if draft:
        _apply_layer(state, draft, is_draft=True)

    # 統一單一 API key 欄體驗：使用者選 anthropic 只填 api_key 時自動對過去
    if state["provider"] == "anthropic" and not state["anthropic_api_key"]:
        if state["api_key"] and state["api_key"] != "EMPTY":
            state["anthropic_api_key"] = state["api_key"]

    state["target_lang"] = state["target_lang"] or lang.browser.get() or lang.ZH_TW

    if state["fast_model"]:
        for t in FAST_TASKS:
            if not state["task_models"].get(t):
                state["task_models"][t] = state["fast_model"]
    state["task_models"]["align"] = state["task_models"].get("align") or state["task_models"].get("translate") or ""

    if state["reasoning"] in ("", "auto"):  # 又短又多的工作不必思考：比較快，也不會把輸出上限用在思考上
        state["task_reasoning"] = {**state["task_reasoning"], **{t: state["task_reasoning"].get(t) or "off" for t in FAST_TASKS}}

    state["vlm_base_url"] = state["vlm_base_url"] or state["base_url"]
    state["vlm_api_key"] = state["vlm_api_key"] or state["api_key"]
    state["ocr_base_url"] = state["ocr_base_url"] or state["vlm_base_url"]
    state["ocr_api_key"] = state["ocr_api_key"] or state["vlm_api_key"]
    state["ocr_model"] = state["ocr_model"] or state["vlm_model"] or state["model"]
    state["embed_base_url"] = state["embed_base_url"] or state["base_url"]
    state["embed_api_key"] = state["embed_api_key"] or state["api_key"]
    state["rerank_base_url"] = state["rerank_base_url"] or state["embed_base_url"]
    state["rerank_api_key"] = state["rerank_api_key"] or state["embed_api_key"]

    if config.LLM_MOCK:
        configured = True
    elif state["provider"] == "anthropic":
        configured = bool(state["anthropic_api_key"])
    else:
        configured = bool(state["model"] and state["base_url"]) and (
            state["api_key"] not in ("", "EMPTY") or _is_local_host(state["base_url"])
        )

    state["source"] = source
    state["llm_configured"] = configured
    return state


def migrate_local_user_llm() -> None:
    """個人版改成只用系統層：舊版存在 local 使用者層的模型設定搬進系統層（原本使用者層優先，所以覆蓋系統值），搬完刪掉。
    金鑰兩層都用同一把 Fernet 加密，原樣搬即可。"""
    uid = config.LOCAL_USER_ID
    us = db.get_settings(uid)
    if not any(k in us for k in ("llm", "target_lang", "s2_api_key")):
        return
    ul = us.pop("llm", None)
    moved = {k: v for k, v in ul.items() if k != "enabled" and not k.startswith("has_") and v not in ("", None)} \
        if isinstance(ul, dict) and ul.get("enabled") else {}
    for k in ("target_lang", "s2_api_key"):
        v = us.pop(k, None)
        if v:
            moved[k] = v
    if moved:
        db.set_system_config({**db.get_system_config(), **moved})
    db.set_settings(uid, us)


def effective_summary(cfg: dict) -> dict:
    """回傳不帶金鑰的有效設定摘要，供 /api/me/llm 與 /api/console/overview 使用。"""
    return {
        "provider": cfg["provider"],
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "fast_model": cfg["fast_model"],
        "vlm_model": cfg["vlm_model"] or cfg["model"],
        "ocr_model": cfg["ocr_model"],
        "embed_model": cfg["embed_model"],
        "rerank_model": cfg["rerank_model"],
        "context_tokens": cfg["context_tokens"],
        "reasoning": cfg["reasoning"],
        "target_lang": cfg["target_lang"],
        "source": cfg["source"],
        "llm_configured": cfg["llm_configured"],
    }


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified


def validate_http_url(url: str, allow_private: bool) -> str:
    """驗證網址格式並依 allow_private 防範 SSRF 內網探測。"""
    u = (url or "").strip()
    p = urlparse(u)
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise HTTPException(400, "請輸入有效的 http 或 https 網址")
    if allow_private:
        return u
    host = p.hostname.lower()
    if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal", ".svc", ".cluster.local")):
        raise HTTPException(400, "不允許連線至內部網路位址")
    try:
        if _is_forbidden_ip(host):
            raise HTTPException(400, "不允許連線至內部網路位址")
        return u
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return u  # 離線環境無 DNS 時交由實際請求處理
    for info in infos:
        addr = info[4][0].split("%", 1)[0]
        try:
            if _is_forbidden_ip(addr):
                raise HTTPException(400, "不允許連線至內部網路位址")
        except ValueError:
            continue
    return u
