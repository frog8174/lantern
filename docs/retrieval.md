# 論文聊天的檢索服務：bge-m3 ＋ reranker

聊天時 `backend/retrieval.py` 找出相關段落，再由 `backend/reading.py` 換成完整的小節送給模型（docs/chat-rag.md）。原本只有關鍵字（BM25），中文問題對英文論文幾乎對不到；這兩個服務補上跨語言的語意檢索：

| 服務 | 模型 | 用途 | 端點 |
|---|---|---|---|
| `bge-m3` | `BAAI/bge-m3`（1024 維） | 段落與問題轉向量，算相似度粗撈 | `/v1/embeddings`，模型名 `bge-m3` |
| `bge-reranker` | `BAAI/bge-reranker-v2-m3` | 粗撈的候選段落逐一和問題比對、重新排序 | `/v1/rerank`，模型名 `bge-reranker` |

## 部署（`deploy/k8s-retrieval/`）
跟 LaBSE 同一套做法（docs/labse.md）：vLLM `v0.28.0`、同 namespace `lantern-services`，**共用 Secret `labse-secrets` 的 `VLLM_API_KEY`**（不用再建 Secret）。新的 PVC `hf-cache-retrieval` 15Gi 給兩個模型共用。

1. `kubectl apply -k deploy/k8s-retrieval`；第一次啟動各要下載約 2.3 GB。
2. `kubectl -n lantern-services get pods -l 'app in (bge-m3,bge-reranker)' -w` 等到 Ready。
3. 驗證（金鑰從環境變數讀）：
   ```bash
   VLLM_API_KEY=... uv run python deploy/k8s-retrieval/check_retrieval.py
   ```
   印出 `OK` 表示中文問題能找到對的英文段落、reranker 也把它排第一。

## 要注意
- **顯存**：bge-m3 設 `--gpu-memory-utilization 0.03`、reranker 設 0.08，和 LaBSE 的 0.03 加起來約 14%，同卡上的其他服務要留得下；卡比較小或啟動時報顯存不足就調高。
- **`--max-model-len 2048`**：`make_chunks` 會把段落切到 800 字元以內，中文約 800～1100 token；reranker 要把問題和段落一起算，2048 還有餘裕。不用模型上限 8192：長文本 reranker 的分數比較不準，送給 Claude 的段落也會變長、變貴。
- **網域**：Ingress 用 `lantern-bge.` / `lantern-reranker.example.com`，只給本機開發用；Lantern 正式環境走叢集內位址。

## Lantern 端設定
| 變數 | 本機 `.env` | 正式（k8s） |
|---|---|---|
| `EMBED_BASE_URL` | `https://lantern-bge.example.com/v1` | ConfigMap：`http://bge-m3.lantern-services.svc.cluster.local:8000/v1` |
| `EMBED_MODEL` | `bge-m3` | ConfigMap：`bge-m3` |
| `EMBED_API_KEY` | 同 `VLLM_API_KEY` | Secret `lantern-secrets` |
| `RERANK_BASE_URL` | `https://lantern-reranker.example.com/v1` | ConfigMap：`http://bge-reranker.lantern-services.svc.cluster.local:8000/v1` |
| `RERANK_MODEL` | `bge-reranker` | ConfigMap：`bge-reranker` |
| `RERANK_API_KEY` | 不設＝沿用 `EMBED_API_KEY` | 同左 |
| `LLM_MODEL_QUERY` | `anthropic:claude-haiku-5-5` | ConfigMap |

## 解析（`backend/pdf_parse.py`）
聊天、摘要、對照翻譯、Wiki 用的都是同一個 `_page_blocks()` 讀出來的文字。
- **雙欄**：照 PDF 原本的順序讀。以前由上往下排，10 篇論文 157 頁裡有 103 頁左右欄交錯，一句話會接到另一欄。拿版面模型的順序當標準，跳錯的次數從 544 降到 36。
- **表格**：一列一行，格子用「 | 」隔開（`_block_text()`）。完整保留的列從 37% 變成 58%；格子裡的字自己換行的表格還認不出來，照一般文字處理。
- **對照翻譯另外拆成格子**（`_cells()`）：只看每段字的位置和大小，不看框線，也不用模型。
  1. 照高度分列，找出左右隔開 0.8 個字以上的地方。
  2. 內文左右對齊時也會隔得開，所以要有證據才算表格：上下幾列空在同一個地方，或整塊就這一列，或隔了 4 個字以上。
  3. 圖說、內文和表格黏在同一塊的先切開；編號的清單一條一段；沒有並排、但每行只有幾個詞的，是圖例和標籤。
  4. 同一格裡換行的字接回來：話沒講完（for、and、連字號），或下一行小寫開頭。
  5. 記下每格的底色和字色。

  聊天和檢索不拆，表格一列一行比較好讀。10 篇論文 157 頁，平均一頁 0.05 秒。
- **參考文獻**：認得「[1]」「1.」、作者-年份（兩種縮排），以及「7. References」「[ 参 考 文 献 ]」這類標題。
- **看不見的字**：不放進內文，只提醒使用者（docs/guardrails.md）。
- **版面模型**：PyMuPDF 2.0 內建，表格更準，但一頁約 0.7 秒、多用約 300 MB 記憶體，所以沒用。

## 查詢流程（`retrieval.search()`）
1. 拿掉參考文獻區：從最後一個「References」標題開始，到下一個附錄標題為止。切段時這兩種標題一定會開新段。
2. 中文問題先用 `query` 模型（Haiku）改寫成英文。同一題只改寫一次，失敗就用原句。
3. 用 bge-m3 和 BM25 算混合分數，取前 30 段。
4. 用 reranker 重排，取前 k 段。**依名次，不設分數門檻**：中文問題的分數普遍偏低，但順序是對的。

容錯：
- reranker 掛了：退回混合分數。
- embedding 服務掛了：上傳照常，只建關鍵字索引。

## 重建索引
解析方式改過（見 CHANGELOG），或設好、換了 `EMBED_MODEL` 之後，執行 `uv run python -m backend.reindex`。
- 先備份 `data/app.db`。
- 一般論文會重新解析 PDF，內文、目錄、摘要、參考文獻都換新的；標題、翻譯、AI 摘要、標註和對話不動。
- 掃描版論文會用現有段落重算向量，保留 OCR 文字。
