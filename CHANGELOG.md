# 變更紀錄

格式參考 [Keep a Changelog](https://keepachangelog.com/zh-TW/1.1.0/)，版號依 [語意化版本](https://semver.org/lang/zh-TW/)。

## [0.4.0] - 2026-12-17

第一個公開版本：同一份程式碼支援個人自架與團隊部署。

### 新增
- 四種登入模式：`local`（單人免登入）、`password`（首次開啟建立管理員）、`oidc`、`dev`。
- 全頁管理後台：模型與系統設定、使用者管理、用量與花費、事件與診斷。
- 三層模型設定（個人 BYOK → 管理後台 → `.env`），金鑰以 Fernet 加密存放；個人版只有管理後台一層。
- 服務商範本：OpenAI、Anthropic、Google Gemini、OpenRouter、DeepSeek、Ollama、vLLM。
- 各家通用的「推理強度」（自動／關閉／低／中／高），自動換成各服務商的參數；不支援時自動略過並記住。
- 用量頁以 token 為主：每日堆疊長條圖、依功能與模型的占比、明細表與 CSV 匯出；花費標示為估算。
- `docker-compose.yml` 一鍵自架；SSRF 防護；MIT 授權。

### 變更
- 不再內建預設模型，第一次使用到管理後台設定；Max Output Tokens 預設 8192。
- 管理後台與部分主介面控制項改用 Master UI，套上 Lantern 的書桌與燈光材質；中文字級統一不小於 14px。
- Kubernetes 部署清單改成去敏範本，私人網域與覆蓋檔放 `deploy/overlays/local/`。

### 相容
- 舊設定 `DISABLE_THINKING=true` 視為推理強度「關閉」，`LLM_EFFORT` 視為對應強度。
- 個人版第一次啟動時，把原本存在使用者層的模型設定搬到系統設定。

## 0.3.x

實驗室內部版本，未公開發布；細節見 git 歷史。

[0.4.0]: https://github.com/frog8174/lantern/releases/tag/v0.4.0
