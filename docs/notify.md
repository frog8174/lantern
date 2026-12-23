# 出事時通知（選用）

沒有設定就不通知，後台照樣看得到。設定 `NOTIFY_URL`，有新的錯誤或有人回報問題時，一分鐘內傳一則訊息到群組。後台總覽最下面看得到有沒有開，也可以按「傳一則測試」。

## 設定
`NOTIFY_URL` 填 webhook 網址，內容是 Slack 的格式 `{"text": "…"}`：

| 服務 | 怎麼填 |
|---|---|
| Slack、Mattermost、Rocket.Chat | 建立 Incoming Webhook，直接貼 |
| Google Chat | 聊天室的「應用程式與整合 → Webhook」，直接貼 |
| Discord | 頻道的 webhook 網址，後面加 `/slack` |
| Microsoft Teams | 不支援，格式不一樣 |

網址本身就是密碼，k8s 要放 Secret：
```sh
kubectl -n lantern create secret generic lantern-notify --from-literal=NOTIFY_URL='<webhook 網址>'
kubectl -n lantern set env deploy/lantern --from=secret/lantern-notify
kubectl -n lantern exec deploy/lantern -- python -m backend.notify     # 傳一則測試
```
`deploy/k8s/networkpolicy.yaml` 只管連進來的，不用改。

## 什麼會通知
- 錯誤（events 的 ERROR）：某個功能失敗、備份失敗、磁碟快滿。
- 使用者回報問題。
- 警告（已經自動改用其他方法的）不通知，後台看得到。

## 不會洗版
- 每分鐘看一次，同一分鐘的併成一則，最多列 5 件。
- 同一個功能的同一種錯誤，6 小時內只說一次；在後台按「處理好了」之後又發生，會再說。
- 送不出去會一直試，後台會顯示「送不出去」。

## 不會外流
訊息只有「哪個功能、哪種錯誤、幾次」和後台連結。論文內容、使用者、回報寫了什麼都不送，要點連結登入後台看。

## 整個站掛掉
站掛了就沒辦法自己通知，要靠外面的東西看：用 [Uptime Kuma](https://github.com/louislam/uptime-kuma)、Gatus 或學校的監控，每分鐘開一次 `https://<你的網域>/api/livez`，不是 200 就通知。這個網址不用登入、不會呼叫模型。監控要裝在別台機器上，不要和 Lantern 放在一起。
