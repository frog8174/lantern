/* 線上展示頁：把 /api/… 換成錄好的資料（data.json），Lantern 原本的程式不用改。
   同一個檔案有兩個身分：網頁裡負責啟用自己、標明是預先錄製；Service Worker 裡負責回答請求（圖片和 PDF 也接得到）。 */
const HOME = "https://github.com/frog8174/lantern", PAPER = "ea7437443423";

if (typeof window === "undefined") {
  const ready = fetch("data.json").then((r) => r.json()), enc = new TextEncoder(), nap = (ms) => new Promise((r) => setTimeout(r, ms));
  const json = (x, status = 200) => new Response(JSON.stringify(x), { status, headers: { "Content-Type": "application/json" } });
  /** 照原本的樣子一小段一小段送。 */
  const play = (events, ms) => new Response(new ReadableStream({ async start(c) { for (const e of events) { c.enqueue(enc.encode(`data: ${e}\n\n`)); await nap(ms); } c.close(); } }), { headers: { "Content-Type": "text/event-stream" } });
  const events = (body) => body.split("\n\n").filter(Boolean).map((l) => l.slice(6));
  const small = (list) => list.flatMap((e) => { const t = e[0] === "{" && JSON.parse(e).t; return t ? t.match(/[^]{1,5}/g).map((s) => JSON.stringify({ t: s })) : [e]; });

  async function answer(req, url) {
    const data = await ready, m = req.method, body = m === "GET" ? "" : await req.text(), at = `${m} ${url.pathname}${url.search}`;
    const chat = m === "POST" && url.pathname.endsWith("/chat"), ask = chat && JSON.parse(body).question.trim();
    const hit = data[body ? `${at} ${body}` : at] || (chat && Object.entries(data).find(([k]) => k.startsWith(at + " ") && JSON.parse(k.slice(at.length + 1)).question === ask)?.[1]);
    if (hit?.file) return new Response((await fetch(hit.file)).body, { headers: { "Content-Type": hit.type } });
    if (hit && /event-stream/.test(hit.type)) { if (chat) await nap(700); return chat ? play(small(events(hit.body)), 22) : play(events(hit.body), 30); }
    if (hit) return new Response(hit.body, { status: hit.status, headers: { "Content-Type": hit.type } });
    if (chat) return play([JSON.stringify({ error: "展示頁只有錄好的問題" }), "[DONE]"], 0);
    if (/\/annotations$/.test(url.pathname) && m === "POST") return json({ comment: "", align: null, ...JSON.parse(body), id: `demo-${Date.now()}`, created: Date.now() / 1000 });  // 畫得出來，重新整理就沒了
    if (/\/(annotations\/|note$|reading$|chat$)/.test(url.pathname)) return json({ ok: true, updated: Date.now() / 1000 });
    return json({ detail: "展示頁沒有這個功能" }, m === "GET" ? 404 : 403);
  }
  addEventListener("install", () => skipWaiting());
  addEventListener("activate", (e) => e.waitUntil(clients.claim()));
  addEventListener("fetch", (e) => { const u = new URL(e.request.url); if (u.origin === location.origin && u.pathname.startsWith("/api/")) e.respondWith(answer(e.request, u)); });
} else if (!navigator.serviceWorker?.controller) {  // 第一次來：先啟用，再載入一次才接得到請求
  const n = +(sessionStorage.demoTry || 0);
  stop();
  if (!navigator.serviceWorker || n > 2) document.documentElement.innerHTML = `<body style="font:16px/1.8 sans-serif;padding:48px">這個瀏覽器開不了展示頁（可能是無痕視窗）。請換一般視窗，或到 <a href="${HOME}">GitHub</a> 看說明。</body>`;
  else { sessionStorage.demoTry = n + 1; navigator.serviceWorker.register("demo.js").then(() => navigator.serviceWorker.ready).then(() => location.reload()); }
} else {
  delete sessionStorage.demoTry;
  if (!location.hash && !sessionStorage.demoSeen) history.replaceState(null, "", `#${PAPER}`);  // 第一次直接打開論文；之後按返回可以回論文庫
  sessionStorage.demoSeen = 1;
  addEventListener("DOMContentLoaded", () => {
    document.head.insertAdjacentHTML("beforeend", `<style>#btnConsole, #btnSettings, #btnLogout { display: none !important; }
      .demobar { flex: none; display: flex; flex-wrap: wrap; gap: 2px 16px; padding: 6px 16px; background: var(--ink); color: var(--desk); font-size: 14px; line-height: 1.6; } .demobar a { color: inherit; text-underline-offset: 3px; }</style>`);
    // 放在最上面佔一條，不蓋住任何東西。CC BY 要標作者、授權和改作
    document.body.insertAdjacentHTML("afterbegin", `<aside class="demobar" aria-label="展示頁說明"><b>展示頁：回答為預先錄製</b><a href="${HOME}">自己架一個</a><span>論文：<a href="https://doi.org/10.1016/j.atech.2024.100515">Williams 等人（2024）</a>，<a href="https://creativecommons.org/licenses/by/4.0/deed.zh-hant">CC BY 4.0</a>，翻譯由 AI 產生</span></aside>`);
    // 每次回答完，列出還沒問過的題目（只有這幾題有錄）
    const ask = sendChat;
    sendChat = async (q) => {
      await ask(q);
      const all = await api(`/api/papers/${PAPER}/suggestions`), out = $("#chatOut"), done = $$(".msg.user", out).map((e) => e.textContent), left = all.filter((x) => !done.includes(x));
      if (!left.length || $(".suggest", out)) return;
      out.insertAdjacentHTML("beforeend", '<div class="suggest"><p class="muted small">還可以問：</p></div>');
      for (const x of left) { const b = document.createElement("button"); b.className = "chip"; b.textContent = x; b.onclick = () => sendChat(x); out.lastElementChild.append(b); }
      out.lastElementChild.scrollIntoView({ block: "end" });
    };
  });
}
