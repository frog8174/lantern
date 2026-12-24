/* 線上展示頁：把 /api/… 換成錄好的資料（data.json 和 lang/<語言>.json），Lantern 原本的程式不用改。
   同一個檔案有兩個身分：網頁裡負責啟用自己、標明是預先錄製；Service Worker 裡負責回答請求（圖片和 PDF 也接得到）。 */
const HOME = "https://github.com/frog8174/lantern", PAPER = "ea7437443423";
const PICKED = "/demo-language";  // 選過的語言放在 Cache 的這一格
const SELF = "demo.js?v=2";  // 資料的格式改了就加 1：以前來過的人，瀏覽器裡還是舊的那份，讀不懂新資料

if (typeof window === "undefined") {
  const enc = new TextEncoder(), nap = (ms) => new Promise((r) => setTimeout(r, ms)), got = {}, load = (f) => (got[f] ||= fetch(f, { cache: "no-cache" }).then((r) => r.json()));
  const json = (x, status = 200) => new Response(JSON.stringify(x), { status, headers: { "Content-Type": "application/json" } });
  /** 照原本的樣子一小段一小段送。 */
  const play = (events, ms) => new Response(new ReadableStream({ async start(c) { for (const e of events) { c.enqueue(enc.encode(`data: ${e}\n\n`)); await nap(ms); } c.close(); } }), { headers: { "Content-Type": "text/event-stream" } });
  const events = (body) => body.split("\n\n").filter(Boolean).map((l) => l.slice(6));
  /** 切小段慢慢送，像真的在寫；長的切大塊一點，最多約 7 秒播完。 */
  const small = (list) => { const cut = new RegExp(`[^]{1,${Math.max(5, Math.ceil(list.join("").length / 300))}}`, "g"); return list.flatMap((e) => { const t = e[0] === "{" && JSON.parse(e).t; return t ? t.match(cut).map((s) => JSON.stringify({ t: s })) : [e]; }); };

  /** 用哪種語言：選過的（放在 Cache：Service Worker 沒事就會被關掉，變數留不住）→ 瀏覽器的 → 英文。規則和 backend/lang.py 一樣，只挑有錄的；中文只錄了繁體。 */
  async function language(langs) {
    const picked = await caches.match(PICKED).then((r) => r?.text());
    if (langs[picked]) return [picked, true];
    const mine = navigator.languages.map((l) => l.toLowerCase().split("-")[0].replace("zh", "zh-TW")).filter((c) => langs[c]);
    return [mine.find((c) => c !== "en") || mine[0] || "en", false];
  }

  async function answer(req, url) {
    const m = req.method, body = m === "GET" ? "" : await req.text(), at = `${m} ${url.pathname}${url.search}`, common = await load("data.json");
    const me = JSON.parse(common["GET /api/me/llm"].body);
    if (url.pathname === "/api/me/llm") {
      if (m === "PUT") {
        const code = Object.keys(me.langs).find((c) => me.langs[c] === JSON.parse(body).target_lang), box = await caches.open("lantern-demo");
        await (code ? box.put(PICKED, new Response(code)) : box.delete(PICKED));
      }
      const [now, picked] = await language(me.langs);
      return json({ ...me, target_lang: me.langs[now], lang_picked: picked });
    }
    const data = { ...common, ...await load(`lang/${(await language(me.langs))[0]}.json`) };
    const chat = m === "POST" && url.pathname.endsWith("/chat"), ask = chat && JSON.parse(body).question.trim();
    const hit = data[body ? `${at} ${body}` : at] || (chat && Object.entries(data).find(([k]) => k.startsWith(at + " ") && JSON.parse(k.slice(at.length + 1)).question === ask)?.[1]);
    if (hit?.file) return new Response((await fetch(hit.file)).body, { headers: { "Content-Type": hit.type } });
    if (hit && /event-stream/.test(hit.type)) { const write = chat || /\/summary$/.test(url.pathname); if (write) await nap(700); return write ? play(small(events(hit.body)), 22) : play(events(hit.body), 30); }
    if (hit) return new Response(hit.body, { status: hit.status, headers: { "Content-Type": hit.type } });
    if (chat) return play([JSON.stringify({ error: "展示頁只有錄好的問題" }), "[DONE]"], 0);
    if (/\/annotations$/.test(url.pathname) && m === "POST") return json({ comment: "", align: null, ...JSON.parse(body), id: `demo-${Date.now()}`, created: Date.now() / 1000 });  // 畫得出來，重新整理就沒了
    if (/\/(annotations\/|note$|reading$|chat$)/.test(url.pathname)) return json({ ok: true, updated: Date.now() / 1000 });
    return json({ detail: "展示頁沒有這個功能" }, m === "GET" ? 404 : 403);
  }
  addEventListener("install", () => skipWaiting());
  addEventListener("activate", (e) => e.waitUntil(clients.claim()));
  addEventListener("fetch", (e) => { const u = new URL(e.request.url); if (u.origin === location.origin && u.pathname.startsWith("/api/")) e.respondWith(answer(e.request, u)); });
} else if (window.caches && new URLSearchParams(location.search).has("lang")) {  // README 的連結：?lang=ja。記下來就拿掉，之後在選單換語言才不會又被改回來
  stop();
  caches.open("lantern-demo").then((c) => c.put(PICKED, new Response(new URLSearchParams(location.search).get("lang")))).finally(() => location.replace(location.pathname + location.hash));
} else if (!navigator.serviceWorker?.controller?.scriptURL.endsWith(SELF)) {  // 第一次來，或還是舊的：先換成這一份，再載入一次才接得到請求
  const n = +(sessionStorage.demoTry || 0), again = () => location.reload();
  stop();
  if (!navigator.serviceWorker || n > 2) document.documentElement.innerHTML = `<body style="font:16px/1.8 sans-serif;padding:48px">This browser cannot open the demo. Open this page in Safari or Chrome, in a normal window, or see <a href="${HOME}">GitHub</a>.<br>這個瀏覽器開不了展示頁。請改用 Safari 或 Chrome 的一般視窗打開，或到 GitHub 看說明。</body>`;
  else {
    sessionStorage.demoTry = n + 1; navigator.serviceWorker.addEventListener("controllerchange", again);
    navigator.serviceWorker.register(SELF).then(() => navigator.serviceWorker.ready).then((r) => r.active.scriptURL.endsWith(SELF) && again());
  }
} else {
  delete sessionStorage.demoTry;
  if (!location.hash && !sessionStorage.demoSeen) history.replaceState(null, "", `#${PAPER}`);  // 第一次直接打開論文；之後按返回可以回論文庫
  sessionStorage.demoSeen = 1;
  addEventListener("DOMContentLoaded", () => {
    const en = UI === "en", doi = "https://doi.org/10.1016/j.atech.2024.100515", by4 = "https://creativecommons.org/licenses/by/4.0/";
    if (en) Object.assign(EN_SERVER, { "展示頁只有錄好的問題": "The demo only has the recorded questions", "展示頁沒有這個功能": "Not available in the demo" });
    document.head.insertAdjacentHTML("beforeend", `<style>#userBox, #btnCrop, #btnHighlight { display: none !important; }  /* 沒有帳號；這兩個工具要真的模型 */
      .demobar { flex: none; display: flex; flex-wrap: wrap; gap: 2px 16px; padding: 6px 16px; background: var(--ink); color: var(--desk); font-size: 14px; line-height: 1.6; } .demobar a { color: inherit; text-underline-offset: 3px; }
      .demobar span { margin-left: auto; } @media (max-width: 699px) { .demobar { gap: 0 12px; padding: 5px 12px; font-size: 13px; } .demobar span { margin: 0; } }</style>`);
    // 放在最上面佔一條，不蓋住任何東西。CC BY 要標作者、授權和改作
    document.body.insertAdjacentHTML("afterbegin", en
      ? `<aside class="demobar" aria-label="About this demo"><b>Demo with recorded answers</b><a href="${HOME}">Run your own</a><span>Paper: <a href="${doi}">Williams et al. (2024)</a>, <a href="${by4}">CC BY 4.0</a>, AI translation</span></aside>`
      : `<aside class="demobar" aria-label="展示頁說明"><b>展示頁：回答為預先錄製</b><a href="${HOME}">自己架一個</a><span>論文：<a href="${doi}">Williams 等人（2024）</a>，<a href="${by4}deed.zh-hant">CC BY 4.0</a>，翻譯由 AI 產生</span></aside>`);
    /** 列出還沒問過的題目（只有這幾題有錄）。每次回答完、換了語言都重列。 */
    async function offer() {
      const all = await api(`/api/papers/${PAPER}/suggestions`), out = $("#chatOut"), done = $$(".msg.user", out).map((e) => e.textContent), left = all.filter((x) => !done.includes(x));
      if (!done.length) return;  // 還沒開始問：原本就會列
      $(".suggest", out)?.remove();
      if (!left.length) return;
      out.insertAdjacentHTML("beforeend", `<div class="suggest"><p class="muted small">${en ? "You could also ask:" : "還可以問："}</p></div>`);
      for (const x of left) { const b = document.createElement("button"); b.className = "chip"; speak(b, x); b.textContent = x; b.onclick = () => sendChat(x); out.lastElementChild.append(b); }
      out.lastElementChild.scrollIntoView({ block: "end" });
    }
    const ask = sendChat, pick = pickLang;
    sendChat = async (q) => { await ask(q); await offer(); };
    pickLang = async (name) => { await pick(name); await offer(); };
  });
}
