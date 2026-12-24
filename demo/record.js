// 錄展示頁的資料：開真的 Lantern，照訪客會做的事走一遍，把每個 /api 回應存下來。每種語言各走一遍。
// 用法：node demo/record.js http://localhost:7808 <PDF 檔> [語言代碼…]    （需要 playwright-core；路徑可用 PLAYWRIGHT 指定）
// 伺服器要用測試登入和空的資料夾：AUTH_MODE=dev、TEST_USERS=zh-TW,en,ja,ko,es,de,ar。一種語言一個帳號，對話才不會互相影響。
// 錄過的不會重錄，只補新的。要重錄某種語言，先把 demo/lang/<代碼>.json 移走。
// 只錄授權允許公開的論文。錄完看一次，確認沒有私人資料、每個回答都對得上論文再提交（tests/test_demo.py 會擋掉一部分）。
const { chromium } = require(process.env.PLAYWRIGHT || "playwright-core"), fs = require("fs"), path = require("path");
const QUESTIONS = {  // 三題問同樣的事：和基準比、方法、限制
  "zh-TW": ["和 Mask R-CNN 比，準確率差多少？為什麼還值得用？", "它怎麼把不是葉子的東西去掉？", "這個方法有哪些限制？"],
  en: ["How much less accurate is it than Mask R-CNN, and why still use it?", "How does it get rid of things that are not leaves?", "What are the limitations of this method?"],
  ja: ["Mask R-CNN と比べて精度はどのくらい低い？それでも使う価値は？", "葉ではないものをどうやって取り除く？", "この手法の限界は？"],
  ko: ["Mask R-CNN보다 정확도가 얼마나 낮고, 그래도 쓸 가치가 있는 이유는?", "잎이 아닌 것은 어떻게 걸러내나요?", "이 방법의 한계는 무엇인가요?"],
  es: ["¿Cuánto menos preciso es que Mask R-CNN y por qué usarlo de todos modos?", "¿Cómo descarta lo que no son hojas?", "¿Qué limitaciones tiene este método?"],
  de: ["Wie viel ungenauer ist es als Mask R-CNN, und warum lohnt es sich trotzdem?", "Wie werden Objekte entfernt, die keine Blätter sind?", "Welche Grenzen hat die Methode?"],
  ar: ["كم تقل دقته عن Mask R-CNN، ولماذا يستحق الاستخدام رغم ذلك؟", "كيف يستبعد ما ليس أوراقًا؟", "ما حدود هذه الطريقة؟"],
};
const PID = "ea7437443423";  // 展示頁裡的論文代號（demo.js 的 PAPER）；每個帳號上傳的代號不同，存檔時都換成它
const [, , BASE, PDF, ...ONLY] = process.argv, OUT = __dirname, COMMON = path.join(OUT, "data.json"), fileOf = (c) => path.join(OUT, "lang", `${c}.json`);
const read = (f) => (fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, "utf8")) : {}), save = (f, x) => fs.writeFileSync(f, JSON.stringify(x, null, 1) + "\n");
const common = read(COMMON), P = `/api/papers/${PID}`;
/** 存檔前整理串流：拿掉「排隊中」。回答和摘要一次只吐一兩個字，照存會大好幾倍、播放也慢，接成一段，播放時再切（demo.js 的 small）。
 *  翻譯不能接：每一筆自己是一份 JSON。 */
const tidy = (key, body) => {
  const out = [], text = /\/(chat |summary$)/.test(key);
  for (const e of body.split("\n\n").filter((e) => e && !e.startsWith('data: {"wait"'))) { const t = text && e.startsWith('data: {"t"') && JSON.parse(e.slice(6)).t; if (t && out.at(-1)?.t) out.at(-1).t += t; else out.push(t ? { t } : e); }
  return out.map((x) => (x.t ? `data: ${JSON.stringify(x)}` : x)).join("\n\n") + "\n\n";
};

async function record(browser, code, names) {
  const data = { ...common, ...read(fileOf(code)) }, todo = [], had = new Set(Object.keys(data)); let busy = 0;
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: code }), p = await ctx.newPage();
  await p.request.post(`${BASE}/api/auth/login`, { data: { user_id: code } });
  await p.request.put(`${BASE}/api/me/llm`, { data: { target_lang: names[code] } });
  const mine = await (await p.request.get(`${BASE}/api/papers`)).json();
  const real = mine[0]?.id || (await (await p.request.post(`${BASE}/api/papers`, { multipart: { file: { name: "leaf-only-sam.pdf", mimeType: "application/pdf", buffer: fs.readFileSync(PDF) } }, timeout: 120000 })).json()).id;
  const same = (t) => t.replaceAll(real, PID);
  const slow = (q) => /\/(locate$|align-map\?)/.test(q.url()); p.on("request", (q) => { busy += slow(q); }); for (const e of ["requestfinished", "requestfailed"]) p.on(e, (q) => { busy -= slow(q); });
  /** 每個頁碼都按一次；等核對的結果回來才按下一個，不然會被取消，訪客按了就沒東西。 */
  const press = async (refs) => { const n = await refs.count(); for (let i = 0; i < n; i++) { await refs.nth(i).click(); await p.waitForTimeout(150); while (busy) await p.waitForTimeout(50); } return n; };
  p.on("response", (r) => {
    const u = new URL(r.url()), q = r.request(); if (!u.pathname.startsWith("/api/")) return;
    const key = same(`${q.method()} ${u.pathname}${u.search}${q.postData() ? " " + q.postData() : ""}`), type = r.headers()["content-type"] || "", status = r.status();
    if (had.has(key) || /image|pdf/.test(type) || /^PUT|\/reading |\/api\/me/.test(key)) return;  // 圖和 PDF 最後另外抓；帳號和模型設定有架設者自己的網址，不錄
    todo.push(r.text().then((body) => { data[key] = { type, status, body: same(body) }; }, (e) => console.log("沒錄到", key.slice(0, 80), e.message.slice(0, 80))));
  });
  await p.goto(`${BASE}/#${real}`); await p.waitForFunction(() => S.pages[0]?.canvas && meLlm, null, { timeout: 30000 }); await p.waitForTimeout(1500);
  for (const q of QUESTIONS[code]) {
    if ([...had].some((k) => k.startsWith(`POST ${P}/chat `) && JSON.parse(k.slice(k.indexOf("{"))).question === q)) continue;
    await p.locator("#chatInput").fill(q); await p.locator("#chatInput").press("Enter"); await p.waitForFunction(() => S.chatBusy); await p.waitForFunction(() => !S.chatBusy, null, { timeout: 180000 });
    console.log(code, q, "頁碼", await press(p.locator("#chatOut .msg.assistant").last().locator("a.pref")), "個");
  }
  if (!had.has(`GET ${P}/summary`)) {
    await p.locator("#btnSummary").click(); await p.waitForFunction(() => document.querySelector("#summaryOut").innerText.length > 200 && !document.querySelector("#summaryOut").ariaBusy, null, { timeout: 180000 });
    await p.evaluate(() => showGist(true)); console.log(code, "摘要，頁碼", await press(p.locator("#summaryOut a.pref")), "個");
  }
  const left = code === "en" ? [] : (await p.evaluate(() => S.pages.map((_, i) => i))).filter((i) => !had.has(`POST ${P}/translate-blocks {"page":${i}}`));  // 論文就是英文
  if (left.length) {
    await p.locator('#trMode [data-mode="side"]').click();
    for (const i of left) { await p.evaluate((i) => goToPage(i), i); await p.waitForFunction((i) => S.tr[i]?.done, i, { timeout: 180000 }); await p.waitForTimeout(1200); while (busy) await p.waitForTimeout(100); }  // 逐句對照表翻完才算，要等它
    console.log(code, "翻譯第", left.map((i) => i + 1).join("、"), "頁");
  }
  await p.goto(BASE); await p.waitForTimeout(1200);
  await Promise.all(todo);
  if (!had.has(`GET ${P}/pdf`)) await files(p, data, real);
  await ctx.close();
  // 每次打開都從頭開始：沒有對話、還沒產生摘要，訪客按了才看得到
  data[`GET ${P}/chat`].body = "[]";
  data[`GET ${P}/suggestions`] = { type: "application/json", status: 200, body: JSON.stringify(QUESTIONS[code]) };
  data[`GET ${P}`].body = JSON.stringify({ ...JSON.parse(data[`GET ${P}`].body), summary: "" });
  return data;
}
/** 圖和 PDF 另外存成檔案；檔名由網址來，參數也算進去（大小縮圖才不會互相蓋掉）。 */
async function files(p, data, real) {
  fs.mkdirSync(path.join(OUT, "files"), { recursive: true });
  const at = (url) => BASE + url.replace(PID, real), figs = await (await p.request.get(at(`${P}/figures`))).json();
  for (const [url, type] of [[`${P}/pdf`, "application/pdf"], [`${P}/thumb.png`, "image/png"], [`${P}/thumb.png?big=1`, "image/png"], ...figs.map((f) => [`${P}/figures/${f.kind}/${f.num}.png`, "image/png"])]) {
    const file = "files/" + url.replace("/api/papers/", "").replace(".png", "").replace(/\W+/g, "-") + (/pdf/.test(type) ? ".pdf" : ".png");
    fs.writeFileSync(path.join(OUT, file), await (await p.request.get(at(url))).body()); data[`GET ${url}`] = { type, file };
  }
}
(async () => {
  const b = await chromium.launch({ channel: "chrome" }), all = {}, req = (await b.newContext()).request;
  await req.post(`${BASE}/api/auth/login`, { data: { user_id: "en" } });
  const names = (await (await req.get(`${BASE}/api/me/llm`)).json()).langs;
  fs.mkdirSync(path.join(OUT, "lang"), { recursive: true });
  // 一次兩種：模型的位子有限，排太長會逾時。完成一種就先存，中斷了不用全部重來
  const codes = Object.keys(QUESTIONS), left = codes.filter((c) => !ONLY.length || ONLY.includes(c)), failed = [];
  const work = async () => { for (let c; (c = left.shift()); ) try { all[c] = await record(b, c, names); save(fileOf(c), all[c]); } catch (e) { failed.push(c); console.log("沒錄完", c, e.message.slice(0, 200)); } };
  await Promise.all([work(), work()]); await b.close();
  if (failed.length) throw new Error(`再跑一次：${failed.join(" ")}`);
  for (const c of codes) all[c] ||= { ...common, ...read(fileOf(c)) };
  const first = all[codes[0]], share = {};
  // 每種語言都一樣的放 data.json，其他的各放各的
  for (const k of Object.keys(first)) if (codes.every((c) => JSON.stringify(all[c][k]) === JSON.stringify(first[k]))) share[k] = first[k];
  share["GET /api/me"] = { type: "application/json", status: 200, body: JSON.stringify({ id: "demo", name: "Demo", email: "", admin: false }) };
  share["GET /api/me/llm"] = { type: "application/json", status: 200, body: JSON.stringify({ auth_mode: "local", llm_configured: true, allow_user_keys: false, is_admin: false, llm: {}, effective: {}, presets: [], langs: Object.fromEntries(codes.map((c) => [c, names[c]])) }) };
  const out = { [COMMON]: share }; for (const c of codes) out[fileOf(c)] = Object.fromEntries(Object.entries(all[c]).filter(([k]) => !(k in share)).map(([k, v]) => [k, /event-stream/.test(v.type) ? { ...v, body: tidy(k, v.body) } : v]));
  const bad = JSON.stringify(out).match(/base_url|api_key|localhost|@example/i);
  if (bad) throw new Error(`錄到不該公開的內容：${bad[0]}，沒有存檔`);
  for (const [f, x] of Object.entries(out)) save(f, x);
  console.log("共用", Object.keys(share).length, "筆；", codes.map((c) => `${c} ${Object.keys(all[c]).length - Object.keys(share).length}`).join("、"));
})().catch((e) => { console.log("中斷", e.message.slice(0, 400)); process.exit(1); });
