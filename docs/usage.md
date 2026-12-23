# API 用量記錄

每次呼叫 Claude 結束時，`backend/llm.py` 的 `_record()` 會從回應的 `usage` 讀出 token 數，存成 `llm_usage` 表裡的一列：

- 時間、使用者、論文、功能（`chat`、`translate`…）、實際用的模型；
- 輸入、輸出、快取寫入、快取讀取的 token 數；
- 估算的美元金額，用 `llm.PRICES` 價目表計算。快取寫入以輸入價 ×1.25 計算；價目調整時要改這張表。

使用者和論文由 `current_user()` / `_paper_or_404()` 寫進 `llm.usage_ctx`。背景工作（預翻譯、書目）建立時會複製這個值，所以也會記到觸發它的那篇論文。

## 誰看得到
只有 `ADMIN_USERS` 名單裡的人看得到：
- 名單用 email（oidc）或使用者 id（dev），以逗號分隔；
- 本機設在 `.env`，正式環境設在 ConfigMap。

看的地方是後台的「用量」（`/console/#usage`），個人的在「設定 → 我的 API 用量」。後台可以：
- 換單位（Tokens、花費、次數）與期間（24 小時到 90 天），並和前一個同樣長、同樣進度的期間比較；紀錄不夠長就不比；
- 點某一天只看那天；點功能、模型、使用者或論文只看那一項，圖上同時留著全部的量當背景。

API 是 `GET /api/console/usage?days=30&t=&task=&model=&user=&paper=`，`t` 是某一段的開頭（`series[].t`）。期間從同一刻起算：1 天是最近 24 個整點，更長是含今天的日曆天，所以總覽、用量和 CSV 的總數一致。
舊的 API 是 `GET /api/admin/usage?days=30`，非管理者呼叫會得到 403。

事件列表、論文診斷、唯讀檢視別人的論文與使用者回報見 docs/admin.md。

## 匯出 CSV
用量頁右上的「CSV」會下載所選期間的每一筆呼叫（新的在前），檔名是 `lantern-usage-{days}d.csv`。

API 是 `GET /api/admin/usage/export?days=30`：只限管理者（其他人 403），`days` 限 1–365。欄位依序是：

`time`, `user`, `user_id`, `paper_id`, `paper_title`, `task`, `model`, `input`, `output`, `cache_write`, `cache_read`, `cost_usd`

- `time`：伺服器時區的 ISO 8601，例如 `2026-11-05T14:03:11+08:00`；
- `user`：email，沒有就用名字或 user id；背景工作沒有使用者時留空；
- `paper_title`：論文已刪除時留空；
- 檔案是 UTF-8 加 BOM，Excel 直接開中文標題才不會變亂碼；
- 開頭是 `= + - @` 的文字會在前面補 `'`，避免 Excel 把論文標題當公式執行。

## 價目修正
Sonnet 5.5 的快取讀取價原本誤設為 0.20，已改成正確的 0.10 美元／百萬 token。修正前記下的列會高估 Sonnet 的快取讀取花費，舊資料不會重算。

## 沒記到的
- 走 OpenAI 相容服務（自架 vLLM）的呼叫：沒有 API 費用，所以不記。
- 中途失敗、沒有拿到最終訊息的串流。
- 實際帳單以 Anthropic Console 為準；這裡是依價目表估算，用來看「哪個功能最花錢」。
