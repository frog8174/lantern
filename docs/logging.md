# 日誌

`backend/log.py` 在 app 載入時呼叫 `setup()`，日誌會送到兩個地方。

## stdout：一行一個 JSON
所有日誌都寫到 stdout，包括 uvicorn 的啟動訊息和 HTTP access log。uvicorn 原本的純文字 handler 會被拿掉。

每一行的欄位：
- `ts`：時間，ISO 8601 格式，帶時區；
- `level`：等級；
- `logger`：來源，例如 `lantern.sse`、`lantern.wiki`、`uvicorn.access`；
- `msg`：訊息內容；
- `user`、`paper`：知道是誰、哪篇論文時才有，從 `llm.usage_ctx` 取得；
- `task`：LLM 功能名稱。`llm.stream_chat` 失敗時會標在例外上，日誌從那裡讀；後台靠它知道是哪個功能壞了；
- `exc`：有例外時附上 traceback；
- 模型呼叫（`lantern.model`）和解析 PDF（`lantern.ingest`）另外帶時間和結果，見 docs/timeouts.md。

```sh
kubectl -n lantern logs deploy/lantern | jq -c 'select(.level=="ERROR")'           # 只看錯誤
kubectl -n lantern logs deploy/lantern --since=1h | jq -r 'select(.exc) | .ts, .exc' # 看 traceback
kubectl -n lantern logs deploy/lantern | grep -v uvicorn.access                      # 不看 access log
```

沒有 jq 時，可以用 `python3 -c 'import sys,json;[print(json.dumps(json.loads(l),ensure_ascii=False,indent=1)) for l in sys.stdin]'` 代替。

## events 表：WARNING 以上
WARNING 以上的日誌另外寫進 SQLite 的 `events` 表，Pod 重啟後還查得到。欄位如下：
- `ts`、`level`；
- `source`：logger 名稱；
- `user_id`、`paper_id`、`task`；
- `message`；
- `detail`：traceback；逾時則是具體的經過（docs/timeouts.md）。都沒有時是 NULL。

每次啟動和寫入時，會刪掉超過 `EVENTS_KEEP_DAYS` 天的資料，預設 30 天。資料庫寫入失敗時只會印到 stderr，不會影響原本的請求。

```sh
kubectl -n lantern exec deploy/lantern -- sqlite3 /data/app.db \
  "SELECT datetime(ts,'unixepoch','localtime'), level, source, user_id, message FROM events ORDER BY ts DESC LIMIT 20"
```

## 會記下哪些失敗
| logger | 什麼時候 | 等級 |
|---|---|---|
| `lantern.http` | 沒接住的例外，回應 500 `{"detail": "internal error"}` | ERROR + traceback |
| `lantern.sse` | 串流回答失敗，前端也會看到錯誤 | ERROR + traceback（模型沒有回應、排隊太久不附） |
| `lantern.wiki` | 背景 wiki 更新失敗 | ERROR + traceback |
| `lantern.backup` | 自動備份失敗、資料磁碟快滿（docs/backup.md） | ERROR |
| `lantern.retrieval`、`lantern.chat` | embedding、改寫、rerank 失敗，已改用退路 | WARNING |
| `lantern.usage`、`lantern.bib`、`lantern.align`、`lantern.auth` | 用量記錄、書目、逐句對應、OIDC callback 失敗 | WARNING |

Starlette 會把 500 的例外再交給 uvicorn 記一次（`Exception in ASGI application`）。`lantern.http` 已經記過這筆，所以 uvicorn 這份會被濾掉。

## 設定
- `LOG_LEVEL`：預設 `INFO`。設成 `WARNING` 就不輸出 access log。
- `EVENTS_KEEP_DAYS`：預設 `30`。
- `httpx` 固定只記 WARNING 以上，否則每個模型請求都會多一行。
