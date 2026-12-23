# 備份與還原（選用）

沒有設定 `BACKUP_DIR` 就不備份，其他功能都不受影響。

**最省事的做法**：放在資料旁邊，不用 NAS，一行就好。防得了誤刪和資料庫寫壞，防不了整顆儲存出事。
```sh
kubectl -n lantern set env deploy/lantern BACKUP_DIR=/data/backup BACKUP_HOUR=19
```
論文檔會多存一份，資料的空間要有現在用量的兩倍以上。

想防得更多再放到 NAS，見後面。設定好之後，Lantern 每天 3 點之後自動備份一次（`BACKUP_HOUR` 可改）。時間照伺服器時區，容器預設是 UTC，也就是台灣上午 11 點；要台灣半夜 3 點就設 `BACKUP_HOUR=19`。後台總覽最下面看得到上次什麼時候做、有幾份；失敗會列進「待處理」。

## 會備份什麼
```
BACKUP_DIR/
  lantern-2026-12-23.db   每天一份完整資料庫：論文資料、標註、筆記、Wiki、問答、設定
  pdfs/                   論文檔，只補新的
  site                    這是哪個站的備份；兩個站不能共用同一個資料夾
```
- **怎麼做**：用 SQLite 的線上備份功能（`sqlite3.Connection.backup`），有人在用也沒關係；做完跑 `integrity_check`，沒過就不換掉舊的。
- **留多久**：最近 14 天每天一份，再往前每個月留第一份，留 6 個月。所以使用者刪掉的論文，最久 6 個月後才會從備份消失。
- **金鑰不在裡面**：`/data/.secret_key` 沒有備份，備份外流時裡面的模型金鑰才解不開。還原到新機器後，要在後台重新填一次模型金鑰。不想重填，就自己另外保管那個檔，或用 `LANTERN_SECRET_KEY` 設定。
- 縮圖不備份，會自己重新產生。

## 放在哪裡
備份和資料放在一起，只防得了誤刪和資料庫壞掉。常見建議是 3-2-1：三份資料、兩種媒介、一份在別的地方。
- **docker compose**：在 `.env` 設 `BACKUP_PATH=<外接碟或 NAS 的資料夾>`。沒設就放在 `./backup`。
- **k8s**：放到叢集以外的儲存，NAS 最方便，做法見下一節。叢集自己的儲存（Ceph、Longhorn）會把資料存好幾份，防得了單顆磁碟壞掉，防不了誤刪、程式寫壞和整個叢集出事。
- **還要一份在別的地方**：把整個資料夾交給 Hyper Backup、restic 或學校的備份服務，記得加密。裡面都是單獨完整的檔案，直接複製就好。
- 不要用複製檔案的方式備份正在使用的 `/data/app.db`，會拿到不完整的資料庫。也不要把 `/data` 放在 NFS 上，SQLite 不建議。

## Synology NAS＋NFS（k8s）
**1. NAS 上**
1. 控制台 → 檔案服務 → NFS：啟用，最高協定選 NFSv4.1。
2. 新增共用資料夾 `lantern-backup`，放在 Btrfs 的儲存空間；配額建議 100 GB。只給它用，不要和別的資料混在一起。
3. 編輯這個資料夾 → NFS 權限 → 新增：
   - 主機名稱或 IP：每一台 k8s 節點的 IP（或節點的網段）。NFS 只靠 IP 認人，不要填 `*`。
   - 權限：讀寫。Squash：**Map all users to admin**。Lantern 用 uid 10001 執行，NAS 上沒有這個人，不對應會寫不進去。
   - 非同步：不要勾，寫進去才算數。
4. 記下頁面下方的「掛載路徑」，例如 `/volume1/lantern-backup`。
5. 套件中心裝 Snapshot Replication，這個資料夾每天一次快照、留 30 天。Lantern 本身有權限刪掉備份，快照是它刪不到的那一份；機型支援的話打開「不可變快照」。

**2. 節點上**：每台要有 NFS 用戶端（Ubuntu、Debian 是 `nfs-common`）。

**3. 試寫**：填好 `deploy/k8s/backup-nfs.yaml` 的兩個 `<…>` 再套用，這時還沒動到 Lantern。
```sh
kubectl apply -f deploy/k8s/backup-nfs.yaml
kubectl -n lantern logs -f backup-check          # 最後一行是 OK 才往下
kubectl -n lantern describe pod backup-check     # 卡在 ContainerCreating 時看原因
```
| 看到 | 多半是 |
|---|---|
| `access denied by server` | NFS 權限沒有這台節點的 IP，或路徑打錯 |
| `bad option`、`need a helper program` | 節點沒裝 NFS 用戶端 |
| `Permission denied`（Pod 的紀錄） | Squash 沒有設成 Map all users to admin |

**4. 掛到 Lantern**（只加掛載和兩個設定，其他不動；網站會重新啟動一次）
```sh
kubectl -n lantern delete pod backup-check
kubectl -n lantern patch deploy lantern --patch-file deploy/k8s/backup-mount.yaml
kubectl -n lantern rollout status deploy/lantern
kubectl -n lantern exec deploy/lantern -- python -m backend.backup         # 馬上做一次
kubectl -n lantern exec deploy/lantern -- python -m backend.backup list
```

**NAS 關機時**：網站照常，只有備份停住，後台和通知會說「沒有回應」，之後自己再試。但這段時間 Lantern 如果重新啟動，會等 NAS 回來才開得起來。NAS 要停很久時先拿掉掛載，恢復後再套用 `backup-mount.yaml`：
```sh
kubectl -n lantern patch deploy lantern --patch-file deploy/k8s/backup-unmount.yaml
```

## 指令
容器裡執行（`kubectl -n lantern exec deploy/lantern -- …` 或 `docker compose exec lantern …`）：
```sh
python -m backend.backup                                  # 現在就備份一次，升級前用
python -m backend.backup list                             # 有哪些
python -m backend.backup restore lantern-2026-12-23.db    # 還原
```
還原不用停站：SQLite 一次換完，缺的論文檔會補回來。原本的資料先另存成 `before-restore-<時間>.db`，要反悔就再還原它；確定不要了自己刪。

**磁碟壞掉、重新安裝**：掛上原本的 `BACKUP_DIR` 啟動新站，再執行 `restore`。還沒還原前，自動備份會停住，不會用空的資料蓋掉好的備份。

**每半年試還原一次**：備份成功不代表還原得回來。找一台測試機，複製一份備份資料夾，照上一段做一次。
