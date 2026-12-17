# 模型配置、本機 GPU 建議與已知限制

個人自架（`AUTH_MODE=local`）統一透過「管理後台 → 模型與系統 → `.env`」進行單層系統設定；團隊部署（`password` / `oidc`）則透過「個人 BYOK → 管理後台系統設定 → `.env` 環境變數」三層順序決定實際呼叫的模型。多數情況在網頁挑好服務商範本、填入 API Key 與模型名稱即可；需要細部調整或自架 vLLM 時再參考本頁。

## 內建服務商範本

| 服務商 | 協定 | 預設端點 | 說明 |
|---|---|---|---|
| OpenAI | `openai` | `https://api.openai.com/v1` | `gpt-4o` / `gpt-4o-mini` |
| Anthropic (Claude) | `anthropic` | 官方 SDK | 支援 Prompt Caching、Effort 分級與安全 fallback |
| Google Gemini | `openai` | `https://generativelanguage.googleapis.com/v1beta/openai/` | 長 Context 可直接整篇送入 |
| OpenRouter | `openai` | `https://openrouter.ai/api/v1` | 單一金鑰切換多廠模型 |
| DeepSeek | `openai` | `https://api.deepseek.com/v1` | 適合低成本長文翻譯與問答 |
| Ollama (本機) | `openai` | `http://localhost:11434/v1` | 免 API Key，單機離線使用 |
| vLLM (本機) | `openai` | `http://localhost:8000/v1` | 高吞吐並發翻譯與視覺推論 |
| 自訂端點 | `openai` | 自填 | 適用 LiteLLM、LM Studio 或內部閘道 |

## 自動相容與降級機制

- **HTTP 400 參數退讓**：遇到端點拒收特定參數時會自動退讓重試並記住組合（移除 vLLM 專用的 `chat_template_kwargs`、`max_tokens` 轉 `max_completion_tokens`、移除推理模型不收的 `temperature` 或 `stream_options`）。
- **思考標籤過濾**：自動移除串流回答中的 `<think>…</think>` 推理內容。
- **主力與輕量模型分流**：填入 `fast_model` 後，翻譯、AI 大綱、建議問題、中英對齊與檢索改寫會自動改走輕量模型。
- **雙軌用量統計**：同時記錄 Anthropic 與 OpenAI（`stream_options.include_usage`）的輸入／輸出／快取 Token 數與估算費用。
- **零外部服務降級**：未設 Embedding / Reranker 自動退回 BM25；未設 LaBSE 句向量自動改問 LLM 對齊。

## 本機 12GB 顯卡啟動 vLLM 範例

vLLM 僅支援 Linux，Windows 使用者可於 WSL2 或另一台 GPU 主機啟動後填入對應的 `Base URL`：

```bash
vllm serve QuantTrio/Qwen3.5-9B-AWQ --served-model-name qwen3.5-9b --port 8000 \
  --max-model-len 65536 --gpu-memory-utilization 0.85 --reasoning-parser qwen3
```

- **Qwen3.5-9B**：文字、視覺看圖與 OCR 同一顆模型全包，64K context 足以將多數論文整篇送入。
- **PaddleOCR-VL-1.6（選配）**：掃描版 PDF 較多時可另開服務，設定 `OCR_BASE_URL`、`OCR_MODEL` 與 `OCR_PROMPT=OCR:`。
- **推理強度**：「管理後台 → 模型與系統」的「推理強度」（環境變數 `LLM_REASONING`），可選自動／關閉／低／中／高，預設「自動」＝不送參數、用模型自己的預設。各服務商的對應：OpenAI、Gemini、Ollama、新版 vLLM 用 `reasoning_effort`（關閉＝`none`）；自架 vLLM 的 Qwen、GLM 另外送 `chat_template_kwargs.enable_thinking=false`；DeepSeek 用 `thinking` 開關、強度只有低／高；OpenRouter 用 `reasoning.effort`；Claude 用 `output_config.effort`，關閉送 `thinking: disabled`。不是每個模型都能關閉或分級，被拒（HTTP 400）時會自動拿掉這個參數重送並記住。舊設定 `DISABLE_THINKING=true`、`LLM_EFFORT` 仍然有效。

## 各 AI 元件獨立模型覆寫（`.env` 進階）

除了 UI 的主力／輕量分流外，透過 `.env` 也能針對 12 個元件分別設定 `LLM_MODEL_<元件>`，並可用 `anthropic:` 或 `openai:` 前綴跨服務商混搭：

| 元件 | 環境變數 | 推薦角色（Claude 範例） | 用途 |
|---|---|---|---|
| 聊天 / 摘要 | `LLM_MODEL_CHAT`、`LLM_MODEL_SUMMARY` | Opus 5.5（medium） | 跨整篇推理；搭配 Prompt Caching 追問低成本 |
| 視覺看圖 | `VLM_MODEL` | Opus 5.5（medium） | 框選圖表、公式與表格判讀 |
| 解釋 / 標註 / 引用 / 筆記 | `LLM_MODEL_EXPLAIN`、`HIGHLIGHT`、`CITE`、`NOTE` | Sonnet 5.5（medium） | 高頻互動與精準照抄原句 |
| 掃描頁 OCR | `OCR_MODEL` | Sonnet 5.5（medium） | 版面還原與 LaTeX 轉寫 |
| 翻譯 / 大綱 / 建議 / 對齊 / 改寫 | `LLM_MODEL_TRANSLATE`、`OUTLINE`、`SUGGEST`、`ALIGN`、`QUERY` | Haiku 5.5（low） | 高吞吐批次工作 |

## 名詞解釋

- **BYOK（Bring Your Own Key）**：由使用者在個人設定填入自己的 API Key，不共用站點配額。
- **SSE（Server-Sent Events）**：透過單一 HTTP 連線持續推送文字片段，形成即時串流顯示。
- **RAG（檢索增強生成）**：先從論文找出相關段落再送進 Prompt，主要用於超出模型 Context 上限的長論文。
- **bbox / textLayer**：正規化座標（`0~1`）與 PDF.js 透明文字層，讓頁面縮放、選字與螢光筆座標精準對齊。

## 已知限制

- 掃描版 PDF 經 OCR 後可用聊天、摘要與整頁翻譯，但因沒有逐字座標，無法選字、自動標註或對照翻譯；局部提問請用「框選問 AI」。
- 自動標註靠模型逐字照抄原句再反查座標，少數被改寫的句子可能標不上原文。
- 圖表預覽依圖說與線條框定，跨頁或側欄圖說偶爾需改用框選提問。
- Semantic Scholar 未設定 `SEMANTIC_SCHOLAR_API_KEY` 時容易遇到限流（HTTP 429）。
- 選字工具列與框選為滑鼠操作設計，手機上較不好操作。
