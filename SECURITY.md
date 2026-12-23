# 安全性政策

## 支援的版本

只修補最新的次版本（目前是 0.5.x）。

## 回報漏洞

請**不要**開公開 issue。到 [Security Advisories](https://github.com/frog8174/lantern/security/advisories/new) 私下回報，附上：

- 影響範圍（哪個端點、哪種登入模式 `local` / `password` / `oidc`）
- 重現步驟或 PoC
- 你的評估（例如能讀到別人的論文、拿到金鑰、SSRF）

收到後會在 7 天內回覆，修好後發布修補版並在 advisory 致謝（除非你希望匿名）。

## 部署者須知

- API 金鑰以 `DATA_DIR/.secret_key` 加密存放；這個檔案和 `app.db` 一起備份、一起保護，不要放進版本控制。
- 沒有設 `AUTH_MODE` 時一律要密碼（`password`）。
- `password` 模式猜錯太多次要等 15 分鐘：同一來源猜同一帳號 5 次，或合計猜同一帳號 30 次。前面沒有反向代理時，來源 IP 可以造假，擋得住的是第二條。
- PyMuPDF 帶進來的 onnxruntime 預設會把使用資訊送到微軟，Lantern 啟動時就關掉（`ORT_DISABLE_TELEMETRY=1`）。0.4.0 沒有關，請自己加上這個環境變數。
- `AUTH_MODE=local` 沒有登入，只適合綁在 `127.0.0.1` 或自己的內網；對外開放請用 `password` 或 `oidc`。
- `password` / `oidc` 模式預設擋掉指向私人網段的模型網址與匯入網址（SSRF 防護）；只有在信任所有使用者時才打開 `ALLOW_PRIVATE_URLS`。`local` / `dev` 預設允許，方便連本機的 Ollama 或 vLLM。
