# 參與開發

## 環境

```bash
uv sync
cp .env.example .env
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 7800
```

不想接模型時，`.env` 設 `LLM_MOCK=true`。前端是純 HTML／CSS／JS，沒有建置步驟，改完重新整理就好。

## 測試

```bash
uv run pytest
```

測試用假的 OpenAI／Anthropic API（`tests/fake_api.py`），不會打真的服務。CI 另外會跑 `node --check frontend/app.js`、檢查 `index.html` 沒有重複 id，並建置 Docker 映像。

改到前端時，請在淺色、深色與手機寬度（390px）各看一次。

## 分支與提交

- 分支命名見 [docs/branches.md](docs/branches.md)：`feat/*`、`fix/*`、`chore/*`，從 `main` 切出，用 PR 合回。
- 一個 PR 做一件事；說明寫清楚「解決什麼、怎麼驗證」。

## 介面

- 視覺規範在 [docs/design.md](docs/design.md)：燈光色只代表目前位置與焦點，朱色只用在刪除與錯誤，中文最小 14px，不用中點分隔。
- 管理後台與部分控制項用 [Master UI](https://ui.master.co)（`frontend/vendor/master-ui.css`，只在 `class="mui"` 的區塊內生效）。要加元件時改 `scripts/vendor_master_ui.py` 的清單後重跑，不要手改 vendor 檔。

## 不要提交

金鑰、`.env`、`DATA_DIR` 內容、私人網域與部署覆蓋檔（放在 `deploy/overlays/local/`，已被忽略）。
