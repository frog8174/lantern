# Workspace LLM Wiki（MVP）

前後端共用規格。參考 Karpathy「LLM Wiki」模式：原始論文不動、wiki 頁由 LLM 擁有並維護、這份文件就是給 LLM 的整理規則（schema）。

## 決定
- 觸發：手動按「更新 Wiki」；只整理還沒整理過的論文（增量）。
- 頁面由 LLM 起草，使用者可以改；改過的頁 LLM 不再重寫（見「第三階段」）。
- 語言：按「更新 Wiki」的人用的語言（docs/languages.md），專有名詞保留英文原文。換語言不會重寫舊的頁。
- 每個說法都要能回到原文：引用寫成 `[[paper:<pid>#p<頁碼從 1 起>]]`。

## 資料表（`backend/db.py`）
```
wiki_pages    (workspace_id, slug, title, markdown, sources TEXT /*JSON [pid]*/, updated REAL,
               PRIMARY KEY (workspace_id, slug))
wiki_ingested (workspace_id, paper_id, ingested REAL, PRIMARY KEY (workspace_id, paper_id))
```
- 刪除 workspace → 一併刪它的 wiki 兩張表資料。刪除論文 → 刪 `wiki_ingested` 該篇；頁面保留（shortcut）。

## 頁面種類與 slug
| 種類 | slug | 內容 |
|---|---|---|
| 首頁 | `index` | workspace 主題概述 + 所有頁面分類目錄 |
| 論文頁 | `paper-<pid>` | 這篇的問題、方法、結果、限制，連到相關概念頁 |
| 概念 / 方法 / 資料集頁 | 小寫英文 kebab，例 `attention-mechanism` | 跨論文整理：定義、各論文怎麼用、比較、爭議 |

連結語法（Markdown 內）：
- 頁面互連：`[[slug]]` 或 `[[slug|顯示文字]]`
- 引用原文：`[[paper:<pid>#p<n>]]`

## 更新流程（後端 `features.py`，提示詞在 `prompts.py`）
對每篇未整理的論文：
1. 取材：標題、摘要；有快取的 summary 就用，沒有就取全文；太長的論文用逐章重點（docs/chat-rag.md）。
2. 規劃：LLM 回 JSON：`{paper_page: {title, markdown}, concepts: [{slug, title, note}]}`，給它現有頁面的 slug/title 清單，優先沿用既有概念頁（避免同義重複頁）。
3. 每個概念頁：給舊 markdown（沒有就空）+ 這篇的重點，LLM 回整頁新 markdown（合併，不是附加），保留舊引用。
4. 全部論文處理完，重寫 `index`。
5. 每篇完成就寫 `wiki_ingested`，中斷後重按只做剩下的。
- 用 `llm` 既有的 task 路由（新增 task 名稱 `wiki`，`.env` 可設 `LLM_MODEL_WIKI`，沒設走預設）。`LLM_MOCK` 時回固定假內容，測試不打模型。

## API
| 方法 | 路徑 | 回傳 |
|---|---|---|
| GET | `/api/workspaces/{wid}/wiki` | `{pages: [{slug, title, updated}], pending: <未整理論文數>}`，index 排第一 |
| GET | `/api/workspaces/{wid}/wiki/{slug}` | `{slug, title, markdown, sources, updated}`；不存在 404 |
| POST | `/api/workspaces/{wid}/wiki/update` | SSE（沿用 `sse()`）。每則 `{"t": JSON 字串}`，內容 `{"msg": "...", "done": n, "total": m}`；結束 `[DONE]`；錯誤照 `sse()` 的 `{"error"}` |
- 都要登入且 workspace 屬於自己（`_ws_or_404`）。
- 更新是伺服器背景任務，不綁瀏覽器連線：重新整理、離開頁面都不會中斷。GET 清單多回 `running`；
  已在跑時再 POST 不會另跑一份，而是接上同一個進度串流（前端打開 Wiki 看到 `running` 就自動接回）。

## 前端
- workspace 頁標題下加分頁切換：「論文」｜「Wiki」。
- Wiki 分頁：左側頁面清單（index 置頂），右側用既有 markdown 渲染（marked + DOMPurify + KaTeX，同 app.js 現有函式）顯示。
- `[[slug]]` → 站內連結切頁；`[[paper:<pid>#p<n>]]` → 上標小號碼，同一篇論文同一個號碼（`renderCited`）。滑過或聚焦顯示論文與頁碼，觸控裝置點一下顯示；頁尾「出處」列出每個號碼的論文和頁碼，點頁碼就開那一頁。
- 「更新 Wiki」按鈕，旁邊顯示 pending 數；更新中顯示 SSE 的 msg 與進度，結束後重載清單。pending 為 0 時按鈕停用。
- 空狀態：還沒有任何頁面時，說明按「更新 Wiki」會做什麼。
- 不用 `prompt()/confirm()/alert()`。

## 這次不做
定期一致性檢查、論文移出 workspace 時改寫頁面。（問答在第二階段、編輯與版本在第三階段補上。）

---

# 第二階段：Wiki 問答、自動更新、反向連結

## 1. Wiki 問答（workspace 第三個分頁「論文｜Wiki｜問答」）
**流程（先查 wiki，不做向量 RAG）**
1. 頁面挑選：wiki 全文估計放得進 context（沿用 features 的 token 估算與 `LLM_CONTEXT_TOKENS` 規則）就全部帶上；
   放不下就把每頁 slug、title、前 300 字給 LLM，請它挑最多 6 頁（`complete_json`）。
2. 補原文：從挑中頁面的 `sources` 論文，挑被最多頁面引用的 5 篇，用 `reading.look()` 各讀相關的完整小節，標成 `[[paper:<pid>#p<n>]]` 可引用的來源。
3. 回答：系統規則同 `WIKI_RULES`（語言、引用、連結格式、不捏造；wiki 沒寫到就明說）；可用 `[[slug]]` 指向 wiki 頁。
   帶最近 10 則對話。task 名稱 `wiki`（沿用 `LLM_MODEL_WIKI`）。

評測（`uv run python -m eval.wiki_eval`，qwen4，10 篇論文建成一個主題、50 題，2026-12-23）：

| 做法 | 平均分 | 數字答到 | 頁碼標對 | 內容（token，中位數） | 秒 |
|---|---|---|---|---|---|
| 以前：每篇來源論文各取 4 小段 | 1.86 | 92% | 93% | 133k | 64 |
| 現在：相關頁面＋最多 5 篇的完整小節 | 1.90 | 96% | 97% | 25k | 38 |

已知問題：50 題有 1 題沒讀到該讀的那篇，因為那 5 篇是照「被幾頁引用」挑的，不是照和問題的關係。

**資料表**：`wiki_messages (id INTEGER PK AUTOINCREMENT, workspace_id, role, content, created)`；刪 workspace 一併刪。

**API**
| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/api/workspaces/{wid}/ask` | body `{question, papers?}`，`papers` 見「只看選的論文」。SSE，和單篇聊天一樣每則 `{"t": 文字片段}`，串完寫入 wiki_messages（user + assistant）。wiki 沒有任何頁面 → 400「先按更新 Wiki」 |
| GET | `/api/workspaces/{wid}/ask` | `[{id, role, content, papers}]` 最近 50 則，舊到新 |
| DELETE | `/api/workspaces/{wid}/ask` | 清空對話 `{ok: true}` |
| POST | `/api/workspaces/{wid}/ask/save` | body `{question, answer}` → LLM 把這則問答整理成一頁 wiki（保留引用），slug `qa-<new_id>`，title 用 LLM 給的短標題，sources = 答案引用到的 pid。回 `{slug, title}` |

**前端**：問答分頁＝對話串（沿用單篇聊天的樣式與 markdown 渲染）、輸入框、清空按鈕。回答裡 `[[slug]]` 點了切到 Wiki 分頁該頁；
`[[paper:…]]` 引用同 Wiki 頁的引用標記。每則回答底下「存成 Wiki 頁」→ 成功後提示並可點過去。wiki 沒頁面時顯示引導（去 Wiki 分頁按更新）。

## 2. 加入論文就自動更新 Wiki（每個 workspace 各自設定）
- 「整理方式」裡的開關（`auto`，預設關）。0.5.0 以前是使用者設定，升級時搬到他當時的每個 workspace。
- 開啟時：論文加入某 workspace（上傳/arXiv 帶 workspace、或 `POST /api/workspaces/{wid}/papers`）→ 該 workspace 沒在跑就啟動同一個背景更新任務；
  在跑的話，任務結束前若又有 pending 且設定仍開著，就接著再跑一輪（直到沒有 pending）。

## 3. 閱讀頁反向連結
- `GET /api/papers/{pid}/wiki` → `[{workspace_id, workspace_name, slug, title}]`：使用者自己的 workspace 中，sources 含這篇的 wiki 頁（論文頁排最前）。
- 前端：閱讀頁右側「摘要」分頁底下加一段「在 Wiki 中」（沒有就不顯示），點了回到該 workspace 的 Wiki 分頁並打開那頁。

---

# 第三階段：改 Wiki、只看選的論文（0.5.1）

## 1. 改一頁
- **編輯**：在同一張紙上改 Markdown，用筆記的編輯器。沒存就離開的內容留在瀏覽器，下次編輯接著寫。
- **請 AI 改**：挑常用的要求或自己寫。模型拿到這一頁、最多 5 篇來源論文裡相關的原文和要求（提示詞 `wiki_revise`），回改好的整頁；前端一段一段比給人看，按「採用」才存。
- **歷史版本**：每次內容被換掉，舊的那份進 `wiki_versions`，每頁留 20 份，最近一份 AI 寫的一定留著。換回 AI 寫的那份，這一頁就恢復自動整理。
- **改過的頁不重寫**：概念頁把新論文的重點接在最後的「新加入的論文」，論文頁和首頁不動。模型正在寫的時候使用者存了，留使用者的。只改標題不算改過。
- 同時改：存的時候帶讀到的 `updated`，對不上回 409 和伺服器那份；再按一次才會用自己的，被換掉的留在歷史版本。

## 2. 整理方式
每個 workspace 一份 `{length, parts, note, auto}`，之後整理新論文時加進 `wiki_plan`、`wiki_page` 的提示詞（`prompts.wiki`）。已經寫好的頁不會自己重寫。

## 3. 只看選的論文
問答左邊點論文，就只依據那幾篇；沒點任何一篇是看全部。選了之後：
- 只帶來源**全部**在選取範圍內的 wiki 頁；混有其他論文的概念頁和首頁整頁不帶；
- 每一篇都讀原文（最多 8 篇），不是照被引用的次數挑；
- 之前的對話只帶範圍沒有超出這次選取的。

## 資料表
```
wiki_edited   (workspace_id, slug, edited REAL)                         使用者改過的頁
wiki_versions (id, workspace_id, slug, title, markdown, mine, saved)    換掉的舊內容，mine＝使用者寫的
wiki_rules    (workspace_id, value JSON)                                整理方式
wiki_messages 多一欄 papers（JSON，NULL＝全部）
```
前三張另開、不加欄位在原本的表上，退回 0.5.0 時舊程式照樣能寫入。

## API
| 方法 | 路徑 | 說明 |
|---|---|---|
| PUT | `/api/workspaces/{wid}/wiki/{slug}` | `{title, markdown, base}` → 存好的那頁；`base` 對不上回 409 |
| DELETE | `/api/workspaces/{wid}/wiki/{slug}` | 刪一頁和它的歷史；首頁不能刪 |
| GET | `/api/workspaces/{wid}/wiki/{slug}/versions` | 以前的內容，新的在前 |
| POST | `/api/workspaces/{wid}/wiki/{slug}/versions/{id}/restore` | 換回去 |
| POST | `/api/workspaces/{wid}/wiki/{slug}/revise` | `{instruction}` → SSE，只回內容、不存 |
| GET／PUT | `/api/workspaces/{wid}/wiki-rules` | 整理方式 |
