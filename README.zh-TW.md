<p align="center"><a href="README.md">English</a> | <b>繁體中文</b></p>

<p align="center"><img src="docs/assets/hero.webp" alt="Lantern：一盞馬燈照著靠在石頭上休息的薛西弗斯。讀論文，點一盞燈。英文翻成中文，點頁碼就看到原文。" width="100%"></p>

<p align="center"><b>線上試用</b>，不用安裝（一篇論文，回答為預先錄製）<br><a href="https://frog8174.github.io/lantern/?lang=zh-TW">繁體中文</a> | <a href="https://frog8174.github.io/lantern/?lang=en">English</a> | <a href="https://frog8174.github.io/lantern/?lang=ja">日本語</a> | <a href="https://frog8174.github.io/lantern/?lang=ko">한국어</a> | <a href="https://frog8174.github.io/lantern/?lang=es">Español</a> | <a href="https://frog8174.github.io/lantern/?lang=de">Deutsch</a> | <a href="https://frog8174.github.io/lantern/?lang=ar">العربية</a></p>

<p align="center"><a href="https://github.com/frog8174/lantern/actions/workflows/ci.yml"><img src="https://github.com/frog8174/lantern/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/frog8174/lantern/releases"><img src="https://img.shields.io/github/v/release/frog8174/lantern" alt="最新版本"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT License"></a></p>

**Lantern 把英文論文翻成中文，AI 的每個回答都能點回原文核對。** 上傳一篇 PDF，就可以左右對照翻譯、畫重點、寫筆記，也可以直接問它問題。回答會附頁碼，點一下，原文那一段就會亮起來。

它裝在你自己的電腦或伺服器上，要用哪一家的 AI 模型由你決定。

<p align="center"><img src="docs/assets/shot-answer.webp" alt="右邊的回答寫著準確率差距並標 p.4，左邊原文第 4 頁，表 1 裡 Leaf Only SAM 那一列亮起來" width="100%">
<br><sub>真的畫面、真的回答（qwen4）：點「p.4」，原文表 1 裡的那一列就亮起來。示範論文見<a href="#授權">最後</a>。</sub></p>

<p align="center"><img src="docs/assets/shot-languages.webp" alt="同一頁論文翻成日文、韓文、西班牙文和阿拉伯文，兩張表和長條圖都留在原位" width="100%">
<br><sub>同一頁，四種語言。可以翻成 23 種，表格和圖都留在原位；阿拉伯文、波斯文、希伯來文從右邊排。</sub></p>

## 它幫你做什麼

<table>
<tr>
<td width="50%" valign="top"><img src="docs/assets/shot-translate.webp" alt="左邊原文、右邊同一頁的中文譯文，兩張表、長條圖和版面都不變"><br><b>左右對照翻譯</b><br>圖表留在原位，打開哪頁翻哪頁。選一句原文，譯文的那一句也會亮。</td>
<td width="50%" valign="top"><img src="docs/assets/shot-wiki.webp" alt="研究主題的 Wiki 頁：田間高通量表型分析"><br><b>把一組論文整理成 Wiki</b><br>每個概念一頁，說法附出處。可以自己改，改過的不會被蓋掉；也可以跨論文提問。</td>
</tr>
<tr>
<td valign="top"><img src="docs/assets/shot-lamplight.webp" alt="燈下模式：只有正在讀的地方是亮的，頁尾有推石頭的進度"><br><b>燈下模式</b><br>只照亮正在讀的地方。讀到哪一節，薛西弗斯就推到哪裡。</td>
<td valign="top"><br><b>還有</b><ul><li>選一段字請 AI 解釋，框一張圖或公式來問</li><li>自動畫重點：新穎、方法、結果</li><li>頁邊註解；筆記支援 Markdown 和 LaTeX，匯出 <code>.md</code></li><li>匯入 PDF 或貼 arXiv 網址</li><li>個人免登入；團隊用帳號密碼或 SSO</li></ul></td>
</tr>
</table>

## 回答可以信嗎

不要直接信，所以回答會附頁碼讓你核對。我們用 10 篇論文量過：

| 你會想知道 | 量到的 |
|---|---|
| 答得對不對 | 100 題平均 1.94 分（滿分 2） |
| 論文沒寫的，會不會亂編 | 20 題平均 1.93 分（滿分 2）：多數會直說沒有寫 |
| 點頁碼，亮的地方對不對 | 237 個引用，96% 亮對段落；其中 92% 還會亮到那一句，97% 亮對 |
| 換成別的語言，一樣準嗎 | 7 種語言各 44 題，和中文的差距都在誤差內 |
| 要等多久 | 一半的回答在 8.3 秒內寫完（四題同時問） |
| 論文裡藏給 AI 的指令，會不會被騙 | 假冒系統訊息的那種：以前 8 次騙到 7 次，現在 16 次 0 次 |

- 回答裡的數字在標的那一頁找不到時，會標「待查」。
- 模型是自己架的 qwen4，題目和分數也是它出、它評的，可能偏高；換模型結果會不同。
- 怎麼量的、哪些沒有變好：[修改與驗證紀錄](docs/evaluation.md)，[實際例子](docs/evaluation-cases.md)。

## 快速開始

**要準備的**：Docker（Compose 2.24 以上），和一把模型的 API 金鑰，或本機的 Ollama、vLLM。模型走 API 的話不用顯卡。

```bash
git clone https://github.com/frog8174/lantern.git
cd lantern
docker compose up -d
```

1. 打開 `http://localhost:7800`，不用登入。
2. 右上角選單 →「管理後台」→「模型」：選服務商、貼金鑰、按「測試連線」、儲存。OpenAI、Claude、Gemini、OpenRouter、DeepSeek、Ollama、vLLM 都有範本。
3. 上傳一篇 PDF，開始問。

- 第一次會下載現成的映像（約 200 MB）。更新：`git pull && docker compose up -d`；自己改過程式就加 `--build`。問一題大約送出 7 千 token；翻譯只算你打開的頁。
- 還沒有金鑰，只想看介面：建一個 `.env`，寫 `LLM_MOCK=true`。
- 預設只有這台電腦連得到。要給別人用，請先看[團隊部署](#團隊部署)。

## 你的論文會送去哪

- **論文、筆記、對話都存在你的 `./data`**，每天自動備份到 `./backup`。金鑰加密後才存。
- **論文內容只送到你設定的模型。** 用本機的 Ollama 或 vLLM，內容就不會離開你的電腦或網路。
- 另外會連的只有：查書目時送標題到 Semantic Scholar（後台可以關）、匯入 arXiv 論文時連 arXiv、瀏覽器載入 Google 字型。沒有使用統計，也不回傳任何資料。

## 先知道的限制

- 論文自己寫錯或造假，模型會照信。
- 格子裡會換行的表格，問答時常讀錯。整張是圖片的圖，裡面的字不會翻，可以框起來問 AI。
- 掃描檔要另外設定 OCR 模型才讀得到字。
- 介面只有中文和英文。回答和翻譯有 23 種語言（預設照瀏覽器），中文以外的還沒請母語的人看過。
- 只有 qwen4 完整量過，其他服務商是照規格接的。瀏覽器只測過 Chrome。
- 一個程式加一個 SQLite 檔，適合個人到一間實驗室：用 30 個帳號壓測過，不適合上百人。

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

## 團隊部署

同一個映像，用 `AUTH_MODE` 決定怎麼登入：

| `AUTH_MODE` | 適合 | 怎麼登入 |
|---|---|---|
| `local` | 個人（`docker compose` 預設） | 不用登入，只開給本機 |
| `password` | 小團隊、VPS | 帳號密碼；第一次打開時建立管理員 |
| `oidc` | 公司、學校 | 接既有的 SSO（[docs/auth.md](docs/auth.md)） |

管理員可以設定全站的模型、管理帳號、看用量和錯誤，也可以讓使用者自己帶金鑰。Kubernetes 的步驟在 [docs/deploy.md](docs/deploy.md)。

## 開發

```bash
uv sync && cp .env.example .env      # 只看介面：LLM_MOCK=true
uv run uvicorn backend.main:app --reload --host 127.0.0.1 --port 7800
uv run pytest -q
```

後端是 FastAPI 加 SQLite，前端是原生 HTML、CSS、JavaScript，沒有建置步驟。文件：

- 使用：[閱讀器](docs/reader.md)、[語言](docs/languages.md)、[Wiki](docs/wiki.md)、[模型設定](docs/models.md)、[後台](docs/admin.md)
- 維運：[部署](docs/deploy.md)、[備份](docs/backup.md)、[通知](docs/notify.md)、[日誌](docs/logging.md)、[逾時與排隊](docs/timeouts.md)
- 原理：[聊天怎麼決定讀哪裡](docs/chat-rag.md)、[檢索](docs/retrieval.md)、[提示詞](docs/prompts.md)、[護欄](docs/guardrails.md)、[設計](docs/design.md)

想幫忙請看 [CONTRIBUTING.md](CONTRIBUTING.md)，安全問題請照 [SECURITY.md](SECURITY.md) 私下回報，版本變更在 [CHANGELOG.md](CHANGELOG.md)。

## 為什麼叫 Lantern

古希臘神話中，薛西弗斯受諸神之罰，終日推石上山；將及山脊之際，巨石便循自身的重量滾回谷底，周而復始。世人多視之為徒勞，唯有潛心治學、在長夜裡細讀過書的人懂得，這道往復不息的山坡，原是求知最誠實的形貌。讀通一篇文獻，註腳裡往往浮現十道更深的叩問；剛將一處推導理順，新的反例又把假設退回山腳。生也有涯而知無涯，學問從無一勞永逸的峰頂；眼界每推高一寸，未知的疆域便向遠處展開一分。

這個時代偏愛捷徑，總想將數十頁的思辨折成三行結論，彷彿略過跋涉，便能直抵理解。然而真正的閱讀終究無法代勞。思想的分量不在終點的摘要裡，而在掌心抵住粗石的阻力之中：在作者欲言又止的但書間駐足，在一段晦澀的論證前反覆折返，親身走過從迷惘到清明之間那段孤獨的陡坡。巨石縱使一次次滾落，山徑已留下步履；那個回到坡底、再度俯身的人，目光與筋骨早已異於昨日。

在 Lantern 的深色書桌上，黑繪陶勾勒的薛西弗斯有時弓身推石，有時佇立嶺上，倦了便倚石小憩；桌角懸著的那盞馬燈，則將一圈暖光收束於眼前攤開的這一頁。燈不許諾山會變矮，只替你照亮字裡行間的脈絡，守住昨夜擱筆時的圈點、眉批與未竟的追問。夜色尚深，山路猶長；燈還亮著，便能從容再讀一頁。

## 授權

Lantern 的程式是 [MIT](LICENSE)。讀 PDF 用的 [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) 是 AGPL-3.0 或商業授權：自己用沒有影響；要改寫後對外提供服務，或放進不公開原始碼的產品，請先看它的條款。

畫面裡的示範論文都是 CC BY 4.0：Williams 等人 2024，[*Leaf only SAM*](https://doi.org/10.1016/j.atech.2024.100515)；Araus 等人 2018，[*Translating High-Throughput Phenotyping into Genetic Gain*](https://doi.org/10.1016/j.tplants.2018.02.001)。
