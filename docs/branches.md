# 分支規範（Branch Conventions）

本專案採單一程式碼庫支援「個人自架（BYOK）」與「團隊 / 實驗室部署（OIDC / 帳密 + Console）」，主支 `main` 維持實驗室既有穩定版本，功能與開源整理透過獨立分支推進。

## 分支類型

| 前綴 | 用途 | 說明 |
|---|---|---|
| `main` | 實驗室穩定主支 | 凍結直接改訂，僅經審查整合穩定變更 |
| `chore/*` | 基礎建設與規範 | 版控忽略規則、CI/建置設定、分支與文件規範（例：`chore/oss-base`） |
| `feat/*` | 新功能開發 | 依模組切分疊加分支，每支通過測試後才往前疊加 |
| `fix/*` | 缺陷修補 | 針對特定 bug 的最小修補分支 |

## 開源產品化四步疊加分支

1. `chore/oss-base`（自 `main` 切出）：建立分支規範文件與強化 `.gitignore`。
2. `feat/step1-core-llm-config`：SQLite WAL 与系統設定表、Fernet 金鑰加密、三層動態設定解析、Per-User/System LLM client 快取、OpenAI 用量紀錄、Anthropic 參數退讓、`features.py` 動態語言與 context。
3. `feat/step2-auth-console-api`：四種登入模式（`local` / `password` / `oidc` / `dev`）、SSRF 防護、`/api/me/llm` BYOK 與 `/api/me/usage`、`/api/console/*` 管理後台端點。
4. `feat/step3-console-byok-ui`：前端 `password` 首次建置與登入介面、改版 Settings（Preset + BYOK + 連線測試 + 個人用量 + 未設金鑰引導）、全頁 `#consoleView` 管理後台。
5. `feat/step4-deploy-oss-polish`：`docker-compose.yml`、K8s 與文件去敏範本化、`LICENSE`、`README.md` 與 `.env.example` 更新、版號升至 `0.4.0`。
6. `feat/personal-console`：導入 `@master/ui` 與 `@master/icons`（光學尺寸 16/20px），個人模式收斂單層後台設定、跨廠統一 `LLM_REASONING`、Token-first 堆疊用量圖表與全版本 UI 元件對齊。

## 私有部署與敏感設定

- 實驗室或個人正式環境的網域、TLS、Secret、Kustomize 覆蓋檔，請放在本地忽略的 `deploy/overlays/local/`（或獨立私有倉庫），不要提交進公開分支。
- `.env.*`（`.env.example` 與 `deploy/k8s/models-*.env` 除外）、`.secret_key`、`*.key`、`*.pem`、`docker-compose.override.yml` 皆已列入 `.gitignore`。
