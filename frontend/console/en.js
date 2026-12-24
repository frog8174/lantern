/* 後台的英文。規則和 ../en.js 一樣；兩邊都有的句子以這裡為準，共用的寫在 ../en.js。 */
const EN_CONSOLE = {
  // ── 頁面 ──
  "Lantern 後台": "Lantern console", "後台": "console", "找人或論文": "Search", "名字、email、論文標題或檔名": "Name, email, paper title or file name", "找不到": "Nothing found",
  "總覽": "Overview", "問題": "Issues", "用量": "Usage", "紀錄": "Calls", "模型": "Models", "使用者": "Users", "回到閱讀": "Back to reading", "主題": "Theme", "跟隨系統": "Follow system", "淺色": "Light", "深色": "Dark",
  "有還沒儲存的修改": "There are unsaved changes", "欄位內容不對，請再看一次": "Something in the form is not right. Please check it", "伺服器回應 {0}": "The server answered {0}",
  "復原": "Undo", "篩選": "Filter", "期間": "Period", "單位": "Unit", "{0} | Lantern 後台": "{0} | Lantern console",
  "這個帳號沒有管理權限": "This account is not an administrator", "請管理員在「使用者」把你設成管理員。": "Ask an administrator to make you one under Users.", "更新失敗，畫面是舊資料：{0}": "Update failed; this is older data: {0}", "讀不到資料": "Could not load the data", "讀取中": "Loading",

  // ── 功能名稱 ──
  "聊天": "Chat", "解釋選取": "Explain", "翻譯": "Translation", "摘要": "Summary", "畫重點": "Auto-highlight", "大綱": "Outline", "引用": "Citations", "建議問題": "Suggested questions", "逐句對齊": "Sentence matching", "筆記草稿": "Note drafts", "改寫查詢": "Query rewriting", "看圖": "Figures", "掃描辨識": "OCR", "語意檢索": "Semantic search", "連線測試": "Connection test", "評測": "Evaluation", "其他": "Other",

  // ── 時間 ──
  "今天 {0}": "Today {0}", "剛剛": "just now", "{0} 分鐘前": "{0} min ago", "{0} 小時前": "{0} h ago", "{0} 天前": "{0} {0|day|days} ago",
  "24 小時": "24 hours", "前一天": "the day before", "前 7 天": "the 7 days before", "前 30 天": "the 30 days before", "前 90 天": "the 90 days before", "到目前為止": "so far", "現在": "now", "最近 {0}": "Last {0}", "{0}同期": "In {0}:",
  "0 秒": "0 s", "{0} 秒": "{0} s",

  // ── 總覽 ──
  "還沒接上模型": "No model connected yet", "先選服務商、填金鑰，大家才能開始用。": "Pick a provider and add a key so people can start.", "去設定": "Set it up",
  "{0}故障中": "{0} is down", "{0}。{1}": "{0}. {1}", "運作正常": "Running fine", "還有 {0} 件事等你處理": "{0} {0|thing needs|things need} your attention", "一切正常": "All good", "沒有失敗，也沒有待處理的事": "No failures, nothing waiting", "這段期間還沒有人用": "Nobody has used it in this period",
  "{0} 件待處理": "{0} open", "正常": "OK", "功能到模型的流量": "Traffic from features to models", "待處理": "Open", "呼叫與失敗的時間分布": "Calls and failures over time", "維護": "Upkeep",
  "最後成功 {0}，之後失敗": "Last worked {0}; since then", "沒有紀錄": "no record", "次，影響": "failures, affecting", "人": "people", "看原因": "See why",
  "呼叫": "Calls", "失敗": "Failed", "有在用的人": "Active people", "處理好了": "Mark as handled", "全部 {0} 件": "All {0}", "沒有待處理的事": "Nothing waiting",
  "備份": "Backup", "沒有開": "Off", "選用": "Optional", "上次 {0}": "Last {0}", "還沒有": "None yet", "每天會自動做一次": "Runs once a day", "共 {0} 份{1}": "{0} {0|copy|copies}{1}", "，和資料放在一起": ", next to the data",
  "通知": "Alerts", "送不出去": "Not sending", "開著": "On", "出事會傳訊息到群組": "Sends a message when something breaks", "傳一則測試": "Send a test", "送出了，去群組看一下": "Sent. Check the group", "磁碟": "Disk", "剩 {0}%": "{0}% left", "{0} GB 可用": "{0} GB free",
  "有人開始用之後，這裡會出現每個功能接到哪個模型": "Once people start, this shows which model each feature uses", "一條線是 {0} 次呼叫{1}": "One line is {0} {0|call|calls}{1}", "，斷掉的是失敗": "; broken lines are failures",
  "看這個功能的問題": "See this feature's issues", "看這個功能的用量": "See this feature's usage", "失敗 {0}": "{0} failed", "{0}，看這個模型的用量": "{0}: see this model's usage", "{0}，呼叫 {1}，失敗 {2}": "{0}: {1} calls, {2} failed",

  // ── 問題 ──
  "回報": "Reports", "錯誤": "Errors", "警告": "Warnings", "全部": "All", "{0} 人": "{0} {0|person|people}", "沒有符合的紀錄": "Nothing matches", "處理後又發生 {0} 次": "Back {0} {0|time|times} since handled", "已處理": "Handled",
  "打開第 {0} 頁": "Open page {0}", "打開這篇論文": "Open this paper", "放回待處理": "Reopen", "到模型設定": "Model settings", "誰": "Who", "時間": "When", "次數": "Count", "最近一次": "Latest", "第一次": "First", "最後成功": "Last worked", "還沒恢復": "still down", "已經恢復": "working again", "影響的人": "People affected", "背景工作": "Background work", "另外 {0} 篇": "{0} more",
  "發生時間": "When it happened", "發生時間分布，共 {0} 次": "When it happened, {0} {0|time|times} in all", "同一時間這個人遇到的錯誤": "Errors this person hit around then", "前後兩小時沒有錯誤紀錄": "No errors within two hours either side", "原始訊息": "Original message", "複製": "Copy", "已複製": "Copied", "瀏覽器不讓複製，請自己選取": "The browser blocked copying; select it by hand",
  "已標成處理好，再發生會自己回來": "Marked as handled; it comes back if it happens again", "已放回待處理": "Reopened", "沒有存成功：{0}": "Not saved: {0}",
  "模型服務的額度用完了": "The model service is out of credit", "到服務商那邊加值，或先換一個模型。": "Top up with the provider, or switch to another model for now.",
  "自動備份失敗": "Automatic backup failed", "看原文的原因；修好後一小時內會自己再試。": "The original message has the reason. Once fixed, it tries again within an hour.",
  "資料磁碟快滿了": "The data disk is almost full", "滿了就不能存論文和筆記。加大磁碟，或清掉不要的檔案。": "When it is full, papers and notes cannot be saved. Add space or clear files you don't need.",
  "重新排序失敗，改用原本的順序": "Reranking failed; using the original order", "回答照常，只是引用的段落可能沒那麼準。": "Answers still work; the passages may be a little less exact.",
  "語意檢索連不上，改用關鍵字": "Semantic search is unreachable; using keywords", "論文照常匯入；修好後要重建索引。": "Papers still import; rebuild the index once it is fixed.",
  "改寫查詢失敗，直接用原句找": "Query rewriting failed; searching with the original question", "回答照常，只是可能漏掉相關段落。": "Answers still work but may miss some passages.",
  "逐句對齊失敗，改用整段": "Sentence matching failed; using whole paragraphs", "閱讀照常，只是點譯文時對不到單句。": "Reading still works; clicking a translation lights up the paragraph instead of the sentence.",
  "排隊逾時": "Queue timeout", "把「同時請求數」調大，或等人少一點。「紀錄」看得到位子被誰用掉。": "Raise “Requests at once”, or wait for a quieter time. Calls shows who is using the seats.",
  "模型回應逾時": "The model timed out", "到「紀錄」看它平常要等多久；一直這樣就檢查模型主機。": "Calls shows how long it normally takes. If this keeps happening, check the model's machine.",
  "呼叫太密集，被服務商擋下": "Too many calls; the provider said no", "把「同時請求數」調小，或過一下再試。": "Lower “Requests at once”, or try again in a while.",
  "金鑰不能用": "The key does not work", "重新填一次金鑰，再按測試連線。": "Enter the key again and test the connection.",
  "這把金鑰沒有權限用這個模型": "This key is not allowed to use this model", "換一個模型，或到服務商那邊開權限。": "Use another model, or get access from the provider.",
  "內容太長，超過模型的上限": "Too long for the model", "把「Context 上限」改成這個模型真正的大小。": "Set “Context limit” to this model's real size.",
  "找不到這個模型": "No such model", "檢查模型名稱有沒有打錯，或服務商已經下架。": "Check the model's name for typos; the provider may also have retired it.",
  "模型服務太忙或出錯": "The model service is busy or failing", "通常會自己恢復；一直沒好就先換一個模型。": "It usually recovers by itself. If not, switch models for now.",
  "連不上模型服務": "Cannot reach the model service", "確認網址對不對、那台機器有沒有開。": "Check the address and that the machine is on.",
  "模型回傳的格式不完整": "The model's reply was incomplete", "再試一次通常會好；常發生就換能力較強的模型。": "Trying again usually works. If it happens often, use a stronger model.",

  // ── 用量、紀錄 ──
  "（背景）": "(background)", "花費": "Cost", "估算花費": "Estimated cost", "這段期間還沒有模型呼叫": "No model calls in this period", "輸入": "Input", "輸出": "Output", "快取命中": "Cached", "{0}，{1} {2}": "{0}: {1} {2}", "沒有資料": "No data", "功能": "Feature", "論文": "Papers", "（已刪除）": "(deleted)",
  "完成": "Done", "再找一次": "Searched again", "停止或離開": "Stopped or left", "回應逾時": "Timed out", "排隊": "Queued", "第一個回應": "First reply", "最慢的 5%": "Slowest 5%", "最長停頓": "Longest pause",
  "「排隊」是最慢那 5% 的時間。超過這些就會停：排隊 {0}、等第一個回應 {1}、寫到一半沒動靜 {2}、改寫查詢全部 {3}。": "“Queued” is the slowest 5%. A call stops after: {0} in the queue, {1} for the first reply, {2} of silence while writing, {3} for a whole query rewrite.",
  "等": "Waiting", "思考": "Thinking", "寫": "Writing", "卡住": "Stuck", "等第一個回應": "Waiting for the first reply", "最近的呼叫": "Recent calls", "只看出事的": "Only problems", "花在哪": "Where the time went", "總共": "Total", "結果": "Result", "背景": "Background", "沒有出事的呼叫": "No problem calls",

  // ── 模型 ──
  "服務商": "Provider", "協定": "Protocol", "網址": "Address", "金鑰": "Key", "主力模型": "Main model", "輕量模型": "Light model", "看圖模型": "Vision model", "看圖網址": "Vision address", "看圖金鑰": "Vision key", "掃描辨識模型": "OCR model", "掃描辨識網址": "OCR address", "掃描辨識金鑰": "OCR key", "語意檢索模型": "Embedding model", "語意檢索網址": "Embedding address", "語意檢索金鑰": "Embedding key", "重新排序模型": "Reranking model", "重新排序網址": "Reranking address", "重新排序金鑰": "Reranking key", "LaBSE 網址": "LaBSE address", "LaBSE 模型": "LaBSE model", "LaBSE 金鑰": "LaBSE key",
  "回答語言": "Answer language", "跟著每個人的瀏覽器": "Follows each person's browser", "推理強度": "Reasoning effort", "Context 上限": "Context limit", "輸出上限": "Output limit", "同時請求數": "Requests at once", "Semantic Scholar 金鑰": "Semantic Scholar key", "內網位址": "Private addresses", "自帶金鑰": "Personal keys", "自行註冊": "Sign-up", "登入按鈕文字": "Sign-in button text",
  "儲存後清除": "Cleared when you save", "已填新金鑰，還沒儲存": "New key entered, not saved yet", "已設定 {0}": "Set: {0}", "還沒設定": "Not set", "{0}（環境變數）": "{0} (environment)",
  "主力": "Main", "例如 claude-sonnet-5-5": "e.g. claude-sonnet-5-5", "輕量": "Light", "沿用 {0}": "Same as {0}", "沿用主力": "Same as main", "單獨指定": "Set on its own", "框選圖表與公式": "Cropped figures and formulas", "掃描版 PDF": "Scanned PDFs", "關閉，掃描版讀不到字": "Off; scanned pages cannot be read", "長論文先找相關段落": "Finds passages in long papers", "不用，改成關鍵字檢索": "Not used; keyword search instead", "重新排序": "Reranking", "把找到的段落再排一次": "Reorders the passages found", "不用": "Not used", "LaBSE 對齊": "LaBSE matching", "原文與譯文逐句對應": "Matches original and translated sentences", "不用，選字時改問輕量模型": "Not used; asks the light model instead",
  "測試中": "Testing", "這項不會測": "Not tested", "連不上": "Unreachable", "單獨指定一個功能的模型": "Set the model for one feature", "單獨指定一個功能…": "Set one feature…", "{0}的模型": "Model for {0}", "自己的網址": "Own URL", "另設網址": "Set URL", "掃描版 PDF 自動辨識文字": "Read scanned PDFs automatically", "沿用上一層的金鑰": "Same key as above", "沿用主要網址": "Same as the main address",
  "測試連線": "Test connection", "連到哪裡": "Where to connect", "自訂": "Custom", "OpenAI 相容": "OpenAI-compatible", "用環境變數的金鑰": "Using the key from the environment", "誰用哪個模型": "Who uses which model", "虛線是沿用上一層": "Dashed means same as above", "怎麼回答": "How it answers", "自動": "Auto", "關閉": "Off", "模型不支援時會自動略過": "Skipped if the model does not support it", "論文放得進去就整篇送": "Papers that fit are sent whole", "常被限流就調小": "Lower it if you get rate-limited",
  "外部資料與存取": "Outside data and access", "用 Semantic Scholar 查書目": "Look papers up in Semantic Scholar", "引用卡片與相關論文": "For reference cards and related papers", "選填，沒有金鑰常被限流": "Optional; often rate-limited without one", "可以連到內網與本機": "Allow private and local addresses", "模型放在自己機器上就要打開；對外開放的站建議關掉": "Needed when the model runs on your own machine; best off for a public site", "使用者可以用自己的金鑰": "People may use their own keys", "開放自行註冊": "Anyone can sign up",
  "單獨指定的功能": "Features set on their own", "還沒儲存": "Not saved: ", "放棄": "Discard", "用新設定測試": "Test the new settings", "MOCK 模式，不會真的連線": "MOCK mode; nothing is really called", "{0} 項連不上": "{0} unreachable", "全部連得上": "Everything is reachable", "測試沒有跑完：{0}": "The test did not finish: {0}", "已儲存，馬上生效": "Saved and in effect now",

  // ── 使用者 ──
  "{0} 人，最近 7 天有 {1} 人在用": "{0} {0|person|people}, {1} active in the last 7 days", "新增使用者": "Add a user", "名稱": "Name", "最後使用": "Last used", "30 天 Tokens": "Tokens, 30 days", "身分": "Role", "還沒用過": "Never", "已停用": "Disabled", "管理員": "Administrator", "自己的金鑰": "own key",
  "找不到這個使用者，可能已經刪除": "No such user; it may have been deleted", "{0} 篇": "{0}", "最近 30 天": "Last 30 days", "{0} 次，{1} tokens，{2}": "{0} calls, {1} tokens, {2}", "用自己的": "Their own", "用站上的": "The site's", "看用量": "Usage", "看問題": "Issues",
  "管理員，由伺服器的 ADMIN_USERS 指定，這裡改不了": "Administrator, set by ADMIN_USERS on the server; it cannot be changed here", "看得到所有人的用量與問題，也能改模型": "Sees everyone's usage and issues, and can change the models", "密碼": "Password", "新密碼": "New password", "新密碼，至少 8 碼": "New password, at least 8 characters", "重設": "Reset", "停用與刪除": "Disable or delete", "停用": "Disable", "立刻登出，資料都留著": "Signs them out now; their data stays",
  "刪除會一起刪掉 {0} 篇論文、筆記和對話，無法復原。": "Deleting also removes {0} {0|paper|papers}, notes and conversations. It cannot be undone.", "輸入帳號確認刪除": "Type the username to confirm", "輸入帳號 {0}": "Type {0}", "帳號": "Username", "密碼，至少 8 碼": "Password, at least 8 characters", "建立": "Create",
  "已設成管理員": "Now an administrator", "已取消管理員": "No longer an administrator", "已恢復": "Enabled again", "已重設密碼": "Password reset", "已刪除，連同 {0} 篇論文": "Deleted, with {0} {0|paper|papers}", "沒有刪除：{0}": "Not deleted: {0}", "已建立，把帳號和密碼交給對方就能登入": "Created. Give them the username and password to sign in",

  // ── 論文診斷 ──
  "論文診斷": "Paper details", "{0}，{1} 匯入": "{0}, imported {1}", "打開（唯讀）": "Open (read only)", "處理到哪裡": "Progress", "可檢索的段落": "Searchable passages", "{0} 段，關鍵字": "{0} passages, keywords", "掃描頁辨識": "Scanned pages read", "有": "Yes", "這篇的紀錄": "This paper's log", "沒有錯誤或回報": "No errors or reports", "這篇論文已經刪除": "This paper has been deleted",
};
Object.assign(EN, EN_CONSOLE);

/* 只有後台看得到的伺服器訊息 */
const EN_CONSOLE_SERVER = {
  "使用者帳號或 email 已存在": "That username or email is taken", "無法停用目前登入中的自己": "You cannot disable your own account", "無法取消目前登入中自己的管理員權限": "You cannot remove your own administrator role", "無法刪除目前登入中的自己": "You cannot delete your own account",
  "還沒設定 NOTIFY_URL": "NOTIFY_URL is not set", "送不出去：{0}": "Could not send: {0}",
  "沒有設定 BACKUP_DIR": "BACKUP_DIR is not set", "BACKUP_DIR 不能和 DATA_DIR 是同一個資料夾": "BACKUP_DIR and DATA_DIR cannot be the same folder", "備份的位置沒有回應": "The backup location is not responding",
  "{0} 裡是另一個站的備份，請換一個資料夾": "{0} holds another site's backups; use a different folder", "{0} 沒有寫完整": "{0} was not written completely", "備份出來的資料庫檢查不過：{0}": "The backed-up database failed its check: {0}",
  "現在一篇論文都沒有，但上一份備份有 {0} 篇。先還原：python -m backend.backup restore {1}": "There are no papers now, but the last backup has {0}. Restore first: python -m backend.backup restore {1}",
  "以 SSO 登入": "Sign in with SSO", "Google Gemini (OpenAI 相容)": "Google Gemini (OpenAI-compatible)", "Ollama (本機)": "Ollama (local)", "vLLM (本機)": "vLLM (local)", "自訂 OpenAI 相容端點": "Custom OpenAI-compatible endpoint",
};
Object.assign(EN_SERVER, EN_CONSOLE_SERVER);
