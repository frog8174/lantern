// 錄展示頁的資料：開真的 Lantern，照訪客會做的事走一遍，把每個 /api 回應存下來。
// 用法：node demo/record.js http://localhost:7808 <論文 id> "<問題>" "<問題>"…    （需要 playwright-core；路徑可用 PLAYWRIGHT 指定）
// 錄過的不會重錄，只補新的。要全部重錄，先把 demo/data.json 移走，並用還沒問過問題的論文庫。
// 只錄授權允許公開的論文。錄完看一次 demo/data.json，確認沒有私人資料、每個回答都對得上論文再提交。
const { chromium } = require(process.env.PLAYWRIGHT || "playwright-core"), fs = require("fs"), path = require("path");
const [, , BASE, PID, ...ASK] = process.argv, OUT = __dirname, FILE = path.join(OUT, "data.json"), todo = [];
const data = fs.existsSync(FILE) ? JSON.parse(fs.readFileSync(FILE, "utf8")) : {}, LIST = `GET /api/papers/${PID}/suggestions`;
const QS = [...new Set([...JSON.parse(data[LIST]?.body || "[]"), ...ASK])];
/** 圖和 PDF 另外存成檔案；檔名由網址來，參數也算進去（大小縮圖才不會互相蓋掉）。 */
async function keep(key, type, body) {
  if (data[key]) return;
  const f = "files/" + key.replace(/^GET \/api\/papers\//, "").replace(/\.png/, "").replace(/\W+/g, "-") + (/pdf/.test(type) ? ".pdf" : ".png");
  const bytes = await body(); fs.writeFileSync(path.join(OUT, f), bytes); data[key] = { type, file: f };
}
(async () => {
  const b = await chromium.launch({ channel: "chrome" }), p = await b.newPage({ viewport: { width: 1440, height: 900 }, locale: "zh-TW" });
  fs.mkdirSync(path.join(OUT, "files"), { recursive: true });
  p.on("response", (r) => {
    const u = new URL(r.url()), q = r.request(); if (!u.pathname.startsWith("/api/")) return;
    const key = `${q.method()} ${u.pathname}${u.search}${q.postData() ? " " + q.postData() : ""}`, type = r.headers()["content-type"] || "", status = r.status();
    if (data[key] || /image|pdf/.test(type)) return;  // 圖和 PDF 最後另外抓
    todo.push(r.text().then((body) => { data[key] = { type, status, body }; }, (e) => console.log("沒錄到", key.slice(0, 80), e.message.slice(0, 80))));
  });
  await p.goto(`${BASE}/#${PID}`); await p.waitForSelector("#chatInput"); await p.waitForTimeout(2500);
  for (const q of ASK) {
    await p.locator("#chatInput").fill(q); await p.locator("#chatInput").press("Enter"); await p.waitForFunction(() => S.chatBusy); await p.waitForFunction(() => !S.chatBusy, null, { timeout: 60000 });
    const refs = p.locator("#chatOut .msg.assistant").last().locator("a.pref"), n = await refs.count();
    for (let i = 0; i < n; i++) { await refs.nth(i).click(); await p.waitForTimeout(350); }
    console.log(q, "頁碼", n, "個");
  }
  await p.evaluate(() => [...document.querySelectorAll("button")].find((x) => /左右對照/.test(x.textContent)).click());
  for (let i = 0, k = await p.evaluate(() => S.pages.length); i < k; i++) { await p.evaluate((i) => goToPage(i), i); await p.waitForTimeout(450); }
  await p.goto(BASE); await p.waitForTimeout(1500);
  const get = async (url, type) => keep(`GET ${url}`, type, async () => (await p.request.get(BASE + url)).body());
  await get(`/api/papers/${PID}/pdf`, "application/pdf");
  for (const s of ["", "?big=1"]) await get(`/api/papers/${PID}/thumb.png${s}`, "image/png");
  for (const f of await (await p.request.get(`${BASE}/api/papers/${PID}/figures`)).json()) await get(`/api/papers/${PID}/figures/${f.kind}/${f.num}.png`, "image/png");
  await Promise.all(todo); await b.close();
  // 帳號和模型設定不照錄：裡面有架設者自己的網址
  data["GET /api/me"].body = JSON.stringify({ id: "demo", name: "展示", email: "", admin: false });
  data["GET /api/me/llm"].body = JSON.stringify({ auth_mode: "local", llm_configured: true, allow_user_keys: false, is_admin: false, llm: {}, effective: {}, presets: [], target_lang: "" });
  data[`GET /api/papers/${PID}/chat`].body = "[]";
  data[LIST] = { type: "application/json", status: 200, body: JSON.stringify(QS) };
  const bad = JSON.stringify(data).match(/base_url|api_key|localhost|@example/i); if (bad) throw new Error(`錄到不該公開的內容：${bad[0]}，沒有存檔`);
  fs.writeFileSync(FILE, JSON.stringify(data, null, 1) + "\n"); console.log("共", QS.length, "題，", Object.keys(data).length, "筆");
})().catch((e) => { console.log("中斷", e.message.slice(0, 300)); process.exit(1); });
