# 部署到 k8s

檔案：`Dockerfile`、`.dockerignore`、`deploy/k8s/`（kustomize）。登入設計見 `docs/auth.md`。

## 架構
```
Ingress（Traefik，TLS）
  └ Service lantern :80
      └ Deployment lantern（replicas 1、Recreate）
          ├ ConfigMap lantern-config（非機密設定）
          ├ Secret lantern-secrets（client secret、session secret、模型 key）
          └ PVC lantern-data → /data（SQLite、PDF、縮圖）
```
- **單副本**：SQLite 只能單寫者；Wiki 更新等背景工作在程序記憶體。多副本前要先換 Postgres 與工作佇列。
- **Pod 重啟**：背景工作會中斷，已完成的部分（已翻的頁、已整理的論文）保留，重按會續做。
- **映像唯讀**：只有 `/data`（PVC）與 `/tmp`（emptyDir）可寫；以 uid 10001 執行，drop 所有 capabilities。

## 1. 映像
有現成的：`ghcr.io/frog8174/lantern`，0.6.2 起每一版都有，`amd64` 和 `arm64` 都能用。把 `deploy/k8s/kustomization.yaml` 的 `images.newName` 改成它就好；沒改的話 Pod 會停在 `ImagePullBackOff`。

改過程式、或叢集連不到外網，就自己建，`newName／newTag` 改成你推上去的那個：
```bash
docker build -t REGISTRY/lantern:0.6.2 .
docker push REGISTRY/lantern:0.6.2
```


## 2. 登入模式設定（password 或 OIDC）
- **內建帳密（`AUTH_MODE=password`，預設推薦）**：不用架設外部 SSO，首次開啟網站依畫面提示建立第一位管理員，之後可在管理後台 **Console → 使用者** 建立帳號或決定是否開放註冊。
- **外部 OIDC / Keycloak（`AUTH_MODE=oidc`）**：在 OIDC client 設定加上你的網域：
  - Valid redirect URIs：`https://lantern.example.com/api/auth/callback`
  - Valid post logout redirect URIs：`https://lantern.example.com/`
  - Web origins：`https://lantern.example.com`
  - 建議把 PKCE Method 設成 **S256**（Lantern 會自動帶）。

## 3. Secret（不要 commit）
```bash
kubectl create namespace lantern
kubectl -n lantern create secret generic lantern-secrets \
  --from-literal=OIDC_CLIENT_SECRET='…' \
  --from-literal=SESSION_SECRET="$(python -c 'import secrets;print(secrets.token_urlsafe(48))')" \
  --from-literal=ANTHROPIC_API_KEY='…'   --from-literal=ALIGN_EMBED_API_KEY='…'   # LaBSE 的 VLLM_API_KEY（docs/labse.md）；沒有就拿掉，逐句對應退回問 LLM
  # --from-literal=EMBED_API_KEY='…'     # bge-m3／reranker 的 VLLM_API_KEY（同一把，docs/retrieval.md）
  # 本機有設 SEMANTIC_SCHOLAR_API_KEY 的話也加上（沒有 key 時 Semantic Scholar 常被限流）
```

## 4. 設定與套用
1. `deploy/k8s/configmap.yaml`：預設採 `AUTH_MODE=password` 與零外部模型依賴；需要 OIDC 或模型組可在 ConfigMap 調整，也可於啟動後進管理後台 Console 熱設定。
2. `deploy/k8s/ingress.yaml`：將 `lantern.example.com` 與 `ingressClassName` 換成你叢集的設定（可用 `kubectl get ingressclass` 查詢）。
3. `deploy/k8s/pvc.yaml`：預設走叢集 default StorageClass，需要指定時取消 `storageClassName` 註解。
4. 套用：`kubectl apply -k deploy/k8s`
5. 驗證：
   ```bash
   kubectl -n lantern rollout status deploy/lantern
   kubectl -n lantern logs deploy/lantern
   curl https://lantern.example.com/api/livez        # {"ok": true}
   ```
   然後瀏覽器開 `https://lantern.example.com` 完成管理員初始化或登入。

## 切換模型組（Claude ↔ 實驗室 qwen4）
模型設定拆成兩份：`deploy/k8s/models-claude.env`、`deploy/k8s/models-qwen.env`。`kustomization.yaml` 的 `configMapGenerator` 只引用其中一份：
```yaml
configMapGenerator:
  - name: lantern-models
    envs:
      - models-qwen.env      # 或 models-claude.env
```
改這一行後 `kubectl apply -k deploy/k8s` 即可。ConfigMap 名稱帶內容雜湊，Deployment 會自動換新 pod，不用 `rollout restart`。

- qwen 組需要 Secret 有 `LLM_API_KEY`（LiteLLM 的金鑰）：
  `kubectl -n lantern patch secret lantern-secrets -p '{"stringData":{"LLM_API_KEY":"…"}}'`
- Claude 組需要 `ANTHROPIC_API_KEY`。兩把可以同時放著，切換時不用動 Secret。
- qwen 組把每個 `LLM_MODEL_<元件>`、`VLM_MODEL`、`OCR_MODEL` 明確設成空值，舊設定留下的 `anthropic:` 不會漏網。
- 走 qwen 的呼叫不記用量（沒有 API 費用），用量頁在這段期間會是空的。

## NetworkPolicy
`deploy/k8s/networkpolicy.yaml` 只允許 `kube-system` 連 Lantern 的 7800，其他 Pod 不能繞過 Ingress 直連。出站沒有限制。

套用前先確認 Traefik 不是 hostNetwork。它在 Cilium 上會被當成節點流量，比對不到 namespace 規則，網站會連不上：
```bash
kubectl -n kube-system get pods -l app.kubernetes.io/name=traefik -o custom-columns=NAME:.metadata.name,HOSTNET:.spec.hostNetwork
```
`HOSTNET` 要是 `<none>` 或 `false`；如果沒有列出 Pod，先用 `kubectl -n kube-system get pods --show-labels | grep -i traefik` 查實際的 label。

網站連不上時，先移除 policy：`kubectl -n lantern delete networkpolicy lantern-ingress`

## Traefik
Ingress 這層不用額外設定：上傳大小預設無上限、SSE 預設即時轉送不緩衝、回應預設沒有寫入逾時。
要和叢集管理者確認的是 Traefik 的 **entrypoint 靜態設定**（Helm values 的 `ports.websecure.transport`／`additionalArguments`）：
- `respondingTimeouts.readTimeout`：Traefik v3 預設 **60 秒**，指的是「讀完整個請求」的時間。上傳 150 MB 的 PDF 在慢網路可能超過 → 建議 `--entryPoints.websecure.transport.respondingTimeouts.readTimeout=600s`。
- `respondingTimeouts.idleTimeout`：預設 180 秒，只影響閒置的 keep-alive 連線，SSE 串流持續有資料不受影響。
- HTTP 轉 HTTPS：通常已在 `web` entrypoint 設好 redirect；沒有的話加 `--entryPoints.web.http.redirections.entryPoint.to=websecure`。
- Traefik 會送 `X-Forwarded-Proto`，映像的 uvicorn 已開 `--proxy-headers`，登入的 redirect URI 會是 https。

## 沒有外網
- 介面用到的程式（PDF.js、KaTeX、筆記編輯器…）都在 `frontend/vendor/`，不必連外。網路字體連不到時改用電腦裡的字體，樣子會不同，功能不受影響。
- 連不到 arXiv、Semantic Scholar、Crossref 時，匯入網址、引用卡片和相關論文不能用；上傳 PDF 照常。
- 程式自己不會往外送資料：PyMuPDF 帶進來的 onnxruntime 預設會把使用資訊送到微軟，啟動時就關掉（`ORT_DISABLE_TELEMETRY=1`）。**0.4.0 沒有關**，還在用的話請在 ConfigMap 加上這一行。

## 常見問題
- **啟動時說「寫不進資料夾」**：掛進來的資料夾要屬於 uid 10001：`sudo chown -R 10001:10001 <資料夾>`。`docker compose` 會自己處理，k8s 由 `fsGroup` 處理；直接 `docker run -v` 要自己做。
- **登入後 redirect_uri 不符**：`PUBLIC_BASE_URL` 要和 Ingress host 完全一致（含 https）；Keycloak client 的 redirect URI 也要一致。
- **Pod 連不到 Keycloak 公開網域**（叢集 hairpin）：在 Pod 裡 `curl https://keycloak…/realms/…/.well-known/openid-configuration` 測；不通時要加叢集內位址的設定（docs/auth.md 的 `OIDC_INTERNAL_URL`，目前未實作，需要時再做）。
- **SSE 字一次全跳出來**：中間有東西在緩衝。Traefik 預設不會；檢查是否另外掛了 Buffering middleware 或前面還有一層代理／CDN。
- **上傳大 PDF 失敗**：多半是 Traefik `readTimeout`（見上）或另外掛的 Buffering middleware 的 `maxRequestBodyBytes`。
- **/api/health 不要當 probe**：它會真的呼叫模型。
- **模型慢、沒回應**：後台「紀錄」看得到每次呼叫花在哪，等多久可以調，見 [docs/timeouts.md](timeouts.md)。
- **查錯誤**：日誌是一行一個 JSON，WARNING 以上的也存在 `events` 表裡，用法見 [docs/logging.md](logging.md)。
- **備份**：設定 `BACKUP_DIR` 就會每天自動做，見 [docs/backup.md](backup.md)。

## 待填
- [ ] 映像倉庫（`kustomization.yaml` 的 `images.newName`，預設是範例網址）
- [ ] 正式網域與 TLS憑證設定（`ingress.yaml` 與 `PUBLIC_BASE_URL`）
- [ ] 確認 IngressClass 名稱與 ClusterIssuer 名稱
- [ ] Traefik `websecure` 的 `readTimeout` 是否要拉長（大檔上傳）

## 本機驗證記錄
- `docker build -t lantern:0.4.0 .` 與受限容器（唯讀根目錄、uid 10001、drop ALL、只有 `/data` 與 `/tmp` 可寫）可正常啟動與解析 PDF。
- OIDC 設定 + `X-Forwarded-Proto: https`：登入導向的 `redirect_uri` 自動使用 `https`，session cookie 帶 `secure`、`httponly`、`samesite=lax`。
- `AUTH_MODE=oidc` 缺設定時拒絕啟動並說明缺哪些變數。
- 唯讀根目錄時 /data 一定要掛 volume（k8s 的 PVC）；一般 `docker run` 不掛 volume 也能啟動。
