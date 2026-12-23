<p align="center">
  <img src="docs/assets/hero.svg" alt="Lantern — 燈下的那一頁" width="100%">
</p>

<p align="center">
  <a href="https://github.com/frog8174/lantern/actions/workflows/ci.yml"><img src="https://github.com/frog8174/lantern/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/frog8174/lantern/releases"><img src="https://img.shields.io/github/v/release/frog8174/lantern" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a>
</p>

古希臘神話中，薛西弗斯受諸神之罰，終日推石上山；將及山脊之際，巨石便循自身的重量滾回谷底，周而復始。世人多視之為徒勞，唯有潛心治學、在長夜裡細讀過書的人懂得，這道往復不息的山坡，原是求知最誠實的形貌。讀通一篇文獻，註腳裡往往浮現十道更深的叩問；剛將一處推導理順，新的反例又把假設退回山腳。生也有涯而知無涯，學問從無一勞永逸的峰頂；眼界每推高一寸，未知的疆域便向遠處展開一分。

這個時代偏愛捷徑，總想將數十頁的思辨折成三行結論，彷彿略過跋涉，便能直抵理解。然而真正的閱讀終究無法代勞。思想的分量不在終點的摘要裡，而在掌心抵住粗石的阻力之中：在作者欲言又止的但書間駐足，在一段晦澀的論證前反覆折返，親身走過從迷惘到清明之間那段孤獨的陡坡。巨石縱使一次次滾落，山徑已留下步履；那個回到坡底、再度俯身的人，目光與筋骨早已異於昨日。

在 Lantern 的深色書桌上，黑繪陶勾勒的薛西弗斯有時弓身推石，有時佇立嶺上，倦了便倚石小憩；桌角懸著的那盞馬燈，則將一圈暖光收束於眼前攤開的這一頁。燈不許諾山會變矮，只替你照亮字裡行間的脈絡，守住昨夜擱筆時的圈點、眉批與未竟的追問。夜色尚深，山路猶長；燈還亮著，便能從容再讀一頁。

---

## 快速開始

單一容器映像同時支援個人自架與團隊部署。

### 個人一鍵啟動（Docker Compose）

```bash
docker compose up -d
```

打開 `http://localhost:7800`，預設為單人免登入模式（`AUTH_MODE=local`）。點右上角「管理後台」→「模型」，挑選服務商範本（OpenAI、Anthropic Claude、Google Gemini、OpenRouter、DeepSeek、Ollama 或 vLLM），貼上 API Key 並按「測試連線」、「儲存設定」即可使用（個人版的模型設定只在這一處）。

- 所有資料（`app.db`、PDF、縮圖與加密主金鑰 `.secret_key`）保存在 `./data`。
- 預設只開給本機（`127.0.0.1`）：免登入模式不適合讓同網路的人連。要多人使用請改 `AUTH_MODE=password`，並調整 `docker-compose.yml` 的 `ports`。
- 模型、開放註冊、SSO 等也可以寫在 `.env`（從 `.env.example` 複製），`docker compose` 會讀進去（需要 Docker Compose 2.24 以上）。
- 介面用到的程式都在映像裡，沒有外網也能用；只有網路字體會改用電腦裡的字體。
- 容器已設定 `host.docker.internal`，可直接連接宿主機的 Ollama（`http://host.docker.internal:11434/v1`）或 vLLM。

### 本機開發（`uv`）

```bash
uv sync
cp .env.example .env
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 7800
```

想先看介面可於 `.env` 設 `LLM_MOCK=true`；Windows 若遇 Hyper-V 保留埠錯誤（`[WinError 10013]`），改換其他 port 即可。

### 團隊部署（Kubernetes 與管理後台）

部署清單位於 `deploy/k8s/`，步驟見 [docs/deploy.md](docs/deploy.md)。預設採 `AUTH_MODE=password`：首次開啟網頁建立第一位管理員帳號，免架設外部 Keycloak；也支援 `AUTH_MODE=oidc` 對接既有 SSO。

---

## 閱讀介面與核心能力

<p align="center">
  <img src="docs/assets/reader-preview.svg" alt="Lantern 閱讀器三欄版面與互動示意" width="100%">
</p>

- **保留版面對照翻譯**：支援原文、譯文疊上與左右並排三種模式，保留原圖表與版面位置；接上 LaBSE 時可預先算出整頁句對，選字即時同步高亮。
- **語境感知解釋與框選問圖**：選取文字（`E`）自動帶入標題、摘要與前後頁給模型解釋並可追問；按住 `Shift` 拖曳框選圖表或公式直接送視覺模型；滑過正文 `Figure` / `Table` 即浮出原圖預覽。
- **頁邊標註與私人筆記**：自動畫重點會將「新穎 / 方法 / 結果」引線標在紙外留白；右側筆記分頁支援 Markdown、LaTeX、一鍵引用原文（含可點回原處的深連結）、由標註擬初稿、匯出 `.md` 與獨立列印。
- **研究主題 Wiki 與論文對話**：可將多篇論文歸入同一個研究主題，自動維護概念頁與跨論文問答（每條說法附 `[[paper:id#p頁碼]]` 出處）；單篇聊天支援短文整篇快取、長文混合檢索（Embedding + BM25 + Rerank）。
- **模型設定與管理後台**：個人自架（`local`）統一於頂列「管理後台 → 模型」設定 API Key 與主力／輕量模型分流；團隊部署（`password` / `oidc`）另支援管理員於管理後台（`/api/console/*`）設定全站預設、管理帳號、匯出用量 CSV、檢視事件診斷，並可開放使用者於設定頁自備金鑰（BYOK）。

<details>
<summary>閱讀頁快捷鍵</summary>

| 動作 | 快捷鍵／操作 |
|---|---|
| 解釋選取文字 | `E` |
| 翻譯選取段落 | `T` |
| 畫螢光筆 | `H`（滑過工具列可換色） |
| 燈下模式：只照亮正在讀的地方 | `L`（或頂列「燈下」）；`Shift + L` 只照游標周圍；右上旋鈕調整範圍 |
| 寫頁邊註解 | `C` 或選字後按右鍵 |
| 引用原文至筆記 | `Q` |
| 框選圖表或公式 | 按住 `Shift` 拖曳 |
| 移動頁面／關閉浮動卡片 | 按住 `Ctrl / ⌘` 拖曳；`Esc` 關閉 |

</details>

---

## 架構與安全

<p align="center">
  <img src="docs/assets/architecture.svg" alt="Lantern 系統架構與三層動態模型路由" width="100%">
</p>

個人自架（`AUTH_MODE=local`）採「管理後台 → `.env`」單層系統設定；團隊部署（`password` / `oidc`）依「個人 BYOK → 管理後台系統設定 → `.env` 預設」三層順序解析，並對不同服務商的 HTTP 400 參數差異自動退讓記憶。各服務商範本、12 元件模型分流、本機 12GB 顯卡跑 vLLM / Qwen3.5-9B 與已知限制，請見 [docs/models.md](docs/models.md)。

| `AUTH_MODE` | 適用場景 | 機制 |
|---|---|---|
| `local` | 個人自架 | 免登入直接進單人管理帳號，自動隱藏登出與問題回報 |
| `password` | VPS / 團隊 K8s | 內建帳密（`scrypt` 雜湊 + 簽章 Cookie），首次啟動建管理員 |
| `oidc` | 企業 / 學校 SSO | Authlib OIDC Authorization Code + PKCE S256（[docs/auth.md](docs/auth.md)） |
| `dev` | 本機開發 | 測試名片免密碼登入 |

- **金鑰加密**：寫入 SQLite 的所有 API Key 以 Fernet 加密（主金鑰讀 `LANTERN_SECRET_KEY` 或自動產生於 `DATA_DIR/.secret_key`），API 回傳一律遮罩。
- **SSRF 防護**：多人公開部署可關閉 `ALLOW_PRIVATE_URLS`，阻擋非管理員匯入或連接 `localhost` 與內網 IP。
- **輕量探針**：未登入呼叫 `/api/health` 僅回狀態不觸發模型請求，避免匿名消耗額度。

---

## 測試與設計文件

```bash
uv sync
uv run pytest -q
```

- 視覺與字體規範：[docs/design.md](docs/design.md)
- 模型配置與本機 GPU 建議：[docs/models.md](docs/models.md)
- 閱讀器、筆記與研究主題 Wiki：[docs/reader.md](docs/reader.md) ｜ [docs/notes-design.md](docs/notes-design.md) ｜ [docs/wiki.md](docs/wiki.md)
- 檢索、對齊與 RAG：[docs/chat-rag.md](docs/chat-rag.md) ｜ [docs/retrieval.md](docs/retrieval.md) ｜ [docs/labse.md](docs/labse.md)
- 認證、後台、部署與分支規範：[docs/auth.md](docs/auth.md) ｜ [docs/admin.md](docs/admin.md) ｜ [docs/deploy.md](docs/deploy.md) ｜ [docs/backup.md](docs/backup.md) ｜ [docs/notify.md](docs/notify.md) ｜ [docs/branches.md](docs/branches.md)
- 安全護欄：[docs/guardrails.md](docs/guardrails.md)

參與開發請看 [CONTRIBUTING.md](CONTRIBUTING.md)，安全性問題請依 [SECURITY.md](SECURITY.md) 私下回報，版本變更見 [CHANGELOG.md](CHANGELOG.md)。

授權條款：[MIT License](LICENSE)。
