/* Lantern 前端：純 JS，不需要打包工具。
 *
 * 結構：
 *   PDF.js 把每一頁畫成 <canvas>（看得到的圖），再疊一層透明的 textLayer（選得到的字）
 *   ，再疊一層 hlLayer（螢光筆）。三層座標一致，所以選到的字、標註都能對齊。
 *   每頁旁邊另有一個 .twin（並排翻譯用的譯文頁），平常隱藏。
 *
 * 互動（仿 Moonlight）：選字 → 浮動工具列（解釋 / 螢光筆 / 翻譯 / 註解 / Ask AI）→ 浮動 AI 卡片；
 * 右側面板四個分頁：問答（摘要、聊天）｜標註（含解釋紀錄）｜筆記｜延伸（文獻、相關論文、Wiki）。
 * PDF 區的捲軸換成「頁面導軌」（#rail），縮放與頁碼是右下角的浮動小控制。
 */
pdfjsLib.GlobalWorkerOptions.workerSrc = "vendor/pdf.worker.min.js";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];

/** 提問框：Enter 送出；Shift+Enter（瀏覽器預設）和 Ctrl+Enter 換行。
 *  take=true：自己取出文字、清空再 send(q)；false：交給表單的 submit 處理。 */
function onAskKey(el, send, take = true) {
  // 浮動工具列（.pill）裡的框往下長高時，整條往上挪，別超出視窗底
  const fit = () => {
    const p = el.closest(".pill"), r = p?.getBoundingClientRect();
    if (r && r.bottom > innerHeight - 8) p.style.top = `${Math.max(8, innerHeight - 8 - r.height)}px`;
  };
  el.addEventListener("input", fit);
  el.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing || e.shiftKey) return;
    e.preventDefault();
    if (e.ctrlKey || e.metaKey) return el.setRangeText("\n", el.selectionStart, el.selectionEnd, "end"), fit();
    if (!take) return send();
    const q = el.value.trim();
    if (!q) return;
    el.value = "";
    send(q);
  });
}

const COLORS = ["yellow", "green", "blue", "pink", "purple"];
// 自訂色：存成 #rrggbb；篩選時歸在 "custom" 這一類
const isHex = (c) => /^#[0-9a-f]{6}$/i.test(c || "");
const colorKey = (c) => (isHex(c) ? "custom" : c);
const tint = (hex, a) => `rgba(${[1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16)).join(", ")}, ${a})`;
const store = {  // localStorage 可能被封鎖（無痕視窗等），讀寫失敗就用預設值
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* 忽略 */ } },
  del(k) { try { localStorage.removeItem(k); } catch { /* 忽略 */ } },
};
let customColor = store.get("lantern.customColor", "#7f9ea0");
const AUTO = { "auto:novelty": T("新穎"), "auto:method": T("方法"), "auto:result": T("結果") };

const S = {
  paper: null, pdf: null, scale: 1.2, pages: [], annotations: [], figures: [], refs: [],
  current: 0, observer: null, cropping: false, chatBusy: false, fit: true,  // fit：還沒自己縮放過，畫面寬度變了就跟著調
  trMode: "off", tr: {}, trQueue: [], trBusy: false,  // 翻譯：tr[頁] = 區塊陣列
  hlColor: "yellow",
  filter: { colors: new Set([...COLORS, "custom"]), who: "all", autoKinds: new Set(Object.keys(AUTO)), labels: true, q: "" },
};
// 管理者開別人的論文（後端多給 owner）：唯讀，不寫標註、聊天、筆記（docs/admin.md）
const RO = () => !!S.paper?.owner;

/* ---------------- API 與串流 ---------------- */
async function api(path, opts = {}) {
  const r = await reach(path, {
    headers: opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {},
    ...opts,
    body: opts.body && !(opts.body instanceof FormData) ? JSON.stringify(opts.body) : opts.body,
  });
  // 沒登入或登入失效；已經在用（有 view）才算中途失效，登入頁改顯示休息的薛西弗斯
  if (r.status === 401 && document.body.dataset.view !== "login") showLogin(!!document.body.dataset.view);
  if (!r.ok) throw new Error(said((await r.json().catch(() => ({}))).detail) || r.statusText);
  return r.json();
}

/** fetch 本身失敗（不是 HTTP 錯誤）＝連不上伺服器：亮起 #offline；之後有回應就收起來。 */
async function reach(path, opts) {
  try {
    const r = await fetch(path, opts);
    $("#offline").hidden = true;
    return r;
  } catch (e) {
    if (e.name !== "AbortError") $("#offline").hidden = false;
    throw e;
  }
}

/** 讀 SSE：伺服器每推一段 data: {"t": "..."}，就呼叫 onText 一次。onWait("queue"｜"model")：開始排隊、輪到了。 */
async function stream(path, { body, method = "POST", signal, onWait } = {}, onText, onMeta) {
  const r = await reach(path, {
    method, signal, headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!r.ok) throw new Error(said((await r.json().catch(() => ({}))).detail) || r.statusText);
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "", full = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) !== -1) {
      const line = buf.slice(0, i).replace(/^data: /, "");
      buf = buf.slice(i + 2);
      if (line === "[DONE]") return full;
      const msg = JSON.parse(line);
      if (msg.error) throw new Error(said(msg.error));
      if (msg.wait) { onWait?.(msg.wait); continue; }
      if (msg.t === undefined) { onMeta?.(msg); continue; }
      full += msg.t;
      onText(full, msg.t);
    }
  }
  throw new Error(T("連線中斷"));  // 寫完一定有 [DONE]
}

/* ---------------- Markdown + LaTeX 顯示 ---------------- */
// 模型的回答可能被論文裡藏的字操控，所以當成外人寫的：只准排版用的標籤，不載入外部圖片，連結露出真正的網址
const MD_SAFE = {
  ALLOWED_TAGS: ["p", "br", "hr", "strong", "b", "em", "i", "u", "s", "del", "sub", "sup", "mark", "code", "pre", "blockquote", "ul", "ol", "li",
    "h1", "h2", "h3", "h4", "h5", "h6", "table", "thead", "tbody", "tr", "th", "td", "a", "span"],
  ALLOWED_ATTR: ["href", "class", "data-page", "align", "start"],
};
const outside = (t) => `<span class="mdout">${escapeHTML(t)}</span>`;
marked.use({ renderer: { image: (href, title, text) => {
  let host = ""; try { host = new URL(href, location.href).host; } catch { /* 網址壞掉就不寫 */ }
  return outside(T`圖片沒有載入${text ? T`：${text}` : ""}${host ? T`（來自 ${host}）` : ""}`);
} } });
DOMPurify.addHook("afterSanitizeAttributes", (n) => {
  if (n.hasAttribute?.("class") && !/^(pref|mdout|mdurl|language-[\w-]+)$/.test(n.className)) n.removeAttribute("class");  // 不能冒用介面的樣式
  if (n.tagName !== "A" || n.className === "pref") return;
  let u; try { u = new URL(n.getAttribute("href")); } catch { /* 站內路徑、壞掉的網址：留字就好 */ }
  if (!u || !/^https?:$/.test(u.protocol)) return n.removeAttribute("href");
  n.target = "_blank"; n.rel = "noopener noreferrer nofollow";
  let full = u.href; try { full = decodeURI(full); } catch { /* 解不開就照原樣 */ }
  if (n.textContent.trim() !== full.replace(/\/$/, "") && n.textContent.trim() !== full) {
    const s = n.ownerDocument.createElement("span"); s.className = "mdurl"; s.textContent = full.length > 80 ? full.slice(0, 80) + "…" : full; n.append(s);
  }
});
/** 標上這段字的語言和方向。看字母，不看設定：以前的回答可能是別種語言。
 *  瀏覽器靠 lang 選對字形（日文的「直」和中文不同），靠 dir 知道阿拉伯文、希伯來文從右邊開始。 */
const SCRIPTS = { ja: /[\u3040-\u30ff]/g, ko: /[\uac00-\ud7a3]/g, ar: /[\u0600-\u06ff]/g, he: /[\u0590-\u05ff]/g, hi: /[\u0900-\u097f]/g, bn: /[\u0980-\u09ff]/g, th: /[\u0e00-\u0e7f]/g, zh: /[\u4e00-\u9fff]/g };
function speak(el, text) {
  const n = text.match(/\p{L}/gu)?.length || 0, set = langCode();
  let c = n ? Object.keys(SCRIPTS).find((k) => (text.match(SCRIPTS[k])?.length || 0) > n * .2) : set;
  if (c === "ar" && /[\u067e\u0686\u0698\u06a9\u06af\u06cc]/.test(text)) c = "fa";  // 波斯文才有的字母
  if (c === "zh") c = set === "zh-CN" ? "zh-Hans" : "zh-Hant";
  el.lang = c || (/^(zh|ja|ko|ar|fa|he|hi|bn|th)/.test(set) || !set ? "en" : set);
  el.dir = /^(ar|fa|he)$/.test(c) ? "rtl" : "ltr";
}
function renderMD(el, text) {
  // 先把公式挖出來，避免 marked 把 _ 和 * 當成斜體
  const math = [];
  const protect = text.replace(/\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\$[^$\n]+?\$|\\\([^\n]+?\\\)/g, (m) => {
    math.push(m); return `@@MATH${math.length - 1}@@`;
  });
  let html = marked.parse(protect).replace(/@@MATH(\d+)@@/g, (_, i) => escapeHTML(math[i]));
  // [p.3] → 可點擊跳頁
  // 也認得 [p.1, p.3]、[p.2–3]；規則和 backend/reading.py 的 _tidy 一樣，待查才標得到同一個連結
  html = html.replace(/\[(?=p)(?:p\.?\s*)?\d+(?:\s*[–-]\s*(?:p\.?\s*)?\d+)?(?:\s*[,、，;；]\s*(?:p\.?\s*)?\d+(?:\s*[–-]\s*(?:p\.?\s*)?\d+)?)*\]/gi, (s) =>
    [...s.matchAll(/(\d+)(?:\s*[–-]\s*(?:p\.?\s*)?(\d+))?/gi)].map(([, a, b]) => `<a class="pref" data-page="${a}">p.${b ? `${a}–${b}` : a}</a>`).join(" "))
    .replace(/<\/a>(?=<a class="pref")/g, "</a> ");
  el.innerHTML = DOMPurify.sanitize(html, MD_SAFE);  // 一定放最後：前面補進去的東西也要檢查
  el.classList.add("md");
  speak(el, text);
  try {
    renderMathInElement(el, {
      delimiters: [
        { left: "$$", right: "$$", display: true }, { left: "\\[", right: "\\]", display: true },
        { left: "$", right: "$", display: false }, { left: "\\(", right: "\\)", display: false },
      ], throwOnError: false,
    });
  } catch (_) { /* KaTeX 失敗就顯示原文 */ }
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a.pref");
  if (!a) return;
  goToPage(+a.dataset.page - 1);
  if (a.closest("#chatOut, #summaryOut")) showSource(a);
});

function escapeHTML(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const icon = (name) => `<svg aria-hidden="true"><use href="#i-${name}"/></svg>`;
// 外部資料（Semantic Scholar）給的網址只接受 http(s)，擋掉 javascript: 之類
const safeUrl = (u) => (/^https?:\/\//i.test(u || "") ? escapeHTML(u) : "#");
const fmtDate = (t) => new Date(t * 1000).toLocaleString(LOCALE, { dateStyle: "short", timeStyle: "short" });

/** 滑鼠座標底下的字：回傳 Range（startContainer = 文字節點、startOffset = 第幾個字）。 */
function caretAt(x, y) {
  if (document.caretRangeFromPoint) return document.caretRangeFromPoint(x, y);
  const p = document.caretPositionFromPoint?.(x, y);
  if (!p) return null;
  const r = document.createRange(); r.setStart(p.offsetNode, p.offset); return r;
}

/* ---------------- 論文庫 ---------------- */
// sideList：閱讀頁左欄列的論文＝這篇所在研究主題的論文（從「全部論文」開的就是全部）
let library = [], tagFilter = null, sideList = [];

async function loadLibrary() {
  library = await api("/api/papers");
  renderLibrary();
}

function renderLibrary() {
  const q = $("#libSearch").value.trim().toLowerCase();
  // 標籤列：所有用過的標籤，點一下只看那個標籤
  const tags = [...new Set(sideList.flatMap((p) => p.tags))].sort();
  if (tagFilter && !tags.includes(tagFilter)) tagFilter = null;
  $("#tagBar").innerHTML = tags.map((t) =>
    `<button class="chip ${t === tagFilter ? "on" : ""}" data-tag="${escapeHTML(t)}">#${escapeHTML(t)}</button>`).join("");
  $$("#tagBar .chip").forEach((b) => (b.onclick = () => {
    tagFilter = tagFilter === b.dataset.tag ? null : b.dataset.tag; renderLibrary();
  }));

  const ul = $("#paperList");
  ul.innerHTML = "";
  const shown = sideList.filter((p) => (!tagFilter || p.tags.includes(tagFilter))
    && (!q || `${p.title} ${p.filename} ${p.tags.join(" ")}`.toLowerCase().includes(q)));
  if (!sideList.length) ul.innerHTML = `<li class="muted small">${T("還沒有論文")}</li>`;
  else if (!shown.length) ul.innerHTML = `<li class="muted small">${T("沒有符合的論文；按 Enter 搜尋全文")}</li>`;
  for (const p of shown) {
    const li = document.createElement("li");
    li.dataset.id = p.id;
    li.innerHTML = `<div class="ptitle"><span>${escapeHTML(p.title || p.filename)}</span>
        ${p.tags.length ? `<div class="ptags">${p.tags.map((t) => `<span>#${escapeHTML(t)}</span>`).join(" ")}</div>` : ""}</div>
      <button class="del tagbtn" data-k="tag" title="${T("編輯標籤")}">#</button>`;
    if (S.paper && S.paper.id === p.id) { li.classList.add("on"); li.setAttribute("aria-current", "page"); }
    li.onclick = async (e) => {
      const k = e.target.dataset.k;
      if (k === "tag") {
        const v = prompt(T("標籤（用逗號分隔，例如：NLP, 待讀）"), p.tags.join(", "));
        if (v === null) return;
        p.tags = (await api(`/api/papers/${p.id}`, { method: "PATCH", body: { tags: v.split(/[,，]/) } })).tags;
        renderLibrary();
      } else { mainEl.classList.remove("showlib"); openPaper(p.id); }
    };
    ul.appendChild(li);
  }
}
async function loadSideList() {
  const ws = S.fromWs;
  $("#sideHead").textContent = ws ? T("同主題的論文") : T("全部論文");
  const list = ws ? await api(`/api/papers?workspace=${encodeURIComponent(ws.id)}`) : (await loadLibrary(), library);
  if (S.fromWs !== ws) return;  // 等的時候又換了來源
  sideList = list;
  renderLibrary();
}

$("#libSearch").addEventListener("input", renderLibrary);
$("#libSearch").addEventListener("keydown", async (e) => {
  if (e.key !== "Enter" || e.isComposing) return;
  const q = e.target.value.trim();
  if (q.length < 2) return;
  const out = $("#searchList");
  $("#searchOut").hidden = false;
  out.innerHTML = `<li class="muted small">${T("搜尋中…")}</li>`;
  const hits = await api(`/api/search?q=${encodeURIComponent(q)}`);
  out.innerHTML = hits.length ? "" : `<li class="muted small">${T("所有論文裡都找不到")}</li>`;
  const re = new RegExp(q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  for (const h of hits) {
    const li = document.createElement("li");
    li.innerHTML = `<div><div class="small muted">${escapeHTML(h.title)}　p.${h.page + 1}</div>
      <div class="small">${escapeHTML(h.snippet).replace(re, (m) => `<mark>${m}</mark>`)}</div></div>`;
    li.onclick = async () => {
      if (S.paper?.id !== h.paper_id) await openPaper(h.paper_id);
      setTimeout(() => goToPage(h.page), 300);
    };
    out.appendChild(li);
  }
});
$("#searchClose").onclick = () => { $("#searchOut").hidden = true; };

/** 薛西弗斯圖示（docs/design.md）：push＝推石（等待中，sisyphus.js 的 <sis-push>）、summit＝石頭到頂（完成）、rest＝休息（空狀態浮水印）、fall＝石頭滾回（失敗，做好的保留）。純裝飾，文字另外寫。 */
function sisyphus(kind, size = 48, cls = "") {
  if (kind === "push") return `<sis-push style="--sz:${size}px"></sis-push>`;
  const layers = kind === "rest" ? '<i class="f"></i>' : '<i class="r"></i><i class="f"></i><i class="s"></i>';
  return `<span class="sis sis-${kind} ${cls}" style="--sz:${size}px" aria-hidden="true">${layers}</span>`;
}

/** 等超過 400ms 才用 place(el) 放上推石（短等待不閃一下）；回傳的函式取消或收掉它，可重複呼叫。 */
function pushLater(place, size = 32, text = "", cls = "sis-line") {
  const w = document.createElement("span");
  w.className = cls;
  w.innerHTML = sisyphus("push", size) + (text && `<span class="muted small">${escapeHTML(text)}</span>`);
  const t = setTimeout(() => place(w), 400);
  return () => { clearTimeout(t); w.remove(); };
}

/** 右下角的小提示，5 秒後自己收掉（不擋操作）。 */
function toast(html) {
  const region = $("#toastRegion");
  region.querySelector(".toast")?.remove();  // 一次只留一張（同一畫面只出現一個薛西弗斯）
  region.insertAdjacentHTML("beforeend", `<dialog open class="toast" aria-label="${T("提示")}"><div class="toast-body"><div class="toast-description">${html}</div></div>
    <form method="dialog" class="toast-close"><button class="btn btn-quiet btn-square btn-xs" aria-label="${T("關閉")}"><svg class="icon" aria-hidden="true"><use href="#i-close-16"/></svg></button></form></dialog>`);
  const t = region.lastElementChild;
  t.addEventListener("close", () => t.remove());
  setTimeout(() => t.isConnected && t.close(), 5000);
}

async function ingest(promise, st = $("#ingestStatus")) {
  const stay = document.body.dataset.view === "ws";  // 研究主題頁上傳：留在原頁，新卡片排最前面
  st.innerHTML = `<span class="sis-line">${sisyphus("push", 32)}${T("解析中…（擷取文字、建立索引）")}</span>`;
  try {
    const res = await promise;
    st.textContent = res.duplicate ? T`這篇已經在論文庫裡${stay && curWs ? T("，已加入這個研究主題") : ""}`
      : T`完成：${res.num_pages} 頁、${res.chunks} 個段落`;
    if (res.scanned_pages) {
      // 掃描版：沒文字層的頁要靠 OCR，否則 AI 讀不到內容
      const msg = res.ocr_pages
        ? T`其中 ${res.scanned_pages} 頁是掃描圖片，已用 OCR 轉成文字（這些頁無法選字與自動標註）`
        : !res.ocr_enabled
          ? T`有 ${res.scanned_pages} 頁是掃描圖片，OCR 已關閉（OCR_ENABLED=false），AI 讀不到這些頁`
          : T`有 ${res.scanned_pages} 頁是掃描圖片，OCR 失敗：${said(res.ocr_error)}`;
      st.innerHTML += `<br><span class="${res.ocr_pages ? "warn" : "err"}">${escapeHTML(msg)}</span>`;
    }
    await loadLibrary();
    if (stay) renderWsCards(curWs); else openPaper(res.id);
  } catch (e) {
    st.innerHTML = `<span class="sis-line">${sisyphus("fall", 48)}<span class="err">${T`沒有匯入：${escapeHTML(e.message)}。論文庫沒有變動；確認檔案是 PDF（或 arXiv 編號、網址正確）後再試一次。`}</span></span>`;
  }
}

// ws：有帶就同時加入那個 workspace；st：顯示進度的元素
function uploadFile(file, ws, st) {
  if (file.size > 150 * 1024 * 1024) return ingest(Promise.reject(new Error(T("PDF 超過 150 MB"))), st);  // 和後端 MAX_PDF_BYTES 一樣；先擋，不用傳完才知道
  const fd = new FormData();
  fd.append("file", file);
  if (ws) fd.append("workspace", ws);
  ingest(api("/api/papers", { method: "POST", body: fd }), st);
}
const importArxiv = (url, ws, st) =>
  ingest(api("/api/papers/arxiv", { method: "POST", body: ws ? { url, workspace: ws } : { url } }), st);

/* ---------------- 開啟論文、畫 PDF ---------------- */
async function openPaper(id) {
  S.paper = await api(`/api/papers/${id}`);
  document.body.classList.toggle("ro", RO());
  $("#roBanner").hidden = !RO();
  $("#roBanner").textContent = RO() ? T`管理者檢視：${S.paper.owner}（唯讀）` : "";
  if (RO() && $('.tabs [data-tab="notebook"]').classList.contains("on")) openPanel("read");
  // 從研究主題頁（或它的 Wiki）打開才記下來源；在閱讀頁裡換篇沿用原來的
  if (document.body.dataset.view !== "reader") S.fromWs = curWs;
  setView("reader");
  if (store.get("lantern.night", "") && !isNight()) setNight(true);
  $("#backName").textContent = S.fromWs?.name || T("全部論文");
  $("#btnHome").setAttribute("aria-label", T`回到${S.fromWs ? T`研究主題「${S.fromWs.name}」` : T("全部論文")}`);
  loadSideList().catch(() => {});
  loadNote(id);
  S.annotations = await api(`/api/papers/${id}/annotations`);
  S.trCtl?.abort();  // 上一篇還在翻的那頁
  S.tr = {}; S.amap = {}; S.trQueue = []; S.figures = []; S.refs = [];
  api(`/api/papers/${id}/figures`).then((f) => { S.figures = f; }).catch(() => {});
  api(`/api/papers/${id}/references`).then((r) => { S.refs = r; renderRefs(); }).catch(() => {});
  $("#paperTitle").textContent = S.paper.title;
  $("#empty").hidden = true;
  $("#pageTotal").textContent = `/ ${S.paper.num_pages}`;
  renderOutline(S.paper.outline);
  S.firstPage?.();
  S.firstPage = pushLater((w) => $(".stage").append(w), 64, T("打開論文中…"), "vwait");  // renderPage 畫好第一頁就收
  try {
    S.pdf = await pdfjsLib.getDocument({ url: `/api/papers/${id}/pdf`, isEvalSupported: false }).promise;
  } catch (e) {
    S.firstPage();
    throw e;
  }
  if (innerWidth < 700) { S.scale = homeScale(); S.fit = true; }  // 手機：每篇打開都是一整頁寬
  buildPages();
  renderInfo();
  renderActivity();
  drawSummary();
  loadPaperWiki(id);
  $("#relatedList").innerHTML = `<li class="muted small">${T("按上方按鈕取得推薦（資料來自 Semantic Scholar）。")}</li>`;
  closeAiCard();
  loadChat();
  history.replaceState(null, "", `#${id}`);
}

function buildPages() {
  const wrap = $("#pages");
  wrap.innerHTML = "";
  wrap.style.setProperty("--zs", S.scale / 1.2);  // 頁距跟著倍率（style.css #pages）
  const sc = S.paper.scanned_pages.length, oc = S.paper.ocr_pages.length;
  if (sc) {  // 掃描版提示
    const b = document.createElement("div");
    b.className = "banner";
    b.textContent = oc
      ? T`這份 PDF 有 ${sc} 頁是掃描圖片，已用 OCR 轉成文字：聊天、摘要可用；這些頁無法選字，請改用「框選」問 AI。`
      : T`這份 PDF 有 ${sc} 頁是掃描圖片且沒有 OCR，AI 讀不到這些頁。請設定視覺模型後重新匯入，或改用「框選」。`;
    wrap.appendChild(b);
  }
  const hid = S.paper.hidden || [];
  if (hid.length) {  // 看不見的字：可能是藏給 AI 看的指令，也可能只是排版殘留，讓使用者自己判斷
    const b = document.createElement("details");
    b.className = "banner hid";
    b.innerHTML = `<summary>${T`這份 PDF 有 ${hid.length} 頁藏著看不見的文字，沒有交給 AI`}</summary><ul>${hid.map((h) => `<li><span>${T`第 ${h.page + 1} 頁`}</span>${escapeHTML(h.text)}</li>`).join("")}</ul>`;
    wrap.appendChild(b);
  }
  S.observer?.disconnect();
  S.pages = [];
  // IntersectionObserver：頁面捲進畫面才畫，100 頁的論文也不會卡
  S.observer = new IntersectionObserver((ents) => {
    for (const e of ents) if (e.isIntersecting) {
      const i = +e.target.dataset.page;
      S.pages[i]?.rendered ? refreshCanvas(i) : renderPage(i);  // 縮放過的舊頁圖捲進來才換清晰版
    }
  }, { root: $("#viewer"), rootMargin: "600px 0px" });

  S.paper.page_sizes.forEach(([w, h], i) => {
    const row = document.createElement("div");
    row.className = "prow";
    const size = `width:${w * S.scale}px;height:${h * S.scale}px`;
    row.innerHTML = `<div class="page" data-page="${i}" style="${size}"><div class="hlLayer"></div><div class="selLayer"></div>
        <div class="pno">${i + 1} / ${S.paper.num_pages}</div></div>
      <div class="twin" data-page="${i}" style="${size}"><div class="trLayer"></div><div class="pno">${T`譯 ${i + 1}`}</div></div>`;
    wrap.appendChild(row);
    const el = $(".page", row);
    S.pages.push({ el, twin: $(".twin", row), rendered: false });
    S.observer.observe(el);
  });
  // 最後一頁之後的「書末頁」：每次開論文隨機一句
  const fin = document.createElement("div");
  fin.className = "fin";
  fin.innerHTML = `<div class="fin-mark">Finis</div><p>${escapeHTML(FIN_LINES[Math.floor(Math.random() * FIN_LINES.length)])}</p>`;
  wrap.appendChild(fin);
  $("#zoomLabel").textContent = `${Math.round(S.scale * 100)}%`;
  drawRail();
}

const FIN_LINES = [
  "Scrolled that fast? Surely you read every single word.",
  "The End. Reviewer 2 still has a few comments.",
  "Finished already? The appendix would like a word.",
  "You made it. Now you know more than half the people who cited it.",
  "If you skimmed, your advisor will never know. Probably.",
  "Congratulations, you have officially read the abstract and the conclusion.",
  "Fin. Time to pretend you understood Section 3.",
  "That was the last page. The supplementary material is 40 more.",
];

async function renderPage(i) {
  const pg = S.pages[i];
  if (!pg || pg.rendered) return;
  pg.rendered = true;
  const page = await S.pdf.getPage(i + 1);
  const viewport = page.getViewport({ scale: S.scale });
  const dpr = window.devicePixelRatio || 1;
  const canvas = document.createElement("canvas");
  canvas.width = Math.floor(viewport.width * dpr);
  canvas.height = Math.floor(viewport.height * dpr);
  canvas.style.width = `${viewport.width}px`;
  canvas.style.height = `${viewport.height}px`;
  pg.el.prepend(canvas);
  pg.canvas = canvas;
  await page.render({ canvasContext: canvas.getContext("2d"), viewport,
                      transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null }).promise;
  pg.drawn = true;
  S.firstPage?.();

  const tl = document.createElement("div");
  tl.className = "textLayer";
  pg.el.style.setProperty("--scale-factor", S.scale);
  pg.el.appendChild(tl);
  await pdfjsLib.renderTextLayer({
    textContentSource: await page.getTextContent(), container: tl, viewport, textDivs: [],
  }).promise;
  // PDF.js 檢視器的做法：拖選時一塊墊底的 endOfContent 蓋滿整層，游標落在字與字之間的空白時，
  // 選取停在最近的字，不會一路跳到頁尾（否則腳註也被選進去）
  const eoc = document.createElement("div");
  eoc.className = "endOfContent";
  tl.appendChild(eoc);
  tl.addEventListener("mousedown", () => tl.classList.add("selecting"));
  drawHighlights(i);
  if (S.trMode === "side") syncTwin(i);
  if (S.trMode !== "off") S.tr[i] ? drawTranslation(i) : queueTranslation(i);
}

/** 標註畫到頁面上：螢光筆、自動標註（含邊欄標籤）、註解（虛線底線 + 邊欄圖示）、解釋（淡底線）。 */
function drawHighlights(i) {
  const pg = S.pages[i];
  if (!pg) return;
  const layer = $(".hlLayer", pg.el);
  layer.innerHTML = "";
  for (const a of S.annotations.filter((a) => a.page === i && visibleOnPage(a))) {
    const cls = AUTO[a.kind] ? a.kind.slice(5) : a.kind === "user" ? colorKey(a.color) : a.kind;
    for (const [x0, y0, x1, y1] of mergeRects(a.rects)) {
      const d = document.createElement("div");
      d.className = `hl ${cls}`;
      d.dataset.id = a.id;
      if (a.kind === "user" && isHex(a.color)) d.style.background = tint(a.color, 0.34);
      Object.assign(d.style, { left: `${x0 * 100}%`, top: `${y0 * 100}%`,
                               width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` });
      layer.appendChild(d);
    }
    const [x0, y0] = a.rects[0] || [0, 0];
    const side = x0 < 0.5 ? "left" : "right";  // 圖示放在離它最近的頁邊
    if (a.kind === "comment") {
      const m = document.createElement("button");
      m.className = `cmark ${side}`;
      m.style.top = `${y0 * 100}%`;
      m.title = a.comment;
      m.innerHTML = icon("comment");
      m.onclick = () => showNote(a.id);
      layer.appendChild(m);
    }
  }
  drawLabels(i, layer);
  markTranslation(i);
  drawMarg(i);
}

/* 自動標註的頁邊標籤：寬螢幕放在紙外的留白（#pages 的 --mgut），細線箭頭指回那段字的第一行；
 * 同一側依目標高度由上往下排、至少隔 LH，不互相疊。並排翻譯時一律放左邊，才不會蓋到譯文頁。
 * 窄螢幕沒有留白，退回放在頁面白邊裡的舊樣式。 */
const wideView = matchMedia("(min-width: 900px)");
wideView.addEventListener("change", refreshHighlights);
function drawLabels(i, layer) {
  if (!S.filter.labels) return;
  const list = S.annotations.filter((a) => a.page === i && AUTO[a.kind] && a.rects[0] && visibleOnPage(a));
  const sideOf = (a) => (S.trMode === "side" || a.rects[0][0] < 0.5 ? "left" : "right");
  if (!wideView.matches) {
    for (const a of list) layer.insertAdjacentHTML("beforeend",
      `<span class="mlabel ${sideOf(a)} ${a.kind.slice(5)}" style="top:${a.rects[0][1] * 100}%">${AUTO[a.kind]}</span>`);
    return;
  }
  const el = S.pages[i].el, W = el.offsetWidth, H = el.offsetHeight;
  const LH = 24, RUN = 28;  // 標籤列高（含間距）、引線在紙外的水平段（px）
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "mlead");
  for (const s of ["left", "right"]) {
    let floor = -Infinity;
    const items = list.filter((a) => sideOf(a) === s).map((a) => {
      const [, y0, , y1] = a.rects[0];  // 指到段落最外緣（所有行最左／最右），高度對齊第一行
      const edge = s === "left" ? Math.min(...a.rects.map((r) => r[0])) : Math.max(...a.rects.map((r) => r[2]));
      return { a, tx: s === "left" ? edge * W - 4 : edge * W + 4, ty: (y0 + y1) / 2 * H };
    }).sort((p, q) => p.ty - q.ty);
    for (const { a, tx, ty } of items) {
      const y = floor = Math.max(ty, floor + LH);
      const k = a.kind.slice(5), sx = s === "left" ? -RUN : W + RUN, bx = s === "left" ? -6 : W + 6;
      // 無印風：一條細淡線，終點一顆小圓點停在段落邊上，不用箭頭
      const path = document.createElementNS(svg.namespaceURI, "path");
      path.setAttribute("class", k);
      path.setAttribute("d", `M${sx} ${y}L${bx} ${y}L${tx} ${ty}`);
      const dot = document.createElementNS(svg.namespaceURI, "circle");
      dot.setAttribute("class", k);
      dot.setAttribute("cx", tx); dot.setAttribute("cy", ty); dot.setAttribute("r", 1.8);
      svg.append(path, dot);
      const b = document.createElement("button");
      b.className = `mlabel out ${s} ${k}`;
      b.style.top = `${y}px`;
      b.textContent = AUTO[a.kind];
      b.title = T("在筆記中查看");
      const hot = (on) => {
        path.classList.toggle("hot", on);
        dot.classList.toggle("hot", on);
        $$(`.hl[data-id="${a.id}"]`, layer).forEach((d) => d.classList.toggle("hot", on));
      };
      b.onmouseenter = b.onfocus = () => hot(true);
      b.onmouseleave = b.onblur = () => hot(false);
      b.onclick = () => showNote(a.id);
      layer.appendChild(b);
    }
  }
  layer.prepend(svg);
}

/** 選取 / 標註的矩形 → 每行一條連續色帶。PDF.js 的 span 之間有縫，原始矩形畫出來是一格一格的：
 *  垂直重疊的併成同一行、x 接起來（隔太遠才分開，例如雙欄）；上下兩行靠得近就切在中線，剛好相接不重疊。
 *  存檔時和畫的時候都過一次（結果不變），舊標註不用改資料。座標是頁內 0~1 的 [x0, y0, x1, y1]。 */
function mergeRects(rects) {
  const lines = [];
  for (const r of [...rects].sort((a, b) => a[1] - b[1])) {
    const l = lines.find((l) => Math.min(l.y1, r[3]) - Math.max(l.y0, r[1]) > 0.5 * Math.min(l.y1 - l.y0, r[3] - r[1]));
    if (l) { l.rs.push(r); l.y0 = Math.min(l.y0, r[1]); l.y1 = Math.max(l.y1, r[3]); }
    else lines.push({ y0: r[1], y1: r[3], rs: [r] });
  }
  lines.sort((a, b) => a.y0 - b.y0);
  const near = (p, n) => n.y0 - p.y1 < 0.6 * Math.min(p.y1 - p.y0, n.y1 - n.y0);
  const ys = lines.map((l, k) => {
    const p = lines[k - 1], n = lines[k + 1];
    return [p && near(p, l) ? (p.y1 + l.y0) / 2 : l.y0, n && near(l, n) ? (l.y1 + n.y0) / 2 : l.y1];
  });
  return lines.flatMap((l, k) => {
    const segs = [];
    for (const r of l.rs.sort((a, b) => a[0] - b[0])) {
      const g = segs.at(-1);
      if (g && r[0] - g[1] < 0.025) g[1] = Math.max(g[1], r[2]);
      else segs.push([r[0], r[2]]);
    }
    return segs.map(([x0, x1]) => [x0, ys[k][0], x1, ys[k][1]]);
  });
}
console.assert((() => {  // 同一行兩段接成一條、上下兩行切在中線、雙欄分開；再合併一次結果不變
  const m = mergeRects([[0.1, 0.1, 0.2, 0.12], [0.21, 0.101, 0.4, 0.12], [0.1, 0.125, 0.3, 0.145], [0.6, 0.126, 0.8, 0.145]]);
  return m.length === 3 && m[0][2] === 0.4 && m[0][3] === m[1][1] && JSON.stringify(mergeRects(m)) === JSON.stringify(m);
})(), "mergeRects self-check");

/** 兩個 0~1 矩形重疊的面積。 */
const overlap = (r, b) => Math.max(0, Math.min(r[2], b[2]) - Math.max(r[0], b[0])) * Math.max(0, Math.min(r[3], b[3]) - Math.max(r[1], b[1]));

function visibleOnPage(a) {
  const f = S.filter;
  if (f.who !== "all" && (f.who === "ai") !== !!AUTO[a.kind]) return false;
  if (a.kind === "user") return f.colors.has(colorKey(a.color));
  if (AUTO[a.kind]) return f.autoKinds.has(a.kind);
  return true;
}

function goToPage(i, flashId) {
  const pg = S.pages[i];
  if (!pg) return;
  pg.el.scrollIntoView({ behavior: calmMotion.matches ? "auto" : "smooth", block: "start" });
  if (flashId) setTimeout(() => {
    $$(`.hl[data-id="${flashId}"]`).forEach((d) => { d.classList.add("flash"); setTimeout(() => d.classList.remove("flash"), 1600); });
  }, 500);
}

$("#viewer").addEventListener("scroll", () => {
  const top = $("#viewer").getBoundingClientRect().top + 80;
  for (const [i, pg] of S.pages.entries()) {
    if (pg.el.getBoundingClientRect().bottom > top) { S.current = i; break; }
  }
  if (document.activeElement !== $("#pageInput")) $("#pageInput").value = S.current + 1;
  syncRail();
  markOutline();
  followNotes();
}, { passive: true });

/* ---------------- 頁面導軌：取代閱讀區的捲軸 ----------------
 * 座標都取自 #viewer 這個真正的捲動容器：導軌高度 ↔ scrollHeight。滾輪、觸控板、鍵盤照常捲 #viewer，
 * 導軌只跟著畫。刻度＝有螢光筆或註解的頁，放在那頁最上面一個標註的位置。 */
const viewerEl = $("#viewer"), rail = $("#rail"), nightEl = $("#night"), ridge = $("#ridge");
const calmMotion = matchMedia("(prefers-reduced-motion: reduce)");
function drawRail() {
  if (!S.pages.length) return;
  const H = viewerEl.scrollHeight || 1, top = new Map();
  for (const a of S.annotations) {
    if ((a.kind === "user" || a.kind === "comment") && a.rects[0]) top.set(a.page, Math.min(top.get(a.page) ?? 1, a.rects[0][1]));
  }
  $(".rticks", rail).innerHTML = [...top].map(([p, y]) => {
    const el = S.pages[p]?.el;  // .page 的 offsetParent 是 #viewer（position: relative），offsetTop 就是捲動座標
    return el ? `<button class="rtick" tabindex="-1" data-page="${p}" aria-label="${T`跳到第 ${p + 1} 頁（有標註）`}"
      style="top:${((el.offsetTop + y * el.offsetHeight) / H) * 100}%"></button>` : "";
  }).join("");
  $(".rend", rail).textContent = S.pages.length;
  [rail, ridge].forEach((el) => el.setAttribute("aria-valuemax", S.pages.length));
  syncRail();
  if (isNight()) drawRidge();
}
function syncRail() {
  const H = viewerEl.scrollHeight || 1, n = S.pages.length, cur = S.current + 1;
  const top = (viewerEl.scrollTop / H) * 100, h = Math.min(100, (viewerEl.clientHeight / H) * 100);
  Object.assign($(".rlamp", rail).style, { top: `${top}%`, height: `${h}%` });
  const lab = $(".rcur", rail);
  lab.textContent = cur;
  lab.style.top = `${Math.min(97, Math.max(3, top + h / 2))}%`;
  rail.classList.toggle("at-start", cur === 1 || top + h / 2 < 8);
  rail.classList.toggle("at-end", cur === n || top + h / 2 > 92);
  for (const el of [rail, ridge]) {
    el.setAttribute("aria-valuenow", cur);
    el.setAttribute("aria-valuetext", T`第 ${cur} 頁，共 ${n} 頁`);
  }
  if (isNight()) syncRidge();
}
rail.addEventListener("pointerdown", (e) => {
  if (!S.pages.length || e.button !== 0) return;
  const tick = e.target.closest(".rtick");
  if (tick) { e.preventDefault(); return goToPage(+tick.dataset.page); }
  e.preventDefault();
  rail.focus({ preventScroll: true, focusVisible: false });
  const r = rail.getBoundingClientRect(), k = viewerEl.scrollHeight / r.height;
  // 點軌道：那個位置移到畫面中間；點在燈光段上就不跳。接著按住不放都能拖
  if (!e.target.closest(".rlamp")) viewerEl.scrollTop = (e.clientY - r.top) * k - viewerEl.clientHeight / 2;
  const y0 = e.clientY, s0 = viewerEl.scrollTop;
  const move = (ev) => { viewerEl.scrollTop = s0 + (ev.clientY - y0) * k; };
  rail.setPointerCapture(e.pointerId);
  rail.classList.add("dragging");
  rail.addEventListener("pointermove", move);
  rail.addEventListener("lostpointercapture", () => {
    rail.removeEventListener("pointermove", move);
    rail.classList.remove("dragging");
  }, { once: true });
});
[$("#rail"), $("#ridge")].forEach((el) => el.addEventListener("keydown", (e) => {
  const n = S.pages.length, c = S.current;
  const to = { ArrowDown: c + 1, ArrowRight: c + 1, PageDown: c + 1, ArrowUp: c - 1, ArrowLeft: c - 1, PageUp: c - 1, Home: 0, End: n - 1 }[e.key];
  if (to == null || !n) return;
  e.preventDefault();
  // 直接跳（不平滑）：連按時 S.current 才跟得上
  S.pages[Math.max(0, Math.min(n - 1, to))].el.scrollIntoView({ block: "start" });
}));
// 視窗或面板寬度變了：scrollHeight 跟著變，刻度位置要重算
let railRaf = 0;
new ResizeObserver(() => { if (!railRaf) railRaf = requestAnimationFrame(() => {
  railRaf = 0;
  if (S.fit && viewerEl.clientWidth && S.pages.length === S.paper?.num_pages) homeZoom();  // 手機轉向
  drawRail();
}); }).observe(viewerEl);

$("#pageInput").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !S.paper) return;
  const n = Math.min(S.paper.num_pages, Math.max(1, parseInt(e.target.value) || 1));
  e.target.value = n;
  goToPage(n - 1);
  e.target.blur();
});

/** 剛好放得進 room 的倍率：最大是平常的 120%，寧可小一點也不要超出去。 */
const fitScale = (room, w) => Math.min(1.2, Math.max(0.25, Math.floor((room / w) * 100) / 100));
/** 平常的大小：電腦 120%，手機一整頁寬；左右對照時兩頁剛好放得下。 */
function homeScale() {
  const w = Math.max(...S.paper.page_sizes.map(([pw]) => pw)), room = viewerEl.clientWidth;
  if (S.trMode === "side") return Math.max(0.5, fitScale(room - (wideView.matches ? 142 : 62), 2 * w));  // 寬螢幕左邊多留 80 給標籤（--mgut）
  return innerWidth < 700 ? fitScale(room, w) : 1.2;
}
function homeZoom() {
  if (homeScale() !== S.scale) zoom(homeScale() / S.scale);
  S.fit = S.trMode !== "side";
}
$("#zoomLabel").onclick = () => S.paper && homeZoom();

/** 縮放；at = [clientX, clientY]：縮放後這一點底下仍是同一處內容（預設閱讀區中心）。
 *  不重建頁面（重建會讓標註、譯文、頁邊標籤消失一瞬間＝閃一下）：頁框直接改尺寸，
 *  文字層跟著 --scale-factor、標註與譯文是百分比定位；舊頁圖拉伸頂著，畫面上的頁再換成清晰版。 */
function zoom(f, at) {
  if (!S.paper) return;
  S.fit = false;
  const v = $("#viewer"), vr = v.getBoundingClientRect();
  const [cx, cy] = at || [vr.left + vr.width / 2, vr.top + vr.height / 2];
  // 錨點：游標底下（或最近）的那一頁，以及游標在頁內的比例位置
  const hit = document.elementFromPoint(cx, cy)?.closest(".page, .twin")
    || S.pages.map((p) => p.el).find((el) => el.getBoundingClientRect().bottom > cy);
  const hr = hit?.getBoundingClientRect();
  const fx = hr ? (cx - hr.left) / hr.width : 0, fy = hr ? (cy - hr.top) / hr.height : 0;
  const s0 = S.scale;
  S.scale = Math.min(3, Math.max(0.25, +(S.scale * f).toFixed(2)));
  if (S.scale === s0) return;
  clearCrop();  // 框選框是 px 定位，縮放後會錯位
  $("#pages").style.setProperty("--zs", S.scale / 1.2);
  const k = S.scale / s0;
  S.pages.forEach((pg, i) => {
    const [w, h] = S.paper.page_sizes[i];
    for (const host of [pg.el, pg.twin]) {
      Object.assign(host.style, { width: `${w * S.scale}px`, height: `${h * S.scale}px` });
      $$("canvas", host).forEach((c) => { c.style.width = c.style.height = "100%"; });
      $$(".trb.done", host).forEach((d) => { d.style.fontSize = `${parseFloat(d.style.fontSize) * k}px`; });
    }
    pg.el.style.setProperty("--scale-factor", S.scale);
    if (pg.rendered) { pg.stale = true; drawHighlights(i); }  // 頁邊標籤的引線是 px，要重畫
  });
  $("#zoomLabel").textContent = `${Math.round(S.scale * 100)}%`;
  if (hit) {
    const nr = hit.getBoundingClientRect();
    v.scrollLeft += nr.left + fx * nr.width - cx;
    v.scrollTop += nr.top + fy * nr.height - cy;
  }
  drawRail();
  // 畫面附近的頁現在就換清晰版；其他頁捲進來時（IntersectionObserver）再換
  const near = v.getBoundingClientRect();
  S.pages.forEach((pg, i) => {
    const r = pg.el.getBoundingClientRect();
    if (pg.stale && r.bottom > near.top - 600 && r.top < near.bottom + 600) refreshCanvas(i);
  });
}

/** 已畫過的頁換成目前倍率的清晰頁圖（文字層、標註不動）；畫好才替換，期間舊圖頂著。 */
async function refreshCanvas(i) {
  const pg = S.pages[i];
  if (!pg?.stale || !pg.canvas) return;
  pg.stale = false;
  const scale = S.scale, page = await S.pdf.getPage(i + 1);
  const viewport = page.getViewport({ scale }), dpr = window.devicePixelRatio || 1;
  const c = document.createElement("canvas");
  c.width = Math.floor(viewport.width * dpr); c.height = Math.floor(viewport.height * dpr);
  c.style.width = `${viewport.width}px`; c.style.height = `${viewport.height}px`;
  await page.render({ canvasContext: c.getContext("2d"), viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : null }).promise;
  if (S.scale !== scale || S.pages[i] !== pg) return;  // 畫的時候又縮放或換了論文：交給下一輪
  pg.canvas.replaceWith(c);
  pg.canvas = c;
  const tc = $("canvas", pg.twin);
  if (tc) { tc.remove(); syncTwin(i); }
}

/* 平滑縮放：先用 CSS transform 即時放大縮小（便宜），停手後才真正重建頁面。
   多次連續（滾輪、捏合、連按按鈕）累積成一次重建，錨點固定在第一下的位置 */
let zoomPend = 1, zoomT = 0, zoomAt = null;
function smoothZoom(f, cx, cy, delay = 160) {
  if (!S.paper) return;
  const wrap = $("#pages");
  if (!zoomAt) {
    const r = wrap.getBoundingClientRect();
    zoomAt = [cx, cy];
    wrap.style.transformOrigin = `${cx - r.left}px ${cy - r.top}px`;
  }
  zoomPend = Math.min(3 / S.scale, Math.max(0.25 / S.scale, zoomPend * f));
  wrap.style.transition = "transform .12s ease-out";
  wrap.style.transform = `scale(${zoomPend})`;
  wrap.classList.add("zooming");  // 紙外標籤字級固定，縮放中先淡出，定案後在新位置淡入
  $("#zoomLabel").textContent = `${Math.round(S.scale * zoomPend * 100)}%`;
  if (isNight() && !zoomT) (function look() { lampRoom(); if (zoomT) requestAnimationFrame(look); })();  // 縮放途中紙就可能蓋到燈
  clearTimeout(zoomT);
  zoomT = setTimeout(() => {
    const g = zoomPend, at = zoomAt;
    zoomPend = 1; zoomAt = null; zoomT = 0;
    wrap.style.transition = wrap.style.transform = "";
    zoom(g, at);
    setTimeout(() => wrap.classList.remove("zooming"), 30);  // 隔一下才拿掉，新畫的標籤才有淡入（rAF 在背景分頁會停）
  }, delay);
}
const viewerCenter = () => { const r = $("#viewer").getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
$("#btnZoomIn").onclick = () => smoothZoom(1.15, ...viewerCenter(), 260);
$("#btnZoomOut").onclick = () => smoothZoom(1 / 1.15, ...viewerCenter(), 260);
// Ctrl／⌘＋滾輪（觸控板捏合也是這個事件）：攔下瀏覽器整頁縮放，改縮論文，以游標為中心
$("#viewer").addEventListener("wheel", (e) => {
  if (!(e.ctrlKey || e.metaKey) || !S.paper) return;
  e.preventDefault();
  smoothZoom(Math.exp(-e.deltaY * 0.002), e.clientX, e.clientY);  // 一格滾輪（deltaY≈100）約 1.2 倍
}, { passive: false });
// 手機兩指縮放：只縮論文，工具列不動，放手後頁圖換成清楚的。兩指一按下就要攔，不然瀏覽器會放大整個畫面
let pinch = 0;
for (const type of ["touchstart", "touchmove"]) viewerEl.addEventListener(type, (e) => {
  if (e.touches.length !== 2) return;
  if (e.cancelable) e.preventDefault();
  const [a, b] = e.touches, d = Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
  if (type === "touchmove") smoothZoom(d / pinch, (a.clientX + b.clientX) / 2, (a.clientY + b.clientY) / 2);
  pinch = d;
}, { passive: false });
// Ctrl／⌘＋拖曳：放大後頁面超出閱讀區時，抓著頁面移動（上下左右）
$("#viewer").addEventListener("mousedown", (e) => {
  const v = e.currentTarget;
  if (e.button !== 0 || !(e.ctrlKey || e.metaKey) || S.cropping) return;
  if (v.scrollWidth <= v.clientWidth && v.scrollHeight <= v.clientHeight) return;
  e.preventDefault();
  const x = e.clientX, y = e.clientY, l = v.scrollLeft, t = v.scrollTop;
  v.classList.add("panning");
  const move = (ev) => { v.scrollLeft = l - (ev.clientX - x); v.scrollTop = t - (ev.clientY - y); };
  const up = () => { v.classList.remove("panning"); removeEventListener("mousemove", move); removeEventListener("mouseup", up); };
  addEventListener("mousemove", move);
  addEventListener("mouseup", up);
});
// 窄螢幕的左欄抽屜
function setLibDrawer(on) {
  $("main").classList.toggle("showlib", on);
  $("#toggleLib").setAttribute("aria-expanded", on);
  if (on) $("#lib").focus();
}
$("#toggleLib").onclick = () => setLibDrawer(!$("main").classList.contains("showlib"));
// 寬螢幕的左欄：預設滑過才展開；按圖釘固定（記在這台瀏覽器）
function setLibPin(on) {
  $("main").classList.toggle("libauto", !on);
  $("#libPin").setAttribute("aria-pressed", on);
  try { localStorage.setItem("lantern.libPin", on ? "1" : "0"); } catch {}
}
$("#libPin").onclick = () => setLibPin($("main").classList.contains("libauto"));
setLibPin((() => { try { return localStorage.getItem("lantern.libPin") === "1"; } catch { return false; } })());
$("#togglePanel").onclick = () => $("main").classList.toggle("nopanel");
// 手機寬度：面板預設收起，要看時從頂列的面板鈕叫出來
if (innerWidth < 700) $("main").classList.add("nopanel");

/* ---------------- 活動面板：拖曳左緣調寬、彈出成浮動視窗 ---------------- */
const mainEl = $("main"), panelEl = $(".panel");
const setPanelWidth = (w) => mainEl.style.setProperty("--panel-w", `${w}px`);
setPanelWidth(+store.get("lantern.panelW", 380));
// 展開書寫另有一個寬度（--nb-w），拖曳時改的是目前這個模式的寬度，各自記住
const setNbWidth = (w) => mainEl.style.setProperty("--nb-w", `${w}px`);
if (store.get("lantern.nbW", "")) setNbWidth(+store.get("lantern.nbW", ""));
const setPanelHeight = (h) => mainEl.style.setProperty("--panel-h", `${h}px`);
if (store.get("lantern.panelH", "")) setPanelHeight(+store.get("lantern.panelH", ""));
const panelAtBottom = () => mainEl.classList.contains("bottompanel") && !mainEl.matches(".nbwide, .floatpanel") && innerWidth >= 700;
$("#panelGrip").addEventListener("mousedown", (e) => {
  e.preventDefault();
  const grip = e.currentTarget, wide = mainEl.classList.contains("nbwide");
  if (panelAtBottom()) {  // 停在下方：上下拖曳改高度
    grip.classList.add("dragging");
    let h = panelEl.offsetHeight, raf = 0;
    const move = (ev) => {
      h = Math.round(Math.min(innerHeight * 0.75, Math.max(160, mainEl.getBoundingClientRect().bottom - ev.clientY)));
      if (!raf) raf = requestAnimationFrame(() => { raf = 0; setPanelHeight(h); });
    };
    const up = () => {
      grip.classList.remove("dragging");
      cancelAnimationFrame(raf); setPanelHeight(h); store.set("lantern.panelH", h);
      removeEventListener("mousemove", move); removeEventListener("mouseup", up);
    };
    addEventListener("mousemove", move);
    addEventListener("mouseup", up);
    return;
  }
  grip.classList.add("dragging");
  let w = panelEl.offsetWidth;
  let raf = 0;  // 拖曳時每一幀最多改一次寬度：改欄寬會讓整份 PDF 重新排版，滑鼠事件比畫面更新頻繁得多
  const move = (ev) => {
    w = Math.round(Math.min(innerWidth * (wide ? 0.8 : 0.55), Math.max(wide ? 420 : 280, innerWidth - ev.clientX)));
    if (!raf) raf = requestAnimationFrame(() => { raf = 0; (wide ? setNbWidth : setPanelWidth)(w); });
  };
  const up = () => {
    grip.classList.remove("dragging");
    cancelAnimationFrame(raf); (wide ? setNbWidth : setPanelWidth)(w);
    store.set(wide ? "lantern.nbW" : "lantern.panelW", w);
    removeEventListener("mousemove", move); removeEventListener("mouseup", up);
  };
  addEventListener("mousemove", move);
  addEventListener("mouseup", up);
});
function setPanelFloat(on) {
  mainEl.classList.toggle("floatpanel", on);
  mainEl.classList.remove("nopanel");
  if (!on) panelEl.removeAttribute("style");  // 清掉浮動時拖曳 / 拉大小留下的位置與尺寸
  store.set("lantern.panelFloat", on ? "1" : "");
}
$("#panelFloat").onclick = () => setPanelFloat(true);
// 停在右側 ↔ 下方（記在這台瀏覽器）；收起用頂列同一個面板鈕再打開
function setPanelBottom(on) {
  mainEl.classList.toggle("bottompanel", on);
  const b = $("#panelBottom"), t = on ? T("移回右側") : T("移到閱讀區下方");
  b.title = t; b.setAttribute("aria-label", t);
  $("use", b).setAttribute("href", on ? "#i-dock-right" : "#i-dock-bottom");
  $("#panelGrip").title = on ? T("拖曳調整高度") : T("拖曳調整寬度");
  $("#panelGrip").setAttribute("aria-orientation", on ? "horizontal" : "vertical");
  store.set("lantern.panelBottom", on ? "1" : "");
}
$("#panelBottom").onclick = () => setPanelBottom(!mainEl.classList.contains("bottompanel"));
if (store.get("lantern.panelBottom", "")) setPanelBottom(true);
$("#panelHide").onclick = () => { setPanelFloat(false); mainEl.classList.add("nopanel"); $("#togglePanel").focus(); };
$("#panelDock").onclick = () => setPanelFloat(false);
makeDraggable(panelEl, $(".phead", panelEl));
if (store.get("lantern.panelFloat", "")) setPanelFloat(true);

/* ---------------- 燈下模式 ----------------
 * 關掉房間的燈，學生燈沿著直桿滑到游標那一行；螢光筆、註解、AI 解釋照原文高度排在紙的右邊；
 * 頁面導軌換成底部的稜線，薛西弗斯推著石頭跟著進度走（sisyphus.js），讀完就到山頂；小石堆是章節。 */
const isNight = () => document.body.classList.contains("night");
const margView = matchMedia("(min-width: 1200px)");  // 放得下頁邊的寬度；不夠就只留燈和山坡
margView.addEventListener("change", refreshHighlights);
// 稜線圖（ground.webp，2688×128）每 1/80 寬度的地面高度，0＝圖頂、1＝圖底；換圖要重量
const RIDGE_Y = [.612, .609, .61, .617, .622, .614, .596, .588, .585, .58, .582, .579, .565, .55, .552, .556, .557, .559, .556, .557, .551, .53, .509, .509, .512, .503, .494,
  .496, .511, .517, .508, .495, .471, .45, .468, .484, .489, .485, .475, .462, .452, .446, .442, .425, .41, .403, .398, .404, .409, .407, .391, .376, .377, .372,
  .368, .363, .354, .345, .345, .349, .348, .343, .338, .342, .343, .329, .318, .316, .312, .307, .298, .294, .3, .304, .296, .28, .202, .19, .197, .199, .2];
const RX0 = 0.075, RXW = 0.88, ridgeX = (p) => RX0 + RXW * p;  // 進度 0~1 → 稜線上的水平位置
/** 稜線上水平 px → 地面高度 px。 */
function groundY(px) {
  const W = ridge.clientWidth || 1, k = Math.max(0, Math.min(79.999, px / W * 80)), i = Math.floor(k);
  return (RIDGE_Y[i] + (RIDGE_Y[i + 1] - RIDGE_Y[i]) * (k - i)) * W * 128 / 2688;
}
const ridgeMan = Sisyphus.mount($(".rgman", ridge), groundY);
const scrollMax = () => Math.max(1, viewerEl.scrollHeight - viewerEl.clientHeight);

let panelBefore = false;
/* 兩種燈：desk＝檯燈，照亮游標那一行上下；spot＝聚光，只照游標周圍。各記各的範圍（0–1，旋鈕的位置） */
const LAMP_V = .54, lampV = { desk: LAMP_V, spot: LAMP_V };  // .54＝預設範圍，旋鈕大約朝正上方
const lampKind = () => document.body.classList.contains("spot") ? "spot" : "desk";
function setLamp(kind, v = lampV[kind]) {
  lampV[kind] = v = Math.min(1, Math.max(0, v));
  document.body.classList.toggle("spot", kind === "spot");
  store.set("lantern.lampKind", kind); store.set(`lantern.lamp.${kind}`, v === LAMP_V ? "" : v.toFixed(3));
  const k = 5.5 ** (v - LAMP_V);  // 等比：每轉一格，範圍都差同樣的倍數；最小約 0.4 倍、最大約 2.2 倍
  nightEl.style.setProperty(kind === "spot" ? "--spot" : "--r", kind === "spot" ? `${(200 * k).toFixed(1)}px` : k.toFixed(3));
  $$("#lampKind button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.m === kind));
  const knob = $("#lampKnob"), pct = Math.round(v * 100);
  knob.style.setProperty("--v", v); knob.setAttribute("aria-valuenow", pct);
  knob.setAttribute("aria-valuetext", T`${kind === "spot" ? T("聚光") : T("檯燈")}範圍 ${Math.round(k * 100)}%`);
}
for (const k of ["desk", "spot"]) lampV[k] = parseFloat(store.get(`lantern.lamp.${k}`, "")) || LAMP_V;
{ const last = store.get("lantern.lampKind", "") === "spot" ? ["desk", "spot"] : ["spot", "desk"]; last.forEach((k) => setLamp(k)); }  // 兩種都套用一次，上次用的放最後
$("#lampKind").onclick = (e) => { const b = e.target.closest("[data-m]"); if (b) setLamp(b.dataset.m); };
{
  const knob = $("#lampKnob"), turn = (d) => setLamp(lampKind(), lampV[lampKind()] + d);
  knob.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault(); knob.focus({ preventScroll: true, focusVisible: false }); knob.setPointerCapture(e.pointerId);
    let x = e.clientX, y = e.clientY;
    const move = (ev) => { turn((ev.clientX - x + y - ev.clientY) / 160); x = ev.clientX; y = ev.clientY; };  // 往右或往上＝放大，160px 轉到底
    knob.addEventListener("pointermove", move); knob.classList.add("turning");
    knob.addEventListener("lostpointercapture", () => { knob.removeEventListener("pointermove", move); knob.classList.remove("turning"); }, { once: true });
  });
  knob.addEventListener("wheel", (e) => { e.preventDefault(); e.stopPropagation(); turn(e.deltaY < 0 ? .05 : -.05); }, { passive: false });
  knob.addEventListener("keydown", (e) => {
    const d = { ArrowUp: .05, ArrowRight: .05, ArrowDown: -.05, ArrowLeft: -.05, PageUp: .2, PageDown: -.2, Home: -1, End: 1 }[e.key];
    if (d) { e.preventDefault(); e.stopPropagation(); turn(d); }
  });
  knob.addEventListener("dblclick", () => setLamp(lampKind(), LAMP_V));
}
function setNight(on) {
  document.body.classList.toggle("night", on);
  $("#btnNight").setAttribute("aria-pressed", on);
  store.set("lantern.night", on ? "1" : "");
  if (on) panelBefore = !mainEl.classList.contains("nopanel");
  mainEl.classList.toggle("nopanel", on || !panelBefore);  // 註解改放頁邊，面板先收起來；離開時還原
  refreshHighlights();
  drawRail();
}
$("#btnNight").onclick = () => setNight(!isNight());
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() !== "l" || e.ctrlKey || e.metaKey || e.altKey || document.body.dataset.view !== "reader") return;
  if (/INPUT|TEXTAREA|SELECT/.test(e.target.tagName) || e.target.isContentEditable || $("dialog[open]")) return;
  if (!e.shiftKey) return setNight(!isNight());
  setLamp(isNight() && lampKind() === "spot" ? "desk" : "spot");  // Shift+L：直接進聚光；已經在聚光就換回檯燈
  if (!isNight()) setNight(true);
});
// 燈跟著游標；觸控沒有游標：檯燈停在畫面上方四成，聚光照最後點的地方
const aimLamp = (e) => {
  if (!isNight() || e.target.closest("#ridge, .zoomctl")) return;
  const r = e.currentTarget.getBoundingClientRect(), y = e.clientY - r.top;
  nightEl.style.setProperty("--ly", `${Math.min(y, r.height - 190)}px`);
  nightEl.style.setProperty("--sx", `${e.clientX - r.left}px`); nightEl.style.setProperty("--sy", `${y}px`);
};
$(".stage").addEventListener("pointermove", (e) => { if (e.pointerType !== "touch") aimLamp(e); });
$(".stage").addEventListener("pointerdown", (e) => { if (e.pointerType === "touch" && lampKind() === "spot") aimLamp(e); });

/** 檯燈擺在桌上，不是夾在紙上：位置只看閱讀區多寬，和縮放、捲動無關（以前跟著紙的左緣，縮放一停就瞬移兩百多 px）。 */
function placeLamp() {
  const W = $(".stage").clientWidth, pw = (S.paper?.page_sizes[0]?.[0] || 595) * 1.2, marg = margView.matches && S.trMode !== "side";
  const left = marg ? 208 + Math.max(0, W - 580 - pw) / 2 : Math.max(0, W - pw) / 2;  // 120% 時紙的左緣（.prow 的左右留白是 208 和 372）
  nightEl.style.setProperty("--px", `${left}px`);
  nightEl.style.setProperty("--cx", `${left + pw * 0.24}px`);
  nightEl.classList.toggle("tight", left < 240);  // 左邊放不下燈：只留光
  lampRoom();
}
/** 紙放大到燈底下時燈淡出，讓出來再淡入；進出差 24px，停在邊界上才不會一直閃。 */
function lampRoom() {
  const pg = S.pages[S.current]?.el; if (!pg) return;
  const lampRight = parseFloat(nightEl.style.getPropertyValue("--px")) - 80, gap = pg.getBoundingClientRect().left - $(".stage").getBoundingClientRect().left - lampRight;
  nightEl.classList.toggle("covered", nightEl.classList.contains("covered") ? gap < 24 : gap < 0);
}

function drawRidge() {
  const W = ridge.clientWidth;
  placeLamp();
  const top0 = viewerEl.getBoundingClientRect().top - viewerEl.scrollTop;  // 不用 offsetTop：這個模式的 .prow 有定位，基準不是 #viewer
  const at = (page, y = 0) => { const r = S.pages[page]?.el.getBoundingClientRect(); return r ? W * ridgeX(Math.min(1, (r.top - top0 + y * r.height) / scrollMax())) : 0; };
  // 章節：取最上面、至少有三個標題的那一層；同一頁擠在一起的只留第一個。放得下才寫名字，放不下的指到才出現
  const lv = [1, 2, 3].find((l) => outline.filter((o) => o.level === l).length > 2);
  const secs = outline.filter((o) => o.level === lv).map((o) => ({ ...o, x: at(o.page) })).filter((o, i, a) => !i || o.x - a[i - 1].x > 14);
  $(".rgmarks", ridge).innerHTML = secs.map((o, i) => {
    const room = (secs[i + 1]?.x ?? W - 72) - o.x - 16;
    return `<button class="rgsec${room < 64 ? " tight" : ""}" tabindex="-1" data-page="${o.page}" style="left:${o.x}px;top:${groundY(o.x)}px;--room:${Math.max(room, 64)}px;--dy:${ridge.clientHeight - groundY(o.x) - 20}px" title="${T`${escapeHTML(o.title)}，第 ${o.page + 1} 頁`}"><svg aria-hidden="true"><use href="#i-cairn"/></svg><span>${escapeHTML(o.title)}</span></button>`;
  }).join("") + S.annotations.filter((a) => !AUTO[a.kind] && a.rects[0]).map((a) => {
    const x = at(a.page, a.rects[0][1]);
    return `<button class="rgnote" tabindex="-1" data-page="${a.page}" style="left:${x}px;top:${groundY(x)}px" title="${escapeHTML(T`第 ${a.page + 1} 頁：${(a.comment || a.text).slice(0, 60)}`)}"></button>`;
  }).join("");
  syncRidge();
}
function syncRidge() {
  lampRoom();
  const p = Math.min(1, viewerEl.scrollTop / scrollMax()), x = ridgeX(p), end = p > 0.985;
  ridgeMan.to(x * ridge.clientWidth, end);
  ridge.classList.toggle("top", end);
  ridge.style.setProperty("--p", `${end ? 110 : x * 100}%`);
  $(".rgpage", ridge).textContent = `${S.current + 1} / ${S.pages.length}`;
  const secs = $$(".rgsec", ridge), cur = secs.filter((b) => +b.dataset.page <= S.current).pop();
  secs.forEach((b) => { b.classList.toggle("past", +b.dataset.page <= S.current); b.classList.toggle("cur", b === cur); });
}
ridge.addEventListener("pointerdown", (e) => {
  if (!S.pages.length || e.button !== 0) return;
  e.preventDefault();
  const m = e.target.closest("[data-page]");
  if (m) return goToPage(+m.dataset.page);
  ridge.focus({ preventScroll: true, focusVisible: false });
  const go = (ev) => { const r = ridge.getBoundingClientRect(); viewerEl.scrollTop = (((ev.clientX - r.left) / r.width - RX0) / RXW) * scrollMax(); };
  go(e);
  ridge.setPointerCapture(e.pointerId);
  ridge.addEventListener("pointermove", go);
  ridge.addEventListener("lostpointercapture", () => ridge.removeEventListener("pointermove", go), { once: true });
});

/** 頁邊：這頁的螢光筆、註解、AI 解釋（自動標註已經有左邊的標籤）。並排翻譯時右邊是譯文頁，不畫。 */
function drawMarg(i) {
  const pg = S.pages[i], row = pg.el.parentElement;
  $(".marg", row)?.remove();
  if (!isNight() || S.trMode === "side" || !margView.matches) return;
  const list = S.annotations.filter((a) => a.page === i && !AUTO[a.kind] && a.rects[0] && visibleOnPage(a)).sort((a, b) => a.rects[0][1] - b.rects[0][1]);
  if (!list.length) return;
  const ul = document.createElement("ul");
  ul.className = "notes marg";
  for (const a of list) {
    const li = noteCard(a), hot = (on) => $$(`.hl[data-id="${a.id}"]`, pg.el).forEach((d) => d.classList.toggle("hot", on));
    li.dataset.y = (a.rects[0][1] + a.rects[0][3]) / 2;
    if (a.kind === "explain") $("details", li).open = true;
    li.onmouseenter = () => hot(true);
    li.onmouseleave = () => hot(false);
    li.oninput = () => layoutMarg(ul);
    ul.append(li);
  }
  row.append(ul);
  layoutMarg(ul);
}
/** 每張對齊原文那一行，擠到就往下讓；超出頁底再整批往上推。 */
function layoutMarg(ul) {
  const H = ul.parentElement.firstElementChild.offsetHeight, items = [...ul.children], GAP = 16;
  let y = 0;
  const top = items.map((li) => { const t = Math.max(y, li.dataset.y * H - 14); y = t + li.offsetHeight + GAP; return t; });
  let floor = H + GAP;
  for (let k = items.length - 1; k >= 0; k--) { top[k] = Math.max(0, Math.min(top[k], floor - GAP - items[k].offsetHeight)); floor = top[k]; }
  items.forEach((li, k) => { li.style.top = `${top[k]}px`; li.style.setProperty("--lead", `${li.dataset.y * H - top[k]}px`); });
}

/* ---------------- 大綱（可收合） ---------------- */
let outline = [];
const BACK = /^[\d.\s]*(ethic|declarations?\b|credit |data (and code )?availab|code (and data )?availab|acknowledg|funding|conflicts? of|competing |author(s|'s|s')? contrib|supplement|致[謝谢]|誌謝|[聲声]明|利益|作者[貢贡]|[資资]料可|[數数]据可|[經经][費费]|基金)/i;
/** 整理大綱：拿掉重複的論文標題那一層；連續兩條以上的聲明、致謝收成一條，把位置留給正文 */
function tidyOutline(items) {
  if (!items.length) return items;
  const norm = (s) => s.toLowerCase().replace(/[^\p{L}\p{N}]/gu, ""), t = norm(items[0].title), top = items[0].level;
  if (items.length > 1 && t.length > 12 && norm(S.paper.title).startsWith(t.slice(0, 40)) && items.slice(1).every((i) => i.level > top))
    items = items.slice(1).map((i) => ({ ...i, level: i.level - 1 }));
  const out = [];
  for (let i = 0; i < items.length;) {
    let j = i;
    while (j < items.length && BACK.test(items[j].title.trim()) && items[j].level === items[i].level) j++;
    if (j - i < 2) { out.push(items[i++]); continue; }
    out.push({ level: items[i].level, page: items[i].page, title: T("聲明與致謝"), back: true }, ...items.slice(i, j).map((x) => ({ ...x, level: x.level + 1 })));
    i = j;
  }
  return out;
}
function renderOutline(items) {
  items = tidyOutline(items);
  // 項目多時預設全部收起，只看得到第一層
  outline = items.map((it, i) => ({ ...it, open: items.length <= 25 && !it.back, parent: (items[i + 1]?.level ?? 0) > it.level }));
  drawOutline();
}
function drawOutline() {
  const ul = $("#outline");
  ul.innerHTML = outline.length ? "" : `<li class="muted small">${T("這份 PDF 沒有目錄，可按「AI 生成」")}</li>`;
  const closedAt = [];  // 目前被收起的祖先層級
  for (const it of outline) {
    while (closedAt.length && closedAt[closedAt.length - 1] >= it.level) closedAt.pop();
    const hidden = closedAt.length > 0;
    if (it.parent && !it.open) closedAt.push(it.level);
    if (hidden) continue;
    const li = document.createElement("li");
    li.dataset.level = Math.min(3, it.level);
    li.dataset.page = it.page;
    li.innerHTML = `<span class="caret">${it.parent ? (it.open ? "▾" : "▸") : ""}</span><span>${escapeHTML(it.title)}</span>`;
    li.onclick = (e) => {
      if (e.target.classList.contains("caret") && it.parent) { it.open = !it.open; drawOutline(); }
      else { setLibDrawer(false); goToPage(it.page); }
    };
    ul.appendChild(li);
  }
  // 收起來時左緣的刻度：一條是一個大章節，讀到的那條亮著
  const top = Math.min(...outline.map((i) => i.level));
  $("#libTicks").innerHTML = outline.filter((i) => i.level === top).slice(0, 40).map((i) => `<i data-page="${i.page}"></i>`).join("");
  markOutline();
}
/** 目前章節：看得到的大綱項目裡，最後一個起始頁不超過目前頁的那個，用燈光色標示。 */
function markOutline() {
  const items = $$("#outline li[data-page]");
  const cur = items.filter((li) => +li.dataset.page <= S.current).pop();
  items.forEach((li) => (li === cur ? li.setAttribute("aria-current", "location") : li.removeAttribute("aria-current")));
  const ticks = $$("#libTicks i"), on = ticks.filter((t) => +t.dataset.page <= S.current).pop();
  ticks.forEach((t) => t.classList.toggle("cur", t === on));
}
$("#btnAiOutline").onclick = async () => {
  if (!S.paper) return;
  $("#outline").innerHTML = `<li class="muted small">${T("生成中…")}</li>`;
  try { renderOutline(await api(`/api/papers/${S.paper.id}/outline-ai`)); }
  catch (e) { $("#outline").innerHTML = `<li class="err small">${escapeHTML(e.message)}</li>`; }
};

/* ---------------- 選字 → 浮動工具列 ---------------- */
const selBar = $("#selBar");
let lastSel = null;

$("#palette").innerHTML = COLORS.map((c, i) =>
  `<button class="sw ${c}" data-color="${c}" title="${T`螢光筆 ${i + 1}`}">${i + 1}</button>`).join("") +
  `<span class="customsw"><button class="sw" data-color="custom" title="${T("自訂色")}">6</button>
   <input type="color" id="customColor" title="${T("換自訂色（選好就直接畫上）")}" aria-label="${T("自訂螢光筆顏色")}"></span>`;
const customSw = $('#palette [data-color="custom"]');
function setCustomColor(c) {
  customColor = c;
  customSw.style.background = c;
  $("#customColor").value = c;
}
setCustomColor(customColor);
// 選好顏色就記住，並直接用新顏色畫上目前選取的文字
$("#customColor").addEventListener("change", (e) => {
  setCustomColor(e.target.value);
  store.set("lantern.customColor", customColor);
  S.hlColor = customColor;
  selAction("highlight");
});

/** 讀目前的選取：文字、頁碼、頁內 0~1 座標（存標註用）、螢幕上的範圍（擺浮動元件用）。 */
/** block：選在譯文（.trb，並排頁或疊加層）裡時是第幾個翻譯區塊，否則 null。 */
function readSelection() {
  const sel = getSelection();
  const text = sel.toString().trim();
  const pageEl = sel.anchorNode?.parentElement?.closest(".page, .twin");
  if (!text || text.length < 2 || !pageEl || !sel.rangeCount) return null;
  const range = sel.getRangeAt(0), trb = sel.anchorNode.parentElement.closest(".trb");
  return { text: text.replace(/\s+/g, " "), page: +pageEl.dataset.page, rects: mergeRects(selRects(range, pageEl)),
           box: range.getBoundingClientRect(), block: trb ? +trb.dataset.i : null };
}

/** range 落在 el（原文頁或譯文頁）上的矩形，換成 el 內 0~1 座標。 */
function selRects(range, el) {
  const pr = el.getBoundingClientRect();
  return [...range.getClientRects()]
    .filter((r) => r.width > 1 && r.height > 1 && r.top >= pr.top - 2 && r.bottom <= pr.bottom + 2
                   && r.left >= pr.left - 2 && r.right <= pr.right + 2)
    .map((r) => [(r.left - pr.left) / pr.width, (r.top - pr.top) / pr.height,
                 (r.right - pr.left) / pr.width, (r.bottom - pr.top) / pr.height]);
}

/* 選取中：原文頁改畫自己的連續選取色帶（原生 ::selection 被 span 縫隙切碎，CSS 已設透明）；
 * 並排模式再點亮對應的區塊：選英文 → 譯文區塊亮框、原文區塊淡框；選中文也一樣兩邊都亮。 */
let litEls = [];
document.addEventListener("selectionchange", () => {
  litEls.forEach((el) => (el.classList.contains("trb") ? el.classList.remove("lit") : el.remove()));
  litEls = [];
  clearLitAlign();
  const sel = getSelection();
  const host = !sel.isCollapsed && sel.rangeCount && sel.anchorNode?.parentElement?.closest(".page, .twin");
  const i = host ? +host.dataset.page : -1, pg = S.pages[i];
  if (!pg) return;
  const range = sel.getRangeAt(0), rects = mergeRects(selRects(range, host));
  const box = (r, cls) => {
    const d = document.createElement("div");
    d.className = cls;
    Object.assign(d.style, { left: `${r[0] * 100}%`, top: `${r[1] * 100}%`,
                             width: `${(r[2] - r[0]) * 100}%`, height: `${(r[3] - r[1]) * 100}%` });
    $(".selLayer", pg.el).appendChild(d);
    litEls.push(d);
  };
  if (host === pg.el && !sel.anchorNode.parentElement.closest(".trb")) rects.forEach((r) => box(r, "sel"));
  const blocks = S.trMode === "side" && S.tr[i];
  if (!blocks) return;
  const lit = host === pg.twin
    ? $$(".trb", pg.twin).filter((d) => range.intersectsNode(d)).map((d) => +d.dataset.i)
    : blocks.flatMap((b, k) => (b.tr && rects.some((r) => overlap(r, b.bbox) > 0) ? [k] : []));
  for (const k of lit) {
    const d = $(`.trb[data-i="${k}"]`, pg.twin);
    if (d) { d.classList.add("lit"); litEls.push(d); }
    box(blocks[k].bbox, "srcbox");
  }
});

/* 並排模式的逐句對應：選完字（放開滑鼠）後，對方那邊只亮「對應的那句」，取代整段的淡框。
 * 先查這頁的逐句對應表（S.amap，LaBSE 算的，即時）；表裡對不到才問 /align（LLM，有伺服器快取）。
 * 英→中：譯文裡那段用燈光色 mark 標出（借 markTranslation 畫）；中→英：原文頁畫出那句的位置。 */
let litAlign = null, litJob = 0;
function clearLitAlign() {
  litJob++;
  if (!litAlign) return;
  const p = litAlign.page;
  litAlign = null;
  markTranslation(p);
}
async function correspond(sel) {
  const blocks = S.trMode === "side" && S.tr[sel.page];
  if (!blocks?.done) return;
  const fromZh = sel.block != null;
  const area = (b) => sel.rects.reduce((s, r) => s + overlap(r, b.bbox), 0);
  const k = fromZh ? sel.block : blocks.reduce((best, b, j) => (b.tr && area(b) > (best < 0 ? 0 : area(blocks[best])) ? j : best), -1);
  if (k < 0 || !blocks[k]?.tr) return;
  const job = ++litJob, pid = S.paper.id, pg = S.pages[sel.page], pairs = mapPairs(sel.page, k, sel.text, fromZh);
  const r = pairs ? { match: blocks[k].tr.slice(...spanOf(pairs, "zh")), rects: pairs.flatMap((p) => p.rects) }
    : await api(`/api/papers/${pid}/align`, { method: "POST",
      body: { page: sel.page, block: k, quote: sel.text.slice(0, 2000), direction: fromZh ? "zh2en" : "en2zh" } }).catch(() => null);
  if (job !== litJob || S.paper?.id !== pid || !r?.match) return;  // 選取已經換了，或對不到（保留整段淡框）
  litEls.filter((el) => el.classList.contains("srcbox") || el.classList.contains("trb"))
    .forEach((el) => (el.classList.contains("trb") ? el.classList.remove("lit") : el.remove()));
  if (fromZh) {
    for (const rc of r.rects || []) {
      const d = document.createElement("div");
      d.className = "srclit";
      Object.assign(d.style, { left: `${rc[0] * 100}%`, top: `${rc[1] * 100}%`,
                               width: `${(rc[2] - rc[0]) * 100}%`, height: `${(rc[3] - rc[1]) * 100}%` });
      $(".selLayer", pg.el).appendChild(d);
      litEls.push(d);
    }
  } else {
    litAlign = { page: sel.page, block: k, zh: r.match };
    markTranslation(sel.page);
  }
}

/** 逐句對應表（後端用 LaBSE 算好、快取）。拿不到就不放，選字時退回問 LLM。 */
async function loadAlignMap(page) {
  const pid = S.paper.id;
  const r = await api(`/api/papers/${pid}/align-map?page=${page}`).catch(() => null);
  if (S.paper?.id === pid && r?.blocks && Object.keys(r.blocks).length) S.amap[page] = r.blocks;
}

/** 選取的字落在區塊原文（fromZh 時是譯文）的哪裡 → 重疊到的句對；對不到回 null。
 *  textLayer 的空白、行尾斷字跟 b.text 不一樣，兩邊都去掉空白和連字號再找；
 *  整段找不到（選取跨到別的區塊）就用頭尾各 20 字定位。 */
function mapPairs(page, k, text, fromZh) {
  const pairs = S.amap?.[page]?.[k], b = S.tr[page]?.[k];
  if (!pairs?.length || !b?.tr) return null;
  const src = fromZh ? b.tr : b.text, skip = /[\s\-‐]/, at = [];
  let flat = "";
  for (let i = 0; i < src.length; i++) if (!skip.test(src[i])) { flat += src[i]; at.push(i); }
  const q = text.replace(/[\s\-‐]/g, "");
  if (!q) return null;
  // shortcut: 很短的選取（如 "the"）在區塊裡重複出現時取第一個；要更準得用選取在 textLayer 裡的位置
  let s = flat.indexOf(q), e = s + q.length;
  if (s < 0) {
    const head = flat.indexOf(q.slice(0, 20)), tail = flat.indexOf(q.slice(-20));
    if (head < 0 && tail < 0) return null;
    s = Math.max(0, head);
    e = tail < 0 ? flat.length : tail + Math.min(20, q.length);
    if (e <= s) return null;
  }
  const from = at[s], to = at[e - 1] + 1, side = fromZh ? "zh" : "en";
  const hit = pairs.filter((p) => p[side][0] < to && p[side][1] > from);
  return hit.length ? hit : null;
}
/** 幾個句對在某一邊涵蓋的範圍（句對是照順序的，連續選幾句就是連續的一段）。 */
const spanOf = (pairs, side) => [Math.min(...pairs.map((p) => p[side][0])), Math.max(...pairs.map((p) => p[side][1]))];

document.addEventListener("mouseup", (e) => {
  $$(".textLayer.selecting").forEach((t) => t.classList.remove("selecting"));
  if (e.button !== 0 || selBar.contains(e.target) || S.cropping || crop) return;
  if (!e.target.closest?.("#pages")) return;
  setTimeout(() => {
    lastSel = readSelection();
    if (!lastSel) { selBar.hidden = true; return; }
    const b = lastSel.box;
    $("#askInput").hidden = true;
    selBar.hidden = false;
    const w = selBar.offsetWidth;
    selBar.style.left = `${Math.min(innerWidth - w - 8, Math.max(8, b.left + b.width / 2 - w / 2))}px`;
    selBar.style.top = `${b.top > 110 ? b.top - 52 : b.bottom + 10}px`;
    correspond(lastSel);
  }, 0);
});
document.addEventListener("mousedown", (e) => {
  if (!selBar.contains(e.target)) selBar.hidden = true;
  if (!$("#ctxMenu").contains(e.target)) $("#ctxMenu").hidden = true;
  if (!$("#citeCard").contains(e.target)) $("#citeCard").hidden = true;
  if (!$("#figCard").contains(e.target)) $("#figCard").hidden = true;
  if (mainEl.classList.contains("showlib") && !e.target.closest("#lib, #toggleLib")) setLibDrawer(false);
});

selBar.addEventListener("click", (e) => {
  const sw = e.target.closest("[data-color]");
  if (sw) { S.hlColor = sw.dataset.color === "custom" ? customColor : sw.dataset.color; return selAction("highlight"); }
  const b = e.target.closest("[data-act]");
  if (b?.dataset.act === "ask") {  // 「問 AI」：在工具列上展開輸入框
    const ask = $("#askInput");
    ask.hidden = false;
    selBar.style.left = `${Math.max(8, Math.min(innerWidth - selBar.offsetWidth - 8, parseFloat(selBar.style.left)))}px`;
    return ask.focus();
  }
  if (b) selAction(b.dataset.act);
});
onAskKey($("#askInput"), (q) => selAction("ask", q));

async function selAction(act, question = "") {
  const sel = lastSel;
  if (!sel || !S.paper) return;
  if (RO() && ["highlight", "comment", "quote"].includes(act)) return;  // 快捷鍵 H／C／Q
  selBar.hidden = true;
  $("#ctxMenu").hidden = true;
  const { text, page, rects, box } = sel;
  const quote = `<blockquote>${escapeHTML(text.length > 220 ? text.slice(0, 220) + "…" : text)}</blockquote>`;
  const base = `/api/papers/${S.paper.id}`;
  if (act === "copy") return navigator.clipboard.writeText(text);
  if (act === "highlight") {
    getSelection().removeAllRanges();
    if (sel.block != null) return highlightTranslation(sel);
    return alignHighlight(await addAnnotation({ page, rects, color: S.hlColor, text }));
  }
  if (act === "comment") return commentEditor(sel);
  if (act === "quote") { getSelection().removeAllRanges(); return quoteToNote(text, page); }
  if (act === "translate") {
    return aiCard({ title: T("翻譯"), anchor: box, quote, url: `${base}/translate`, body: { text, page } });
  }
  // explain / ask：結果記到活動面板的「解釋」
  aiCard({
    title: question ? T`問：${question}` : T("解釋"), anchor: box, quote, question,
    url: `${base}/explain`, body: { text, page, question },
    followup: textFollowup(text, page),
    save: (thread) => addAnnotation({ page, rects, text, kind: "explain", color: "explain", comment: thread }),
  });
}

// 快捷鍵：選字後按 E 解釋、H 螢光筆、T 翻譯、C 註解、Q 引用到筆記；Esc 關閉浮動元件
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    setCropping(false); clearCrop(); closeAiCard(); setLibDrawer(false);
    selBar.hidden = true; $("#ctxMenu").hidden = true; $("#citeCard").hidden = true; hideFigure();
    // 筆記：先關引用選單；再按一次（且焦點在筆記裡、編輯器沒先用掉這個 Esc）才收回展開書寫
    if (!$("#nbCitePick").hidden) $("#nbCitePick").hidden = true;
    else if (!e.defaultPrevented && mainEl.classList.contains("nbwide")
             && (document.activeElement === document.body || document.activeElement?.closest("#tab-notebook"))) $("#nbWide").click();
    return;
  }
  if (selBar.hidden || e.ctrlKey || e.metaKey || e.altKey || /INPUT|TEXTAREA/.test(document.activeElement?.tagName)
      || document.activeElement?.isContentEditable) return;  // 筆記編輯器（CodeMirror）是 contenteditable
  const act = { e: "explain", h: "highlight", t: "translate", c: "comment", q: "quote" }[e.key.toLowerCase()];
  if (act) { e.preventDefault(); selAction(act); }
});

/* ---------------- 右鍵選單 ---------------- */
$("#pages").addEventListener("contextmenu", (e) => {
  const sel = readSelection();
  if (!sel) return;  // 沒選字就用瀏覽器原本的選單
  e.preventDefault();
  lastSel = sel;
  selBar.hidden = true;
  const m = $("#ctxMenu");
  m.hidden = false;
  m.style.left = `${Math.min(innerWidth - 180, e.clientX)}px`;
  m.style.top = `${Math.min(innerHeight - 230, e.clientY)}px`;
});
$("#ctxMenu").addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  if (b) selAction(b.dataset.act);
});

/* ---------------- 浮動 AI 卡片 ---------------- */
const card = $("#aiCard");
let cardJob = 0;  // 開新卡片時，舊的串流結果就不要再寫進來

function placeFloating(el, anchor, width) {
  if (el.dataset.sized) width = el.offsetWidth || width;  // 使用者拉過大小就沿用，只換位置
  else el.style.width = `${width}px`;
  el.style.left = `${Math.min(innerWidth - width - 12, Math.max(12, anchor.left))}px`;
  const below = innerHeight - anchor.bottom - 16;
  if (el.dataset.sized) {
    const h = el.offsetHeight;
    el.style.maxHeight = "none"; el.style.bottom = "";
    el.style.top = `${Math.max(8, below >= h ? anchor.bottom + 10 : Math.min(innerHeight - h - 8, anchor.top - h - 10))}px`;
  } else if (below >= 280) {
    el.style.top = `${anchor.bottom + 10}px`; el.style.bottom = "";
    el.style.maxHeight = `${below - 10}px`;
  } else if (anchor.top - 70 >= 280) {
    el.style.top = ""; el.style.bottom = `${innerHeight - anchor.top + 10}px`;
    el.style.maxHeight = `${anchor.top - 70}px`;
  } else {
    // 上下都放不下（例如框了一張很高的圖）：改放在旁邊，頂端對齊但不超出畫面
    const right = anchor.right + 12, left = anchor.left - width - 12;
    el.style.left = `${right + width <= innerWidth - 12 ? right : left >= 12 ? left : Math.max(12, innerWidth - width - 12)}px`;
    const top = Math.min(Math.max(64, anchor.top), innerHeight - 320);
    el.style.top = `${Math.max(8, top)}px`; el.style.bottom = "";
    el.style.maxHeight = `${innerHeight - Math.max(8, top) - 16}px`;
  }
}

function closeAiCard() { card.hidden = true; cardJob++; stopCard(); }
const stopCard = () => $$(".ans", card).forEach((a) => a.stop?.());  // 沒人看了就別再寫，把模型讓給別人

/** 回答下面的一行：在等什麼、停止。字出來以後只剩停止；一下就好的不顯示。 */
function runBar(target, size, label, onStop, follow) {
  const b = document.createElement("div");
  b.className = "runbar";
  b.innerHTML = `<span class="sis-line">${size ? sisyphus("push", size) : ""}<span class="muted small" role="status">${label}</span></span><button type="button" class="small">${T("停止")}</button>`;
  $("button", b).onclick = onStop;
  const line = $(".sis-line", b), say = (t) => { $("[role=status]", b).textContent = t; };
  const show = setTimeout(() => { target.after(b); follow?.(); }, 400);
  let slow;
  const think = () => { slow = setTimeout(() => say(T("模型還在想…")), 10000); };
  think();
  return {
    wait(w) { clearTimeout(slow); if (w === "queue") say(T("排隊中，輪到你就開始")); else { say(label); think(); } },
    writing() { clearTimeout(slow); line.remove(); },
    end() { clearTimeout(slow); clearTimeout(show); b.remove(); },
  };
}

/**
 * 串流一段回答到 target，回傳完整文字；停掉或失敗回 null，寫好的字留著。
 * wait：第一段文字出來前放多大的推石（0 = 不放）；draw：怎麼畫；again：按「再試一次」時做什麼；follow：下面多出東西時怎麼捲。target.stop() 可以從外面停。
 */
async function streamInto(target, url, body, { method = "POST", wait = 0, onMeta, draw = renderMD, label = T("回答中…"), again, follow } = {}) {
  const ctl = new AbortController(), bar = runBar(target, wait, label, () => ctl.abort(), follow);
  let got = "";
  target.stop = () => ctl.abort();
  target.classList.add("cursor");
  target.setAttribute("aria-busy", "true");  // 串完才念出整段，不要一個字一個字報
  try {
    const full = await stream(url, { body, method, signal: ctl.signal, onWait: bar.wait }, (t) => { got = t; bar.writing(); draw(target, t); }, onMeta);
    draw(target, full);
    return full;
  } catch (e) {
    const p = document.createElement("p"), stopped = e.name === "AbortError";
    p.className = "cut small";
    p.setAttribute("role", "status");
    p.innerHTML = `<span class="${stopped ? "muted" : "err"}">${stopped ? T("已停止") : escapeHTML(e.message)}</span>${again ? `<button type="button" class="small">${T("再試一次")}</button>` : ""}`;
    if (again) $("button", p).onclick = again;
    got ? draw(target, got) : target.replaceChildren();
    target.append(p);
    follow?.();
    return null;
  } finally {
    bar.end();
    target.classList.remove("cursor");
    target.removeAttribute("aria-busy");
  }
}

/**
 * 開一張浮動卡片，串流 url 的回答。
 * save(answer)：第一段回答完成後呼叫（存解釋紀錄）；followup(q) 回傳 {url, body}：卡片底部可以追問。
 */
// 解釋紀錄的格式：第一段 + 每次追問以 --- 分隔。** 後面要空一格，否則緊接全形冒號時粗體不會生效
const qa = (q, a) => (q ? T`**問：** ${q}\n\n${a}` : a);

/**
 * prior + annId：從「標註」分頁接續舊對話（不重新產生，直接顯示先前的問答）。
 * card.thread 是整串對話的 Markdown，追問時當作 history 送給後端，也會存回解釋紀錄。
 */
async function aiCard({ title, anchor, quote = "", url, body, method = "POST", question = "", save = null,
                        followup = null, html = null, prior = null, annId = null }) {
  const job = ++cardJob, args = arguments[0];
  stopCard();
  card.hidden = false;
  $(".atitle", card).textContent = title;
  const bodyEl = $(".abody", card);
  bodyEl.innerHTML = quote;
  $(".afollow", card).hidden = !followup;
  card.followup = followup;
  card.thread = prior || "";
  card.annId = annId;
  placeFloating(card, anchor, 460);
  if (html) { bodyEl.insertAdjacentHTML("beforeend", html); return; }
  const out = document.createElement("div");
  out.className = "ans";
  bodyEl.appendChild(out);
  if (prior) { renderMD(out, prior); $("textarea", $(".afollow", card)).focus(); return; }
  const full = await streamInto(out, url, body, { method, again: () => aiCard(args) });
  if (job !== cardJob) return;
  // 回答第一行若是「## 標題」，拿來當卡片標題（Moonlight 的 "Understanding …"）
  const h = full && full.match(/^\s*##\s*(.+)/);
  if (h) { $(".atitle", card).textContent = h[1].trim(); $("h2", out)?.remove(); }
  if (!full) return;
  card.thread = qa(question, full);
  if (save && !RO()) {
    const a = await save(card.thread);
    if (job === cardJob) card.annId = a.id;
  }
}

onAskKey($(".afollow textarea", card), () => $(".afollow", card).requestSubmit(), false);
$(".afollow", card).addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("textarea", e.target), q = input.value.trim();
  if (!q || !card.followup) return;
  input.value = "";
  const job = cardJob;
  const { url, body } = card.followup(q, card.thread);
  const bodyEl = $(".abody", card);
  bodyEl.insertAdjacentHTML("beforeend", `<div class="fq">${escapeHTML(q)}</div>`);
  const asked = bodyEl.lastElementChild;
  const out = document.createElement("div");
  out.className = "ans";
  bodyEl.appendChild(out);
  out.scrollIntoView({ block: "end" });
  const full = await streamInto(out, url, body, { again: () => { asked.remove(); out.remove(); input.value = q; e.target.requestSubmit(); } });
  if (!full || job !== cardJob) return;
  // 追問也存回解釋紀錄，之後關掉卡片還能從「標註」分頁接續
  card.thread = `${card.thread}\n\n---\n\n${qa(q, full)}`;
  const a = S.annotations.find((x) => x.id === card.annId);
  if (a) {
    a.comment = card.thread;
    api(`/api/annotations/${a.id}`, { method: "PATCH", body: { comment: a.comment } });
    renderNotes();
    drawMarg(a.page);
  }
});
card.addEventListener("click", (e) => {
  const k = e.target.closest("[data-k]")?.dataset.k;
  if (k === "close") closeAiCard();
  if (k === "copy") navigator.clipboard.writeText($$(".ans", card).map((a) => a.innerText).join("\n\n"));
});
makeDraggable(card, $(".ahead", card));
// 右下角拉大小（CSS resize）：拉過之後記住尺寸，自動算的 max-height 也要拿掉，否則拉不高
let cardSize = null;
card.addEventListener("mousedown", (e) => {
  const r = card.getBoundingClientRect();  // 只認右下角的拉把，避免串流中內容長高被誤判成手動調整
  if (e.clientX > r.right - 20 && e.clientY > r.bottom - 20) cardSize = [card.offsetWidth, card.offsetHeight];
});
addEventListener("mouseup", () => {
  if (cardSize && (cardSize[0] !== card.offsetWidth || cardSize[1] !== card.offsetHeight)) {
    card.dataset.sized = "1";
    card.style.maxHeight = "none";
  }
  cardSize = null;
});

/** 拖曳標題列移動浮動視窗。 */
function makeDraggable(el, handle) {
  handle.addEventListener("mousedown", (e) => {
    if (e.target.closest("button")) return;
    const r = el.getBoundingClientRect(), dx = e.clientX - r.left, dy = e.clientY - r.top;
    const move = (ev) => {
      el.style.left = `${Math.max(0, Math.min(innerWidth - 80, ev.clientX - dx))}px`;
      el.style.top = `${Math.max(0, Math.min(innerHeight - 40, ev.clientY - dy))}px`;
      el.style.bottom = "auto"; el.style.right = "auto";
    };
    const up = () => { removeEventListener("mousemove", move); removeEventListener("mouseup", up); };
    addEventListener("mousemove", move);
    addEventListener("mouseup", up);
    e.preventDefault();
  });
}

/* ---------------- 註解 ---------------- */
function commentEditor(sel) {
  const quote = `<blockquote>${escapeHTML(sel.text.slice(0, 220))}</blockquote>`;
  aiCard({ title: T("新增註解"), anchor: sel.box, quote,
           html: `<textarea class="cedit" rows="4" placeholder="${T("寫下你的想法或疑問…")}"></textarea>
                  <div class="row end"><button class="link small" data-c="cancel">${T("取消")}</button><button data-c="save">${T("儲存")}</button></div>` });
  const ta = $(".cedit", card);
  ta.focus();
  $('[data-c="cancel"]', card).onclick = closeAiCard;
  $('[data-c="save"]', card).onclick = async () => {
    if (!ta.value.trim()) return;
    await addAnnotation({ page: sel.page, rects: sel.rects, text: sel.text, kind: "comment", color: "comment",
                          comment: ta.value.trim() });
    closeAiCard();
    getSelection().removeAllRanges();
    if (!isNight()) openPanel("notes");  // 燈下模式：註解已經出現在旁邊的頁邊
  };
}

async function addAnnotation(body) {
  const a = await api(`/api/papers/${S.paper.id}/annotations`, { method: "POST", body });
  S.annotations.push(a);
  drawHighlights(a.page);
  renderActivity();
  return a;
}

async function deleteAnnotation(a) {
  await api(`/api/annotations/${a.id}`, { method: "DELETE" });
  S.annotations = S.annotations.filter((x) => x.id !== a.id);
  drawHighlights(a.page);
  renderActivity();
}

/** 英文螢光筆 → 問模型譯文裡對應哪一段，存在標註上（之後不再問）。對應到重疊面積最大的翻譯區塊。
 *  譯文還沒翻完時先跳過；那頁翻完時 pumpTranslation 會再掃一次沒有 align 的螢光筆補上。 */
async function alignHighlight(a) {
  const blocks = S.tr[a.page];
  if (!blocks?.done) return;
  const area = (b) => a.rects.reduce((s, r) => s + overlap(r, b.bbox), 0);
  const k = blocks.reduce((best, b, j) => (b.tr && area(b) > (best < 0 ? 0 : area(blocks[best])) ? j : best), -1);
  if (k < 0) return;
  const pairs = mapPairs(a.page, k, a.text, false);  // 對應表對得到就不問 LLM
  const r = pairs ? { match: blocks[k].tr.slice(...spanOf(pairs, "zh")) }
    : await api(`/api/papers/${S.paper.id}/align`, { method: "POST",
      body: { page: a.page, block: k, quote: a.text.slice(0, 2000) } }).catch(() => ({ match: "" }));
  a.align = { block: k, zh: r.match };
  if (!RO()) await api(`/api/annotations/${a.id}`, { method: "PATCH", body: { align: a.align } }).catch(() => {});
  drawHighlights(a.page);
}

/** 在譯文上畫螢光筆：對回英文原句、標在原文頁上（譯文那段也標）；對不到就標整個原文區塊。 */
async function highlightTranslation(sel) {
  const { page, block, text } = sel, b = S.tr[page]?.[block];
  if (!b) return;
  const pairs = mapPairs(page, block, text, true);
  const r = pairs ? { match: b.text.slice(...spanOf(pairs, "en")), rects: pairs.flatMap((p) => p.rects) }
    : await api(`/api/papers/${S.paper.id}/align`, { method: "POST",
      body: { page, block, quote: text.slice(0, 2000), direction: "zh2en" } }).catch(() => ({ match: "", rects: [b.bbox] }));
  return addAnnotation({ page, rects: r.rects, color: S.hlColor, text: r.match || text, align: { block, zh: text } });
}

/* ---------------- 圖表預覽：滑過 "Figure 3" / "Table 2" ---------------- */
const figCard = $("#figCard");
const FIG_RE = /\b(Figure|Fig\.?|Table|Tab\.)\s*(\d+)/gi;
let figKey = null, figShowT = null, figHideT = null, figMoveT = 0;

function figureUnder(x, y) {
  const pos = caretAt(x, y);
  const node = pos?.startContainer;
  if (!node || node.nodeType !== 3 || !node.parentElement.closest(".textLayer")) return null;
  // "Figure" 和 "3" 有時被 PDF.js 拆成相鄰兩個 span，接起來再比對
  const next = node.parentElement.nextElementSibling?.textContent || "";
  const txt = node.textContent + " " + next, off = pos.startOffset;
  for (const m of txt.matchAll(FIG_RE)) {
    if (m.index <= off && off <= m.index + m[0].length && m.index < node.textContent.length) {
      const kind = m[1].toLowerCase().startsWith("tab") ? "table" : "figure";
      return S.figures.find((f) => f.kind === kind && f.num === m[2]) || null;
    }
  }
  return null;
}

$("#pages").addEventListener("mousemove", (e) => {
  if (!S.figures.length || S.cropping || e.buttons) return;
  const now = Date.now();
  if (now - figMoveT < 80) return;  // 節流：caretRangeFromPoint 不便宜
  figMoveT = now;
  const fig = figureUnder(e.clientX, e.clientY);
  const key = fig && `${fig.kind}${fig.num}`;
  if (key && key === figKey) { clearTimeout(figHideT); return; }
  clearTimeout(figShowT);
  if (fig) {
    figShowT = setTimeout(() => showFigure(fig, e.clientX, e.clientY), 250);
  } else if (!figCard.hidden) {
    figHideT = setTimeout(hideFigure, 350);
  }
});
figCard.addEventListener("mouseenter", () => clearTimeout(figHideT));
figCard.addEventListener("mouseleave", () => { figHideT = setTimeout(hideFigure, 350); });
function hideFigure() { figCard.hidden = true; figKey = null; }

function showFigure(fig, x, y) {
  clearTimeout(figHideT);
  figKey = `${fig.kind}${fig.num}`;
  const src = `/api/papers/${S.paper.id}/figures/${fig.kind}/${fig.num}.png`;
  const label = fig.kind === "table" ? T("表") : T("圖");
  figCard.innerHTML = `<img src="${src}" alt="">
    <div class="small cap">${escapeHTML(fig.caption)}</div>
    <div class="acts"><button class="link small" data-k="go">${T`跳到第 ${fig.page + 1} 頁 →`}</button>
    <button class="link small" data-k="ai">${icon("explain")}${T`請 AI 解釋這張${label}`}</button></div>`;
  figCard.hidden = false;
  const w = 460;
  figCard.style.left = `${Math.max(8, Math.min(innerWidth - w - 8, x - w / 2))}px`;
  // 放在游標下方；太靠底就放上方
  const below = y + 20, h = Math.min(420, innerHeight * 0.6);
  figCard.style.top = `${below + h < innerHeight ? below : Math.max(8, y - h - 14)}px`;
  $('[data-k="go"]', figCard).onclick = () => { hideFigure(); goToPage(fig.page); };
  $('[data-k="ai"]', figCard).onclick = async () => {
    const anchor = figCard.getBoundingClientRect();
    hideFigure();
    const blob = await (await fetch(src)).blob();
    const image = await new Promise((r) => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(blob); });
    explainImage(image, fig.page, "", anchor, fig.bbox, `${label} ${fig.num}`);
  };
}

/* ---------------- 智慧引用：點 [12] 或 (Peters et al., 2018a) ---------------- */
$("#pages").addEventListener("click", async (e) => {
  if (S.cropping || !S.paper || getSelection().toString()) return;
  if (!e.target.closest(".textLayer")) return;
  const pos = caretAt(e.clientX, e.clientY);
  if (!pos) return;
  const node = pos.startContainer, txt = node.textContent || "", off = pos.startOffset;
  const base = `/api/papers/${S.paper.id}`;
  const at = { left: e.clientX, top: e.clientY, bottom: e.clientY + 8 };
  // 樣式一：[12] / [3, 5–7]
  const l = txt.lastIndexOf("[", off), r = txt.indexOf("]", off);
  const inner = l !== -1 && r !== -1 && r - l <= 30 ? txt.slice(l + 1, r) : "";
  if (/^[\d,\s–-]+$/.test(inner)) {
    const nums = [];
    for (const part of inner.split(",")) {
      const [a, b] = part.split(/[–-]/).map((s) => parseInt(s));
      if (b && b - a < 10) for (let k = a; k <= b; k++) nums.push(k); else if (a) nums.push(a);
    }
    return showCite(nums.map((n) => ({ label: `[${n}]`, url: `${base}/reference/${n}` })), at);
  }
  // 樣式二：(Peters et al., 2018a) / Devlin and Chang (2019)。引用常跨行，把前後 span 接起來找
  const prev = node.parentElement?.previousElementSibling?.textContent || "";
  const next = node.parentElement?.nextElementSibling?.textContent || "";
  const joined = `${prev} ${txt} ${next}`, pos2 = prev.length + 1 + off;
  const AY = /([A-Z][\p{L}'’-]+)(?:\s+et\s+al\.?|\s+(?:and|&)\s+[A-Z][\p{L}'’-]+)?,?\s*\(?((?:19|20)\d{2}[a-z]?)\b/gu;
  for (const m of joined.matchAll(AY)) {
    if (m.index <= pos2 && pos2 <= m.index + m[0].length) {
      return showCite([{ label: m[0].replace(/^\(|\s+/g, " ").trim(),
                         url: `${base}/reference-search?author=${encodeURIComponent(m[1])}&year=${m[2]}` }], at);
    }
  }
});

/** 由 Semantic Scholar 的資料拼一份 BibTeX（沒有查到就用原文當 note）。 */
function bibtex(r) {
  const p = r.paper;
  if (!p) return `@misc{ref${r.num},\n  note = {${r.raw}}\n}`;
  const first = (p.authors?.[0]?.name || "anon").split(" ").pop().toLowerCase();
  const word = (p.title.match(/[A-Za-z]{4,}/) || ["paper"])[0].toLowerCase();
  const f = [`title = {${p.title}}`, `author = {${(p.authors || []).map((a) => a.name).join(" and ")}}`,
             p.venue && `journal = {${p.venue}}`, p.year && `year = {${p.year}}`,
             p.externalIds?.DOI && `doi = {${p.externalIds.DOI}}`, p.externalIds?.ArXiv && `eprint = {${p.externalIds.ArXiv}}`];
  return `@article{${first}${p.year || ""}${word},\n  ${f.filter(Boolean).join(",\n  ")}\n}`;
}

/** items: [{label, url}]，每個 url 回傳 {num, raw, paper, note}。 */
async function showCite(items, at) {
  const c = $("#citeCard");
  c.hidden = false;
  placeFloating(c, at, 440);
  c.innerHTML = `<span class="muted small">${T("查詢中…")}</span>`;
  const parts = await Promise.all(items.slice(0, 5).map((it) => api(it.url).catch(() => null)));
  c.innerHTML = "";
  parts.forEach((r, k) => {
    const div = document.createElement("div");
    div.className = "cite";
    if (!r || !r.raw) {
      div.innerHTML = `<p class="muted small">${T`${escapeHTML(items[k].label)} 找不到這筆參考文獻`}</p>`;
      return c.appendChild(div);
    }
    const p = r.paper, abs = p?.abstract || "";
    const ax = p?.externalIds?.ArXiv;
    const have = ax && library.some((x) => (x.filename || "").includes(ax));
    // 原文連結：DOI 優先（學校網路下通常能直接看全文），沒有 Semantic Scholar 資料時從參考文獻原文抓
    const doi = p?.externalIds?.DOI || (r.raw.match(/\b10\.\d{4,9}\/[^\s,;]+/) || [""])[0].replace(/[.)]+$/, "");
    const q = p?.title || r.raw.replace(/^\[\d+\]\s*/, "").slice(0, 160);
    const links = [doi && `<a href="${safeUrl(`https://doi.org/${doi}`)}" target="_blank" rel="noopener">${T("原文（DOI）")}</a>`,
                   ax && `<a href="${safeUrl(`https://arxiv.org/abs/${ax}`)}" target="_blank" rel="noopener">arXiv</a>`,
                   `<a href="${safeUrl(`https://scholar.google.com/scholar?q=${encodeURIComponent(q)}`)}" target="_blank" rel="noopener">Google Scholar</a>`]
      .filter(Boolean).join("　");
    div.innerHTML = `<div class="tag small">${escapeHTML(items[k].label)}</div>
      ${p ? `<h4><a href="${safeUrl(p.url)}" target="_blank" rel="noopener">${escapeHTML(p.title)}</a></h4>
        <div class="small muted">${escapeHTML((p.authors || []).slice(0, 4).map((a) => a.name).join(", "))}${(p.authors || []).length > 4 ? ` +${p.authors.length - 4}` : ""}
        　${escapeHTML(p.venue || "")} ${p.year ?? ""}</div>
        ${abs ? `<p class="small abs">${escapeHTML(abs)}</p>${abs.length > 260 ? `<button class="link small" data-k="more">${T("展開")}</button>` : ""}` : ""}`
        : `<div class="raw">${escapeHTML(r.raw)}</div>`}
      ${r.note ? `<div class="small warn">${escapeHTML(r.note)}</div>` : ""}
      <div class="small links">${links}</div>
      <div class="acts">
        <button class="chip" data-k="why">${T("為何引用？")}</button>
        <button class="chip" data-k="bib">BibTeX</button>
        ${ax ? (have ? `<span class="small muted">${T("✓ 已在論文庫")}</span>` : `<button class="chip" data-k="save">${T("存到論文庫")}</button>`) : ""}
        ${p ? `<span class="small muted cnt">${icon("quote")}${p.citationCount ?? "?"}</span>` : ""}
      </div>
      <div class="why"></div>`;
    div.addEventListener("click", async (e) => {
      const kk = e.target.closest("[data-k]")?.dataset.k;
      if (kk === "more") { $(".abs", div).classList.add("open"); e.target.remove(); }
      if (kk === "bib") { navigator.clipboard.writeText(bibtex(r)); e.target.textContent = T("已複製"); }
      if (kk === "save") {
        e.target.disabled = true; e.target.textContent = T("匯入中…");
        ingest(api("/api/papers/arxiv", { method: "POST", body: { url: ax } }));
      }
      if (kk === "why") {
        e.target.disabled = true;
        const why = () => streamInto($(".why", div), `/api/papers/${S.paper.id}/reference/${encodeURIComponent(r.num)}/why`, null, { method: "GET", again: why });
        await why();
      }
    });
    c.appendChild(div);
  });
}

/* ---------------- 框選圖表 / 公式：Shift＋拖曳，或按「框選」（Ctrl/⌘＋拖曳 讓給移動頁面） ---------------- */
let crop = null, cropDone = null;
function setCropping(on) {
  S.cropping = on;
  $("#viewer").classList.toggle("cropping", on);
  $("#btnCrop").classList.toggle("active", on);
}
function clearCrop() { cropDone?.box.remove(); cropDone = null; $("#cropBar").hidden = true; }
$("#btnCrop").onclick = () => setCropping(!S.cropping);
$("#pages").addEventListener("mousedown", (e) => {
  const pageEl = e.target.closest(".page, .twin");  // 譯文頁和原文頁同尺寸，框的位置直接對應
  if (!pageEl || e.button !== 0 || !(S.cropping || e.shiftKey)) return;
  e.preventDefault();
  clearCrop();
  if (!S.cropping) setCropping(true);
  const pr = pageEl.getBoundingClientRect();
  const box = document.createElement("div");
  box.className = "cropBox";
  pageEl.appendChild(box);
  crop = { pageEl, pr, box, x0: e.clientX - pr.left, y0: e.clientY - pr.top };
});
document.addEventListener("mousemove", (e) => {
  if (!crop) return;
  const x = Math.max(0, Math.min(crop.pr.width, e.clientX - crop.pr.left));
  const y = Math.max(0, Math.min(crop.pr.height, e.clientY - crop.pr.top));
  Object.assign(crop.box.style, {
    left: `${Math.min(x, crop.x0)}px`, top: `${Math.min(y, crop.y0)}px`,
    width: `${Math.abs(x - crop.x0)}px`, height: `${Math.abs(y - crop.y0)}px`,
  });
  crop.x1 = x; crop.y1 = y;
});
document.addEventListener("mouseup", () => {
  if (!crop) return;
  const c = crop;
  crop = null;
  setCropping(false);
  selBar.hidden = true;
  getSelection().removeAllRanges();
  if (c.x1 == null || Math.abs(c.x1 - c.x0) < 12 || Math.abs(c.y1 - c.y0) < 12) { c.box.remove(); return; }
  // 框保留在頁面上，旁邊浮出工具列（Moonlight 的作法），不再跳 prompt 視窗
  cropDone = c;
  const r = c.box.getBoundingClientRect(), bar = $("#cropBar");
  bar.hidden = false;
  bar.style.left = `${Math.min(innerWidth - bar.offsetWidth - 8, Math.max(8, r.right - bar.offsetWidth))}px`;
  bar.style.top = `${r.bottom + 8 + 50 < innerHeight ? r.bottom + 8 : r.top - 52}px`;
  $("#cropAsk").focus();
});
$("#cropBar").addEventListener("click", (e) => {
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "close") clearCrop();
  if (act === "explain") explainCrop("");
});
onAskKey($("#cropAsk"), explainCrop);

function explainCrop(question) {
  if (!cropDone) return;
  const { pageEl, box, x0, y0, x1, y1, pr } = cropDone;
  const page = +pageEl.dataset.page;
  const canvas = S.pages[page].canvas;
  if (!canvas) return;
  // 頁面上的 CSS 像素 → canvas 實際像素（高 DPI 螢幕會差 2 倍）
  const k = canvas.width / pr.width;
  const sx = Math.min(x0, x1) * k, sy = Math.min(y0, y1) * k;
  const sw = Math.abs(x1 - x0) * k, sh = Math.abs(y1 - y0) * k;
  const out = document.createElement("canvas");
  const f = Math.min(1, 1280 / Math.max(sw, sh));  // 太大的圖縮小，省 token
  out.width = sw * f; out.height = sh * f;
  out.getContext("2d").drawImage(canvas, sx, sy, sw, sh, 0, 0, out.width, out.height);
  const rect = [Math.min(x0, x1) / pr.width, Math.min(y0, y1) / pr.height, Math.max(x0, x1) / pr.width, Math.max(y0, y1) / pr.height];
  const anchor = box.getBoundingClientRect();
  $("#cropBar").hidden = true;
  explainImage(out.toDataURL("image/png"), page, question, anchor, rect, T("框選區域"));
}

function explainImage(image, page, question, anchor, rect, label) {
  aiCard({
    title: question ? T`問：${question}` : T`解釋${label}`, anchor, question,
    quote: `<img class="qimg" src="${image}" alt="">`,
    url: `/api/papers/${S.paper.id}/explain-image`, body: { image, page, question },
    followup: imageFollowup(image, page),
    // color "image"：之後接續時知道要重新取框選區域的圖
    save: (thread) => addAnnotation({ page, rects: [rect], text: T`［${label}］`, kind: "explain", color: "image", comment: thread }),
  });
}

const textFollowup = (text, page) => (q, history) =>
  ({ url: `/api/papers/${S.paper.id}/explain`, body: { text, page, question: q, history } });
const imageFollowup = (image, page) => (q, history) =>
  ({ url: `/api/papers/${S.paper.id}/explain-image`, body: { image, page, question: q, history } });

/** 從「標註」分頁接續之前的對話；框選的會從 PDF 重新切出當時那塊區域的圖。 */
async function resumeExplain(a, anchor) {
  const short = a.text.length > 18 ? `${a.text.slice(0, 18)}…` : a.text;
  if (a.color === "image" || a.text.startsWith("［")) {  // 舊紀錄沒有 image 標記，用「［框選區域］」這類文字判斷
    const [x0, y0, x1, y1] = a.rects[0];
    const blob = await (await fetch(`/api/papers/${S.paper.id}/region.png?page=${a.page}&x0=${x0}&y0=${y0}&x1=${x1}&y1=${y1}`)).blob();
    const image = await new Promise((r) => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(blob); });
    return aiCard({ title: T`接續：${short}`, anchor, quote: `<img class="qimg" src="${image}" alt="">`,
                    followup: imageFollowup(image, a.page), prior: a.comment, annId: a.id });
  }
  aiCard({ title: T`接續：${short}`, anchor, quote: `<blockquote>${escapeHTML(a.text.slice(0, 220))}</blockquote>`,
           followup: textFollowup(a.text, a.page), prior: a.comment, annId: a.id });
}

/* ---------------- 保留版面翻譯：疊加 / 並排 ----------------
 * 只翻「畫面上已畫出來的頁」，一次一頁、目前這頁優先；翻過的頁後端有快取。 */
$("#trMode").addEventListener("click", (e) => {
  const b = e.target.closest("[data-mode]");
  if (!b || !S.paper) return;
  S.trWant = "";
  if (b.dataset.mode !== "off" && langCode() === "en" && inEnglish(S.paper.abstract || "")) {
    S.trWant = b.dataset.mode;  // 選好語言就直接翻
    toast(`<span>${T("這篇本來就是英文。要翻成哪種語言？")}</span>`);
    $("#langBox").open = true;
    $("#langList button")?.focus();
    return;
  }
  setTrMode(b.dataset.mode);
});
/** 英文摘要裡，這幾個字大約占兩成。 */
function inEnglish(text) {
  const w = text.toLowerCase().match(/[\p{L}]+/gu) || [];
  return w.length > 20 && w.filter((x) => /^(the|of|and|in|to|is|for|with|a|that)$/.test(x)).length > w.length * .12;
}

function setTrMode(mode) {
  S.trMode = mode;
  $$("#trMode button").forEach((x) => x.setAttribute("aria-pressed", x.dataset.mode === mode));
  $("#pages").classList.toggle("tr-overlay", mode === "overlay");
  $("#pages").classList.toggle("tr-side", mode === "side");
  S.pages.forEach((_, i) => drawHighlights(i));  // 頁邊標籤的位置跟著並排與否換邊
  if (mode === "off") { S.trQueue = []; return; }
  if (mode === "side") {
    S.fit = false;
    if (S.scale > homeScale()) {  // 兩頁並排放不下就自動縮小到剛好塞滿閱讀區寬度
      const cur = S.current;
      S.scale = homeScale();
      buildPages();
      goToPage(cur);
      return;  // 新頁面畫出來時 renderPage 會自己補譯文頁
    }
  }
  queueTranslation(S.current, true);
  S.pages.forEach((pg, i) => {
    if (!pg.rendered) return;
    if (mode === "side") syncTwin(i);
    S.tr[i] ? drawTranslation(i) : queueTranslation(i);
  });
  goToPage(S.current);
}

/** 並排模式：把原文頁的畫面複製到譯文頁當底圖，圖表、公式原樣保留，文字段落再蓋上譯文。 */
function syncTwin(i) {
  const pg = S.pages[i];
  if (!pg?.drawn || $("canvas", pg.twin)) return;  // 還在畫的先不複製：renderPage 畫完會再叫一次，不然圖表會一直是空白
  const c = document.createElement("canvas");
  c.width = pg.canvas.width; c.height = pg.canvas.height;
  c.style.width = pg.canvas.style.width; c.style.height = pg.canvas.style.height;
  c.getContext("2d").drawImage(pg.canvas, 0, 0);
  pg.twin.prepend(c);
}

function queueTranslation(i, first = false) {
  if (S.tr[i] || S.trQueue.includes(i)) return;
  first ? S.trQueue.unshift(i) : S.trQueue.push(i);
  pumpTranslation();
}

async function pumpTranslation() {
  if (S.trBusy || !S.trQueue.length || S.trMode === "off") return;
  S.trBusy = true;
  const page = S.trQueue.shift(), pid = S.paper.id;
  const blocks = [], ctl = S.trCtl = new AbortController();
  try {
    await stream(`/api/papers/${pid}/translate-blocks`, { body: { page }, signal: ctl.signal }, (_full, piece) => {
      if (S.paper?.id !== pid) return ctl.abort();  // 翻到一半換了論文
      const ev = JSON.parse(piece);
      if (ev.blocks) { blocks.push(...ev.blocks); S.tr[page] = blocks; drawTranslation(page); }
      else if (ev.error) throw new Error(said(ev.error));
      else { blocks[ev.i].tr = ev.tr; drawTranslation(page, ev.i); }
    });
    if (S.paper?.id === pid && S.tr[page]) { blocks.done = true; drawTranslation(page); }
    // 拿逐句對應表（不擋下一頁翻譯）；拿到後再把翻譯前就畫好的螢光筆補同步到譯文，能查表就不問 LLM
    // 換過語言的，記著的那段在這份譯文裡找不到，也重找；表格拆開後段落的編號會變，位置對不上的也重找
    if (S.paper?.id === pid) loadAlignMap(page).then(() => S.annotations
      .filter((x) => x.page === page && (x.kind === "user" || AUTO[x.kind]) && !(x.align && blocks[x.align.block]?.tr?.includes(x.align.zh) && x.rects.some((r) => overlap(r, blocks[x.align.block].bbox)))).forEach(alignHighlight));
  } catch (e) {
    const pg = S.paper?.id === pid && e.name !== "AbortError" && S.pages[page];
    if (pg) {
      delete S.tr[page];
      for (const host of [pg.el, pg.twin]) {
        const layer = trLayer(host);
        layer.innerHTML = `<div class="trErr">${T`第 ${page + 1} 頁翻譯失敗：${escapeHTML(e.message)}`} <button type="button" class="link">${T("再試一次")}</button></div>`;
        $("button", layer).onclick = () => { layer.innerHTML = ""; queueTranslation(page, true); };
      }
    }
  }
  S.trBusy = false;
  pumpTranslation();
}

function trLayer(host) {
  let layer = $(".trLayer", host);
  if (!layer) { layer = document.createElement("div"); layer.className = "trLayer"; host.appendChild(layer); }
  return layer;
}

/** 畫譯文：疊加層（原文頁上）和並排頁各畫一份。只給 idx 時只更新那一段（串流時用）。 */
function drawTranslation(page, idx) {
  const pg = S.pages[page], blocks = S.tr[page];
  if (!pg || !blocks) return;
  for (const host of [pg.el, pg.twin]) {
    const layer = trLayer(host);
    speak(layer, blocks.map((b) => b.tr || "").join(" "));
    const list = idx == null ? blocks.map((b, i) => [b, i]) : [[blocks[idx], idx]];
    if (idx == null) layer.innerHTML = "";
    for (const [b, i] of list) {
      let d = $(`.trb[data-i="${i}"]`, layer);
      // 顯示原文的：翻完了還沒譯文的（公式、頁碼這類刻意不翻的區塊），和翻了還是一樣的格子（Mask R-CNN）
      if ((blocks.done && !b.tr) || (b.cell && b.tr?.replace(/\s/g, "") === b.text.replace(/\s/g, ""))) { d?.remove(); continue; }
      if (!d) {
        d = document.createElement("div");
        d.className = "trb";
        d.dataset.i = i;
        const [x0, y0, x1, y1] = b.bbox;
        Object.assign(d.style, { left: `${x0 * 100}%`, top: `${y0 * 100}%`,
                                 width: `${(x1 - x0) * 100}%`, height: `${(y1 - y0) * 100}%` });
        d.title = b.text;  // 滑鼠停著可看原文
        if (b.cell) {  // 表格的格子、圖上的標籤：看起來要像原本就印在那裡。左邊沒有和長短不同的字對齊，就是置中的
          d.classList.add("cell", b.cell > 1 ? "many" : "one");
          d.classList.toggle("mid", !blocks.some((o) => Math.abs(o.bbox[0] - x0) < .002 && Math.abs(o.bbox[2] - x1) > .004));
          if (b.bg) d.style.setProperty("--paper", b.bg);
          if (b.fg) d.style.color = b.fg;
        } else {  // 框和下一段疊到的地方不寫字（padding 的 % 是照頁寬算）
          const next = Math.min(y1, ...blocks.filter((o) => Math.min(x1, o.bbox[2]) - Math.max(x0, o.bbox[0]) > .01 && o.bbox[1] > (y0 + y1) / 2).map((o) => o.bbox[1])), [w, h] = S.paper.page_sizes[page];
          d.style.paddingBottom = `${((y1 - next) * h / w) * 100}%`;
        }
        layer.appendChild(d);
      }
      if (b.tr) {
        d.textContent = b.tr;
        d.classList.add("done");
        if (!b.cell) d.style.overflow = "hidden";  // 量的時候才會把底部的 padding 算進去
        fitText(d, b.size);
        d.style.overflow = "";
      }
    }
  }
  markTranslation(page);
}

/** 譯文裡標出螢光筆的對應段落（疊加層、並排頁都畫）。zh 是空的或在譯文裡找不到，就淡淡地標整段。 */
function markTranslation(i) {
  const pg = S.pages[i], blocks = S.tr[i];
  if (!pg || !blocks) return;
  const anns = S.annotations.filter((a) => a.page === i && a.align && visibleOnPage(a));
  if (litAlign?.page === i) anns.push({ id: "lit", align: litAlign, lit: true });
  for (const d of [pg.el, pg.twin].flatMap((host) => $$(".trb.done", host))) {
    const tr = blocks[d.dataset.i].tr, marks = [];
    for (const a of anns.filter((a) => a.align.block === +d.dataset.i)) {
      const at = a.align.zh ? tr.indexOf(a.align.zh) : -1;
      marks.push(at < 0 ? [0, tr.length, a, "weak"] : [at, at + a.align.zh.length, a, ""]);
    }
    if (!marks.length && !d.children.length) continue;
    d.textContent = "";
    let pos = 0;
    for (const [s, e, a, weak] of marks.sort((x, y) => x[0] - y[0] || (y[2].lit ? 1 : 0) - (x[2].lit ? 1 : 0))) {
      if (s < pos) continue;  // shortcut: 重疊的對應段只畫先開始的那段；要疊色再拆成小段
      const m = document.createElement("mark");
      m.className = `trm ${weak}${a.lit ? " lit" : ""}`;
      m.dataset.id = a.id;
      // 自動標註用類別色（新穎／方法／結果），螢光筆用使用者選的顏色，選取對應用燈光色
      m.style.setProperty("--c", a.lit ? "var(--lamp-fill)" : AUTO[a.kind] ? `var(--${a.kind.slice(5)}-bg)`
        : isHex(a.color) ? tint(a.color, 0.34) : `var(--hl-${a.color})`);
      m.textContent = tr.slice(s, e);
      d.append(tr.slice(pos, s), m);
      pos = e;
    }
    d.append(tr.slice(pos));
  }
}

/** 譯文塞進原文的框：從原文字級開始，放不下先收行距，再縮字。size 是 PDF 的 pt，乘上縮放倍率就是畫面 px。
 *  德文、俄文比英文長三成，最小要跟著原文的字級，不能定死幾 px：縮小看的時候會整段切掉，放大也救不回來。 */
function fitText(el, size = 10) {
  if (!el.offsetParent) return;  // 隱藏中的層量不到高度，等顯示時重畫
  const cell = el.matches(".cell");  // 格子還要看寬度：只有一行的不換行，德文一個字就可能比格子長
  const put = (fs) => { el.style.fontSize = `${fs}px`; return el.scrollHeight <= el.clientHeight + 1 && (!cell || el.scrollWidth <= el.clientWidth + 1); };
  const px = size * S.scale, full = cell ? Math.min(Math.max(7, px), px * 1.18) : Math.max(7, px);  // 縮小看時不小於 7px；格子只有一行高，最多大一成八，整張表才會一樣大
  el.classList.remove("tight", "wide");
  if (cell && !put(full)) el.classList.add("wide");  // 「Test → 測試集」：格子之間至少隔 1.2 個字，左右多佔一個字也碰不到隔壁
  if (put(full)) return;
  el.classList.add("tight");
  if (put(full)) return;
  let lo = Math.min(6, size * S.scale * .5), hi = full;  // 對半找最大放得下的字級
  for (let k = 0; k < 5; k++) { const mid = (lo + hi) / 2; put(mid) ? lo = mid : hi = mid; }
  put(lo);
}

/* ---------------- 自動標註 ---------------- */
$("#btnHighlight").onclick = async () => {
  if (!S.paper) return;
  const btn = $("#btnHighlight");
  const refresh = S.annotations.some((a) => a.kind.startsWith("auto:"))
    && confirm(T("已經有自動標註了，要重新產生嗎？（取消 = 只顯示現有的）"));
  btn.disabled = true;
  btn.lastChild.textContent = T("標註中…");
  const stop = pushLater((w) => btn.after(w));
  try {
    const auto = await api(`/api/papers/${S.paper.id}/auto-highlight${refresh ? "?refresh=true" : ""}`, { method: "POST" });
    S.annotations = S.annotations.filter((a) => !a.kind.startsWith("auto:")).concat(auto);
    auto.forEach(alignHighlight);  // 已翻好的頁馬上同步到譯文；沒翻的頁等翻完時補
    setNoteWho("all");
    renderActivity();
    openPanel("notes");
  } catch (e) {
    alert(T`自動標註失敗：${e.message}`);
  }
  stop();
  btn.disabled = false;
  btn.lastChild.textContent = T("自動畫重點");
};

/* ---------------- 活動面板 ---------------- */
function openPanel(name) {
  $("main").classList.remove("nopanel");
  selectTab(name);
}
function selectTab(name) {
  store.set("lantern.tab", name);  // 重新整理後停在同一個分頁
  $$(".tabs button[data-tab]").forEach((b) => {
    b.tabIndex = b.dataset.tab === name ? 0 : -1;
    b.classList.toggle("on", b.dataset.tab === name);
    b.setAttribute("aria-selected", b.dataset.tab === name);
  });
  $$(".tab").forEach((t) => t.classList.toggle("on", t.id === `tab-${name}`));
  nbWideApply();  // 展開書寫只跟著「筆記」分頁
  if (name === "notes") followNotes(true);
}
$$(".tabs button[data-tab]").forEach((b) => (b.onclick = () => openPanel(b.dataset.tab)));
$(".tabs").addEventListener("keydown", (e) => {  // 左右鍵、Home、End 換分頁
  const all = $$(".tabs button[data-tab]").filter((b) => b.offsetParent), i = all.indexOf(e.target);
  const to = i < 0 ? -1 : { ArrowRight: (i + 1) % all.length, ArrowLeft: (i + all.length - 1) % all.length, Home: 0, End: all.length - 1 }[e.key] ?? -1;
  if (to < 0) return;
  e.preventDefault(); openPanel(all[to].dataset.tab); all[to].focus();
});

function showNote(id) {
  if (!$(`.marg li[data-id="${id}"]`)) openPanel("notes");
  flashItem(id);
}
function flashItem(id) {
  setTimeout(() => {
    const li = $(`.marg li[data-id="${id}"]`) || $(`.notes li[data-id="${id}"]`);
    if (li) { if (!li.closest(".marg")) expandNote(li); li.scrollIntoView({ block: "center" }); li.classList.add("flash"); setTimeout(() => li.classList.remove("flash"), 1600); }
  }, 50);
}

function renderInfo() {
  const p = S.paper;
  // 標題頂列已經有了；原文摘要論文第一頁就看得到，預設收著
  const n = `<span class="fr">${T`${p.num_pages} 頁　${p.references} 筆文獻`}</span>`;
  $("#paperInfo").innerHTML = p.abstract ? `<details><summary class="small">${T("原文摘要")}${n}</summary><p lang="en">${escapeHTML(p.abstract)}</p></details>`
    : `<div class="small muted">${n}</div>`;
}

function renderActivity() { renderNotes(); drawRail(); }

// 標註分頁的篩選器
$("#colorFilter").innerHTML = [...COLORS, "custom"].map((c) =>
  `<button class="sw ${c} on" data-color="${c}" title="${c === "custom" ? T("自訂色") : c}"></button>`).join("");
$("#autoFilter").innerHTML = Object.entries(AUTO).map(([k, v]) =>
  `<label class="mtag ${k.slice(5)}"><input type="checkbox" data-auto="${k}" checked>${v}</label>`).join("");
$("#colorFilter").onclick = (e) => {
  const c = e.target.dataset.color;
  if (!c) return;
  S.filter.colors.has(c) ? S.filter.colors.delete(c) : S.filter.colors.add(c);
  e.target.classList.toggle("on", S.filter.colors.has(c));
  refreshHighlights();
};
$("#autoFilter").onchange = (e) => {
  const k = e.target.dataset.auto;
  e.target.checked ? S.filter.autoKinds.add(k) : S.filter.autoKinds.delete(k);
  refreshHighlights();
};
$("#noteWho").onclick = (e) => { const b = e.target.closest("[data-w]"); if (b) setNoteWho(b.dataset.w); };
function setNoteWho(w) {
  S.filter.who = w;
  $$("#noteWho button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.w === w)));
  refreshHighlights();
}
$("#noteFilter").onclick = (e) => { const on = $("#noteMore").hidden; $("#noteMore").hidden = !on; e.currentTarget.setAttribute("aria-expanded", on); };
$("#showLabels").onchange = (e) => { S.filter.labels = e.target.checked; refreshHighlights(); };
$("#noteSearch").oninput = (e) => { S.filter.q = e.target.value.trim().toLowerCase(); refreshHighlights(); };
function refreshHighlights() {
  const f = S.filter;
  $("#noteFilter").textContent = f.q || f.colors.size <= COLORS.length || f.autoKinds.size < 3 ? T("篩選中") : T("篩選");  // 收起來也看得出有東西被濾掉
  S.pages.forEach((_, i) => drawHighlights(i)); renderNotes();
}

function noteItem(a, inner) {
  const li = document.createElement("li");
  li.dataset.id = a.id;
  li.className = a.kind === "user" ? colorKey(a.color) : a.kind.replace("auto:", "auto ");
  if (a.kind === "user" && isHex(a.color)) li.style.borderLeftColor = a.color;
  li.innerHTML = `<div class="meta"><span>p.${a.page + 1}</span><span>${fmtDate(a.created)}</span>
      <button class="link small quote" data-k="quote" title="${T("把這則引用到「筆記」分頁")}">${T("引用")}</button>
      <button class="link small del" data-k="del">${T("刪除")}</button></div>${inner}`;
  li.addEventListener("click", (e) => {
    if (e.target.dataset.k === "del") return deleteAnnotation(a);
    if (e.target.dataset.k === "quote") return quoteToNote(a.text, a.page, a);
    if (/TEXTAREA|SUMMARY|A/.test(e.target.tagName)) return;
    const marg = li.closest(".marg");  // 頁邊的那張：原文就在旁邊，點了是展開
    if (!marg) { if (expandNote(li, true)) goToPage(a.page, a.id); return; }
    li.classList.toggle("open");
    layoutMarg(marg);
  });
  return li;
}

/** 一則標註的卡片：標註分頁、解釋紀錄、燈下模式的頁邊都用這張。 */
function noteCard(a) {
  if (a.kind === "explain") {
    const turns = ((a.comment || "").match(/\n---\n/g) || []).length + 1;
    const li = noteItem(a, `<span class="mtag exp">${T("解釋")}</span><blockquote>${escapeHTML(a.text.slice(0, 160))}</blockquote>
      <details><summary class="small">${T`看解釋${turns > 1 ? T`（${turns} 段對話）` : ""}`}</summary><div class="ans"></div></details>
      <button class="link small resume" data-k="resume">${icon("chat")}${T("繼續對話")}</button>`);
    renderMD($(".ans", li), a.comment || "");
    $(".resume", li).addEventListener("click", (e) => {
      e.stopPropagation();  // 不要觸發整列的「跳到那一頁」
      const r = li.getBoundingClientRect();
      resumeExplain(a, { left: r.left - 472, top: r.top, bottom: r.top });
    });
    return li;
  }
  const tag = AUTO[a.kind] ? `<span class="mtag ${a.kind.slice(5)}">${AUTO[a.kind]}</span>` : "";
  const li = noteItem(a, a.kind === "comment"
    ? `<blockquote>${escapeHTML(a.text.slice(0, 160))}</blockquote>
      <textarea rows="2"${RO() ? " readonly" : ""}>${escapeHTML(a.comment)}</textarea>`
    : `${tag}<div class="txt">${escapeHTML(a.text)}</div>
      <textarea rows="1" placeholder="${T("加備註")}"${RO() ? " readonly" : ""}>${escapeHTML(a.comment || "")}</textarea>`);
  $("textarea", li).onchange = (e) => {
    a.comment = e.target.value;
    api(`/api/annotations/${a.id}`, { method: "PATCH", body: { comment: a.comment } });
    if (a.kind === "comment") drawHighlights(a.page);
  };
  return li;
}
/** 打開一則（同時只開一則），回傳是不是打開了；toggle = 再點一次收起來 */
function expandNote(li, toggle) {
  const on = !(toggle && li.classList.contains("open"));
  $$("#notesList li.open").forEach((x) => x.classList.remove("open"));
  li.classList.toggle("open", on);
  const d = $("details", li); if (d) d.open = on;
  return on;
}
const noteAt = (a) => { const r = a.rects?.[0]; return a.page * 100 + (r ? (r[0] > .48 ? 50 : 0) + r[1] : 0); };  // 頁 → 左右欄 → 由上而下
function renderNotes() {
  const q = S.filter.q, box = $("#notesList"), all = S.annotations, was = $("li.open", box)?.dataset.id;
  const items = all.filter((a) => visibleOnPage(a) && (!q || `${a.text} ${a.comment}`.toLowerCase().includes(q))).sort((a, b) => noteAt(a) - noteAt(b));
  $("#noteCount").textContent = all.length || "";
  box.innerHTML = items.length ? "" : all.length ? `<p class="muted small">${T("沒有符合的標註。")}</p>`
    : `<p class="muted small">${T("在論文上選取文字，可以畫重點（H）、寫註解（C）或請 AI 解釋（E），都會依頁碼排在這裡。")}</p><p class="muted small">${T("頂列的「自動畫重點」會先替你標出新穎處、方法與結果。")}</p>`;
  for (const a of items) {
    let g = box.lastElementChild;
    if (g?.dataset.page !== String(a.page)) {
      g = document.createElement("section"); g.dataset.page = a.page;
      g.innerHTML = `<h3>${T`第 ${a.page + 1} 頁`}</h3><ul class="notes"></ul>`;
      box.append(g);
    }
    const li = noteCard(a);
    li.tabIndex = 0;
    li.onkeydown = (e) => { if (e.target === li && e.key === "Enter") li.click(); };
    $("ul", g).append(li);
    if (a.id === was) expandNote(li);  // 重畫清單時，打開的那則維持打開
  }
  followNotes(false, true);
}
/** 標註清單跟著讀到的那一頁：小標亮起來；滑鼠在面板上或正在打字時不搶著捲 */
let notesPage = -1;
function followNotes(force, markOnly) {
  if (!force && !markOnly && notesPage === S.current) return;
  notesPage = S.current;
  const gs = $$("#notesList > section"), cur = gs.filter((g) => +g.dataset.page <= S.current).pop();
  gs.forEach((g) => (+g.dataset.page === S.current ? g.setAttribute("aria-current", "location") : g.removeAttribute("aria-current")));
  if (markOnly || (!force && (panelEl.matches(":hover") || $("textarea:focus, input:focus", panelEl)))) return;
  $("#notesList").scrollTo({ top: cur && cur !== gs[0] ? cur.offsetTop : 0, behavior: force || calmMotion.matches ? "auto" : "smooth" });
}

function renderRefs() {
  const ul = $("#refList"), q = $("#refSearch").value.trim().toLowerCase();
  const items = S.refs.filter((r) => !q || r.raw.toLowerCase().includes(q));
  $("#refCount").textContent = S.refs.length || "";
  ul.innerHTML = items.length ? "" : `<li class="muted small empty">${T("這份 PDF 沒有解析出參考文獻。")}</li>`;
  for (const r of items) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="rnum">${escapeHTML(r.num)}</span><span class="small">${escapeHTML(r.raw)}</span>`;
    li.onclick = () => {
      const b = li.getBoundingClientRect();
      showCite([{ label: `[${r.num}]`, url: `/api/papers/${S.paper.id}/reference/${encodeURIComponent(r.num)}` }],
               { left: b.left - 450, top: b.top, bottom: b.top });
    };
    ul.appendChild(li);
  }
}
$("#refSearch").oninput = renderRefs;
$("#moreKind").onclick = (e) => {
  const k = e.target.closest("[data-k]")?.dataset.k; if (!k) return;
  $$("#moreKind button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.k === k)));
  $$("#tab-refs .feed > section").forEach((s) => { s.hidden = s.dataset.k !== k; });
  $("#tab-refs .feed").scrollTop = 0;
};

/* ---------------- 筆記分頁（docs/notes-design.md）----------------
 * 每篇一份 Markdown。編輯器是 CodeMirror 6（即時排版，見下方 nbMountCM）；載入失敗就留著原生 textarea。
 * 兩者都經過 nbGet / nbSet / nbSel / nbReplace，其他程式不必知道現在是哪一個。
 * 自動儲存：停手 1 秒、失焦、切走分頁時存；組字中不存。PUT 帶 base_updated，別的分頁先存過會回 409，不覆蓋。
 * 還沒存進伺服器的內容隨時備份在 localStorage（lantern.note.<pid>），存成功才清掉。 */
const nbText = $("#nbText");
const NB = { pid: null, updated: null, saved: "", timer: 0, busy: false, again: false, conflict: null, composing: false,
             locked: true, setting: false, statTimer: 0 };
let cm = null, cmx = null;  // CodeMirror 的 EditorView 與它的幾個工具；null = 還沒載入或載入失敗，用 textarea
const nbKey = (pid) => `lantern.note.${pid}`;
const nbStatus = (t, cls = "") => {
  $("#nbStatus").textContent = $("#nbHeadStatus").textContent = t;
  $("#nbStatus").className = $("#nbHeadStatus").className = `small ${cls || "muted"}`;
};
const nbGet = () => (cm ? cm.state.doc.toString() : nbText.value);
/** 程式換掉整份內容（載入、改用另一份）：不算使用者編輯，不備份、不進復原紀錄。 */
function nbSet(md) {
  NB.setting = true;
  if (cm) cm.dispatch({ changes: { from: 0, to: cm.state.doc.length, insert: md }, annotations: cmx.addToHistory.of(false) });
  else nbText.value = md;
  NB.setting = false;
  nbStatsLater();
}
/** 讀到伺服器那份之前鎖住，免得打的字被蓋掉。 */
function nbLock(on) {
  NB.locked = nbText.readOnly = on;
  cm?.dispatch({ effects: cmx.lock(on) });
}
const nbSel = () => (cm ? [cm.state.selection.main.from, cm.state.selection.main.to] : [nbText.selectionStart, nbText.selectionEnd]);
/** 把 [from, to) 換成 text，選取 [a, b]（預設游標放在插入內容之後）。 */
function nbReplace(from, to, text, a = from + text.length, b = a) {
  if (cm) {
    cm.dispatch({ changes: { from, to, insert: text }, selection: { anchor: a, head: b }, scrollIntoView: true, userEvent: "input" });
    cm.focus();  // updateListener 會呼叫 noteChanged
  } else {
    nbText.focus();
    nbText.setRangeText(text, from, to);
    nbText.setSelectionRange(a, b);
    noteChanged();
  }
}

/** 筆記頂端的提示列（衝突、還原草稿）：文字 + 幾個動作按鈕；不給 actions 就收起來。 */
function nbMsg(text, actions = []) {
  const m = $("#nbMsg");
  m.hidden = !text;
  m.innerHTML = text ? `<span>${escapeHTML(text)}</span>` : "";
  for (const [label, fn] of actions) {
    const b = document.createElement("button");
    b.className = "small";
    b.textContent = label;
    b.onclick = () => { nbMsg(""); fn(); };
    m.append(b);
  }
}

async function loadNote(pid) {
  if (NB.pid && NB.pid !== pid) saveNote();  // 換篇前把上一篇沒存的送出去（saveNote 先記下 pid 與內容）
  clearTimeout(NB.timer);
  Object.assign(NB, { pid, updated: null, saved: "", conflict: null });
  nbSet("");
  nbLock(true);
  nbMsg(""); nbStatus(""); nbHead();
  $("#nbDraftBox").hidden = true;
  const cardNote = S.paper?.note;
  $("#nbCardNote").hidden = !cardNote;
  $("#nbCardNote").textContent = cardNote ? T`論文卡備註：${cardNote}` : "";
  let n;
  try {
    n = await api(`/api/papers/${pid}/note`);
  } catch (e) {
    if (NB.pid === pid) nbStatus(T`讀不到筆記：${e.message}`, "err");
    return;
  }
  if (NB.pid !== pid) return;
  Object.assign(NB, { updated: n.updated, saved: n.markdown });
  nbSet(n.markdown);
  nbLock(false);
  if ($('#nbMode [aria-pressed="true"]')?.dataset.m === "preview") renderWiki($("#nbPreview"), n.markdown);
  if (n.updated) nbStatus(T`上次儲存 ${fmtDate(n.updated)}`);
  const local = store.get(nbKey(pid), null);
  if (local == null || local === n.markdown) return store.del(nbKey(pid));
  nbMsg(T("這台電腦上有一份還沒存進伺服器的筆記內容（可能上次存檔失敗或分頁被關掉）。"), [
    [T("還原那份"), () => { nbSet(local); noteChanged(); }],
    [T("不用了"), () => store.del(nbKey(pid))],
  ]);
}

/** 內容變了：先備份到 localStorage，停手 1 秒後存。組字中（注音、倉頡選字）什麼都不做，等 compositionend。 */
function noteChanged() {
  if (NB.setting || NB.composing || !NB.pid) return;
  nbStatsLater();
  store.set(nbKey(NB.pid), nbGet());
  clearTimeout(NB.timer);
  NB.timer = setTimeout(saveNote, 1000);
  if (!NB.conflict) nbStatus(T("尚未儲存…"));
}
nbText.addEventListener("input", (e) => { if (!e.isComposing) noteChanged(); });
nbText.addEventListener("compositionstart", () => { NB.composing = true; clearTimeout(NB.timer); });
nbText.addEventListener("compositionend", () => { NB.composing = false; noteChanged(); });
nbText.addEventListener("blur", () => { if (!NB.composing) saveNote(); });
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") saveNote(); });

async function saveNote() {
  clearTimeout(NB.timer);
  const pid = NB.pid, md = nbGet();
  if (!pid || NB.locked || md === NB.saved || NB.conflict) return;
  if (NB.busy) { NB.again = true; return; }  // 一次只送一個，不然第二個會拿舊的 updated 撞 409
  NB.busy = true;
  nbStatus(T("儲存中…"));
  try {
    const r = await reach(`/api/papers/${pid}/note`, { method: "PUT", headers: { "Content-Type": "application/json" },
                                                      body: JSON.stringify({ markdown: md, base_updated: NB.updated }) });
    const out = await r.json().catch(() => ({}));
    if (r.status === 401) showLogin(true);
    if (NB.pid !== pid) {  // 送出後已換篇：只收尾備份
      if (r.ok) store.del(nbKey(pid));
    } else if (r.status === 409) {
      noteConflict(out);
    } else if (!r.ok) {
      throw new Error(r.status === 422 ? T("筆記太長（上限約一百萬字）") : said(out.detail) || r.statusText);
    } else {
      Object.assign(NB, { updated: out.updated, saved: md });
      if (nbGet() === md) store.del(nbKey(pid));
      nbStatus(T`已儲存 ${new Date(out.updated * 1000).toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" })}`);
    }
  } catch (e) {
    if (NB.pid === pid) nbStatus(T`沒存進去（${e.message}）。內容已留在這台電腦上，繼續編輯或離開欄位時會再試。`, "err");
  } finally {
    NB.busy = false;
    if (NB.again) { NB.again = false; saveNote(); }
  }
}

/** 409：伺服器上的版本比這裡新（另一個分頁或裝置改過）。不自動覆蓋任何一邊，讓使用者選。 */
function noteConflict(server) {
  NB.conflict = server;
  nbStatus(T("暫停自動儲存：有另一份比較新的版本"), "warn");
  nbMsg(T("另一個分頁（或裝置）改過這份筆記。你這邊的內容還在編輯框裡，沒有被蓋掉。"), [
    [T("用我這份"), () => { NB.updated = server.updated; NB.conflict = null; saveNote(); }],
    [T("改用另一份（我這份先複製）"), async () => {
      await navigator.clipboard.writeText(nbGet()).then(() => toast(`<span>${T("你原本那份已複製到剪貼簿")}</span>`),
        () => toast(`<span class="err">${T("複製失敗；你原本那份仍備份在這台電腦上")}</span>`));
      Object.assign(NB, { updated: server.updated, saved: server.markdown, conflict: null });
      nbSet(server.markdown);
      if ($('#nbMode [aria-pressed="true"]')?.dataset.m === "preview") renderWiki($("#nbPreview"), server.markdown);
      nbStatus(T`已載入較新的版本 ${fmtDate(server.updated)}`);
    }],
  ]);
}

function setNbMode(m) {
  $$("#nbMode button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.m === m)));
  $("#nbSheet").hidden = $("#nbFmt").hidden = $("#nbMoreFmt").hidden = m === "preview";
  $("#nbPreview").hidden = m !== "preview";
  if (m === "preview") {
    renderWiki($("#nbPreview"), nbGet() || T("*（還沒寫任何東西）*"));
    saveNote();
  }
}
$("#nbMode").onclick = (e) => { const b = e.target.closest("button[data-m]"); if (b) setNbMode(b.dataset.m); };

// 預覽與編輯器裡的引用晶片：同一篇直接跳頁並閃標註；別篇先開那篇
$("#nbPreview").onclick = $("#nbEditor").onclick = (e) => {
  if (e.target.closest("a.wref")) return e.preventDefault();  // [[slug]] 是 Wiki 頁，閱讀頁裡沒有對應，只顯示
  const c = e.target.closest(".wcite");
  if (c) openAt(c.dataset.pid, +c.dataset.page, c.dataset.aid)
    .catch((err) => toast(`<span class="err">${T`開不了這篇論文：${escapeHTML(err.message)}（可能已經被刪除）`}</span>`));
};

/** 在游標處插入一段 Markdown（前後補空行），切到編輯並觸發自動儲存。 */
function insertIntoNote(md) {
  if (NB.locked) return toast(`<span>${T("筆記還在載入，稍等一下再試")}</span>`);
  openPanel("notebook");
  setNbMode("edit");
  const [s, e] = nbSel(), pre = nbGet().slice(0, s);
  const lead = !pre || pre.endsWith("\n\n") ? "" : pre.endsWith("\n") ? "\n" : "\n\n";
  nbReplace(s, e, `${lead}${md.trim()}\n\n`);
}

/** 引用到筆記：原文做成引用區塊 + 回連標記；從標註來的帶 @aid（點了會閃那則標註），選字來的只到頁。 */
function quoteToNote(text, page, a = null) {
  if (!S.paper) return;
  const link = `[[paper:${S.paper.id}#p${page + 1}${a ? `@${a.id}` : ""}]]`;
  let md = `> ${String(text).replace(/\s+/g, " ").trim()}\n> ${link}`;
  if (a && a.kind !== "explain" && a.comment?.trim()) md += `\n\n${a.comment.trim()}`;  // 使用者的備註接在下面
  insertIntoNote(md);
}

// AI 擬初稿：串到草稿框，按「插入」才放進筆記（不邊串邊改 textarea，免得打亂游標與組字）
$("#nbDraft").onclick = async () => {
  if (!S.paper) return;
  const btn = $("#nbDraft"), out = $("#nbDraftOut"), pid = S.paper.id;
  $("#nbDraftBox").hidden = false;
  $("#nbInsert").disabled = true;
  btn.disabled = true;
  out.innerHTML = "";
  NB.draft = await streamInto(out, `/api/papers/${pid}/note/draft`, null, { wait: 32, draw: renderWiki, label: T("擬稿中…"), again: () => btn.click() });
  if (S.paper?.id === pid) $("#nbInsert").disabled = !NB.draft;
  btn.disabled = false;
};
$("#nbInsert").onclick = () => { insertIntoNote(NB.draft || ""); $("#nbDraftBox").hidden = true; };
$("#nbDraftClose").onclick = () => { $("#nbDraftBox").hidden = true; $("#nbDraftOut").stop?.(); };

/** 匯出 .md（Obsidian 友善）：YAML frontmatter + 引用標記換成可點回 Lantern 的網址 #<pid>/p<n>/<aid>。 */
$("#nbExport").onclick = async () => {
  if (!S.paper) return;
  const p = S.paper, base = location.origin + location.pathname;
  const bib = await api(`/api/papers/${p.id}/cite`).then((r) => r.bib || {}, () => ({}));  // 書目拿不到就略過作者年份
  const body = nbGet().replace(/\[\[paper:([^#\s\]]+)#p(\d+)(?:@(\w+))?(?:\|[^\]]*)?\]\]/g,
    (_, pid, n, aid) => `[p.${n}](${base}#${pid}/p${n}${aid ? `/${aid}` : ""})`);
  const q = (s) => JSON.stringify(String(s));  // JSON 字串也是合法的 YAML 雙引號字串
  const authors = (bib.authors || []).map((a) => [a.given, a.family].filter(Boolean).join(" ")).filter(Boolean);
  const fm = [`title: ${q(p.title || p.filename)}`,
    authors.length ? `authors:\n${authors.map((a) => `  - ${q(a)}`).join("\n")}` : "",
    bib.year ? `year: ${q(bib.year)}` : "", bib.doi ? `doi: ${q(bib.doi)}` : "",
    `source: ${q(`${base}#${p.id}`)}`, `exported: ${q(new Date().toISOString().slice(0, 10))}`].filter(Boolean).join("\n");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([`---\n${fm}\n---\n\n${body}\n`], { type: "text/markdown;charset=utf-8" }));
  a.download = `${(p.title || p.filename).replace(/[\\/:*?"<>|]+/g, " ").slice(0, 80).trim() || "note"}.md`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
};

// 列印／存成 PDF：只印渲染好的筆記（style.css 的 body.printnote）
$("#nbPrint").onclick = () => {
  const area = $("#nbPrintArea");
  renderWiki(area, `# ${S.paper?.title || ""}\n\n${nbGet()}`);
  document.body.classList.add("printnote");
  addEventListener("afterprint", () => document.body.classList.remove("printnote"), { once: true });
  print();
};

/* ---- 筆記：字數、大綱、展開書寫 ---- */
const NB_CJK = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/gu;
/** 字數：中日韓每個字算一字，其他文字以詞計；引用標記 [[…]] 不算。 */
function nbWords(md) {
  const s = md.replace(/\[\[[^\]\n]*\]\]/g, " ");
  return (s.match(NB_CJK)?.length || 0) + (s.replace(NB_CJK, " ").match(/[\p{L}\p{N}]+(?:['’.-][\p{L}\p{N}]+)*/gu)?.length || 0);
}
/** 筆記裡的 # 標題（跳過程式碼區塊），pos 是該行在全文的位置。 */
function nbHeadings(md) {
  const out = [];
  let fence = false, pos = 0;
  for (const line of md.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) fence = !fence;
    const m = !fence && /^(#{1,6})\s+(.+?)[\s#]*$/.exec(line);
    if (m) out.push({ level: m[1].length, text: m[2], pos });
    pos += line.length + 1;
  }
  return out;
}
function nbStats() {
  const md = nbGet();
  $("#nbCount").textContent = T`${nbWords(md).toLocaleString()} 字`;
  $("#nbSeed").hidden = !!md.trim() || !S.annotations.length || RO();
  if (!mainEl.classList.contains("nbwide")) return;
  const hs = nbHeadings(md);
  $("#nbOutline").innerHTML = hs.length
    ? `<ul aria-label="${T("筆記大綱")}">${hs.map((h) => `<li><button class="lv${Math.min(h.level, 3)}" data-pos="${h.pos}">${escapeHTML(h.text)}</button></li>`).join("")}</ul>`
    : "";  // 沒有標題就不顯示（點線大綱只在有標題時出現）
}
const nbStatsLater = () => { clearTimeout(NB.statTimer); NB.statTimer = setTimeout(nbStats, 250); };
$("#nbOutline").onclick = (e) => {
  const b = e.target.closest("button[data-pos]");
  if (!b) return;
  const pos = Math.min(+b.dataset.pos, nbGet().length);
  if (cm) { cm.dispatch({ selection: { anchor: pos }, effects: cmx.scrollTo(pos) }); cm.focus(); }
  else { nbText.focus(); nbText.setSelectionRange(pos, pos); }
};

const nbBib = {};  // pid → 書目（/cite 第一次可能要問模型，所以只在展開書寫時才拿、拿過就記著）
/** 展開書寫的標頭：論文標題，作者與年份。 */
async function nbHead() {
  const p = S.paper;
  $("#nbTitle").textContent = p ? p.title || p.filename : "";
  $("#nbMeta").textContent = "";
  if (!p || !mainEl.classList.contains("nbwide")) return;
  nbBib[p.id] ??= await api(`/api/papers/${p.id}/cite`).then((r) => r.bib || {}, () => ({}));
  if (S.paper?.id !== p.id) return;
  const b = nbBib[p.id], fam = (b.authors || []).map((a) => a.family || a.given).filter(Boolean);
  $("#nbMeta").textContent = [fam.slice(0, 3).join(T("、")) + (fam.length > 3 ? T(" 等") : ""), b.year].filter(Boolean).join(T("，"));
}

/** 展開書寫：筆記拿走大半個畫面，PDF 留在左邊。選擇記在這個瀏覽器；只在「筆記」分頁開著時生效。 */
function nbWideApply() {
  const on = store.get("lantern.nbWide", "") === "1" && $("#tab-notebook").classList.contains("on");
  if (on && mainEl.classList.contains("floatpanel")) setPanelFloat(false);  // 浮動小視窗放不下大張紙，先停靠
  mainEl.classList.toggle("nbwide", on);
  const btn = $("#nbWide"), label = on ? T("收回側欄") : T("展開書寫");
  btn.title = T`${label}（Esc ${on ? T("也可以") : T("收回")}）`;
  btn.setAttribute("aria-label", label);
  btn.setAttribute("aria-pressed", on);
  $("use", btn).setAttribute("href", on ? "#i-collapse" : "#i-expand");
  if (on) { nbHead(); nbStats(); }
}
$("#nbWide").onclick = () => {
  store.set("lantern.nbWide", mainEl.classList.contains("nbwide") ? "" : "1");
  nbWideApply();
  cm?.focus();
};

/* ---- 筆記：格式工具列、快捷鍵、斜線選單共用的動作 ---- */
const MOD = /Mac|iPhone|iPad/.test(navigator.platform) ? "⌘" : "Ctrl+";
if (MOD === "⌘") $$("#keys .kmod").forEach((k) => { k.innerHTML = `${icon("command-16")}command`; });
/** 前後包標記（粗體、斜體、公式…）；已經包著就拿掉。 */
function nbWrap(m) {
  const doc = nbGet(), [f, t] = nbSel(), n = m.length;
  const wrapped = doc.slice(f - n, f) === m && doc.slice(t, t + n) === m
    && !(m === "*" && doc[f - n - 1] === "*" && doc[t + n] === "*");  // **粗體** 裡按斜體 → 變 ***粗斜體***，不是拆掉粗體
  if (wrapped) nbReplace(f - n, t + n, doc.slice(f, t), f - n, t - n);
  else nbReplace(f, t, m + doc.slice(f, t) + m, f + n, t + n);
}
/** 選到的每一行開頭加標記（標題、清單、引用）；都已經有就拿掉。標題、清單會換掉同類的舊標記。 */
function nbLine(p) {
  const doc = nbGet(), [f, t] = nbSel();
  const a = doc.lastIndexOf("\n", f - 1) + 1, e = doc.indexOf("\n", t), b = e < 0 ? doc.length : e;
  const lines = doc.slice(a, b).split("\n");
  const kind = p[0] === "#" ? /^#{1,6} / : p === "> " ? /^> / : /^([-*+]|\d+[.)]) /;
  const on = lines.every((l) => (p === "1. " ? /^\d+[.)] /.test(l) : l.startsWith(p)));
  const out = lines.map((l, i) => (on ? "" : p === "1. " ? `${i + 1}. ` : p) + l.replace(kind, "")).join("\n");
  nbReplace(a, b, out, a + out.length);
}
function nbLink() {
  const doc = nbGet(), [f, t] = nbSel(), txt = doc.slice(f, t);
  if (/^https?:\/\/\S+$/.test(txt)) return nbReplace(f, t, `[](${txt})`, f + 1);  // 選的是網址：游標放進 [] 填字
  const s = `[${txt || T("連結文字")}](https://)`;
  if (txt) nbReplace(f, t, s, f + s.length - 9, f + s.length - 1);  // 選起 https://，直接貼網址
  else nbReplace(f, t, s, f + 1, f + 5);
}
function nbMathBlock() {
  const doc = nbGet(), [f, t] = nbSel(), lead = !f || doc[f - 1] === "\n" ? "" : "\n";
  const s = `${lead}$$\n${doc.slice(f, t)}\n$$\n`;
  nbReplace(f, t, s, f + lead.length + 3, f + s.length - 4);
}
/** 插入引用：從這篇的標註挑一則，跟「標註」分頁的「引用」一樣放進原文與回連標記。 */
function nbCitePick() {
  const box = $("#nbCitePick");
  if (!box.hidden) { box.hidden = true; return; }
  const list = S.annotations.filter((a) => a.text?.trim()).sort((x, y) => x.page - y.page);
  box.innerHTML = list.length
    ? `<ul>${list.map((a) => `<li><button data-id="${escapeHTML(a.id)}"><span class="small muted">p.${a.page + 1}</span><span>${escapeHTML(a.text.replace(/\s+/g, " ").slice(0, 90))}</span></button></li>`).join("")}</ul>`
    : `<p class="small muted">${T("這篇還沒有標註。在 PDF 選字後按「引用」（Q）也能直接放進筆記。")}</p>`;
  box.hidden = false;
  $("button", box)?.focus();
}
$("#nbCitePick").onclick = (e) => {
  const b = e.target.closest("button[data-id]"), a = b && S.annotations.find((x) => x.id === b.dataset.id);
  if (!a) return;
  $("#nbCitePick").hidden = true;
  quoteToNote(a.text, a.page, a);
};
document.addEventListener("mousedown", (e) => { if (!e.target.closest("#nbCitePick, [data-cmd=cite]")) $("#nbCitePick").hidden = true; });

// [名稱, 動作, 快捷鍵]；工具列的 title、斜線選單、Ctrl/⌘ 快捷鍵都從這裡來
const NB_CMDS = {
  h1: [T("標題一"), () => nbLine("# ")], h2: [T("標題二"), () => nbLine("## ")], h3: [T("標題三"), () => nbLine("### ")],
  bold: [T("粗體"), () => nbWrap("**"), "B"], italic: [T("斜體"), () => nbWrap("*"), "I"], code: [T("程式碼"), () => nbWrap("`")],
  link: [T("連結"), nbLink, "K"], ul: [T("項目清單"), () => nbLine("- ")], ol: [T("編號清單"), () => nbLine("1. ")],
  quote: [T("引用區塊"), () => nbLine("> ")], math: [T("行內公式"), () => nbWrap("$")], mathblock: [T("公式區塊"), nbMathBlock],
  cite: [T("插入標註引用"), nbCitePick],
};
const NB_KEYS = { b: "bold", i: "italic", k: "link" };
for (const b of $$("#nbTools [data-cmd]")) {
  const [name, , key] = NB_CMDS[b.dataset.cmd];
  b.title = key ? T`${name}（${MOD}${key}）` : name;
  b.setAttribute("aria-label", name);
}
// 「標題」「更多」兩個選單：選了、點到外面或按 Esc 就收起來
const nbMenus = (open) => $$("#nbTools [data-menu]").forEach((b) => { const on = b === open; $(`#${b.dataset.menu}`).hidden = !on; b.setAttribute("aria-expanded", on); });
$("#nbTools").addEventListener("click", (e) => { const b = e.target.closest("[data-menu]"); nbMenus(b?.getAttribute("aria-expanded") === "false" ? b : null); });
$("#nbTools").addEventListener("keydown", (e) => { const b = e.key === "Escape" && $('#nbTools [data-menu][aria-expanded="true"]'); if (b) { e.stopPropagation(); nbMenus(null); b.focus(); } });
document.addEventListener("mousedown", (e) => { if (!e.target.closest(".nbmenu, [data-menu]")) nbMenus(null); });
$("#nbSeed").onclick = () => $("#nbDraft").click();
$("#nbTools").onmousedown = (e) => { if (e.target.closest("[data-cmd], [data-menu]")) e.preventDefault(); };  // 不搶走編輯器的焦點與選取
$("#nbTools").onclick = (e) => {
  const b = e.target.closest("[data-cmd]");
  if (b && !NB.locked) NB_CMDS[b.dataset.cmd][1]();
};
nbText.addEventListener("keydown", (e) => {  // 純文字備援也有快捷鍵
  const c = (e.ctrlKey || e.metaKey) && !e.altKey && NB_KEYS[e.key.toLowerCase()];
  if (c && !NB.locked) { e.preventDefault(); NB_CMDS[c][1](); }
});

/* ---- CodeMirror 6：即時排版的 Markdown 編輯器 ----
 * 打包成 vendor/codemirror.js 一個檔（scripts/vendor_frontend.py），用到新的名字時要加進那支的 ENTRY 再重跑。
 * 打開筆記才載入；載不到就留在 textarea，筆記照常能寫能存。 */
let cmKitP = null;
const cmKit = () => (cmKitP ||= makeCmKit());
/** 編輯器的共用零件：筆記和 Wiki 用同一套即時排版。 */
async function makeCmKit() {
  const cm6 = await import("./vendor/codemirror.js");
  const { Decoration: D, WidgetType, EditorView: EV, tags: t } = cm6;

  class MathW extends WidgetType {
    constructor(tex, block) { super(); this.tex = tex; this.block = block; }
    eq(o) { return o.tex === this.tex && o.block === this.block; }
    toDOM() {
      const el = document.createElement(this.block ? "div" : "span");
      el.className = this.block ? "cm-mathblock" : "cm-math";
      try { katex.render(this.tex, el, { displayMode: this.block, throwOnError: false }); } catch { el.textContent = this.tex; }
      return el;
    }
    ignoreEvent() { return false; }  // 點公式 = 把游標放進去，露出原文
  }
  class CiteW extends WidgetType {  // 點擊交給 #nbEditor 的 onclick（跟預覽同一段）
    constructor(m) { super(); this.m = m; }
    eq(o) { return o.m.join() === this.m.join(); }
    toDOM() {
      const s = document.createElement("span");
      s.innerHTML = citeChip(...this.m);
      s.firstElementChild.onmousedown = (e) => e.preventDefault();  // 不讓焦點離開編輯器（失焦重畫會把這顆換掉，click 就丟了）
      return s.firstElementChild;
    }
  }

  /** 即時排版：標題、引用、程式碼整行換樣式；游標不在的那幾行藏起 # ** > ` 標記，公式與引用標記換成排好的樣子。
   * Markdown 原文一字不改，游標一碰到就露出原文。 */
  function build(state) {
    const doc = state.doc, sel = state.selection.ranges, out = [], code = [], marks = [], taken = [];
    const near = (f, to) => state.field(focused) && sel.some((r) => r.from <= to && r.to >= f);  // 沒在編輯就全部排好
    const lineCls = (f, to, cls) => { for (let p = f; p <= to;) { const l = doc.lineAt(p); out.push(D.line({ class: cls }).range(l.from)); p = l.to + 1; } };
    cm6.syntaxTree(state).iterate({ enter(n) {
      const h = /^ATXHeading(\d)$/.exec(n.name);
      if (h) lineCls(n.from, n.from, `cm-h cm-h${h[1]}`);
      else if (n.name === "Blockquote") lineCls(n.from, n.to, "cm-bq");
      else if (n.name === "FencedCode" || n.name === "CodeBlock") { lineCls(n.from, n.to, "cm-fence"); code.push([n.from, n.to]); return false; }
      else if (n.name === "InlineCode") code.push([n.from, n.to]);
      else if (n.name === "ListMark") out.push(D.mark({ class: "cm-lm" }).range(n.from, n.to));
      else if (/^(HeaderMark|EmphasisMark|QuoteMark|CodeMark)$/.test(n.name)) {
        const l = doc.lineAt(n.from);
        if (!near(l.from, l.to)) marks.push([n.from, n.to + (/Header|Quote/.test(n.name) && doc.sliceString(n.to, n.to + 1) === " " ? 1 : 0)]);
      }
    } });
    const re = /\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$|\[\[paper:([^#\s\]]+)#p(\d+)(?:@(\w+))?(?:\|[^\]\n]*)?\]\]/g;
    for (const m of doc.toString().matchAll(re)) {
      const f = m.index, to = f + m[0].length;
      if (code.some(([a, b]) => f >= a && f < b)) continue;
      taken.push([f, to]);
      if (near(f, to)) { if (!m[3]) out.push(D.mark({ class: "cm-mathsrc" }).range(f, to)); continue; }
      if (m[3]) { out.push(D.replace({ widget: new CiteW([m[3], m[4], m[5]]) }).range(f, to)); continue; }
      const block = m[1] != null && f === doc.lineAt(f).from && to === doc.lineAt(to).to;
      out.push(D.replace({ widget: new MathW((m[1] ?? m[2]).trim(), m[1] != null), block }).range(f, to));
    }
    for (const [f, to] of marks) if (!taken.some(([a, b]) => f < b && to > a)) out.push(D.replace({}).range(f, to));
    return D.set(out, true);
  }
  const focusFx = cm6.StateEffect.define();
  const focused = cm6.StateField.define({ create: () => false, update: (v, tr) => tr.effects.reduce((a, e) => (e.is(focusFx) ? e.value : a), v) });
  // shortcut: 每次打字或移動游標都重算整份筆記，上萬行才會覺得慢；到時改成只算畫面上看得到的範圍。
  const live = cm6.StateField.define({
    create: build,
    update: (d, tr) => (tr.docChanged || tr.selection || tr.effects.some((e) => e.is(focusFx)) || cm6.syntaxTree(tr.state) !== cm6.syntaxTree(tr.startState) ? build(tr.state) : d),
    provide: (f) => EV.decorations.from(f),
  });
  const look = cm6.HighlightStyle.define([
    { tag: t.heading, fontFamily: "var(--font-head)", fontWeight: "600" },
    { tag: t.strong, fontWeight: "700" }, { tag: t.emphasis, fontStyle: "italic" }, { tag: t.strikethrough, textDecoration: "line-through" },
    { tag: t.monospace, fontFamily: "ui-monospace, Consolas, monospace", fontSize: ".88em" },
    { tag: t.link, color: "var(--link)" }, { tag: t.url, color: "var(--ink-3)" },
    { tag: [t.processingInstruction, t.meta, t.contentSeparator], color: "var(--ink-3)" },  // # ** > ` 等標記
  ]);
  // 斜線選單：行首打 / 列出工具列的動作
  const slash = (ctx) => {
    const line = ctx.state.doc.lineAt(ctx.pos);
    if (!/^\/[a-z0-9]*$/i.test(ctx.state.sliceDoc(line.from, ctx.pos))) return null;
    return { from: line.from, validFor: /^\/[a-z0-9]*$/i, options: Object.entries(NB_CMDS).map(([k, [name, run, key]]) => ({
      label: `/${k}`, detail: key ? T`${name}（${MOD}${key}）` : name,
      apply: (view, _c, from, to) => { view.dispatch({ changes: { from, to } }); run(); } })) };
  };
  const base = (label, hint) => [cm6.history(), EV.lineWrapping, cm6.placeholder(hint),
    cm6.markdown({ base: cm6.markdownLanguage, completeHTMLTags: false }),  // GFM；Enter 會接續清單與引用
    cm6.syntaxHighlighting(look), focused, live, EV.focusChangeEffect.of((_s, on) => focusFx.of(on)),
    EV.contentAttributes.of({ "aria-label": label, spellcheck: "false" })];
  const keys = cm6.keymap.of([...cm6.defaultKeymap, ...cm6.historyKeymap]);
  return { cm6, base, slash, keys, mount: (parent, doc, label, changed) => new EV({ parent, state: cm6.EditorState.create({ doc, extensions: [base(label, ""), keys, EV.updateListener.of((u) => u.docChanged && changed(u.state.doc.toString()))] }) }) };
}

async function nbMountCM() {
  const { cm6, base, slash } = await cmKit(), EV = cm6.EditorView;
  const roC = new cm6.Compartment();
  const doc = nbText.value, had = document.activeElement === nbText;
  const view = new EV({ parent: $("#nbEditor"), state: cm6.EditorState.create({
    doc, selection: { anchor: Math.min(nbText.selectionStart, doc.length), head: Math.min(nbText.selectionEnd, doc.length) },
    extensions: [
      base(nbText.getAttribute("aria-label"), nbText.placeholder),
      cm6.autocompletion({ override: [slash], icons: false }),
      cm6.keymap.of([...Object.entries(NB_KEYS).map(([k, c]) => ({ key: `Mod-${k}`, run: () => (NB.locked || NB_CMDS[c][1](), true) })),
        ...cm6.defaultKeymap, ...cm6.historyKeymap]),
      roC.of(cm6.EditorState.readOnly.of(NB.locked)),
      EV.updateListener.of((u) => {
        if (u.docChanged) noteChanged();
        if (u.focusChanged && !u.view.hasFocus && !NB.composing) saveNote();
      }),
      // 組字（注音、倉頡選字）中不存，跟 textarea 同一套
      EV.domEventHandlers({
        compositionstart: () => { NB.composing = true; clearTimeout(NB.timer); },
        compositionend: () => { NB.composing = false; noteChanged(); },
      }),
    ] }) });
  cmx = { addToHistory: cm6.Transaction.addToHistory, lock: (on) => roC.reconfigure(cm6.EditorState.readOnly.of(on)),
          scrollTo: (pos) => EV.scrollIntoView(pos, { y: "start", yMargin: 24 }) };
  cm = view;
  nbText.hidden = true;
  if (had) cm.focus();
  nbStats();
}
nbMountCM().catch((e) => { console.warn(T("筆記編輯器載入失敗，改用純文字"), e); $("#nbPlain").hidden = false; });

if (["notes", "notebook", "refs"].includes(store.get("lantern.tab", ""))) selectTab(store.get("lantern.tab", ""));

/* ---------------- 摘要 ---------------- */
/** 摘要小卡平常只露「一句話總結」那一節（沒有那一節就露開頭幾行），對話才不會被擠到下面；完整內容按了才展開 */
function showGist(open) {
  const out = $("#summaryOut"), has = !!out.textContent.trim(), box = $("#gist");
  const h = $$("h1, h2, h3", out).find((x) => /一句話|TL;?DR/i.test(x.textContent));
  for (let n = h?.nextElementSibling; n && !/^(H[1-3]|HR)$/.test(n.tagName); n = n.nextElementSibling) n.classList.add("lead");
  box.classList.toggle("has", has); box.classList.toggle("open", open); box.classList.toggle("nolead", !$(".lead", out));
  $("#btnSummary").hidden = $("#gistNone").hidden = has;
  $("#gistMore").hidden = !has; $("#btnSummaryRe").hidden = !has || !open;
  $("#gistMore").textContent = open ? T("收起") : T("看完整摘要");
  $("#gistMore").setAttribute("aria-expanded", open);
}
$("#gistMore").onclick = () => { showGist(!$("#gist").classList.contains("open")); $("#tab-read .feed").scrollTop = 0; };
function drawSummary() {
  $("#summaryOut").innerHTML = "";
  if (S.paper.summary) renderMD($("#summaryOut"), S.paper.summary);
  showGist(false);
}
async function runSummary(refresh) {
  const btn = $(refresh ? "#btnSummaryRe" : "#btnSummary"), label = btn.textContent;
  if (!S.paper || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = T("產生中…");
  $("#gist").classList.add("has", "open");
  const ok = await streamInto($("#summaryOut"), `/api/papers/${S.paper.id}/summary${refresh ? "?refresh=true" : ""}`, null, { method: "GET", wait: 32, label: T("產生中…"), again: () => runSummary(refresh) });
  btn.disabled = false;
  btn.textContent = label;
  showGist(true);
  if (ok === null) { $("#btnSummary").hidden = false; $("#gistMore").hidden = $("#btnSummaryRe").hidden = true; }  // 失敗：留著錯誤訊息，可以再試一次
}
$("#btnSummary").onclick = () => runSummary(false);
$("#btnSummaryRe").onclick = () => runSummary(true);

/* 延伸分頁的 Wiki：這篇的論文頁（slug = paper-<id>）置頂，下面是其他提到這篇的頁面 */
async function loadPaperWiki(pid) {
  const box = $("#paperWiki");
  box.innerHTML = `<p class="muted small">${T("讀取中…")}</p>`;
  const links = await api(`/api/papers/${pid}/wiki`).catch(() => []);
  if (S.paper?.id !== pid) return;
  $("#wikiCount").textContent = links.length || "";
  const item = (l) => `<li><button class="wbitem" data-ws="${escapeHTML(l.workspace_id)}" data-slug="${escapeHTML(l.slug)}">
    ${escapeHTML(l.title)}<span class="small muted">${escapeHTML(l.workspace_name)}</span></button></li>`;
  const own = links.filter((l) => l.slug === `paper-${pid}`), rest = links.filter((l) => l.slug !== `paper-${pid}`);
  box.innerHTML = !links.length
    ? `<p class="muted">${T("這篇還沒整理進任何研究主題的 Wiki。到研究主題的 Wiki 分頁按「更新 Wiki」，它的論文頁就會出現在這裡。")}</p>`
    : `${own.length ? `<section class="psec"><h3>${T("這篇的論文頁")}</h3><ul class="wblist">${own.map(item).join("")}</ul></section>` : ""}
      ${rest.length ? `<section class="psec"><h3>${T("提到這篇的頁面")}</h3><ul class="wblist">${rest.map(item).join("")}</ul></section>` : ""}`;
}
$("#paperWiki").onclick = async (e) => {
  const b = e.target.closest("button[data-ws]");
  if (!b) return;
  const ws = (await api("/api/workspaces")).find((w) => w.id === b.dataset.ws);
  if (!ws) return;
  await showWs(ws);
  openWikiPage(b.dataset.slug);
};

/* ---------------- 相關論文推薦 ---------------- */
async function loadRelated(url) {
  const ul = $("#relatedList");
  ul.innerHTML = `<li class="muted small">${T("查詢中…")}</li>`;
  let recs;
  try { recs = await api(url); }
  catch (e) { ul.innerHTML = `<li class="err small">${escapeHTML(e.message)}</li>`; return; }
  ul.innerHTML = recs.length ? "" : `<li class="muted small">${T("沒有推薦結果")}</li>`;
  for (const r of recs) {
    const ax = r.externalIds?.ArXiv;
    const li = document.createElement("li");
    const abs = r.abstract || "";
    li.innerHTML = `<a href="${safeUrl(r.url)}" target="_blank" rel="noopener">${escapeHTML(r.title)}</a>
      <div class="small muted">${escapeHTML((r.authors || []).slice(0, 3).map((a) => a.name).join(", "))}${(r.authors || []).length > 3 ? T(" 等") : ""}
        　${r.year ?? ""}${r.venue ? "　" + escapeHTML(r.venue) : ""}　${T`被引用 ${r.citationCount ?? "?"} 次`}</div>
      ${abs ? `<details class="small"><summary>${T("摘要#abstract")}</summary>${escapeHTML(abs)}</details>` : ""}
      <div class="acts">${r.in_library ? `<span class="small muted">${T("✓ 已在論文庫")}</span>`
        : ax ? `<button class="link small" data-ax="${escapeHTML(ax)}">${T`匯入 arXiv:${escapeHTML(ax)}`}</button>` : ""}</div>`;
    const btn = $("[data-ax]", li);
    if (btn) btn.onclick = () => { btn.disabled = true; btn.textContent = T("匯入中…");
      ingest(api("/api/papers/arxiv", { method: "POST", body: { url: ax } })); };
    ul.appendChild(li);
  }
}
$("#btnRelated").onclick = () => S.paper && loadRelated(`/api/papers/${S.paper.id}/related`);
$("#btnRecLib").onclick = () => loadRelated("/api/recommendations");

/** 點引用：除了跳頁，還亮出根據的那一句，整段留淡底；沒把握是哪一句就亮整段。幾秒後淡掉。 */
let sourceSeq = 0, sourceMarks = [];
async function showSource(a) {
  const page = +a.dataset.page - 1, pid = S.paper?.id, seq = ++sourceSeq, box = a.closest("li, p, td") || a.parentElement;
  const r = document.createRange(); r.setStart(box, 0); r.setEndBefore(a);
  // 引用前面的那一句。句點後面接大寫或沒有大小寫的文字才算一句結束（Fig. 3、e.g. 不是）
  let text = r.toString().replace(/p\.\d+(–\d+)?/g, "").split(/[。！？।॥؟۔\n]|[.!?]\s+(?=[\p{Lu}\p{Lo}])/u).filter((t) => /[\p{L}\p{N}].*[\p{L}\p{N}]/u.test(t)).pop()?.trim();
  text ||= box.previousElementSibling?.innerText.replace(/\s+/g, " ").trim();  // 頁碼自己一行：說的是上面那張表
  if (!pid || !text) return;
  const { rects, line = [] } = await api(`/api/papers/${pid}/locate`, { method: "POST", body: { page, text: text.slice(-1500) } }).catch(() => ({ rects: [] }));
  const host = $(`.page[data-page="${page}"]`);
  if (seq !== sourceSeq || S.paper?.id !== pid || !host) return;
  for (const x of sourceMarks) x.replaceWith();  // 上一次亮的先收掉
  if (innerWidth < 700 && rects.length) {  // 手機上一整頁的字太小：放大到這一段剛好放得進畫面
    const s = fitScale(viewerEl.clientWidth - 16, S.paper.page_sizes[page][0] * Math.max(...rects.map((r) => r[2] - r[0])));
    if (S.scale < s) zoom(s / S.scale);
  }
  const put = ([x0, y0, x1, y1], cls) => {
    const d = document.createElement("div"); d.className = `found ${cls}`;
    d.style.cssText = `left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%`;
    d.onanimationend = () => d.replaceWith();
    host.appendChild(d);
    return d;
  };
  sourceMarks = [...rects.map((r) => put(r, line.length ? "faint" : "")), ...mergeRects(line).map((r) => put(r, "line"))];
  // 捲到那一句的高度，左右照整段對齊：手機放大後，對齊句子會切掉半段
  const own = line.length && rects.find(([x0, y0, x1, y1]) => line[0][0] >= x0 - .01 && line[0][0] <= x1 && line[0][1] >= y0 - .01 && line[0][1] <= y1);
  if (own) sourceMarks.unshift(put([own[0], line[0][1], own[2], line[0][3]], "aim"));
  sourceMarks[0]?.scrollIntoView({ block: "center", inline: "center", behavior: calmMotion.matches ? "auto" : "smooth" });
}

/* ---------------- 問這篇論文（「讀懂」分頁底部的聊天） ---------------- */
async function loadChat() {
  if (!S.paper) { $("#chatOut").innerHTML = `<p class="muted">${T("先開啟一篇論文。")}</p>`; return; }
  const out = $("#chatOut"), pid = S.paper.id;
  out.innerHTML = "";
  const msgs = await api(`/api/papers/${pid}/chat`).catch(() => []);
  if (S.paper?.id !== pid) return;  // 等的時候換了論文
  for (const m of msgs) addReceipt(addMsg(m.role, m.content, false), m);
  $("#tab-read").classList.toggle("quiet", !msgs.length);  // 還沒有對話：小標與「清除對話」不出現
  if (!msgs.length) {
    out.innerHTML = `<div class="suggest"><p class="muted small">${T("可以這樣問：")}</p></div>`;
    const qs = await api(`/api/papers/${pid}/suggestions`).catch(() => []);
    const list = qs.length ? qs : [T("這篇的主要貢獻是什麼？"), T("方法的核心步驟有哪些？"), T("實驗結果說明了什麼？")];
    if (S.paper?.id !== pid) return;
    for (const q of list) {
      const b = document.createElement("button");
      b.className = "chip";
      speak(b, q);
      b.textContent = q;
      b.onclick = () => sendChat(q);
      $(".suggest", out)?.appendChild(b);
    }
  }
}

// scroll = false：開論文時載入舊對話，分頁要停在最上面的摘要，不要捲到底
function addMsg(role, text, scroll = true) {
  const d = document.createElement("div");
  d.className = `msg ${role}`;
  if (role === "user") { d.textContent = text; d.dir = "auto"; } else { renderMD(d, text); if (text) addCopy(d, text); }
  $("#chatOut").appendChild(d);
  if (scroll) d.scrollIntoView({ block: "end" });
  return d;
}
/** 回答下面說明這次讀了哪裡；數字對不上的引用標成「待查」。 */
function addReceipt(d, m) {
  if (!m?.read) return;
  const { whole, parts, pages } = m.read, prefs = $$("a.pref", d);
  for (const x of m.doubt) {
    const a = prefs[x.i]; if (!a) continue;
    a.classList.add("doubt");
    a.dataset.tag = T("待查");
    a.title = T`待查：第 ${a.textContent.slice(2)} 頁的文字裡找不到 ${x.nums.join(T("、"))}${x.on.length ? T`，第 ${x.on.join(T("、"))} 頁有` : T("，整篇的文字都沒有，可能來自圖表")}`;
  }
  if (!whole && !parts.length) return;  // 舊的對話沒有記錄
  const p = document.createElement("details"); p.className = "mread";
  p.innerHTML = whole ? `<summary>${T`讀了整篇，${pages} 頁`}</summary>`
    : `<summary>${T`讀了 ${parts.length} 處，全文 ${pages} 頁`}</summary><ul>${parts.map((t) => `<li>${escapeHTML(said(t))}</li>`).join("")}</ul>`;
  if (whole) p.classList.add("flat");
  d.appendChild(p);
}
function addCopy(d, text) {
  const b = document.createElement("button");
  b.className = "icon mcopy";
  b.title = T("複製");
  b.innerHTML = icon("copy");
  b.onclick = () => navigator.clipboard.writeText(text);
  d.appendChild(b);
}

async function sendChat(q) {
  if (!q || !S.paper || S.chatBusy) return;
  S.chatBusy = true;
  $(".suggest", $("#chatOut"))?.remove();
  $("#tab-read").classList.remove("quiet");
  const u = addMsg("user", q), d = addMsg("assistant", "");
  let meta;
  const full = await streamInto(d, `/api/papers/${S.paper.id}/chat`, { question: q, page: S.current }, { wait: 32, onMeta: (m) => { meta = m; }, follow: () => $("#chatOut").lastElementChild.scrollIntoView({ block: "end" }),
    again: () => { if (!S.chatBusy) { u.remove(); d.remove(); sendChat(q); } } });
  if (full) { addCopy(d, full); addReceipt(d, meta); }
  d.scrollIntoView({ block: "end" });
  S.chatBusy = false;
}
$("#chatForm").onsubmit = (e) => {
  e.preventDefault();
  const q = $("#chatInput").value.trim();
  $("#chatInput").value = "";
  sendChat(q);
};
onAskKey($("#chatInput"), () => $("#chatForm").requestSubmit(), false);
// 不用 confirm()：第一下只是「上膛」，三秒內再按一次才真的清除
$("#chatClear").onclick = async (e) => {
  const b = e.currentTarget;
  if (!S.paper) return;
  if (!b.dataset.armed) {
    b.dataset.armed = "1";
    b.textContent = T("再按一次清除");
    setTimeout(() => { delete b.dataset.armed; b.textContent = T("清除對話"); }, 3000);
    return;
  }
  await api(`/api/papers/${S.paper.id}/chat`, { method: "DELETE" });
  delete b.dataset.armed; b.textContent = T("清除對話");
  loadChat();
};

/* ---------------- 畫面切換：登入 / 首頁 / workspace / 閱讀 ---------------- */
// CSS 依 body[data-view] 決定顯示哪一頁（閱讀頁的工具列、側欄等在其他頁都收起來）
const setView = (v) => { document.body.dataset.view = v; };
let workspaces = [], curWs = null;  // curWs = 目前的 workspace；null = 全部論文

/* 登入頁的短句：每 10 秒淡入換一句；第三欄是只在這幾點出現（當地時間，可跨午夜） */
const SAYINGS = [
  [T("燈亮著，就還能再讀一頁。")], [T("夜很長，論文也是；燈先替你點好了。")], [T("把一頁讀懂，比翻過十頁有用。")], [T("字太小的地方，燈會幫你照近一點。")],
  [T("石頭又滾下來了，那就再推一次。")], [T("今天也推到山頂一次就好。")], [T("讀不完的論文，就是那顆石頭；但山頂的風景是真的。")],
  [T("Related work 不會自己寫，但我們可以先讀。")], [T("先讀摘要，不丟臉。")], [T("你下載的論文，總有一天會讀到。")], [T("Reviewer 2 不在這裡，放心讀。")],
  [T("鍥而不舍，金石可鏤。"), T("《荀子》")], [T("業精於勤，荒於嬉。"), T("韓愈")], [T("學而不思則罔，思而不學則殆。"), T("《論語》")],
  [T("讀累了就休息，論文不會跑掉。")], [T("卡住的地方先標起來，明天再看會比較清楚。")], [T("今天讀得少也沒關係，有讀就好。")],
  [T("慢慢來，理解比速度重要。")], [T("你不是一個人在讀，燈陪著你。")],
  [T("喝口水吧，論文不會因為你脫水而變短。")], [T("眼睛說它想看看遠方，不是下一篇 PDF。")], [T("椅子也累了，起來走兩步再回來。")],
  [T("咖啡是燃料，不是正餐。")], [T("讀不懂不一定是你的問題，有些作者自己也沒想清楚。")], [T("第三杯咖啡了？燈都替你擔心。")],
  [T("已經很晚了，這一頁讀完就去睡吧；Reviewer 2 也睡了。"), "", [23, 5]],
  [T("早安，先從一篇摘要開始吧；咖啡可以邊讀邊喝。"), "", [5, 10]],
];
let sayTimer = 0, sayLast = "";
function nextSaying() {
  if (document.body.dataset.view !== "login") { clearInterval(sayTimer); sayTimer = 0; return; }
  const h = new Date().getHours();
  const pool = SAYINGS.filter(([t, , w]) => t !== sayLast && (!w || (w[0] < w[1] ? h >= w[0] && h < w[1] : h >= w[0] || h < w[1])));
  const [text, who] = pool[Math.floor(Math.random() * pool.length)];
  sayLast = text;
  const el = $("#loginSay");
  const set = () => {
    el.textContent = text;
    if (who) el.insertAdjacentHTML("beforeend", `<small>${escapeHTML(who)}</small>`);
    el.classList.remove("fade");
  };
  if (!el.textContent || matchMedia("(prefers-reduced-motion: reduce)").matches) return set();
  el.classList.add("fade");
  setTimeout(set, 900);
}

const LAMP = '<span class="llamp" aria-hidden="true"><i class="f"></i><i class="l"></i></span>';
// expired：用到一半登入失效（401）
async function showLogin(expired = false) {
  setView("login");
  if (!sayTimer) { nextSaying(); sayTimer = setInterval(nextSaying, 10000); }
  const g = $("#userGrid"), note = $("#loginNote");
  g.innerHTML = "";
  note.textContent = "";
  const cfg = await api("/api/auth/config").catch(() => ({ mode: "dev" }));
  $("#appVer").textContent = cfg.version ? `v${cfg.version}` : "";
  if (cfg.mode === "local") {
    return api("/api/me").then(enter).catch((e) => { note.textContent = e.message; });
  }
  if (cfg.mode === "oidc") {  // OIDC：整頁導去登入，回來時後端已建好 session
    const failed = new URLSearchParams(location.search).has("login_error");
    note.textContent = failed ? T("登入沒有完成：請再試一次；若一直失敗，請聯絡管理員確認帳號。")
      : expired ? T("登入已失效，請重新登入。") : "";
    g.innerHTML = `<a class="sso" href="/api/auth/login">${LAMP}${escapeHTML(said(cfg.oidc_label) || T("以 SSO 登入"))}</a>`;
    return;
  }
  if (cfg.mode === "password") {
    let reg = false;
    const drawForm = () => {
      const setup = !!cfg.needs_setup;
      note.textContent = expired ? T("登入已失效，請重新登入。") : "";
      const title = setup ? T("初始化系統管理員") : reg ? T("建立帳號") : T("登入 Lantern");
      g.innerHTML = `<div class="mui"><form class="card lform" id="authForm">
        <header class="card-header"><h3 class="card-title">${title}</h3></header>
        <div class="card-body">
          <label class="field">${T`帳號 ID${setup || reg ? "" : T(" 或 Email")}`}<input class="input" name="username" required autocomplete="username" placeholder="${setup ? "admin" : T("alice 或 email")}"></label>
          ${setup || reg ? `<label class="field">${T("顯示名稱")}<input class="input" name="name" required placeholder="${T("你的名稱")}"></label>
            <label class="field">${T("Email（選填）")}<input class="input" name="email" type="email" autocomplete="email" placeholder="you@example.com"></label>` : ""}
          <label class="field">${T`密碼${setup || reg ? T("（至少 8 碼）") : ""}`}<input class="input" name="password" type="password" required ${setup || reg ? 'minlength="8"' : ""} autocomplete="${setup || reg ? "new-password" : "current-password"}"></label>
          <p class="err small" id="authErr" hidden></p>
        </div>
        <footer class="card-footer">
          <button type="submit" class="btn btn-primary">${setup ? T("建立並登入") : reg ? T("註冊並登入") : T("登入")}</button>
          ${!setup && cfg.allow_signup ? `<button type="button" class="btn btn-quiet btn-sm" id="authToggle">${reg ? T("已有帳號？返回登入") : T("註冊新帳號")}</button>` : ""}
        </footer>
      </form></div>`;
      if ($("#authToggle")) $("#authToggle").onclick = () => { reg = !reg; drawForm(); };
      $("#authForm").onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const body = Object.fromEntries(fd.entries());
        const errEl = $("#authErr");
        errEl.hidden = true;
        try {
          const ep = setup ? "/api/auth/setup" : reg ? "/api/auth/register" : "/api/auth/login";
          enter(await api(ep, { method: "POST", body }));
        } catch (err) {
          errEl.textContent = err.message;
          errEl.hidden = false;
        }
      };
    };
    drawForm();
    return;
  }
  note.textContent = expired ? T("登入已失效，點一下自己的名片重新進入。")
    : T("測試登入：免密碼，點一下名片就進入自己的論文庫。");
  try {
    const users = await api("/api/auth/users");
    g.innerHTML = users.length
      ? '<div class="cards users">' + users.map((u) => `<button class="card" data-id="${escapeHTML(u.id)}"><span class="uinit">${escapeHTML([...u.name][0])}</span>
          <span class="cname">${escapeHTML(u.name)}</span></button>`).join("") + "</div>"
      : `<p class="cards-empty">${T("沒有可登入的測試使用者（請在 .env 設定 TEST_USERS）。")}</p>`;
  } catch (e) {
    g.innerHTML = `<p class="cards-empty err">${T`讀不到使用者清單：${escapeHTML(e.message)}`}</p>`;
  }
  $$("#userGrid .card").forEach((b) => (b.onclick = async () =>
    enter(await api("/api/auth/login", { method: "POST", body: { user_id: b.dataset.id } }))));
}

let meLlm = null;
function syncLlmHints() {
  const showHint = !!meLlm && !meLlm.llm_configured;
  $$(".llm-hint").forEach((el) => (el.hidden = !showHint));
  const localMode = meLlm?.auth_mode === "local";
  $("#btnLogout").hidden = localMode;
  $("#btnReport").hidden = localMode;
  $("#setPwSec").hidden = meLlm?.auth_mode !== "password";
  // 個人版：模型設定只在後台一處
  $("#setLlmBox").hidden = localMode;
  $("#setLlmLocal").hidden = !localMode;
}
/* ---------------- 語言（docs/languages.md）：介面存在這台瀏覽器；回答和翻譯的語言存在伺服器 ---------------- */
const langName = (n) => n.replace(/\s*[（(].*/, "");  // 繁體中文（台灣用語）→ 繁體中文
/** 現在這種語言的代碼；清單外的（以前自己打的）回空字串。 */
const langCode = () => Object.keys(meLlm?.langs || {}).find((c) => meLlm.langs[c] === meLlm.target_lang) || "";
function fillLangs() {
  Object.assign($("#langNow"), { textContent: meLlm ? langName(meLlm.target_lang) : UI === "en" ? "English" : "中文", lang: meLlm ? langCode() : "" });
  $("#langHead").hidden = !meLlm;  // 還沒登入：只能換介面
  if (!meLlm) return;
  const now = meLlm.target_lang, opt = (n, c = "") => `<option value="${escapeHTML(n)}" lang="${c}">${escapeHTML(langName(n))}</option>`;
  const all = Object.entries(meLlm.langs).map(([c, n]) => opt(n, c)).join("") + (langCode() ? "" : opt(now));
  $("#langList").innerHTML = Object.entries(meLlm.langs).map(([c, n]) => `<button type="button" lang="${c}" data-name="${escapeHTML(n)}" aria-pressed="${n === now}">${escapeHTML(langName(n))}</button>`).join("");
  $("#setLang").innerHTML = `<option value="">${meLlm.lang_picked ? T("自動") : T`自動：${langName(now)}`}</option>${all}`;
  $("#setLang").value = meLlm.lang_picked ? now : "";
}
async function pickLang(name) {
  const want = S.trWant, was = meLlm.target_lang;
  S.trWant = "";
  try { meLlm = await api("/api/me/llm", { method: "PUT", body: { target_lang: name } }); }
  catch (e) { toast(`<span class="err">${T`沒有存成：${escapeHTML(e.message)}`}</span>`); }
  fillLangs();
  if (!S.paper || document.body.dataset.view !== "reader" || meLlm.target_lang === was) return;
  const pid = S.paper.id;
  S.trCtl?.abort();
  S.tr = {}; S.amap = {}; S.trQueue = [];
  $$("#pages .trLayer").forEach((l) => { l.innerHTML = ""; });
  if (want) { $(".toast")?.remove(); setTrMode(want); }  // 問過「要翻成哪種語言」，選好了
  else if (S.trMode !== "off") { queueTranslation(S.current, true); S.pages.forEach((pg, i) => pg.rendered && queueTranslation(i)); }
  else toast(`<span>${T`換成${escapeHTML(langName(meLlm.target_lang))}了，之後的回答和翻譯都用它`}</span>`);
  const p = await api(`/api/papers/${pid}`);  // 每種語言各有一份摘要
  if (S.paper?.id !== pid) return;
  S.paper.summary = p.summary;
  drawSummary();
  if (!$("#chatOut .msg")) loadChat();  // 建議問題也換
}
$("#setLang").onchange = (e) => pickLang(e.target.value);
$("#langList").onclick = (e) => { const b = e.target.closest("button"); if (b) { $("#langBox").open = false; pickLang(b.dataset.name); } };
const setUi = (v) => { store.set("lantern.ui", v); location.reload(); };
for (const b of $$("#uiSeg button")) { b.ariaPressed = b.dataset.ui === UI; b.onclick = () => b.dataset.ui !== UI && setUi(b.dataset.ui); }
fillLangs();
$("#setUi").value = UI;
$("#setUi").onchange = (e) => setUi(e.target.value);

async function refreshMeLlm() {
  meLlm = await api("/api/me/llm").catch(() => null);
  syncLlmHints();
  fillLangs();
  return meLlm;
}

async function enter(user) {
  $("#userName").textContent = user.name;
  $("#userInit").textContent = [...user.name][0];
  $("#btnConsole").hidden = !user.admin;
  await refreshMeLlm();
  const [id, p, aid] = location.hash.slice(1).split("/");
  if (id) openAt(id, +(p || "").slice(1), aid).catch(showHome); else showHome();
}

/** 深連結 #<pid>/p<n>/<aid>（匯出的筆記用）：開論文、跳到第 n 頁（從 1 起）、閃一下那則標註。只有 #<pid> 就只開論文。 */
async function openAt(pid, page, aid) {
  if (S.paper?.id !== pid || document.body.dataset.view !== "reader") {
    await openPaper(pid);
    if (page) await new Promise((r) => setTimeout(r, 300));  // 同 openCite：等頁面排好再跳
  }
  if (page) goToPage(page - 1, /^\w+$/.test(aid || "") ? aid : undefined);  // aid 會進 CSS 選擇器，只收英數
}
addEventListener("hashchange", () => {
  const [id, p, aid] = location.hash.slice(1).split("/");
  if (id && document.body.dataset.view && document.body.dataset.view !== "login") openAt(id, +(p || "").slice(1), aid).catch(() => {});
});

/** 「3 天前」「昨天」這類相對時間（首頁卡片）。 */
const RTF = new Intl.RelativeTimeFormat(LOCALE, { numeric: "auto" });
function ago(t) {
  const s = Date.now() / 1000 - t;
  for (const [u, n] of [["year", 31536000], ["month", 2592000], ["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60]])
    if (s >= n) return RTF.format(-Math.floor(s / n), u);
  return T("剛剛");
}
/** 顯示方式的切換鈕：選了就換 target 的 data-mode（樣式全在 style.css），記在這台瀏覽器。 */
function viewSwitch(seg, target, key, def) {
  const set = (m) => {
    target.dataset.mode = m;
    $$("button", seg).forEach((b) => { b.classList.toggle("on", b.dataset.m === m); b.setAttribute("aria-pressed", b.dataset.m === m); });
  };
  seg.onclick = (e) => { const m = e.target.closest("button")?.dataset.m; if (m) { set(m); store.set(key, m); } };
  const saved = store.get(key, def);
  set($(`button[data-m="${saved}"]`, seg) ? saved : def);
}
viewSwitch($("#homeMode"), $("#homeView"), "lantern.homeMode", "lit");
viewSwitch($("#wsMode"), $("#wsPapers"), "lantern.wsMode", "list");
/** 作者、出處、年份。伺服器用中文標點接好的，英文介面換成半形。 */
const by = (p) => (UI === "en" ? p.byline.replace(/ 等(?=，|$)/, " et al.").replace("，", ", ") : p.byline);
const thumbURL = (pid, big) => `/api/papers/${encodeURIComponent(pid)}/thumb.png${big ? "?big=1" : ""}`;
/** 首頁的紙堆：最上面是最新 3 篇的首頁，下面露出的紙邊跟篇數一樣多（--n，最多 12），所以論文多的主題看起來就比較厚。
 *  w = {id, name, count, recent, updated, tags}；沒有論文時是一張空白的紙框。 */
function tile(w) {
  const sheets = (w.recent || []).slice(0, 3).reverse().map((pid, i, a) =>
    `<img class="sheet s${a.length - 1 - i}" src="${thumbURL(pid)}" alt="" loading="lazy">`).join("");
  const meta = w.count ? T`${w.count} 篇${w.updated ? T`，${ago(w.updated)}更新` : ""}` : T("還沒有論文");
  return `<button class="pile" data-id="${escapeHTML(w.id)}">
  <span class="cstack${w.count ? "" : " bare"}" style="--n:${Math.min(w.count || 0, 12)}" aria-hidden="true">${sheets}</span>
  <span class="cname">${escapeHTML(w.name)}</span><span class="ccount">${meta}</span>
  ${w.tags?.length ? `<span class="ctags">${w.tags.map((t) => `#${escapeHTML(t)}`).join(" ")}</span>` : ""}</button>`;
}
/** 「全部論文」的卡片資料：從已載入的論文庫算（後端只替研究主題算）。 */
function allTile() {
  const by = [...library].sort((a, b) => b.created - a.created), cnt = {};
  library.forEach((p) => p.tags.forEach((t) => (cnt[t] = (cnt[t] || 0) + 1)));
  return { id: "", name: T("全部論文"), count: library.length, recent: by.slice(0, 3).map((p) => p.id),
           updated: by[0]?.created, tags: Object.keys(cnt).sort((a, b) => cnt[b] - cnt[a]).slice(0, 2) };
}
/** 燈下的那一頁：最近加入的論文；論文庫是空的就換成休息的薛西弗斯。 */
function renderLit() {
  const p = library.reduce((m, x) => (!m || x.created > m.created ? x : m), null);
  $("#homeLit").innerHTML = `<div class="hcone" aria-hidden="true"></div><div class="lhang" aria-hidden="true"><div class="lchain"></div><span class="lamp3 pendant"><i class="b"></i><i class="f"></i><i class="l"></i></span></div>` + (p
    ? `<div class="hpaper" aria-hidden="true"><img src="${thumbURL(p.id, true)}" alt=""></div>
      <div class="hcap"><span class="small muted">${T("最近加入")}</span><h3>${escapeHTML(p.title || p.filename)}</h3>
        ${p.byline ? `<p class="small muted">${escapeHTML(by(p))}</p>` : ""}<button class="primary" data-id="${escapeHTML(p.id)}">${T("開始讀")}</button></div>`
    : `<div class="hcap bare">${sisyphus("rest", 240)}<h3>${T("桌上還沒有論文")}</h3><p class="small muted">${T("打開「全部論文」，上傳 PDF 或匯入 arXiv")}</p></div>`);
}

async function showHome() {
  setView("home");
  history.replaceState(null, "", location.pathname);
  [workspaces] = await Promise.all([api("/api/workspaces"), loadLibrary()]);
  $("#wsGrid").innerHTML = tile(allTile()) + workspaces.map((w) => tile(w)).join("");
  renderLit();
}
$("#homeLit").onclick = (e) => { const b = e.target.closest("button[data-id]"); if (b) openPaper(b.dataset.id); };
$("#wsGrid").onclick = (e) => {
  const b = e.target.closest("button.pile");
  if (b) showWs(workspaces.find((w) => w.id === b.dataset.id) || null);
};
$("#wsNew").onclick = async (e) => {
  const name = await inlineInput(e.currentTarget, T("新研究主題的名稱"), "", T("例如：RAG、待讀"));
  if (name) showWs(await api("/api/workspaces", { method: "POST", body: { name } }));
};

async function showWs(ws = curWs) {
  $("#wsMore").open = false;
  if (ws?.id !== curWs?.id) { wsTab = "papers"; wikiSlug = null; $("#wikiProg").textContent = ""; $("#wikiBar").hidden = true; }
  curWs = ws;
  setView("ws");
  $("#wsTitle").textContent = ws ? ws.name : T("全部論文");
  $$("#wsView .ws-only").forEach((b) => (b.hidden = !ws));
  $("#wsStatus").textContent = "";
  setWsTab(ws ? wsTab : "papers");
  await renderWsCards(ws);
}

/** 只重畫論文卡片（背景取書目的輪詢也走這裡，不動分頁、Wiki、上傳狀態）。 */
async function renderWsCards(ws) {
  wsPaperList = ws ? await api(`/api/papers?workspace=${encodeURIComponent(ws.id)}`) : (await loadLibrary(), library);
  wsPaperFor = ws?.id ?? null;
  // 正在寫備註或看引用時不重畫，免得打到一半被洗掉；關掉編輯器／對話框時會用最新清單重畫
  if (!cardsBusy()) paintWsCards();
  if (ws && wsTab === "ask") restoreAsk();  // 選論文的清單跟著更新
  // 有論文還在背景取書目：過幾秒再刷新，直到都跑完或離開這頁
  if (wsPaperList.some((p) => p.fetching_bib)) setTimeout(() => {
    if (document.body.dataset.view === "ws" && curWs === ws) renderWsCards(ws);
  }, 4000);
}
const cardsBusy = () => !!$("#wsPapers .cnote-ed, #wsPapers [data-armed]") || $("#citeDlg").open;

// 排序在前端做（清單已經抓回來了）；同分時用加入時間新→舊
// added：加入這個研究主題的時間（全部論文 = 上傳時間），重複上傳加進來的舊論文也排最前面
const SORTS = {
  new: (a, b) => b.added - a.added,
  old: (a, b) => a.added - b.added,
  title: (a, b) => (a.title || a.filename).localeCompare(b.title || b.filename, "zh-Hant", { sensitivity: "base" }) || b.created - a.created,
  star: (a, b) => !!b.starred - !!a.starred || b.created - a.created,
  // 沒年份當 -∞ 排最後；兩篇都沒有會得 NaN，落到加入時間
  year: (a, b) => (b.year ?? -Infinity) - (a.year ?? -Infinity) || b.created - a.created,
};
let wsSort = store.get("lantern.wsSort", "new");
if (!SORTS[wsSort]) wsSort = "new";
$("#wsSort").value = wsSort;
$("#wsSort").onchange = (e) => { wsSort = e.target.value; store.set("lantern.wsSort", wsSort); paintWsCards(); };

/** 用 wsPaperList 畫卡片；focusId + sel 指定重畫後焦點放回哪顆按鈕。 */
function paintWsCards(focusId, sel) {
  const del = curWs ? T("移出這個研究主題（論文本身保留）") : T("刪除這篇論文");
  const html = [...wsPaperList].sort(SORTS[wsSort]).map((p) => `<div class="card${p.starred ? " starred" : ""}${p.fetching_bib ? " busy" : ""}" data-id="${escapeHTML(p.id)}">
      <img class="cthumb" src="${thumbURL(p.id)}" alt="" loading="lazy">
      <div class="cbody">
      <button class="copen">${escapeHTML(p.title || p.filename)}</button>
      ${p.byline ? `<span class="cby">${escapeHTML(by(p))}</span>` : ""}
      ${p.fetching_bib ? `<span class="cstage">${T("取得書目中")}</span>` : ""}
      ${p.tags.length ? `<div class="ptags">${p.tags.map((t) => `#${escapeHTML(t)}`).join(" ")}</div>` : ""}
      ${p.note ? `<p class="cnote">${escapeHTML(p.note)}</p>` : ""}</div>
      <span class="cring">${trRing(p)}</span><span class="ccount" title="${T`${fmtDate(p.created)} 加入`}">${new Date(p.created * 1000).toLocaleDateString(LOCALE)}</span>
      <span class="cacts">
        <button class="cact cnote-btn" aria-expanded="false" title="${p.note ? T("編輯備註") : T("寫備註")}"><svg aria-hidden="true"><use href="#i-pen"/></svg>${T("備註")}</button>
        <button class="cact ccite" aria-haspopup="dialog" title="${T("複製引用格式")}"><svg aria-hidden="true"><use href="#i-quote"/></svg>${T("引用#cite")}</button>
        <button class="cact cstar" aria-pressed="${!!p.starred}" aria-label="${T("星號")}" title="${p.starred ? T("取消星號") : T("加星號")}"><svg aria-hidden="true"><use href="#i-star"/></svg></button>
        <button class="cact cdel" title="${del}" aria-label="${del}"><svg aria-hidden="true"><use href="#i-close"/></svg></button></span></div>`);
  const box = $("#wsPapers");
  if (!html.length) box.innerHTML = `<p class="cards-empty">${sisyphus("rest", 240, "wm")}<span>${curWs ? T("這個研究主題還沒有論文：上傳 PDF、匯入 arXiv，或加入既有論文。") : T("還沒有論文：上傳 PDF 或匯入 arXiv 開始。")}</span></p>`;
  else patchCards(box, html);
  if (focusId) $(`#wsPapers .card[data-id="${CSS.escape(focusId)}"] ${sel}`)?.focus();
}
/** 背景輪詢每 4 秒重畫一次：整片 innerHTML 會讓縮圖重新載入閃一下、進度圈的動畫接不上。
 *  只換內容有變的卡片，沒變的原地不動；換掉的卡片沿用原本的縮圖元素。 */
const cardHTML = new WeakMap();
function patchCards(box, html) {
  const old = new Map($$(".card[data-id]", box).map((c) => [c.dataset.id, c]));
  const next = html.map((h) => {
    const t = document.createElement("template");
    t.innerHTML = h.trim();
    const c = t.content.firstElementChild, o = old.get(c.dataset.id);
    if (o && cardHTML.get(o) === h) return o;
    cardHTML.set(c, h);
    if (o) $(".cthumb", c).replaceWith($(".cthumb", o));
    return c;
  });
  const cur = [...box.children];
  if (cur.length === next.length && cur.every((c, i) => old.get(next[i].dataset.id) === c)) {
    next.forEach((c, i) => { if (c !== cur[i]) cur[i].replaceWith(c); });  // 順序沒變：只換有變的那幾張
  } else box.replaceChildren(...next);
}
const cardPaper = (id) => wsPaperList.find((x) => x.id === id);
// 回傳 {tags, note, starred}；寫回目前清單裡那一筆（輪詢可能已經換掉清單物件）
const patchPaper = async (id, body) => Object.assign(cardPaper(id) || {}, await api(`/api/papers/${id}`, { method: "PATCH", body }));

/** 在卡片裡展開備註編輯框：失焦或 Ctrl+Enter 存，Esc 放棄。 */
function openNote(card, p) {
  const ta = document.createElement("textarea");
  ta.className = "cnote-ed"; ta.rows = 4; ta.value = p.note || "";
  ta.placeholder = T("寫下這篇的重點或待辦…");
  ta.setAttribute("aria-label", T`《${p.title || p.filename}》的備註（Ctrl+Enter 儲存，Esc 取消）`);
  const old = card.querySelector(".cnote");
  old ? old.replaceWith(ta) : card.querySelector(".cbody").append(ta);
  card.querySelector(".cnote-btn").setAttribute("aria-expanded", "true");
  ta.focus();
  let done = false;
  ta.onblur = async () => {
    if (done) return;
    done = true;
    const note = ta.value.trim();
    try {
      if (note !== (cardPaper(p.id)?.note || "")) await patchPaper(p.id, { note });
      paintWsCards(p.id, ".cnote-btn");
    } catch (err) {  // 存失敗：留著編輯框和內容，再點進去、離開就會重試
      done = false;
      card.querySelector(".cerr")?.remove();
      ta.insertAdjacentHTML("afterend", `<p class="cerr" role="alert">${T`備註沒存到：${escapeHTML(err.message)}`}</p>`);
    }
  };
  ta.onkeydown = (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ta.blur(); }
    else if (e.key === "Escape") { e.stopPropagation(); done = true; paintWsCards(p.id, ".cnote-btn"); }
  };
}

/** 對照翻譯的進度圈（只有圈，不顯示數字）；還沒翻過的論文不畫。 */
function trRing(p) {
  if (!p.tr_done) return "";
  const pct = Math.round(100 * Math.min(1, p.tr_done / (p.tr_total || 1)));
  return `<svg class="tr-ring${pct >= 100 ? " done" : ""}" viewBox="0 0 20 20" role="img" aria-label="${T`對照翻譯 ${pct}%`}">
    <circle cx="10" cy="10" r="8"/><circle class="fill" cx="10" cy="10" r="8" pathLength="100" stroke-dasharray="${pct} 100"/></svg>`;
}
$("#wsPapers").onclick = async (e) => {
  const card = e.target.closest(".card");
  const id = card?.dataset.id;
  if (!id || e.target.closest(".cnote-ed")) return;
  if (e.target.closest(".cstar")) {
    try { await patchPaper(id, { starred: !cardPaper(id)?.starred }); }
    catch (err) { $("#wsStatus").textContent = T`星號沒存到：${err.message}`; return; }
    return paintWsCards(id, ".cstar");
  }
  if (e.target.closest(".cnote-btn")) return card.querySelector(".cnote-ed")?.focus() ?? openNote(card, cardPaper(id));
  if (e.target.closest(".ccite")) return openCiteDlg(cardPaper(id));
  const del = e.target.closest(".cdel");
  if (!del) return openPaper(id);
  if (!armDelete(del)) return;
  try { await api(curWs ? `/api/workspaces/${curWs.id}/papers/${id}` : `/api/papers/${id}`, { method: "DELETE" }); }
  catch (err) { $("#wsStatus").textContent = T`${curWs ? T("移出") : T("刪除")}失敗：${err.message}`; return; }
  delete del.dataset.armed;  // 還上膛的按鈕會讓 cardsBusy() 擋掉重畫，刪掉的卡片就留在畫面上
  showWs();
};

/* 引用對話框：GET /api/papers/{pid}/cite，第一次比較慢（後端要去查書目） */
const CITE_STYLES = [["apa", "APA 7"], ["ieee", "IEEE"], ["mla", "MLA 9"], ["bibtex", "BibTeX"]];
let citePid = null, citeStyles = {};
async function openCiteDlg(p) {
  citePid = p.id; citeStyles = {};
  $("#citePaper").textContent = p.title || p.filename;
  $("#citeBody").innerHTML = `<p class="muted small">${T("正在取得書目資料…第一次會花幾秒。")}</p>`;
  $("#citeDlg").showModal();
  try {
    const { styles } = await api(`/api/papers/${p.id}/cite`);
    if (citePid !== p.id) return;
    citeStyles = styles;
    $("#citeBody").innerHTML = CITE_STYLES.filter(([k]) => styles[k]).map(([k, name]) => `<section class="cstyle" data-k="${k}">
        <div class="chead"><span>${name}</span><button type="button" class="btn btn-sm ccopy" data-k="${k}"><svg class="icon" aria-hidden="true"><use href="#i-copy-16"/></svg><span>${T("複製")}</span></button></div>
        <pre>${escapeHTML(styles[k])}</pre></section>`).join("")
      || `<p class="muted small">${T("這篇論文的書目資料不夠，產生不了引用。")}</p>`;
  } catch (err) {
    if (citePid === p.id) $("#citeBody").innerHTML = `<p class="err small">${T`取不到書目資料：${escapeHTML(err.message)}`}</p>`;
  }
}
$("#citeBody").onclick = async (e) => {
  const b = e.target.closest(".ccopy");
  if (!b) return;
  const label = b.querySelector("span");
  try { await navigator.clipboard.writeText(citeStyles[b.dataset.k]); label.textContent = T("已複製"); }
  catch { label.textContent = T("無法複製，請手動選取"); }
  clearTimeout(b._t); b._t = setTimeout(() => (label.textContent = T("複製")), 2000);
};
$("#citeClose").onclick = () => $("#citeDlg").close();
// 開著時輪詢沒重畫卡片：關掉後補畫，焦點回到「引用」鈕
$("#citeDlg").onclose = () => { const id = citePid; citePid = null; paintWsCards(id, ".ccite"); };

/* ---------------- Workspace Wiki（docs/wiki.md） ---------------- */
let wsTab = "papers", wsPaperList = [], wsPaperFor = null, wikiSlug = null, wikiBusy = false;

function setWsTab(t) {
  wsTab = t;
  $$("#wsTabs button").forEach((b) => b.setAttribute("aria-pressed", b.dataset.tab === t));
  $("#wsPapers").hidden = $("#wsSort").hidden = $("#wsMode").hidden = t !== "papers";
  $("#wsWiki").hidden = t !== "wiki";
  $("#wsAsk").hidden = t !== "ask";
  if (t === "ask") loadAsk();
  if (t === "wiki") return loadWiki();
}
$("#wsTabs").onclick = (e) => {
  const b = e.target.closest("button[data-tab]");
  if (b && b.dataset.tab !== wsTab) setWsTab(b.dataset.tab);
};

// 論文短標題：取冒號前那段（「BERT: Pre-training…」→「BERT」），太長就截斷
const shortTitle = (t) => { t = String(t).split(/[:：]/)[0].trim(); return t.length > 26 ? t.slice(0, 24) + "…" : t; };

/** [[paper:pid#pN@aid]] 的晶片（Wiki、筆記預覽、筆記編輯器共用）：短標題 + 頁碼，點了 openAt。 */
function citeChip(pid, page, aid) {
  const p = wsPaperList.find((x) => x.id === pid) || library.find((x) => x.id === pid) || (S.paper?.id === pid && S.paper);
  const full = p ? p.title || p.filename : T("論文");
  return `<button class="wcite" data-pid="${escapeHTML(pid)}" data-page="${page}"${aid ? ` data-aid="${aid}"` : ""} title="${T`${escapeHTML(full)}，第 ${page} 頁`}"
    aria-label="${T`開啟《${escapeHTML(full)}》第 ${page} 頁`}">${document.body.dataset.view !== "reader" ? `${citeNo.get(pid) || "＋"}:` : S.paper?.id === pid ? "" : `${escapeHTML(shortTitle(full))} `}p.${page}</button>`;
}

/** 把 [[slug|字]]、[[paper:pid#pN]] 換成自己產生的標記；先用佔位字串躲過 marked / DOMPurify，所有內容都 escape。 */
function renderWiki(el, md) {
  const out = [];
  const text = md.replace(/\[\[([^\]|\n]+)(?:\|([^\]\n]+))?\]\]/g, (_, target, label) => {
    target = target.trim();
    const c = /^paper:([^#\s]+)#p(\d+)(?:@(\w+))?$/.exec(target);  // @aid：筆記裡的標註錨點
    if (c) {
      out.push(citeChip(c[1], c[2], c[3]));
    } else {
      out.push(`<a class="wref" href="#" data-slug="${escapeHTML(target)}">${escapeHTML(label?.trim() || target)}</a>`);
    }
    return `@@WL${out.length - 1}@@`;
  });
  renderMD(el, text);
  el.innerHTML = el.innerHTML.replace(/@@WL(\d+)@@/g, (_, i) => out[i]);
}

let citeNo = new Map();  // 目前這頁 Wiki 的號碼：編輯時引用寫成「1:p.2」，和看的時候一樣
/** Wiki 與問答的出處：內文只留一個上標小號碼（一篇論文一號），頁尾列出每個號碼是哪篇、哪幾頁。 */
function renderCited(el, md, shared) {
  renderWiki(el, md);
  const src = shared || new Map();
  for (const c of $$(".wcite", el)) {
    const { pid, page } = c.dataset;
    if (!src.has(pid)) src.set(pid, { n: src.size + 1, title: c.title.replace(/，第 \d+ 頁$/, ""), pages: new Set() });
    const s = src.get(pid), before = c.previousSibling, gap = before?.nodeType === 3 && !before.data.trim();
    s.pages.add(+page);
    const last = gap ? before.previousSibling : before;
    if (last?.classList?.contains("wnum") && last.dataset.pid === pid) {  // 緊接著同一篇的另一頁：併成一個號碼
      last.dataset.pages += `,${page}`; if (gap) before.remove(); c.remove(); continue;
    }
    if (before?.nodeType === 3) before.data = before.data.replace(/\s+$/, "");  // 號碼貼著前一個字
    // 用 span 不用 button：瀏覽器把 button 當成一塊圖，前後都會斷行，標點就跑到下一行開頭
    const n = Object.assign(document.createElement("span"), { className: last?.classList?.contains("wnum") ? "wnum more" : "wnum", textContent: s.n, tabIndex: 0 });
    Object.assign(n.dataset, c.dataset, { pages: page });
    n.setAttribute("role", "button"); n.setAttribute("aria-label", T`出處 ${s.n}：${s.title}，第 ${page} 頁`);
    c.replaceWith(n);
    if (n.previousSibling?.nodeType === 3) n.previousSibling.data += "\u2060";  // 號碼也不要自己跑到下一行（word joiner，看不見）
  }
  for (const p of $$("p", el)) if (p.children.length && !p.textContent.replace(/[\d\s,\u2060]/g, "") && [...p.children].every((x) => x.matches(".wnum"))) { p.className = "wonly"; p.prepend(T("出處 ")); }
  if (shared) return;
  if (el.closest("#wikiPage")) citeNo = new Map([...src].map(([pid, s]) => [pid, s.n]));
  if (src.size) el.insertAdjacentHTML("beforeend", `<section class="srcs" aria-label="${T("出處")}"><h4>${T("出處")}</h4><ol>${[...src].map(([pid, s]) =>
    `<li value="${s.n}"><span class="st">${escapeHTML(s.title)}</span> <span class="sp">${[...s.pages].sort((a, b) => a - b).map((p) =>
      `<button class="spage" data-pid="${escapeHTML(pid)}" data-page="${p}" aria-label="${T`第 ${p} 頁`}">p.${p}</button>`).join("")}</span></li>`).join("")}</ol></section>`);
}
// 滑過或聚焦號碼：說是哪一篇、哪幾頁；移到小卡上可以點頁碼
const srcTip = $("#srcTip");
let tipTimer = 0;
function showTip(n) {
  clearTimeout(tipTimer);
  const p = [...wsPaperList, ...library].find((x) => x.id === n.dataset.pid), pages = n.dataset.pages.split(",");
  srcTip.innerHTML = `<b>${escapeHTML(p?.title || p?.filename || T("論文"))}</b><span>${pages.map((p) => `<button class="spage" data-pid="${escapeHTML(n.dataset.pid)}" data-page="${p}">${T`第 ${p} 頁`}</button>`).join("")}</span>`;
  srcTip.hidden = false;
  const r = n.getBoundingClientRect(), t = srcTip.getBoundingClientRect();
  srcTip.style.left = `${Math.max(8, Math.min(innerWidth - t.width - 8, r.left + r.width / 2 - t.width / 2))}px`;
  srcTip.style.top = `${r.top - t.height - 8 > 8 ? r.top - t.height - 8 : r.bottom + 8}px`;
}
const hideTip = () => { clearTimeout(tipTimer); tipTimer = setTimeout(() => { srcTip.hidden = true; }, 180); };
for (const [on, off] of [["pointerover", "pointerout"], ["focusin", "focusout"]]) {
  document.addEventListener(on, (e) => { const n = e.target.closest?.(".wnum"); if (n) showTip(n); else if (e.target.closest?.("#srcTip")) clearTimeout(tipTimer); });
  document.addEventListener(off, (e) => { if (e.target.closest?.(".wnum, #srcTip")) hideTip(); });
}
// 觸控沒有滑過：點號碼先看是哪篇，再從小卡選頁
document.addEventListener("click", (e) => { const n = e.target.closest(".wnum"); if (n && matchMedia("(hover: none)").matches) { e.stopPropagation(); showTip(n); } }, true);
document.addEventListener("keydown", (e) => { if ((e.key === "Enter" || e.key === " ") && e.target.matches?.(".wnum")) { e.preventDefault(); e.target.click(); } });
srcTip.onclick = (e) => { const b = e.target.closest(".spage"); if (b) { srcTip.hidden = true; openCite(b); } };

/** keep：Wiki 更新跑完時用；正在改這一頁就只換左欄，不把編輯中的內容洗掉。 */
async function loadWiki(keep = false) {
  const ws = curWs, page = $("#wikiPage");
  let w;
  try {
    w = await api(`/api/workspaces/${ws.id}/wiki`);
  } catch (e) {
    page.innerHTML = `<p class="cards-empty err">${T`讀不到這個研究主題的 Wiki：${escapeHTML(e.message)}`}</p>`;
    return;
  }
  if (curWs?.id !== ws.id) return;
  $("#wikiPending").textContent = w.pending ? T`${w.pending} 篇論文待整理` : w.pages.length ? T("所有論文都已整理") : "";
  $("#wikiUpdate").disabled = wikiBusy || !w.pending;
  if (w.running && !wikiBusy) $("#wikiUpdate").onclick();  // 重新整理前已在跑：接回進度
  drawWikiList(w.pages);
  if (!w.pages.length) {
    page.innerHTML = `<div class="wempty">${sisyphus("rest", 240, "wm")}<h3>${T("這個研究主題還沒有 Wiki")}</h3>
      <p>${T("按「更新 Wiki」，Lantern 會逐篇讀過這裡的論文，為每篇寫一頁重點，把反覆出現的方法、概念與資料集整理成跨論文的條目，最後寫一頁總覽串起全部。")}</p>
      <p>${T("每個說法都標著出處，點一下就回到論文的那一頁。之後加入新論文再按一次，只會整理新的那幾篇。")}</p>
      ${w.pending ? "" : `<p>${T("先到「論文」分頁加入論文，才有東西可以整理。")}</p>`}</div>`;
    return;
  }
  if (keep && (page.matches(".editing, .diffing") || $("#wikiAsk")?.childElementCount)) return;
  await showWikiPage(w.pages.some((p) => p.slug === wikiSlug) ? wikiSlug : w.pages[0].slug);
}

/** Wiki 標題拆成 [主標, 原文]。模型常寫成「Genetic gain（遺傳增益）與育種方程式」，中文句子被拆開；
 *  有中文名稱就中文在前：[遺傳增益與育種方程式, Genetic gain]。SAM、GrabCut 這種專有名稱維持原樣。拆不出來就整個當主標。 */
function splitTitle(t) {
  const zh = (s) => /[\u4e00-\u9fff]/.test(s), m = /^([^（(]+?)\s*[（(]([^（()）]+)[)）]\s*(.*)$/.exec(t.trim());
  if (!m) return [t, ""];
  const [, a, inner, rest] = m, parts = inner.split(/[,，、;；]\s*/).filter(Boolean), named = parts.filter(zh), abbr = parts.filter((x) => !zh(x));
  if (zh(a)) return zh(inner) ? [t, ""] : [a + rest, inner];  // 已經是「中文（原文）」
  if (/^\S*(?:[a-z0-9-][A-Z]|[A-Z]{2})\S*$/.test(a)) return rest ? [t, ""] : [a, inner];  // GrabCut、MAS-YOLO、CLIP：名字本身就是主標
  if (named.length !== 1 || (parts.length > 2 && /[a-z]/i.test(named[0]))) return rest || named.length ? [t, ""] : [a, inner];
  return [named[0] + rest, abbr.length ? `${a}（${abbr.join("，")}）` : a];
}
const wikiName = (t, mark = "") => { const [main, sub] = splitTitle(t); return `${escapeHTML(main)}${mark}${sub ? `<small>${escapeHTML(sub)}</small>` : ""}`; };
// 中文名稱在前（照筆畫），英文名稱在後（照字母），不要混著排
const byStroke = new Intl.Collator("zh-Hant-TW-u-co-stroke"), isZh = (p) => /^[\u4e00-\u9fff]/.test(splitTitle(p.title)[0]);
const byName = (a, b) => isZh(b) - isZh(a) || byStroke.compare(splitTitle(a.title)[0], splitTitle(b.title)[0]);
let wikiPages = [];
function drawWikiList(pages = wikiPages) {
  wikiPages = pages;
  const q = $("#wikiFind").value.trim().toLowerCase(), row = (p) => `<li><button class="witem${p.slug === "index" ? " home" : ""}" data-slug="${escapeHTML(p.slug)}"${p.slug === wikiSlug ? ' aria-current="page"' : ""}>${wikiName(p.title, p.edited ? `<i class="wed" title="${T("你改過這一頁")}"></i>` : "")}</button></li>`;
  const hit = pages.filter((p) => !q || p.title.toLowerCase().includes(q)), home = hit.filter((p) => p.slug === "index");
  const paper = hit.filter((p) => p.slug.startsWith("paper-")).sort(byName), idea = hit.filter((p) => p.slug !== "index" && !p.slug.startsWith("paper-")).sort(byName);
  $("#wikiFind").hidden = pages.length < 9;
  $("#wikiList").innerHTML = [["", home], [T("概念與方法"), idea], [T("論文"), paper]].filter(([, x]) => x.length).map(([t, x]) =>
    `${t ? `<h3>${t}<span>${x.length}</span></h3>` : ""}<ul>${x.map(row).join("")}</ul>`).join("") || `<p class="muted small">${T("沒有符合的頁面。")}</p>`;
}
$("#wikiFind").oninput = () => drawWikiList();

async function showWikiPage(slug) {
  const ws = curWs, page = $("#wikiPage");
  let p;
  try {
    p = await api(`/api/workspaces/${ws.id}/wiki/${encodeURIComponent(slug)}`);
  } catch (e) {
    page.innerHTML = `<p class="cards-empty err">${T`開不了「${escapeHTML(slug)}」這一頁：${escapeHTML(e.message)}`}</p>`;
    return;
  }
  if (curWs?.id !== ws.id) return;
  wikiSlug = slug;
  $$("#wikiList .witem").forEach((b) => (b.dataset.slug === slug ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  p.body = noTitle(p.markdown || "", p);
  drawWikiPage(p);
}
/** 模型照規定在第一行寫「# 頁名」：頁首已經有了，拿掉。使用者自己寫的只在和標題同名時拿掉。 */
const noTitle = (md, p) => md.replace(/^\s*#\s+(.+)(\n|$)/, (m, t) => (!p.edited || t.trim() === p.title.trim() ? "" : m));
const wikiURL = (p, tail = "") => `/api/workspaces/${curWs.id}/wiki/${encodeURIComponent(p.slug)}${tail}`;
/** 存一頁。伺服器那份比較新（Wiki 更新或別的分頁改過）就不存，回 false；再存一次會用這份，被換掉的留在歷史版本。 */
async function saveWikiPage(p, title, markdown) {
  const r = await reach(wikiURL(p), { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, markdown, base: p.updated }) });
  const out = await r.json().catch(() => ({}));
  if (r.status === 409 && out.updated) { p.updated = out.updated; return false; }
  if (!r.ok) throw new Error(typeof out.detail === "string" ? said(out.detail) : T("沒有存成"));
  loadWiki();  // 左欄的標題和「改過」記號也要換
  return true;
}
const WIKI_CLASH = T("這一頁剛剛在別的地方更新過。再按一次會用你這份，原本那份留在歷史版本。");
/** 平常看的樣子：標題右邊三個動作（編輯、請 AI 改、更多）。 */
function drawWikiPage(p) {
  const page = $("#wikiPage"), can = p.slug !== "index";
  page.className = "wpage";
  page.innerHTML = `<header class="whead"><h1 class="wtitle" tabindex="-1">${wikiName(p.title)}</h1>
      <div class="wtools"><button data-w="edit">${icon("pen")}${T("編輯")}</button><button data-w="ai">${T("請 AI 改")}</button><details class="mnu"><summary aria-label="${T("這一頁的其他動作")}" title="${T("其他動作")}">${icon("more")}</summary>
        <div class="menu"><button data-w="history">${T("歷史版本")}</button>${can ? `<button data-w="delete">${T("刪除這一頁")}</button>` : ""}</div></details></div></header>
    <div id="wikiAsk"></div><div class="wbody"></div>
    <p class="wmeta">${p.edited ? T`你在 ${fmtDate(p.edited)} 改過，更新 Wiki 時不會動你寫的，${can ? T("新論文的重點接在最後面") : T("也不會重寫")}` : T`更新於 ${fmtDate(p.updated)}`}${p.sources?.length ? T`，整理自 ${p.sources.length} 篇論文` : ""}</p>`;
  renderCited($(".wbody", page), p.body);
  $(".whead", page).onclick = async (e) => {
    const b = e.target.closest("[data-w]"), w = b?.dataset.w;
    if (w === "edit") editWikiPage(p);
    if (w === "ai") askWikiAI(p);
    if (w === "history") { $(".mnu", page).open = false; showWikiHistory(p); }
    if (w === "delete" && armDelete(b)) {
      try { await api(wikiURL(p), { method: "DELETE" }); store.del(wikiDraft(p)); await loadWiki(); focusWikiTitle(); }
      catch (err) { $("#wikiAsk").innerHTML = `<p class="err">${T`沒有刪掉：${escapeHTML(err.message)}`}</p>`; }
    }
  };
}
const wikiDraft = (p) => `lantern.wiki.${curWs.id}.${p.slug}`;
/** 就地編輯：同一張紙，同一套編輯器（筆記用的那個）。沒存就離開的內容留在這台電腦，下次編輯接著寫。 */
async function editWikiPage(p, text) {
  const page = $("#wikiPage"), kit = await cmKit(), key = wikiDraft(p), left = text === undefined ? store.get(key, "") : "";
  if (wikiSlug !== p.slug) return;  // 等編輯器載入的時候換頁了
  page.className = "wpage editing";
  page.innerHTML = `<header class="whead"><input class="wtitle" id="wikiTitle" aria-label="${T("標題")}" value="${escapeHTML(p.title)}">
      <div class="wtools"><button data-w="cancel">${T("取消")}</button><button data-w="save" class="primary">${T("儲存")}</button></div></header>
    <p class="whint" role="status">${left ? T("接著上次沒存的內容，按「取消」就丟掉。") : T("可以用 Markdown。「1:p.2」是出處，刪掉就沒有了。")}</p><div class="cmdoc wbody"></div>`;
  const view = kit.mount($(".cmdoc", page), left || (text ?? p.body), T("這一頁的內容"), (md) => store.set(key, md));
  view.focus();
  $(".whead", page).onclick = async (e) => {
    const b = e.target.closest("[data-w]"), w = b?.dataset.w, md = view.state.doc.toString(), title = $("#wikiTitle").value.trim() || p.title;
    if (w === "cancel" && (md === p.body || armDelete(b))) { store.del(key); drawWikiPage(p); }
    if (w === "save") {
      b.disabled = true;
      try {
        if (await saveWikiPage(p, title, md === p.body ? p.markdown : md)) store.del(key);  // 只改標題：內容原封不動送回去
        else { $(".whint", page).textContent = WIKI_CLASH; b.disabled = false; }
      } catch (err) { $(".whint", page).innerHTML = `<span class="err">${T`沒有存成：${escapeHTML(err.message)}。內容還在這裡。`}</span>`; b.disabled = false; }
    }
  };
}
/** 請 AI 改：挑一個常用的，或自己寫。改完先看差在哪，按「採用」才存。 */
const WIKI_ASKS = [T("精簡一半"), T("寫得更白話"), T("加一張比較表"), T("補上各論文的限制")];
function askWikiAI(p) {
  const box = $("#wikiAsk");
  box.innerHTML = `<form class="waiform"><div class="waichips">${WIKI_ASKS.map((t) => `<button type="button">${t}</button>`).join("")}</div>
    <div class="wairow"><input aria-label="${T("想怎麼改")}" placeholder="${T("或直接寫想怎麼改，例如：以育種的角度重寫背景")}"><button class="primary">${T("改寫")}</button><button type="button" class="link" data-x>${T("取消")}</button></div></form>`;
  const f = $("form", box), input = $("input", f);
  input.focus();
  $("[data-x]", f).onclick = () => { box.innerHTML = ""; };
  $(".waichips", f).onclick = (e) => { if (e.target.tagName === "BUTTON") { input.value = e.target.textContent; f.requestSubmit(); } };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const want = input.value.trim();
    if (!want) return;
    box.innerHTML = `<p class="waiwait" role="status">${sisyphus("push", 32)}<span>${T("改寫中…通常不到一分鐘")}</span><button type="button" class="link">${T("不等了")}</button></p>`;
    const wait = box.firstChild, ctl = new AbortController();
    $("button", wait).onclick = () => { box.innerHTML = ""; ctl.abort(); };
    const onWait = (w) => { $("span:not([class])", wait).textContent = w === "queue" ? T("排隊中，輪到你就開始") : T("改寫中…通常不到一分鐘"); };
    try {
      const md = (await stream(wikiURL(p, "/revise"), { body: { instruction: want }, signal: ctl.signal, onWait }, () => {})).replace(/^\s*```(?:markdown|md)?\s*\n([\s\S]*?)```\s*$/, "$1");
      if (wait.isConnected) showWikiDiff(p, noTitle(md, {}).trim(), want);  // 換頁、開始編輯或按了不等：結果就不要了
    } catch (err) {
      if (!wait.isConnected) return;
      box.replaceChildren(f);  // 想怎麼改還留在框裡，直接再按一次
      f.insertAdjacentHTML("beforeend", `<p class="err small" role="alert">${T`沒有改成：${escapeHTML(err.message)}`}</p>`);
    }
  };
}
/** 一段一段比：沒變的照舊，刪掉的淡掉加刪除線，新的有底色。 */
function diffBlocks(a, b) {
  const cut = (x) => x.split(/\n{2,}/).map((t) => t.replace(/^\n+|\s+$/g, "")).filter((t) => t.trim()), A = cut(a), B = cut(b), L = Array.from({ length: A.length + 1 }, () => new Uint16Array(B.length + 1));
  for (let i = A.length - 1; i >= 0; i--) for (let j = B.length - 1; j >= 0; j--) L[i][j] = A[i] === B[j] ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out = [];
  for (let i = 0, j = 0; i < A.length || j < B.length;) {
    if (i < A.length && j < B.length && A[i] === B[j]) { out.push(["", A[i++]]); j++; }
    else if (i < A.length && (j >= B.length || L[i + 1][j] >= L[i][j + 1])) out.push(["del", A[i++]]);
    else out.push(["ins", B[j++]]);
  }
  return out;
}
/** 把 md 和現在的內容比給人看；回傳改了幾段。 */
function drawDiff(p, md) {
  const page = $("#wikiPage"), parts = diffBlocks(p.body, md), body = $(".wbody", page), src = new Map(), count = (x) => parts.filter(([k]) => k === x).length;
  page.className = "wpage diffing";
  body.innerHTML = "";
  for (const [k, t] of parts) { const d = document.createElement("div"); if (k) d.className = `df ${k}`; renderCited(d, t, src); body.append(d); }
  return Math.max(count("del"), count("ins"));
}
function showWikiDiff(p, md, want) {
  const n = drawDiff(p, md);
  $("#wikiAsk").innerHTML = `<div class="waibar"><span role="status">${T`依「${escapeHTML(want)}」${n ? T`改了 ${n} 段，還沒存` : T("看過，沒有要改的地方")}`}</span><span><button data-d="no">${n ? T("不用") : T("知道了")}</button>${n ? `<button data-d="edit">${T("再自己改")}</button><button data-d="yes" class="primary">${T("採用")}</button>` : ""}</span></div>`;
  $("#wikiAsk .waibar").onclick = async (e) => {
    const d = e.target.closest("[data-d]")?.dataset.d, say = $("#wikiAsk [role=status]");
    if (d === "no") drawWikiPage(p);
    if (d === "edit") editWikiPage(p, md);
    if (d === "yes") try { if (!await saveWikiPage(p, p.title, md)) say.textContent = WIKI_CLASH; } catch (err) { say.innerHTML = `<span class="err">${T`沒有存成：${escapeHTML(err.message)}`}</span>`; }
  };
}
/** 歷史版本：選一份，看換回去會變成怎樣，再決定。 */
async function showWikiHistory(p) {
  const box = $("#wikiAsk");
  let vs;
  try { vs = await api(wikiURL(p, "/versions")); } catch (err) { box.innerHTML = `<p class="err">${T`讀不到歷史版本：${escapeHTML(err.message)}`}</p>`; return; }
  if (!box.isConnected) return;
  if (!vs.length) { box.innerHTML = `<p class="waiwait">${T("還沒有以前的版本。之後每次改動，換掉的那份都會留在這裡。")}</p>`; return; }
  box.innerHTML = `<div class="waibar"><label>${T("換回")} <select aria-label="${T("選一個以前的版本")}">${vs.map((v) => `<option value="${v.id}">${T`${fmtDate(v.saved)}，${v.mine ? T("你改的") : T("AI 整理的")}`}</option>`).join("")}</select></label>
    <span><button data-d="no">${T("關閉")}</button><button data-d="yes" class="primary">${T("換回這一版")}</button></span></div>`;
  const pick = $("select", box), draw = () => { const v = vs.find((x) => x.id === +pick.value); drawDiff(p, noTitle(v.markdown, { title: v.title, edited: v.mine })); };
  pick.onchange = draw; draw();
  $(".waibar", box).onclick = async (e) => {
    const d = e.target.closest("[data-d]")?.dataset.d;
    if (d === "no") drawWikiPage(p);
    if (d === "yes") try { await api(wikiURL(p, `/versions/${pick.value}/restore`), { method: "POST" }); await loadWiki(); } catch (err) { box.insertAdjacentHTML("beforeend", `<p class="err">${T`沒有換回去：${escapeHTML(err.message)}`}</p>`); }
  };
}
/* 整理方式：每個研究主題各自一份（docs/wiki.md） */
const howParts = () => $$("#howParts input"), setHowLen = (v) => $$("#howLen button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.v === v)));
$("#wikiHow").onclick = async () => {
  const r = await api(`/api/workspaces/${curWs.id}/wiki-rules`);
  setHowLen(r.length);
  howParts().forEach((x) => { x.checked = r.parts.includes(x.value); });
  $("#howNote").value = r.note; $("#howAuto").checked = r.auto; $("#howMsg").textContent = "";
  $("#howDlg").showModal();
};
$("#howClose").onclick = $("#howCancel").onclick = () => $("#howDlg").close();
$("#howLen").onclick = (e) => { const b = e.target.closest("[data-v]"); if (b) setHowLen(b.dataset.v); };
$("#howForm").onsubmit = async (e) => {
  e.preventDefault();
  const parts = howParts().filter((x) => x.checked).map((x) => x.value);
  if (!parts.length) { $("#howMsg").textContent = T("至少留一個段落。"); return; }
  try {
    await api(`/api/workspaces/${curWs.id}/wiki-rules`, { method: "PUT", body: { length: $('#howLen [aria-pressed="true"]').dataset.v, parts, note: $("#howNote").value.trim(), auto: $("#howAuto").checked } });
    $("#howDlg").close();
    toast(`<span>${T("整理方式存好了，之後整理新論文時套用")}</span>`);
  } catch (err) { $("#howMsg").textContent = T`沒有存成：${err.message}`; }
};

function focusWikiTitle() {
  const h = $("#wikiPage .wtitle");
  if (h) { h.focus({ preventScroll: true }); if (h.getBoundingClientRect().top < 60) h.scrollIntoView({ block: "start" }); }
}
/** 從 Wiki 以外的地方（問答、閱讀頁）跳到目前 workspace 的某一頁 Wiki。 */
async function openWikiPage(slug) {
  wikiSlug = slug;
  await setWsTab("wiki");
  focusWikiTitle();
}
/** Wiki 頁與問答共用：點引用標記就開論文跳到那一頁。 */
async function openCite(c) {
  try {
    await openPaper(c.dataset.pid);
    setTimeout(() => goToPage(+c.dataset.page - 1), 300);  // 同搜尋結果：等頁面排好再跳
  } catch (err) {
    showWs();
    $("#wsStatus").innerHTML = `<span class="err">${T`開不了這篇論文：${escapeHTML(err.message)}（可能已經被刪除）`}</span>`;
  }
}
$("#wsWiki").onclick = async (e) => {
  const l = e.target.closest("[data-slug]");
  if (l) {
    e.preventDefault();
    await showWikiPage(l.dataset.slug);
    focusWikiTitle();
    return;
  }
  const c = e.target.closest(".wcite, .wnum, .spage");
  if (c) openCite(c);
};

/* ---------------- Wiki 問答（docs/wiki.md 第二階段） ---------------- */
let askBusy = false, askOn = new Set();  // askOn：只看這幾篇；空的＝這個主題的全部論文（新加的也算進來）
const askKey = () => `lantern.ask.${curWs.id}`;
function drawAskPapers() {
  const all = wsPaperList, q = $("#askFind").value.trim().toLowerCase(), n = askOn.size;
  $("#askFind").hidden = all.length < 9;
  $("#askPapers").classList.toggle("some", n > 0);
  $("#askPapers").innerHTML = all.filter((p) => !q || `${p.title} ${p.byline || ""}`.toLowerCase().includes(q)).map((p) => {
    const on = askOn.has(p.id), t = escapeHTML(p.title || p.filename);
    return `<li><button type="button" data-id="${p.id}" aria-pressed="${on}" title="${on ? T("不看這篇") : n ? T("這篇也看") : T("只看這篇")}"><img src="${thumbURL(p.id)}" alt="" loading="lazy"><span><b>${t}</b>${p.byline ? `<small>${escapeHTML(by(p))}</small>` : ""}</span>${on ? icon("close") : ""}</button></li>`; }).join("");
  $("#askCount").textContent = n ? T`只看 ${n} 篇` : T`看全部 ${all.length} 篇`;
  $("#askAll").hidden = !n; $("#askHint").hidden = n > 0;
  $("#askScope").hidden = !n;
  $("#askScope").innerHTML = n ? `${T`只看${titled(all.filter((p) => askOn.has(p.id)).slice(0, 2).map((p) => p.title || p.filename))}${n > 2 ? T`等 ${n} 篇` : ""}`}<button type="button" class="link small" id="askReset">${T("看全部")}</button>` : "";
  store.set(askKey(), JSON.stringify([...askOn]));
}
$("#askPapers").onclick = (e) => {
  const id = e.target.closest("[data-id]")?.dataset.id; if (!id) return;
  if (!askOn.delete(id)) askOn.add(id);
  drawAskPapers(); $(`#askPapers [data-id="${id}"]`)?.focus();
};
$("#askFind").oninput = drawAskPapers;
$("#askAll").onclick = () => { askOn.clear(); drawAskPapers(); };
$("#askScope").onclick = (e) => { if (e.target.id === "askReset") { askOn.clear(); drawAskPapers(); $("#qaInput").focus(); } };
/** 《甲》《乙》；英文是 “A”, “B”。 */
const titled = (list) => list.map((t) => T`《${escapeHTML(shortTitle(t))}》`).join(UI === "en" ? ", " : "");
const askPapers = () => (askOn.size ? [...askOn] : null);

/** 上次選的論文；清單還沒讀到（剛切換主題）就先不動，renderWsCards 讀到會再叫一次。 */
function restoreAsk() {
  if (wsPaperFor !== curWs?.id) return;
  askOn = new Set(JSON.parse(store.get(askKey(), "[]")).filter((id) => wsPaperList.some((p) => p.id === id)));
  drawAskPapers();
}

let askLoading = false;  // 紀錄還沒載完就先別送：載完會重畫，新問題會不見
async function loadAsk() {
  const ws = curWs, out = $("#askOut");
  let msgs, w;
  askLoading = true;
  try {
    [msgs, w] = await Promise.all([api(`/api/workspaces/${ws.id}/ask`), api(`/api/workspaces/${ws.id}/wiki`)]);
  } catch (e) {
    out.innerHTML = `<p class="cards-empty err">${T`讀不到問答紀錄：${escapeHTML(e.message)}`}</p>`;
    return;
  } finally { askLoading = false; }
  if (curWs?.id !== ws.id) return;
  out.innerHTML = "";
  restoreAsk();
  let q = "";
  for (const m of msgs) {
    if (m.role === "user") q = m.content;
    addAsk(m.role, m.content, q, m.id, m.papers);
  }
  $$("#askOut .qitem").slice(0, -1).forEach((d) => { d.open = false; });  // 只打開最近一題
  const empty = !w.pages.length;
  $("#qaInput").disabled = $("#qaForm button").disabled = empty;
  $("#askClear").hidden = !msgs.length;
  if (empty) out.insertAdjacentHTML("beforeend", `<div class="wempty qempty"><h3>${T("先有 Wiki，才能問")}</h3>
    <p>${T("問答會先查這個研究主題的 Wiki 再回答。現在還沒有任何 Wiki 頁：到 Wiki 分頁按「更新 Wiki」，整理好就能回來問。")}</p>
    <button class="tool" data-go="wiki">${T("到 Wiki 分頁")}</button></div>`);
}

/** 一則問答：問題是可收合的條目標題（<details>），回答是一張羊皮紙放在同一個條目裡；
 *  q 是回答前那個問題（存成 Wiki 頁要一起送）；id 是問題在伺服器上的編號（刪單題用）。 */
function addAsk(role, text, q, id, papers) {
  if (role === "user") {
    const item = document.createElement("details");
    item.className = "qitem";
    item.open = true;
    if (id) item.dataset.id = id;
    item.innerHTML = `<summary class="qa user"><span class="qtext"></span><button class="qdel" type="button" aria-label="${T("刪除這一題")}"><svg aria-hidden="true"><use href="#i-close"/></svg></button></summary>`;
    $(".qtext", item).textContent = text;
    if (papers?.length) item.insertAdjacentHTML("beforeend", `<p class="qfrom">${T`只看${titled(papers.map((x) => wsPaperList.find((p) => p.id === x)?.title || T("已刪除的論文")))}`}</p>`);
    $("#askOut").appendChild(item);
    return item.firstChild;
  }
  const d = document.createElement("div");
  d.className = `qa ${role}`;
  d.innerHTML = '<div class="wbody qbody" aria-live="polite"></div>';
  renderCited(d.firstChild, text);
  if (text) addSave(d, q, text);
  ($("#askOut > .qitem:last-of-type") || $("#askOut")).appendChild(d);
  return d;
}

function addSave(d, question, answer) {
  const f = document.createElement("div");
  f.className = "qsave";
  f.innerHTML = `<button class="qsavebtn">${T("存成 Wiki 頁")}</button><span class="qstat" role="status"></span>`;
  const b = f.firstChild, st = f.lastChild, ws = curWs;
  b.onclick = async () => {
    b.disabled = true;
    st.textContent = T("整理成 Wiki 頁中…");
    try {
      const p = await api(`/api/workspaces/${ws.id}/ask/save`, { method: "POST", body: { question, answer } });
      b.remove();
      st.innerHTML = `${T("已存成 Wiki 頁")}<a class="wref" href="#" data-slug="${escapeHTML(p.slug)}">${escapeHTML(p.title)}</a>`;
      $("a", st).focus();
    } catch (e) {
      b.disabled = false;
      st.innerHTML = `<span class="err">${T`沒有存成：${escapeHTML(e.message)}`}</span>`;
    }
  };
  d.appendChild(f);
}

async function sendAsk(q, papers = askPapers()) {
  const ws = curWs;
  askBusy = true;
  $("#askClear").hidden = false;
  const head = addAsk("user", q, "", null, papers);
  const follow = () => head.scrollIntoView({ block: "start", behavior: "smooth" });
  follow();
  const d = addAsk("assistant", ""), body = d.firstChild;
  const full = await streamInto(body, `/api/workspaces/${ws.id}/ask`, { question: q, papers }, { wait: 32, draw: renderCited, follow,
    again: () => { if (!askBusy) { head.parentElement.remove(); sendAsk(q, papers); } } });
  if (full) addSave(d, q, full);
  askBusy = false;
  // 串流不回編號：再查一次，拿最新那則問題的 id，這題才能單獨刪（沒答完的也可以）
  const last = await api(`/api/workspaces/${ws.id}/ask`).then((ms) => ms.findLast((m) => m.role === "user"), () => null);
  if (last) head.parentElement.dataset.id = last.id;
}
$("#qaForm").onsubmit = (e) => {
  e.preventDefault();
  const q = $("#qaInput").value.trim();
  if (!q || askBusy || askLoading) return;
  $("#qaInput").value = "";
  sendAsk(q);
};
onAskKey($("#qaInput"), () => $("#qaForm").requestSubmit(), false);
$("#askClear").onclick = async (e) => {
  if (!armDelete(e.currentTarget)) return;
  await api(`/api/workspaces/${curWs.id}/ask`, { method: "DELETE" });
  loadAsk();
};
$("#wsAsk").onclick = async (e) => {
  const del = e.target.closest(".qdel");
  if (del) {  // 在 summary 裡：不要觸發收合
    e.preventDefault();
    const item = del.closest(".qitem");
    if (!armDelete(del)) return;
    try {
      await api(`/api/workspaces/${curWs.id}/ask/${item.dataset.id}`, { method: "DELETE" });
      item.remove();
      if (!$("#askOut .qitem")) $("#askClear").hidden = true;
    } catch (err) {
      del.textContent = T("刪不掉");
    }
    return;
  }
  if (e.target.closest("[data-go]")) return setWsTab("wiki");
  const l = e.target.closest("a[data-slug]");
  if (l) { e.preventDefault(); return openWikiPage(l.dataset.slug); }
  const c = e.target.closest(".wcite, .wnum, .spage");
  if (c) openCite(c);
};

$("#wikiUpdate").onclick = async () => {
  const ws = curWs, prog = $("#wikiProg"), bar = $("#wikiBar");
  const here = () => curWs?.id === ws.id;
  wikiBusy = true;
  $("#wikiUpdate").disabled = true;
  // 推石動畫只建一次，之後只換文字（重建會讓動畫跳回第一格）
  prog.innerHTML = `<span class="sis-line">${sisyphus("push", 48)}<span class="wmsg">${T("開始整理…")}</span></span>`;
  bar.removeAttribute("value"); bar.hidden = false;
  try {
    await stream(`/api/workspaces/${ws.id}/wiki/update`, {}, (_, t) => {
      let m;
      try { m = JSON.parse(t); } catch { m = { msg: t }; }
      if (!here()) return;
      const msg = $(".wmsg", prog);
      (msg || prog).textContent = said(m.msg || "");
      bar.hidden = false;
      if (m.total) { bar.max = m.total; bar.value = m.done || 0; }
    });
    if (here()) prog.innerHTML = `<span class="sis-line">${sisyphus("summit", 48)}${T("Wiki 已更新。")}</span>`;
  } catch (e) {
    if (here()) prog.innerHTML = `<span class="sis-line">${sisyphus("fall", 48)}<span class="err">${T`更新沒有完成：${escapeHTML(e.message)}。已整理好的論文會保留，再按一次「更新 Wiki」只做剩下的。`}</span></span>`;
  }
  wikiBusy = false;
  bar.hidden = true;
  if (here() && wsTab === "wiki") loadWiki(true);
};

$("#wsUpload").onclick = () => $("#wsFile").click();
$("#wsFile").onchange = (e) => {
  const f = e.target.files[0];
  e.target.value = "";  // 同一個檔案再選一次也要觸發
  if (f) uploadFile(f, curWs?.id, $("#wsStatus"));
};
$("#wsArxiv").onclick = async (e) => {
  const url = await inlineInput(e.currentTarget, T("arXiv 編號或 PDF 網址"), "", T("arXiv 編號或 PDF 網址"));
  if (url) importArxiv(url, curWs?.id, $("#wsStatus"));
};
$("#wsAdd").onclick = async () => {
  const inWs = new Set($$("#wsPapers .card").map((c) => c.dataset.id));
  await loadLibrary();
  const rest = library.filter((p) => !inWs.has(p.id));
  $("#addList").innerHTML = rest.map((p) => `<li><button class="aitem" data-id="${escapeHTML(p.id)}">${escapeHTML(p.title || p.filename)}</button></li>`).join("")
    || `<li class="muted small">${T("所有論文都已經在這個研究主題裡了。")}</li>`;
  $("#addDlg").showModal();
};
$("#addList").onclick = async (e) => {
  const b = e.target.closest("button[data-id]");
  if (!b) return;
  await api(`/api/workspaces/${curWs.id}/papers`, { method: "POST", body: { paper_id: b.dataset.id } });
  b.closest("li").remove();  // 對話框不關，可以連續加好幾篇
  showWs();
};
$("#addClose").onclick = () => $("#addDlg").close();
$("#wsRename").onclick = async (e) => {
  const name = await inlineInput(e.currentTarget, T("研究主題名稱"), curWs.name);
  if (name && name !== curWs.name) showWs(await api(`/api/workspaces/${curWs.id}`, { method: "PATCH", body: { name } }));
};
$("#wsDelete").onclick = async (e) => {
  if (!armDelete(e.currentTarget)) return;
  await api(`/api/workspaces/${curWs.id}`, { method: "DELETE" });
  showHome();
};
$("#wsBack").onclick = showHome;
$("#btnHome").onclick = () => showWs(S.fromWs || null);

/** 就地輸入框（取代 prompt()）：暫時換掉 anchor 按鈕。Enter 確認、Esc 或離開取消；回傳去掉空白的值，取消回 null。 */
function inlineInput(anchor, label, value = "", placeholder = "") {
  return new Promise((resolve) => {
    const inp = document.createElement("input");
    inp.className = "inline-in";
    inp.value = value;
    inp.placeholder = placeholder;
    inp.setAttribute("aria-label", T`${label}（Enter 確認，Esc 取消）`);
    anchor.hidden = true;
    anchor.after(inp);
    inp.focus();
    inp.select();
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      inp.remove();
      anchor.hidden = false;
      if (v === null) anchor.focus();  // 取消：焦點回到原按鈕
      resolve(v);
    };
    inp.onkeydown = (e) => {
      if (e.isComposing) return;
      if (e.key === "Enter") { e.preventDefault(); finish(inp.value.trim() || null); }
      else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(null); }
    };
    inp.onblur = () => finish(null);
  });
}

// 刪除一律按兩下（不用 confirm()）：第一下按鈕變朱色、換成一句俚語提醒刪了救不回來，3 秒內再按才刪
const DELETE_IDIOMS = [T("覆水難收，再按一次"), T("潑出去的水收不回來"), T("一去不復返，確定？"), T("船過水無痕，真的要刪？"), T("此去無回頭，再按一次")];
let idiomTurn = 0;
/** 回傳 true = 已上膛的第二下，該刪了；false = 第一下，只上膛。 */
function armDelete(b) {
  if (b.dataset.armed) return true;
  const html = b.innerHTML, label = b.getAttribute("aria-label"), msg = DELETE_IDIOMS[idiomTurn++ % DELETE_IDIOMS.length];
  b.dataset.armed = "1";
  b.textContent = msg;
  if (label) b.setAttribute("aria-label", msg);
  setTimeout(() => {
    delete b.dataset.armed;
    b.innerHTML = html;
    if (label) b.setAttribute("aria-label", label);
  }, 3000);
  return false;
}
// 收合選單（帳號、研究主題的其他動作、快捷鍵）：點外面或按 Esc 收起；改名、刪除要在選單裡接著操作，所以點選單內不自動收
addEventListener("pointerdown", (e) => $$("details:is(.mnu, .keys)[open]").forEach((d) => d.contains(e.target) || (d.open = false)));
addEventListener("keydown", (e) => { if (e.key === "Escape") $$("details:is(.mnu, .keys)[open]").forEach((d) => { d.open = false; $("summary", d).focus(); }); });
$("#userBox .menu").onclick = () => { $("#userBox").open = false; };
// 主題：自動（跟系統）→ 淺色 → 深色；<head> 裡的小段程式在畫面出來前就套用
const THEMES = { auto: T("自動（跟隨系統）"), light: T("淺色"), dark: T("深色") };
function setTheme(t) {
  if (t === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  store.set("lantern.theme", t);
  const keys = Object.keys(THEMES), next = keys[(keys.indexOf(t) + 1) % keys.length];
  const b = $("#btnTheme"), label = T`主題：${THEMES[t]}。按一下改成${THEMES[next]}`;
  b.innerHTML = `<svg aria-hidden="true"><use href="#i-theme-${t}"/></svg>`;
  b.setAttribute("aria-label", label);
  b.title = label;
}
setTheme(store.get("lantern.theme", "auto") in THEMES ? store.get("lantern.theme", "auto") : "auto");
$("#btnTheme").onclick = () => {
  const keys = Object.keys(THEMES), cur = document.documentElement.dataset.theme || "auto";
  setTheme(keys[(keys.indexOf(cur) + 1) % keys.length]);
};
$("#btnSettings").onclick = openSettings;
$$(".open-llm-set").forEach((b) => (b.onclick = () => (meLlm?.auth_mode === "local" ? (location.href = "/console/#models") : openSettings())));

function fillPresets(sel, presets, current) {
  sel.innerHTML = `<option value="">${T("（沿用 / 自訂）")}</option>` +
    (presets || []).map((p) => `<option value="${escapeHTML(p.id)}">${escapeHTML(said(p.label))}</option>`).join("");
  sel.value = current || "";
}

function renderTestResult(box, res) {
  if (!res) { box.innerHTML = ""; return; }
  if (res.mock) { box.innerHTML = `<p class="ok">${T("MOCK 模式正常運作中。")}</p>`; return; }
  const rows = Object.entries(res).filter(([k, v]) => v && typeof v === "object" && ("ok" in v || "skipped" in v || "same_as" in v));
  box.innerHTML = `<table><thead><tr><th>${T("角色")}</th><th>${T("模型")}</th><th>${T("狀態")}</th></tr></thead><tbody>${rows.map(([k, v]) => {
    const st = v.same_as ? `<span class="muted">${T`同 ${escapeHTML(v.same_as)}`}</span>`
      : v.skipped ? `<span class="muted">${escapeHTML(v.skipped)}</span>`
      : v.ok ? `<span class="ok">${T("正常")}</span>${v.reply ? ` <span class="muted small">(${escapeHTML(v.reply)})</span>` : ""}${v.dim ? ` <span class="muted small">(${v.dim}d)</span>` : ""}`
      : `<span class="err">${escapeHTML(said(v.error) || T("失敗"))}</span>`;
    return `<tr><td>${escapeHTML(TASK_NAMES[k] || k)}</td><td>${escapeHTML(v.model || "—")}</td><td>${st}</td></tr>`;
  }).join("")}</tbody></table>`;
}

function syncUserKeyUI() {
  if (!meLlm) return;
  const isLocal = meLlm.auth_mode === "local";
  const canByok = meLlm.allow_user_keys || meLlm.is_admin;
  const enabled = isLocal ? true : $("#setLlmEnabled").checked;
  $("#setByokRow").hidden = isLocal || !canByok;
  $("#setLlmManaged").hidden = canByok;
  if (!canByok) $("#setLlmManaged").textContent = T("目前由管理員統一提供模型與金鑰。");
  const lockModel = !canByok || (!isLocal && !enabled);
  $$("#setLlmFields input, #setLlmFields select, #setClearKey, #setAdvBox input, #setAdvBox select").forEach((el) => {
    el.disabled = lockModel;
  });
  const presetObj = (meLlm.presets || []).find((p) => p.id === $("#setPreset").value);
  $("#setBaseUrlWrap").hidden = presetObj?.provider === "anthropic";
}

function paintMeLlm(data) {
  meLlm = data;
  syncLlmHints();
  fillLangs();
  const ul = data.llm || {}, eff = data.effective || {};
  const srcName = { user: T("個人設定"), system: T("站點系統設定"), env: T("環境預設") }[eff.source] || eff.source;
  $("#setLlmEff").textContent = eff.llm_configured
    ? T`目前使用（${srcName}）：${eff.provider} / ${eff.model || "—"}`
    : T("目前尚未設定可用模型與金鑰。");
  fillPresets($("#setPreset"), data.presets, ul.preset);
  $("#setLlmEnabled").checked = data.auth_mode === "local" ? true : !!ul.enabled;
  $("#setBaseUrl").value = ul.base_url || (data.auth_mode === "local" ? eff.base_url || "" : "");
  const key = ul.provider === "anthropic" ? (ul.anthropic_api_key || ul.api_key || "") : (ul.api_key || "");
  $("#setApiKey").value = "";
  $("#setApiKey").dataset.cleared = "";
  $("#setApiKey").placeholder = (ul.has_api_key || ul.has_anthropic_api_key)
    ? T`已設定（${key}），留空保留舊金鑰` : T("sk-... 或 EMPTY（本機免金鑰）");
  $("#setModel").value = ul.model || (data.auth_mode === "local" ? eff.model || "" : "");
  $("#setFastModel").value = ul.fast_model || "";
  $("#setVlmModel").value = ul.vlm_model || "";
  $("#setEmbedModel").value = ul.embed_model || "";
  $("#setCtxTokens").value = ul.context_tokens || eff.context_tokens || 65536;
  $("#setConcurrency").value = ul.concurrency || 4;
  $("#setReasoning").value = ul.reasoning || "auto";
  $("#setS2Key").value = "";
  $("#setS2Key").placeholder = data.has_s2_api_key ? T`已設定（${data.s2_api_key}）` : T("選填，避免推薦限流");
  $("#setLlmMsg").textContent = "";
  $("#setLlmTestOut").innerHTML = "";
  syncUserKeyUI();
}

async function openSettings() {
  const [llmData, st] = await Promise.all([api("/api/me/llm"), api("/api/me/settings")]);
  paintMeLlm(llmData);
  $("#setTrack").checked = st.track_reading;
  $("#uPwRow").hidden = $("#setPwSec").hidden;
  $("#uLlm").textContent = ($("#setLlmEff").textContent.split("/").pop() || "").trim();
  setUserView("home");
  $("#setDlg").showModal();
  drawWeek();
}

$("#setPreset").onchange = () => {
  const p = (meLlm?.presets || []).find((x) => x.id === $("#setPreset").value);
  if (p) {
    $("#setBaseUrl").value = p.base_url || "";
    if (p.default_model) $("#setModel").value = p.default_model;
    if (p.fast_model !== undefined) $("#setFastModel").value = p.fast_model || "";
    if (p.context_tokens) $("#setCtxTokens").value = p.context_tokens;
  }
  syncUserKeyUI();
};
$("#setLlmEnabled").onchange = syncUserKeyUI;
$("#setApiKey").oninput = () => { $("#setApiKey").dataset.cleared = ""; };
$("#setClearKey").onclick = () => {
  $("#setApiKey").value = "";
  $("#setApiKey").dataset.cleared = "1";
  $("#setApiKey").placeholder = T("已標記清除（按下儲存後生效）");
};

function collectUserLlmBody() {
  const canByok = meLlm && (meLlm.allow_user_keys || meLlm.is_admin);
  const body = {};
  const s2 = $("#setS2Key").value.trim();
  if (s2) body.s2_api_key = s2;
  if (!canByok) return body;
  const presetId = $("#setPreset").value;
  const presetObj = (meLlm.presets || []).find((p) => p.id === presetId);
  const provider = presetObj?.provider || (meLlm.llm?.provider || "openai");
  const enabled = meLlm.auth_mode === "local" ? true : $("#setLlmEnabled").checked;
  const llm = {
    enabled,
    preset: presetId,
    provider,
    base_url: $("#setBaseUrl").value.trim(),
    model: $("#setModel").value.trim(),
    fast_model: $("#setFastModel").value.trim(),
    vlm_model: $("#setVlmModel").value.trim(),
    embed_model: $("#setEmbedModel").value.trim(),
    context_tokens: +$("#setCtxTokens").value || 65536,
    concurrency: +$("#setConcurrency").value || 4,
    reasoning: $("#setReasoning").value,
  };
  const keyVal = $("#setApiKey").dataset.cleared === "1" ? "__CLEAR__" : $("#setApiKey").value.trim();
  if (keyVal) {
    if (provider === "anthropic") llm.anthropic_api_key = keyVal;
    else llm.api_key = keyVal;
  }
  body.llm = llm;
  return body;
}

$("#btnSaveMyLlm").onclick = async () => {
  const msg = $("#setLlmMsg");
  msg.className = "small muted";
  msg.textContent = T("儲存中…");
  try {
    paintMeLlm(await api("/api/me/llm", { method: "PUT", body: collectUserLlmBody() }));
    msg.className = "small ok";
    msg.textContent = T("已儲存");
  } catch (e) {
    msg.className = "small err";
    msg.textContent = e.message;
  }
};
$("#btnTestMyLlm").onclick = async () => {
  const out = $("#setLlmTestOut"), btn = $("#btnTestMyLlm");
  btn.disabled = true;
  out.innerHTML = `<p class="muted">${T("測試連線中…")}</p>`;
  try {
    renderTestResult(out, await api("/api/me/llm/test", { method: "POST", body: collectUserLlmBody() }));
    muiTables(out);
  } catch (e) {
    out.innerHTML = `<p class="err">${escapeHTML(e.message)}</p>`;
  } finally { btn.disabled = false; }
};
$("#btnPwSave").onclick = async () => {
  const msg = $("#pwMsg");
  msg.className = "small muted";
  msg.textContent = T("更新中…");
  try {
    await api("/api/auth/password", { method: "POST", body: { old_password: $("#pwOld").value, new_password: $("#pwNew").value } });
    $("#pwOld").value = $("#pwNew").value = "";
    msg.className = "small ok";
    msg.textContent = T("密碼已更新");
  } catch (e) {
    msg.className = "small err";
    msg.textContent = e.message;
  }
};
$("#setClose").onclick = () => $("#setDlg").close();
$("#setTrack").onchange = async (e) => {
  const track_reading = e.target.checked;
  try { await api("/api/me/settings", { method: "PUT", body: { track_reading } }); if (!track_reading) readSpans.clear(); }
  catch (err) { e.target.checked = !track_reading; toast(`<span class="err">${T`沒有存成：${escapeHTML(err.message)}`}</span>`); }
};

/* ---------------- 閱讀時間（docs/usage.md） ----------------
 * 每 5 秒看一次：在閱讀頁、視窗在最前面、3 分鐘內有動過滑鼠或鍵盤，才把這 5 秒算給目前這一頁。
 * 一分鐘送一次，切走或關掉分頁時也送；關掉「記錄閱讀時間」後伺服器不收。 */
const READ_TICK = 5, READ_IDLE = 180;
let readSpans = new Map(), readPid = null, readMoved = Date.now(), readTicks = 0;
for (const ev of ["pointermove", "pointerdown", "keydown", "wheel", "touchmove"]) addEventListener(ev, () => { readMoved = Date.now(); }, { passive: true, capture: true });
function sendReading() {
  const spans = [...readSpans].map(([k, secs]) => { const [page, tr] = k.split("/"); return { page: +page, tr: tr === "1", secs }; });
  readSpans.clear();
  if (spans.length) fetch("/api/me/reading", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ paper_id: readPid, day: localDay(new Date()), spans }) }).catch(() => {});  // 連不上就算了，不補送
}
setInterval(() => {
  const pid = document.body.dataset.view === "reader" && S.paper && !RO() ? S.paper.id : null;
  if (pid !== readPid || ++readTicks % (60 / READ_TICK) === 0) sendReading();
  readPid = pid;
  if (!pid || document.hidden || !document.hasFocus() || Date.now() - readMoved > READ_IDLE * 1000) return;
  const k = `${S.current}/${S.trMode === "off" ? 0 : 1}`;
  readSpans.set(k, (readSpans.get(k) || 0) + READ_TICK);
}, READ_TICK * 1000);
document.addEventListener("visibilitychange", () => { if (document.hidden) sendReading(); });

/* ---------------- API 用量（docs/usage.md） ---------------- */
const TASK_NAMES = { chat: T("聊天"), explain: T("解釋選取"), translate: T("翻譯"), summary: T("摘要"), highlight: T("自動標重點"),
  outline: T("AI 大綱"), cite: T("引用#cite"), suggest: T("建議問題"), wiki: "Wiki", align: T("對齊"), note: T("筆記草稿"),
  vision: T("看圖"), ocr: "OCR", health: T("連線檢查"), query: T("理解問題"), llm: T("文字模型"), embed: "Embedding" };
const usd = (n) => n ? "$" + n.toFixed(n >= 1 ? 2 : 4) : "$0";
// 以 token 為主（各家主控台都先看 token）；花費只是依內建價目表的估算，自架與未列價的模型算 $0
const num = (n) => (n || 0).toLocaleString(LOCALE);
const compact = (n) => new Intl.NumberFormat(LOCALE, { notation: "compact", maximumFractionDigits: 1 }).format(n || 0);
const promptTokens = (r) => (r.input || 0) + (r.cache_write || 0) + (r.cache_read || 0);
const hitRate = (r) => { const all = promptTokens(r);
  return all ? Math.round(100 * (r.cache_read || 0) / all) + "%" : "–"; };
const localDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
/** 共用 renderer 產生的表格套上 Master UI 的 table contract。 */
function muiTables(root) {
  root.querySelectorAll("table").forEach((t) => {
    t.classList.add("table", "table-compact");
    t.querySelectorAll("tr").forEach((r) => r.classList.add("table-row"));
    t.querySelectorAll("th").forEach((c) => c.classList.add(c.closest("thead") ? "table-heading" : "table-cell"));
    t.querySelectorAll("td").forEach((c) => c.classList.add("table-cell"));
  });
}

/* ---- 設定視窗：首頁是清單，點進去在同一個視窗換內容，左上角返回 ---- */
const UVIEWS = { home: T("設定"), stats: T("閱讀與用量"), llm: T("AI 模型與金鑰"), pw: T("修改密碼") };
function setUserView(v) {
  const dlg = $("#setDlg");
  dlg.dataset.view = v;
  $$("[data-v]", $(".set-body", dlg)).forEach((x) => { if (x.dataset.v in UVIEWS) x.hidden = x.dataset.v !== v; });
  $("#setHead").textContent = UVIEWS[v];
  $("#setBack").hidden = v === "home";
  $("#statDays").hidden = v !== "stats";
  $(".set-body", dlg).scrollTop = 0;
  if (v === "stats") drawStats();
}
$("#setDlg").addEventListener("click", (e) => {
  const go = e.target.closest("[data-go]")?.dataset.go;
  if (go) { setUserView(go); $("#setBack").focus(); }
});
$("#setBack").onclick = () => { const from = $("#setDlg").dataset.view; setUserView("home"); $(`#setDlg [data-go="${from}"]`)?.focus(); };
// Esc 先返回上一層，在首頁才關掉視窗
$("#setDlg").addEventListener("cancel", (e) => { if ($("#setDlg").dataset.view !== "home") { e.preventDefault(); $("#setBack").click(); } });

/* ---- 閱讀紀錄與 API 用量（只有自己看得到，docs/usage.md） ---- */
const WD = [T("日"), T("一"), T("二"), T("三"), T("四"), T("五"), T("六")];
const dayKey = localDay, addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
/** 秒數 → 大字＋小單位 */
function dur(s, big = true) {
  const m = Math.round(s / 60), h = Math.floor(m / 60), u = (n, t) => (big ? `<b>${n}</b><i>${t}</i>` : `${n} ${t}`);
  return h ? `${u(h, T("小時"))}${m % 60 ? ` ${u(m % 60, T("分"))}` : ""}` : u(m, T("分鐘"));
}
const LEVELS = [0, 1, 15, 30, 60];  // 分鐘：沒讀、15 分以內、半小時以內、一小時以內、更多
const levelOf = (s) => LEVELS.filter((m) => s / 60 >= m && s > 0).length - (s > 0 ? 1 : 0);
let statDays = 30, heatBack = 0, reading = null;

async function drawWeek() {
  reading = await api(`/api/me/reading?days=30&today=${localDay(new Date())}`).catch(() => null);
  if (!reading) return;
  const t = new Date(), wk = Array.from({ length: 7 }, (_, i) => addDays(t, i - 6)), sum = wk.reduce((a, d) => a + (reading.daily[dayKey(d)] || 0), 0);
  $("#uWeek").innerHTML = wk.map((d) => `<i class="lv${levelOf(reading.daily[dayKey(d)] || 0)}"></i>`).join("");
  $("#uLead").textContent = sum ? T`這 7 天讀了 ${dur(sum, false)}` : T("這 7 天還沒有閱讀紀錄");
  $("#uSub").textContent = T`${reading.streak ? T`連續 ${reading.streak} 天，` : ""}看閱讀紀錄與 API 用量`;
}

$("#statDays").onclick = (e) => {
  const b = e.target.closest("[data-d]"); if (!b) return;
  statDays = +b.dataset.d;
  $$("#statDays button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  drawStats();
};

async function drawStats() {
  const el = $("#statsView"), days = statDays;
  if (!el.innerHTML) el.innerHTML = `<p class="muted small">${T("讀取中…")}</p>`;
  let r, u;
  try { [r, u] = await Promise.all([api(`/api/me/reading?days=${days}&today=${localDay(new Date())}`), api(`/api/me/usage?days=${days}`)]); }
  catch (e) { el.innerHTML = `<p class="err">${escapeHTML(e.message)}</p>`; return; }
  if (days !== statDays) return;
  reading = r;
  const today = new Date(), wk = Array.from({ length: 7 }, (_, i) => addDays(today, i - 6)), diff = r.total - r.prev;
  const { orig, tr } = r.per_page, slow = Math.max(orig, tr), mins = (s) => (s / 60).toFixed(1);
  const topics = r.topics.slice(0, 3), rest = r.topics.slice(3).reduce((a, x) => a + x.s, 0), parts = rest ? [...topics, { name: T`其他 ${r.topics.length - 3} 個主題`, s: rest, other: true }] : topics;
  el.innerHTML = `${$("#setTrack").checked ? "" : `<p class="unote uoff">${T("現在沒有在記錄閱讀時間，下面是以前的紀錄。")}</p>`}
    <div class="ucells">
      <section><h3>${T("總閱讀時間")}</h3><p class="ubig">${dur(r.total)}</p>
        <p class="unote">${r.total ? T`讀了 ${r.papers} 篇、${num(r.pages)} 頁` : T("打開論文閱讀就會開始計時")}</p>
        <p class="unote">${r.prev ? T`比前 ${days} 天${diff >= 0 ? T("多") : T("少")} ${dur(Math.abs(diff), false)}` : "&nbsp;"}</p></section>
      <section><h3>${T("平均每頁")}</h3><p class="ubig">${r.per_page.all ? `<b>${mins(r.per_page.all)}</b><i>${T("分鐘")}</i>` : "<b>—</b>"}</p>
        ${orig && tr ? `<dl class="ucmp"><dt>${T("原文")}</dt><dd><i style="width:${100 * orig / slow}%"></i></dd><dd>${mins(orig)}</dd><dt>${T("開譯文")}</dt><dd><i style="width:${100 * tr / slow}%"></i></dd><dd>${mins(tr)}</dd></dl>` : `<p class="unote">${T("有開過譯文之後，這裡會比較兩種速度")}</p>`}</section>
      <section><h3>${T("連續閱讀")}</h3><p class="ubig"><b>${r.streak}</b><i>${T("天")}</i></p>
        <ol class="uweekbig">${wk.map((d) => { const s = r.daily[dayKey(d)] || 0; return `<li data-tip="${tipDay(d, s)}"><i class="${s ? "on" : ""}"></i>${WD[d.getDay()]}</li>`; }).join("")}</ol>
        <p class="unote">${T`最長連續 ${r.best} 天，共 ${r.active} 個閱讀日`}</p></section>
    </div>
    <div class="urow">
      <section class="uheat"><header><div><h3>${T("活躍度")}</h3><p class="unote" id="heatSpan"></p></div>
          <span><button type="button" class="icon" id="heatPrev" aria-label="${T("更早")}"><svg aria-hidden="true"><use href="#i-back"/></svg></button><button type="button" class="icon" id="heatNext" aria-label="${T("更近")}"><svg aria-hidden="true"><use href="#i-back"/></svg></button></span></header>
        <div id="heat"></div>
        <p class="ukey"><span>${T("少")}</span>${[0, 1, 2, 3, 4].map((l) => `<i class="lv${l}"></i>`).join("")}<span>${T("多")}</span></p></section>
      <section class="uwhere"><h3>${T("時間花在哪")}</h3><p class="unote">${T("依研究主題")}</p>
        ${r.total ? donut(parts, r.total) : `<p class="unote unone">${T("開始讀論文後，這裡會分出每個主題的時間。")}</p>`}
        <ul class="urank time">${parts.map((x, i) => `<li><i class="dot p${x.other ? "x" : i}"></i><span>${escapeHTML(x.name)}</span><b>${Math.round(100 * x.s / r.total)}%</b></li>`).join("")}</ul></section>
    </div>
    <div class="uapi"><header><h3>${T("API 用量")}</h3><p class="unote">${T("只算你自己的呼叫")}</p></header>${u.total.calls ? apiCells(u, days) : `<p class="unote">${T("這段期間還沒有呼叫模型。")}</p>`}</div>`;
  heatBack = 0; drawHeat();
  $("#heatPrev").onclick = () => { heatBack++; drawHeat(); };
  $("#heatNext").onclick = () => { heatBack--; drawHeat(); };
}
const tipDay = (d, s) => T`${d.getMonth() + 1}/${d.getDate()}（${WD[d.getDay()]}）${s ? T`讀了 ${dur(s, false)}` : T("沒有閱讀")}`;

/** 每欄一週、每列星期幾，一次看 30 週 */
function drawHeat() {
  const W = 30, now = new Date(), end = addDays(now, 6 - now.getDay() - heatBack * W * 7), start = addDays(end, 1 - W * 7);
  let cells = "", months = "", lastM = -1;
  for (let w = 0; w < W; w++) {
    const first = addDays(start, w * 7);
    if (first.getMonth() !== lastM && first.getDate() <= 7) { months += `<span style="grid-column:${w + 2}">${first.toLocaleDateString(LOCALE, { month: "short" })}</span>`; lastM = first.getMonth(); }
    for (let k = 0; k < 7; k++) {
      const d = addDays(first, k), s = reading.daily[dayKey(d)] || 0;
      cells += d > now ? `<i style="grid-area:${k + 2}/${w + 2}" class="no"></i>` : `<i style="grid-area:${k + 2}/${w + 2}" class="lv${levelOf(s)}" data-tip="${tipDay(d, s)}"></i>`;
    }
  }
  $("#heat").innerHTML = `<div class="hgrid" role="img" aria-label="${T("每天閱讀時間")}">${months}${[1, 3, 5].map((k) => `<b style="grid-row:${k + 2}">${WD[k]}</b>`).join("")}${cells}</div>`;
  $("#heat").scrollLeft = 1e5;  // 窄螢幕先看最近的日子
  $("#heatSpan").textContent = T`每天讀了多久，${start.getFullYear()}/${start.getMonth() + 1}/${start.getDate()} 到${heatBack ? ` ${end.getFullYear()}/${end.getMonth() + 1}/${end.getDate()}` : T("今天")}`;
  $("#heatNext").disabled = !heatBack;
  $("#heatPrev").disabled = !Object.keys(reading.daily).some((k) => k < dayKey(start));
}

function donut(parts, total) {
  const R = 46, C = 2 * Math.PI * R; let at = 0;
  return `<svg class="udonut" viewBox="0 0 120 120" role="img" aria-label="${parts.map((x) => `${escapeHTML(x.name)} ${Math.round(100 * x.s / total)}%`).join(T("、"))}">${parts.map((x, i) => {
    const len = C * x.s / total, a = `<circle class="p${x.other ? "x" : i}" cx="60" cy="60" r="${R}" stroke-dasharray="${Math.max(0, len - 2)} ${C}" stroke-dashoffset="${-at}" data-tip="${T`${escapeHTML(x.name)}：${dur(x.s, false)}`}"/>`;
    at += len; return a; }).join("")}<text x="60" y="58">${total < 3600 ? Math.max(1, Math.round(total / 60)) : (total / 3600).toFixed(total < 36e4 ? 1 : 0)}</text><text class="s" x="60" y="74">${total < 3600 ? T("分鐘") : T("小時")}</text></svg>`;
}

function apiCells(u, days) {
  const t = u.total, by = new Map();
  for (const x of u.daily_model || []) by.set(x.day, (by.get(x.day) || 0) + (x.tokens || 0));
  const list = Array.from({ length: days }, (_, i) => addDays(new Date(), i - days + 1)), top = Math.max(1, ...by.values()), peak = [...by].sort((a, b) => b[1] - a[1])[0]?.[0];
  const rank = (head, rows, name) => `<section><h4>${head}</h4><ul class="urank api">${rows.slice(0, 5).map((x) => `<li><span>${escapeHTML(name(x))}</span><em>${compact(x.tokens)}</em><b>${Math.round(100 * (x.tokens || 0) / t.tokens)}%</b><s style="width:${100 * (x.tokens || 0) / (rows[0].tokens || 1)}%"></s></li>`).join("")}</ul></section>`;
  return `<dl class="ustat"><div><dt>Tokens</dt><dd>${compact(t.tokens)}</dd></div><div><dt>${T("呼叫")}</dt><dd>${num(t.calls)}</dd></div><div><dt>${T("快取命中")}</dt><dd>${hitRate(t)}</dd></div>
      <div data-tip="${T("依內建價目表估算；自架與未列價的模型不計")}"><dt>${T("估算花費")}</dt><dd>${usd(t.cost)}</dd></div></dl>
    <ol class="ubars" style="--n:${days}" aria-label="${T("每天的 tokens")}">${list.map((d, i) => { const k = dayKey(d), v = by.get(k) || 0; return `<li data-tip="${T`${d.getMonth() + 1}/${d.getDate()}：${num(v)} tokens`}"><i style="height:${v ? Math.max(3, Math.round(123 * v / top / 5) * 5 + 3) : 0}px"></i>${k === peak ? `<em>${compact(v)}</em>` : ""}${(list.length - 1 - i) % Math.ceil(days / 6) === 0 ? `<span>${d.getMonth() + 1}/${d.getDate()}</span>` : ""}</li>`; }).join("")}</ol>
    <div class="uranks">${rank(T("功能"), u.by_task, (x) => TASK_NAMES[x.task] || x.task)}${rank(T("模型"), u.by_model, (x) => x.model)}${rank(T("論文"), u.top_papers, (x) => x.title || T("（已刪除）"))}</div>`;
}
// 圖上的提示：方格、圓環、長條共用一個
const uTip = document.createElement("div"); uTip.className = "utip"; uTip.hidden = true; $("#setDlg").append(uTip);
$("#statsView").addEventListener("pointermove", (e) => {
  const t = e.target.closest("[data-tip]"); uTip.hidden = !t; if (!t) return;
  uTip.textContent = t.dataset.tip;
  const d = $("#setDlg").getBoundingClientRect(), w = uTip.offsetWidth;
  uTip.style.left = `${Math.min(d.width - w - 8, Math.max(8, e.clientX - d.left - w / 2))}px`; uTip.style.top = `${e.clientY - d.top - 40}px`;
});
$("#statsView").addEventListener("pointerleave", () => { uTip.hidden = true; });
$(".set-body").addEventListener("scroll", () => { uTip.hidden = true; });

/* ---------------- 回報問題（所有人，docs/admin.md） ---------------- */
let reportCtx = {};
$("#btnReport").onclick = () => {
  // 在閱讀自己的論文時自動附上論文與目前頁碼（從 1 起）
  const p = document.body.dataset.view === "reader" && S.paper && !RO() ? S.paper : null;
  reportCtx = p ? { paper_id: p.id, page: S.current + 1 } : {};
  $("#reportCtx").textContent = p ? T`會附上：${p.title}，第 ${S.current + 1} 頁` : T("不會附上論文");
  $("#setDlg").close();
  $("#reportDlg").showModal();
  $("#reportText").focus();
};
$("#reportForm").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#reportText").value.trim();
  if (!text) return;
  $("#reportSend").disabled = true;
  try {
    await api("/api/report", { method: "POST", body: { ...reportCtx, text } });
    $("#reportText").value = "";
    $("#reportDlg").close();
    toast(`<span>${T("已送出，謝謝回報")}</span>`);
  } catch (err) {
    toast(`<span class="err">${T`沒有送出：${escapeHTML(err.message)}`}</span>`);
  } finally { $("#reportSend").disabled = false; }
};
$("#reportClose").onclick = $("#reportCancel").onclick = () => $("#reportDlg").close();
$("#btnLogout").onclick = async () => {
  const r = await api("/api/auth/logout", { method: "POST" });
  if (r.logout_url) { location.href = r.logout_url; return; }  // Keycloak：連同 Keycloak 那邊一起登出，再回到首頁
  history.replaceState(null, "", location.pathname);
  showLogin();
};

/* ---------------- 啟動 ---------------- */
// 401 時 api() 已經切到登入頁；其他錯誤（例如伺服器沒開）也退回登入頁顯示錯誤
api("/api/me").then(enter).catch(() => document.body.dataset.view || showLogin());

// 縮放與頁碼列：Master UI toolbar，整列一個 Tab 停點、方向鍵移動（頁碼欄保留自己的方向鍵）
import("./vendor/toolbar.js").then(({ toolbar }) => toolbar($("#zoomBar"))).catch(() => {});
