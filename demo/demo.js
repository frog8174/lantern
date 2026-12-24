/* 線上展示頁：把 /api/… 換成錄好的資料（data.json 和 lang/<語言>.json），Lantern 原本的程式不用改。
   直接在網頁裡接手 fetch，不用 Service Worker：在 iPhone 的 LINE、Facebook、Threads 裡點開連結，用的是 App 內建的瀏覽器，那裡沒有。 */
const HOME = "https://github.com/frog8174/lantern", PAPER = "ea7437443423";

{
  const real = window.fetch.bind(window), enc = new TextEncoder(), nap = (ms) => new Promise((r) => setTimeout(r, ms)), got = {};
  /** 每份資料只抓一次；沒抓到的不留著，按「再試一次」才有用。 */
  const load = (f) => (got[f] ||= real(f, { cache: "no-cache" }).then((r) => r.json()).catch((e) => { delete got[f]; throw e; }));
  const json = (x, status = 200) => new Response(JSON.stringify(x), { status, headers: { "Content-Type": "application/json" } });
  /** PDF 分成三十幾個小段，少一段就有一頁畫不出來：整段收完才算數，失敗再試兩次。 */
  const part = async (f, req, left = 2) => {
    try { const r = await real(f, req); if (!r.ok) throw r.status; return new Response(await r.arrayBuffer(), r); }
    catch (e) { if (!left || req.signal.aborted) throw e; await nap(500); return part(f, req, left - 1); }
  };
  /** 照原本的樣子一小段一小段送；按「停止」就斷掉，和真的連線一樣。 */
  const play = (events, ms, signal) => new Response(new ReadableStream({ async start(c) {
    const stop = () => c.error(new DOMException("", "AbortError"));
    if (signal.aborted) return stop();
    signal.addEventListener("abort", stop);
    for (const e of events) { c.enqueue(enc.encode(`data: ${e}\n\n`)); await nap(ms); }
    c.close();
  } }), { headers: { "Content-Type": "text/event-stream" } });
  const events = (body) => body.split("\n\n").filter(Boolean).map((l) => l.slice(6));
  /** 切小段慢慢送，像真的在寫；長的切大塊一點，最多約 7 秒播完。 */
  const small = (list) => { const cut = new RegExp(`[^]{1,${Math.max(5, Math.ceil(list.join("").length / 300))}}`, "g"); return list.flatMap((e) => { const t = e[0] === "{" && JSON.parse(e).t; return t ? t.match(cut).map((s) => JSON.stringify({ t: s })) : [e]; }); };

  let picked = new URLSearchParams(location.search).get("lang");  // README 的連結：?lang=ja。記下來就從網址拿掉，之後在選單換語言才不會又被改回來
  /** 選過的語言記在這個瀏覽器裡；儲存被封鎖就只記到關掉這一頁。 */
  const keep = (code) => { picked = code; try { code ? localStorage.setItem("lantern.demoLang", code) : localStorage.removeItem("lantern.demoLang"); } catch { /* 忽略 */ } };
  if (picked) { keep(picked); history.replaceState(null, "", location.pathname + location.hash); } else try { picked = localStorage.getItem("lantern.demoLang"); } catch { /* 忽略 */ }
  /** 用哪種語言：選過的 → 瀏覽器的 → 英文。規則和 backend/lang.py 一樣，只挑有錄的；中文只錄了繁體。 */
  const language = (langs) => {
    if (Object.hasOwn(langs, picked)) return [picked, true];
    const mine = navigator.languages.map((l) => l.toLowerCase().split("-")[0].replace("zh", "zh-TW")).filter((c) => langs[c]);
    return [mine.find((c) => c !== "en") || mine[0] || "en", false];
  };

  async function answer(req, url) {
    const m = req.method, body = m === "GET" ? "" : await req.text(), at = `${m} ${url.pathname}${url.search}`, common = await load("data.json");
    const me = JSON.parse(common["GET /api/me/llm"].body);
    if (url.pathname === "/api/me/llm") {
      if (m === "PUT") keep(Object.keys(me.langs).find((c) => me.langs[c] === JSON.parse(body).target_lang));
      const [now, chose] = language(me.langs);
      return json({ ...me, target_lang: me.langs[now], lang_picked: chose });
    }
    const data = { ...common, ...await load(`lang/${language(me.langs)[0]}.json`) };
    const chat = m === "POST" && url.pathname.endsWith("/chat"), ask = chat && JSON.parse(body).question.trim();
    const hit = data[body ? `${at} ${body}` : at] || (chat && Object.entries(data).find(([k]) => k.startsWith(at + " ") && JSON.parse(k.slice(at.length + 1)).question === ask)?.[1]);
    if (hit?.file) return (req.headers.has("Range") ? part : real)(hit.file, req);  // 連同「只要這一段」的標頭一起轉過去
    if (hit && /event-stream/.test(hit.type)) { const write = chat || /\/summary$/.test(url.pathname); if (write) await nap(700); return write ? play(small(events(hit.body)), 22, req.signal) : play(events(hit.body), 30, req.signal); }
    if (hit) return new Response(hit.body, { status: hit.status, headers: { "Content-Type": hit.type } });
    if (chat) return play([JSON.stringify({ error: "展示頁只有錄好的問題" }), "[DONE]"], 0, req.signal);
    if (/\/annotations$/.test(url.pathname) && m === "POST") return json({ comment: "", align: null, ...JSON.parse(body), id: `demo-${Date.now()}`, created: Date.now() / 1000 });  // 畫得出來，重新整理就沒了
    if (/\/(annotations\/|note$|reading$|chat$)/.test(url.pathname)) return json({ ok: true, updated: Date.now() / 1000 });
    return json({ detail: "展示頁沒有這個功能" }, m === "GET" ? 404 : 403);
  }
  window.fetch = (input, init) => { const u = new URL(input.url ?? input, location); return u.origin === location.origin && u.pathname.startsWith("/api/") ? answer(new Request(input, init), u) : real(input, init); };
  // <img> 不經過 fetch：/api/… 的圖在這裡一定找不到，找不到就換成錄好的檔案
  addEventListener("error", async ({ target: el }) => {
    if (el.tagName !== "IMG") return;
    const u = new URL(el.src, location), hit = (await load("data.json"))[`GET ${u.pathname}${u.search}`];
    if (hit) el.src = hit.file;
  }, true);
  navigator.serviceWorker?.getRegistration().then((r) => r?.unregister()).catch(() => {});  // 舊版展示頁裝的，以前來過的人才有
}

try {  // 第一次直接打開論文；之後按返回可以回論文庫
  if (!location.hash && !sessionStorage.demoSeen) history.replaceState(null, "", `#${PAPER}`);
  sessionStorage.demoSeen = 1;
} catch { /* 儲存被封鎖：從論文庫開始 */ }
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
  // 先抓看得到的那一頁。pdf.js 預設同時抓整份，Chrome 會讓小段排在整份後面，等於全部下載完才看得到第一頁
  const { getDocument } = pdfjsLib;
  pdfjsLib = { ...pdfjsLib, getDocument: (o) => getDocument({ ...o, disableStream: true, rangeChunkSize: 131072 }) };
  const ask = sendChat, pick = pickLang;
  sendChat = async (q) => { await ask(q); await offer(); };
  pickLang = async (name) => { await pick(name); await offer(); };
});
