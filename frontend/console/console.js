/* Lantern 後台（docs/admin.md）。獨立頁面，不共用閱讀器的樣式與程式。
   一條線＝一次模型呼叫；冷色＝正常流量，熱色只給故障。 */

/* ---------------- 工具 ---------------- */
const $ = (s, el = document) => el.querySelector(s), $$ = (s, el = document) => [...el.querySelectorAll(s)];
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
class Safe { constructor(s) { this.s = s; } toString() { return this.s; } }
const put = (v) => v instanceof Safe ? v.s : Array.isArray(v) ? v.map(put).join("") : v == null || v === false ? "" : String(v).replace(/[&<>"']/g, (c) => ESC[c]);
/** HTML 樣板：插進來的值一律跳脫，只有 h`` 自己產生的片段例外。 */
const h = (s, ...v) => new Safe(s.reduce((a, x, i) => a + put(v[i - 1]) + x));
const ico = (n) => h`<svg class="i" aria-hidden="true"><use href="#i-${n}"/></svg>`;

async function api(path, opt = {}) {
  const r = await fetch(`/api/console/${path}`, opt.body === undefined ? opt
    : { ...opt, headers: { "Content-Type": "application/json" }, body: JSON.stringify(opt.body) });
  if (r.status === 401) { location.href = "/"; return new Promise(() => {}); }
  if (!r.ok) {
    const d = await r.json().catch(() => ({}));
    throw Object.assign(new Error(typeof d.detail === "string" ? d.detail : Array.isArray(d.detail) ? "欄位內容不對，請再看一次" : `伺服器回應 ${r.status}`), { status: r.status });
  }
  return r.json();
}

const TASKS = { chat: "聊天", explain: "解釋選取", translate: "翻譯", summary: "摘要", highlight: "畫重點", outline: "大綱", cite: "引用", suggest: "建議問題",
  wiki: "Wiki", align: "逐句對齊", note: "筆記草稿", query: "改寫查詢", vision: "看圖", ocr: "掃描辨識", embed: "語意檢索", health: "連線測試", eval: "評測" };
const taskName = (t) => TASKS[t] || t || "其他";
const modelName = (m) => (m || "").split("/").pop();
const num = (n) => Math.round(n || 0).toLocaleString("zh-TW");
const short = (n) => n < 10000 ? num(n) : new Intl.NumberFormat("zh-TW", { notation: "compact", maximumFractionDigits: 1 }).format(n);
const usd = (n) => !n ? "$0" : n < .01 ? "<$0.01" : `$${n.toFixed(2)}`;
const METRIC = { tokens: ["Tokens", short, num], cost: ["估算花費", usd, usd], calls: ["呼叫", num, num] };
const pad = (n) => String(n).padStart(2, "0");
const D = (t) => new Date(t * 1000), hm = (t) => `${pad(D(t).getHours())}:${pad(D(t).getMinutes())}`, md = (t) => `${D(t).getMonth() + 1}/${D(t).getDate()}`;
const when = (t) => D(t).toDateString() === new Date().toDateString() ? `今天 ${hm(t)}` : `${md(t)} ${hm(t)}`;
function ago(t) {
  const s = Date.now() / 1000 - t;
  return s < 60 ? "剛剛" : s < 3600 ? `${Math.floor(s / 60)} 分鐘前` : s < 86400 ? `${Math.floor(s / 3600)} 小時前` : s < 86400 * 30 ? `${Math.floor(s / 86400)} 天前` : md(t);
}
const RANGE = { 1: "24 小時", 7: "7 天", 30: "30 天", 90: "90 天" }, BEFORE = { 1: "前一天", 7: "前 7 天", 30: "前 30 天", 90: "前 90 天" };
const readerLink = (pid, page) => `/#${encodeURIComponent(pid)}${page ? `/p${+page}` : ""}`;
const pageOf = (i) => { try { return JSON.parse(i.detail || "{}").page || null; } catch { return null; } };

let toastTimer;
function toast(text, undo) {
  $("#toast").innerHTML = h`<span>${text}</span>${undo && h`<button type="button">復原</button>`}`;
  $("#toast").classList.add("on");
  if (undo) $("#toast button").onclick = () => { $("#toast").classList.remove("on"); undo(); };
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("#toast").classList.remove("on"), 6000);
}

/** 把服務商的錯誤講成人話，並說下一步。認不得就照原文；原文在詳細頁一定看得到。 */
const WHY = [
  [/insufficient_quota|exceeded your current quota|credit balance|billing/i, "模型服務的額度用完了", "到服務商那邊加值，或先換一個模型。", 1],
  [/^backup failed/, "自動備份失敗", "看原文的原因；修好後一小時內會自己再試。", 1],
  [/^data disk almost full/, "資料磁碟快滿了", "滿了就不能存論文和筆記。加大磁碟，或清掉不要的檔案。", 1],
  [/^rerank failed/, "重新排序失敗，改用原本的順序", "回答照常，只是引用的段落可能沒那麼準。", 1],
  [/^embed failed/, "語意檢索連不上，改用關鍵字", "論文照常匯入；修好後要重建索引。", 1],
  [/^query rewrite failed|^plan failed/, "改寫查詢失敗，直接用原句找", "回答照常，只是可能漏掉相關段落。", 1],
  [/^align-map/, "逐句對齊失敗，改用整段", "閱讀照常，只是點譯文時對不到單句。", 1],
  [/ModelSilent: 排隊逾時/, "排隊逾時", "把「同時請求數」調大，或等人少一點。「紀錄」看得到位子被誰用掉。", 1],
  [/ModelSilent: /, "模型回應逾時", "到「紀錄」看它平常要等多久；一直這樣就檢查模型主機。", 1],
  [/RateLimitError|\b429\b/, "呼叫太密集，被服務商擋下", "把「同時請求數」調小，或過一下再試。", 1],
  [/AuthenticationError|\b401\b|invalid.{0,12}api.?key/i, "金鑰不能用", "重新填一次金鑰，再按測試連線。", 1],
  [/PermissionDenied|\b403\b/, "這把金鑰沒有權限用這個模型", "換一個模型，或到服務商那邊開權限。", 1],
  [/context.{0,12}length|maximum context|too long|too many tokens/i, "內容太長，超過模型的上限", "把「Context 上限」改成這個模型真正的大小。", 1],
  [/NotFoundError|\b404\b/, "找不到這個模型", "檢查模型名稱有沒有打錯，或服務商已經下架。", 1],
  [/overloaded|\b(529|50[0234])\b|InternalServerError/i, "模型服務太忙或出錯", "通常會自己恢復；一直沒好就先換一個模型。", 1],
  [/APIConnectionError|ConnectError|ConnectTimeout|APITimeoutError|timed? ?out/i, "連不上模型服務", "確認網址對不對、那台機器有沒有開。", 1],
  [/JSONDecodeError|Expecting /, "模型回傳的格式不完整", "再試一次通常會好；常發生就換能力較強的模型。", 1],
];
const why = (i) => { if (i.level === "REPORT") return { title: i.message }; const w = WHY.find(([re]) => re.test(i.message)); return w ? { title: w[1], tip: w[2], fix: w[3] } : { title: i.message.replace(/^stream failed: /, "") }; };

/** 重畫時留住鍵盤焦點：元素用 data-k 認人。 */
function paint(el, html) {
  const k = el.contains(document.activeElement) && document.activeElement.dataset.k;
  el.innerHTML = html;
  if (k) $$("[data-k]", el).find((x) => x.dataset.k === k)?.focus({ preventScroll: true });
}

/* ---------------- 路由：#頁面?參數，重新整理與上一頁都會回到同一個畫面 ---------------- */
const S = { page: "", q: {}, more: null, over: null, issues: null, pulse: null, usage: null, users: null, cfg: null, draft: {}, test: null, seq: 0 };
const href = (page, q = {}) => { const p = new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== null)); return `#${page}${p.size ? `?${p}` : ""}`; };
const go = (page, q) => { location.hash = href(page, q); };
const swap = (q) => { history.replaceState(null, "", href(S.page, S.q = { ...S.q, ...q })); };
const local = () => S.over?.auth_mode === "local";

async function route() {
  const [page, qs] = location.hash.slice(1).split("?");
  const to = PAGES[page] && !(page === "users" && local()) ? page : "overview", moved = to !== S.page;
  S.page = to; S.q = Object.fromEntries(new URLSearchParams(qs));
  $$("[data-nav]").forEach((a) => a.toggleAttribute("aria-current", a.dataset.nav === to));
  if (moved) { $("#main").className = `p-${to}`; $("#main").innerHTML = ""; scrollTo(0, 0); }
  const seq = ++S.seq;
  try {
    await PAGES[to].load(() => seq === S.seq);
  } catch (e) {
    if (seq !== S.seq) return;
    if (e.status === 403) $("#main").innerHTML = h`<div class="blank"><h1>這個帳號沒有管理權限</h1><p>請管理員在「使用者」把你設成管理員。</p><a class="btn" href="/">回到閱讀</a></div>`;
    else if ($("#main").childElementCount) toast(`更新失敗，畫面是舊資料：${e.message}`);
    else { $("#main").innerHTML = h`<div class="blank"><h1>讀不到資料</h1><p>${e.message}</p><button type="button" class="btn" id="retry">再試一次</button></div>`; $("#retry").onclick = route; }
  }
}

/** 分頁標題與圖示也說狀態：釘著分頁就看得到有沒有出事。 */
function mark() {
  const open = (S.issues || []).filter((i) => i.open).length, down = broken();
  $("#navOpen").hidden = !open; $("#navOpen").textContent = open;
  $("#navOpen").classList.toggle("hot", !!down.length);
  document.title = `${down.length ? `${down.map((f) => taskName(f.task)).join("、")}故障中` : open ? `${open} 件待處理` : "正常"} | Lantern 後台`;
  $("#favicon").href = "data:image/svg+xml," + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><rect width="16" height="16" rx="4" fill="#15171a"/><path d="${down.length ? "M3 8h4M11 5.5v5" : "M3 5.5h10M3 8h10M3 10.500h10"}" stroke="${down.length ? "#ff6a3d" : "#9fd0f0"}" stroke-width="1.6" stroke-linecap="round"/></svg>`);
}
/** 還沒恢復的功能：最後一次成功之後，至少失敗 3 次，而且最近一天內還在失敗。 */
const broken = () => (S.pulse?.failed || []).filter((f) => f.since_ok >= 3 && S.pulse.now - f.last < 86400);

const seg = (name, now, items) => h`<div class="seg" role="group" aria-label="${name}">${Object.entries(items).map(([v, t]) =>
  h`<button type="button" data-${name === "期間" ? "days" : "metric"}="${v}" data-k="s${v}" aria-pressed="${String(v) === String(now)}">${t}</button>`)}</div>`;

/* ---------------- 總覽 ---------------- */
const days = () => +(S.q.days || localStorage.getItem("lantern.console.days") || 1);
async function loadOverview(fresh) {
  const d = [1, 7, 30].includes(days()) ? days() : 30, same = S.pulse?.days === d;
  const [p, issues] = await Promise.all([api(`pulse?days=${d}${same ? `&since=${S.pulse.now}` : ""}`), api("issues")]);
  if (!fresh()) return;
  const first = !$("#flow"), before = S.pulse;
  Object.assign(S, { pulse: p, issues });
  mark();
  const t = p.total, prev = p.previous, down = broken(), open = issues.filter((i) => i.open), none = !S.over.effective.llm_configured;
  const cause = down[0] && issues.find((i) => i.level === "ERROR" && i.task === down[0].task);
  const head = none ? ["還沒接上模型", "先選服務商、填金鑰，大家才能開始用。"]
    : down.length ? [`${down.map((f) => taskName(f.task)).join("、")}故障中`, `${why(cause).title}。${why(cause).tip || ""}`]
    : open.length ? ["運作正常", `還有 ${open.length} 件事等你處理`] : ["一切正常", t.calls ? "沒有失敗，也沒有待處理的事" : "這段期間還沒有人用"];
  const cell = (name, v, old, hot) => h`<div><dt>${name}</dt><dd class="${hot ? "hot" : ""}">${v}</dd>${old !== undefined && h`<small>${BEFORE[d]} <b>${old}</b></small>`}</div>`;
  if (first) $("#main").innerHTML = h`<header class="top" id="oHead"></header><dl class="cells" id="oCells"></dl>
    <section class="flow" aria-label="功能到模型的流量"><div id="flow"></div><p class="key" id="flowKey"></p></section>
    <section class="todo" id="todo" aria-label="待處理"></section>
    <section class="beat" id="beat" aria-label="呼叫與失敗的時間分布"></section>
    <dl class="care" id="care" aria-label="維護"></dl>`;
  paint($("#oHead"), h`<div class="state${down.length ? " hot" : ""}"><h1>${head[0]}</h1><p>${head[1]}</p>${down.length > 0 && h`<p class="facts">最後成功 ${down[0].last_ok ? ago(down[0].last_ok) : "沒有紀錄"}，之後失敗 <b>${down[0].since_ok}</b> 次，影響 <b>${cause.users.length}</b> 人</p>`}</div>
    ${none ? h`<a class="btn main" href="#models">去設定</a>` : cause && down.length ? h`<a class="btn main" href="${href("issues", { i: cause.key })}">看原因</a>` : ""}${seg("期間", d, { 1: "24 小時", 7: "7 天", 30: "30 天" })}`);
  paint($("#oCells"), h`${cell("呼叫", num(t.calls), prev ? num(prev.calls) : undefined)}${cell("失敗", num(t.errors), prev && p.previous_errors ? num(prev.errors) : undefined, t.errors)}${
    cell("Tokens", short(t.tokens), prev ? short(prev.tokens) : undefined)}${cell("估算花費", usd(t.cost), prev ? usd(prev.cost) : undefined)}${cell("有在用的人", num(t.users), prev ? num(prev.users) : undefined)}`);
  paint($("#todo"), h`<h2>待處理 <b>${open.length || ""}</b></h2>${open.length ? h`<ul>${open.slice(0, 5).map((i) => h`<li>${issueRow(i, href("issues", { i: i.key }))}<button type="button" class="tick" data-done="${i.key}" data-k="d${i.key}" aria-label="處理好了" title="處理好了">${ico("check")}</button></li>`)}</ul>${
    open.length > 5 && h`<a class="more" href="#issues">全部 ${open.length} 件</a>`}` : h`<p class="calm">沒有待處理的事</p>`}`);
  drawBeat($("#beat"), p, d);
  drawCare($("#care"), p.upkeep);
  drawFlow($("#flow"), p, first || !same);  // 等旁邊排好才量得到高度
  if (!first && before?.days === d) pulses(p.recent);
}

/** 維護：備份和通知都是選用，沒開就安靜寫著；開了卻出事才變橘色。 */
function drawCare(box, { backup: b, notify: n, disk }) {
  const row = (name, v, more, hot) => h`<div><dt>${name}</dt><dd class="${hot ? "hot" : ""}">${v}</dd><small>${more}</small></div>`;
  paint(box, h`${!b.on ? row("備份", "沒有開", "選用")
    : b.error ? row("備份", "失敗", b.error, true)
    : b.late ? row("備份", b.last ? `上次 ${ago(b.last)}` : "還沒有", `每天會自動做一次`, !!b.last)
    : row("備份", when(b.last), `共 ${b.count} 份${b.same_disk ? "，和資料放在一起" : ""}`)}${
    n.on ? h`<div><dt>通知</dt><dd class="${n.error ? "hot" : ""}">${n.error ? "送不出去" : "開著"}</dd><small>${n.error || (n.ok ? `上次 ${ago(n.ok)}` : "出事會傳訊息到群組")}</small><button type="button" class="link" data-act="ping" data-k="ping">傳一則測試</button></div>`
      : row("通知", "沒有開", "選用")}${
    row("磁碟", `剩 ${Math.floor(100 * disk.free / disk.total)}%`, `${(disk.free / 1e9).toFixed(disk.free < 1e10 ? 1 : 0)} GB 可用`, disk.low)}`);
}

/** 流量圖：左邊是功能，右邊是模型。線多到畫不清楚時，一條線代表 unit 次。 */
let strands = {}; const hue = new Map();  // 模型第一次出現就固定顏色，換期間、換排名都不變
function drawFlow(box, p, enter) {
  const W = box.clientWidth, small = W < 560, L = small ? 104 : 168, Rw = small ? 118 : 152, x0 = L + 12, x1 = W - Rw - 12;
  const sum = (rows, k) => rows.reduce((m, r) => m.set(r[k], (m.get(r[k]) || 0) + r.calls), new Map());
  const bad = new Map(p.failed.map((f) => [f.task, f])), ok = sum(p.flow, "task");
  const models = [...sum(p.flow, "model")].sort((a, b) => b[1] - a[1]), tasks = [...new Set([...bad.keys(), ...ok.keys()])]
    .map((t) => ({ t, ok: ok.get(t) || 0, bad: bad.get(t)?.count || 0, down: broken().some((f) => f.task === t) }))
    .sort((a, b) => b.down - a.down || b.ok + b.bad - a.ok - a.bad);
  // 即時更新時位置不動：同一個期間沿用第一次的順序，新出現的排最後；故障的功能變了才重排
  const mode = `${p.days}|${tasks.filter((r) => r.down).map((r) => r.t)}`, was = S.order?.mode === mode ? S.order : { m: [], t: [] };
  const hold = (list, old, id) => { const at = new Map(old.map((x, i) => [x, i])); return list.sort((a, b) => (at.get(id(a)) ?? 1e6) - (at.get(id(b)) ?? 1e6)); };
  hold(models, was.m, (x) => x[0]); hold(tasks, was.t, (x) => x.t); S.order = { mode, m: models.map((x) => x[0]), t: tasks.map((x) => x.t) };
  strands = {}; models.forEach(([m]) => hue.has(m) || hue.set(m, Math.min(hue.size, 4)));
  if (!tasks.length) { box.innerHTML = h`<p class="calm">有人開始用之後，這裡會出現每個功能接到哪個模型</p>`; $("#flowKey").textContent = ""; return; }
  const all = tasks.reduce((n, r) => n + r.ok + r.bad, 0), unit = Math.ceil(all / 260), n = (c) => c && Math.max(1, Math.round(c / unit));
  $("#flowKey").textContent = `一條線是 ${unit} 次呼叫${p.failed.length ? "，斷掉的是失敗" : ""}`;
  box.style.minHeight = `${tasks.length * 28 + 8}px`;
  const H = box.clientHeight;
  let s = 5; const slot = (r) => Math.max(26, (n(r.ok) + n(r.bad)) * s + 12);
  while (s > .8 && tasks.reduce((a, r) => a + slot(r), 0) > H) s -= .1;
  // 左右都把剩下的高度平均分給間隔
  const gapL = (H - tasks.reduce((a, r) => a + slot(r), 0)) / tasks.length;
  const rn = models.map(([m]) => p.flow.filter((f) => f.model === m).reduce((a, f) => a + n(f.calls), 0));
  const mh = (i) => Math.max(38, rn[i] * s), gapR = Math.max(0, (H - models.reduce((a, _, i) => a + mh(i), 0)) / models.length);
  const mTop = {}, tPos = {}; let y = gapR / 2;
  models.forEach(([m], i) => { mTop[m] = y + (mh(i) - rn[i] * s) / 2; tPos[m] = y + mh(i) / 2; y += mh(i) + gapR; });
  // 固定亂數：重畫時斷線的位置不會跳
  let sd = 7; const rnd = () => (sd = sd * 16807 % 2147483647) / 2147483647;
  const paths = [], breaks = [], nodes = [], left = []; y = gapL / 2;
  for (const r of tasks) {
    const c = (n(r.ok) + n(r.bad)) * s, mid = y + slot(r) / 2; let yy = mid - c / 2 + s / 2;
    const split = r.bad && slot(r) > 44;  // 高度夠就把兩個數字各自對齊自己的線
    left.push({ ...r, y: mid, split, a: split ? -n(r.bad) * s / 2 : 0, b: split ? n(r.ok) * s / 2 : 0 });
    if (r.ok) nodes.push(h`<path class="node" d="M${x0 - 4} ${yy - s / 2}v${n(r.ok) * s}"/>`);
    models.forEach(([m]) => {
      const f = p.flow.find((f) => f.task === r.t && f.model === m); if (!f) return;
      const mine = [];
      for (let i = 0; i < n(f.calls); i++, yy += s) {
        const y1 = mTop[m] + s / 2, dx = (x1 - x0) * .5; mTop[m] += s;
        mine.push(`M${x0} ${yy.toFixed(1)}C${x0 + dx} ${yy.toFixed(1)} ${x1 - dx} ${y1.toFixed(1)} ${x1} ${y1.toFixed(1)}`);
      }
      strands[`${r.t}|${m}`] = mine;
      paths.push(h`<path class="wire c${hue.get(m)}" data-t="${r.t}" data-m="${m}" d="${mine.join("")}"/>`);
    });
    if (r.bad) {
      const nb = n(r.bad), from = yy - s / 2; let d = "", dots = [];
      for (let i = 0; i < nb; i++, yy += s) {
        const xe = x0 + (x1 - x0) * (.2 + .24 * rnd()), ye = yy + (i - (nb - 1) / 2) * s * .5 + (rnd() - .5) * 8;
        d += `M${x0} ${yy.toFixed(1)}C${x0 + (xe - x0) * .55} ${yy.toFixed(1)} ${x0 + (xe - x0) * .6} ${ye.toFixed(1)} ${xe.toFixed(1)} ${ye.toFixed(1)}`;
        dots.push(h`<circle cx="${xe.toFixed(1)}" cy="${ye.toFixed(1)}" r="1.8"/>`);
      }
      nodes.push(h`<path class="node hot" d="M${x0 - 4} ${from}v${nb * s}"/>`);
      breaks.push(h`<g class="cut" data-t="${r.t}"><path d="${d}"/>${dots}</g>`);
    }
    y += slot(r) + gapL;
  }
  models.forEach(([m], i) => nodes.push(h`<path class="node" d="M${x1 + 4} ${mTop[m] - rn[i] * s}v${rn[i] * s}"/>`));
  paint(box, h`<svg width="${W}" height="${H}" class="${enter ? "enter" : ""}" style="--w:${Math.max(.7, Math.min(1.6, s * .42)).toFixed(2)}" aria-hidden="true">${paths}${breaks}${nodes}<g id="sparks"></g></svg>
    ${left.map((r) => h`<button type="button" class="ft${r.down ? " hot" : ""}${r.split ? " split" : ""}" style="top:${r.y}px;width:${L}px;--a:${r.a}px;--b:${r.b}px" data-focus-t="${r.t}" data-k="t${r.t}" title="${r.bad ? "看這個功能的問題" : "看這個功能的用量"}"><b>${taskName(r.t)}</b>${r.bad > 0 && h`<em>失敗 ${num(r.bad)}</em>`}<i>${num(r.ok)}</i></button>`)}
    ${models.map(([m, c]) => h`<button type="button" class="fm" style="top:${tPos[m]}px;width:${Rw}px" data-focus-m="${m}" data-k="m${m}" title="${m}，看這個模型的用量"><b>${modelName(m)}</b><i>${num(c)}</i></button>`)}`);
  const dim = (e) => {
    const el = e.target.closest?.("[data-focus-t],[data-focus-m]"), t = el?.dataset.focusT, m = el?.dataset.focusM;
    $("svg", box).classList.toggle("pick", !!el);
    $$("[data-t]", box).forEach((x) => x.classList.toggle("on", !!el && (t ? x.dataset.t === t : x.dataset.m === m)));
  };
  box.onpointerover = box.onfocusin = dim; box.onpointerleave = box.onfocusout = () => dim({ target: box });
  box.onclick = (e) => {
    const el = e.target.closest("button"); if (!el) return;
    const { focusT: t, focusM: m } = el.dataset;
    t && bad.has(t) ? go("issues", { task: t }) : go("usage", { days: p.days, ...(t ? { task: t } : { model: m }) });
  };
}
/** 光點＝上次更新之後真的發生的呼叫，沿著自己的線跑一次。沒有新呼叫就不動。 */
function pulses(recent) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  let i = 0;
  for (const r of recent) for (let k = 0; k < Math.min(r.calls, 6) && i < 24; k++) {
    const own = strands[`${r.task}|${r.model}`]; if (!own?.length) continue;
    const dot = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    dot.setAttribute("r", 3); dot.setAttribute("class", "spark");
    dot.style.offsetPath = `path("${own[k % own.length]}")`;
    $("#sparks").append(dot);
    dot.animate([{ offsetDistance: "0%", opacity: 0 }, { opacity: 1, offset: .12 }, { opacity: 1, offset: .88 }, { offsetDistance: "100%", opacity: 0 }],
      { duration: 1400, delay: i++ * 130, easing: "cubic-bezier(.45,.05,.35,1)", fill: "both" }).onfinish = () => dot.remove();
  }
}

const slotName = (t, step) => step >= 86400 ? md(t) : `${step > 3600 ? md(t) + " " : ""}${hm(t)}–${hm(t + step)}`;
/** 時間軸：往上是呼叫、往下是失敗。 */
function drawBeat(box, p, d) {
  const max = Math.max(1, ...p.series.map((s) => s.calls)), low = Math.max(0, ...p.series.map((s) => s.errors)), step = d === 1 ? 3600 : d === 7 ? 21600 : 86400;
  const every = (d === 1 ? 3 : 5) * (innerWidth < 700 ? 2 : 1), scale = Math.max(max, low), last = p.series.length - 1;
  paint(box, h`<p class="read"><span id="beatRead"></span></p><div class="cols" style="--n:${p.series.length};--low:${Math.ceil(52 * low / scale)}px">${p.series.map((s, i) => h`<div class="col${i === last ? " now" : ""}" tabindex="${i === last ? 0 : -1}" data-i="${i}" data-k="b${i}" role="img" aria-label="${slotName(s.t, step)}，呼叫 ${s.calls}，失敗 ${s.errors}">
    <span class="up"><i style="height:${s.calls ? Math.max(4, 52 * s.calls / scale) : 0}px"></i></span><span class="dn"><i style="height:${s.errors ? Math.max(4, 52 * s.errors / scale) : 0}px"></i></span><em>${(d === 7 ? D(s.t).getHours() === 0 && (innerWidth > 700 || (last - i) % 8 < 4) : i % every === last % every) ? step === 3600 ? hm(s.t) : md(s.t) : ""}</em></div>`)}</div>`);
  const read = (i) => { const s = p.series[i]; $("#beatRead").innerHTML = h`<b>${slotName(s.t, step)}</b> 呼叫 <b>${num(s.calls)}</b>${s.errors > 0 && h` <span class="hot">失敗 <b>${num(s.errors)}</b></span>`}${i === last && h` <span class="dim">到目前為止</span>`}`; };
  read(last); scrub(box, read, () => read(last));
}
/** 指到哪一格就讀哪一格；鍵盤用左右鍵。 */
function scrub(box, read, rest, pick) {
  const at = (e) => e.target.closest?.("[data-i]");
  box.onpointerover = (e) => { const c = at(e); if (c) read(+c.dataset.i); };
  box.onfocusin = (e) => { const c = at(e); if (c?.matches(":focus-visible")) read(+c.dataset.i); };  // 滑鼠點過留下的焦點不算
  box.onpointerleave = box.onfocusout = rest;
  box.onclick = (e) => { const c = at(e); if (c && pick) pick(+c.dataset.i); };
  box.onkeydown = (e) => {
    const c = at(e), to = c && { ArrowLeft: c.previousElementSibling, ArrowRight: c.nextElementSibling }[e.key];
    if (to) { e.preventDefault(); c.tabIndex = -1; to.tabIndex = 0; to.focus(); }
    else if (c && pick && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); pick(+c.dataset.i); }
  };
}

/* ---------------- 問題 ---------------- */
const LEVEL = { REPORT: "回報", ERROR: "錯誤", WARNING: "警告" };
const issueRow = (i, to, on) => h`<a class="iss ${i.level.toLowerCase()}" href="${to}" data-k="i${i.key}"${on ? h` aria-current="true"` : ""}><span class="mk">${i.level === "REPORT" ? ico("talk") : num(i.count)}</span><span class="tx"><b>${why(i).title}</b><small>${
  i.level === "REPORT" ? i.users[0]?.name || "" : [i.task ? taskName(i.task) : "", `${i.users.length} 人`].filter(Boolean).join("，")}<time>${ago(i.last)}</time></small></span></a>`;

async function loadIssues(fresh) {
  const old = JSON.stringify(S.issues), list = await api("issues");
  if (!fresh()) return;
  S.issues = list; mark();
  if ($("#iList") && old === JSON.stringify(list) && S.shown === location.hash) return;  // 沒變就不重畫，正在讀的人不會被打斷
  paintIssues();
}
function paintIssues() {
  const { task, user, i: key } = S.q, view = S.q.view || (task || user ? "all" : "open"), all = S.issues;
  const base = all.filter((i) => (!task || i.task === task) && (!user || i.users.some((u) => u.id === user)));
  const VIEW = { open: ["待處理", (i) => i.open], report: ["回報", (i) => i.level === "REPORT"], error: ["錯誤", (i) => i.level === "ERROR"], warning: ["警告", (i) => i.level === "WARNING"], all: ["全部", () => true] };
  let rows = base.filter(VIEW[view]?.[1] || VIEW.open[1]);
  const cur = all.find((i) => i.key === key) || (innerWidth > 900 ? rows[0] : null);
  if (cur && !rows.includes(cur) && base.includes(cur)) rows = [cur, ...rows];  // 剛標成處理好的先留在原地
  const who = user && (all.flatMap((i) => i.users).find((u) => u.id === user)?.name || user);
  if (!$("#iList")) $("#main").innerHTML = h`<header class="top" id="iHead"></header><div id="iList"></div><article id="iOne" tabindex="-1"></article>`;
  paint($("#iHead"), h`<h1>問題</h1><div class="tabs" role="group" aria-label="篩選">${Object.entries(VIEW).map(([v, [t, f]]) => h`<button type="button" data-view="${v}" data-k="v${v}" aria-pressed="${v === view}">${t} <b>${base.filter(f).length}</b></button>`)}</div>
    ${(task || user) && h`<div class="tags">${task && h`<button type="button" class="tag" data-drop="task">${taskName(task)}${ico("close")}</button>`}${user && h`<button type="button" class="tag" data-drop="user">${who}${ico("close")}</button>`}</div>`}`);
  paint($("#iList"), rows.length ? h`${rows.map((i) => issueRow(i, href("issues", { ...S.q, i: i.key }), i === cur))}` : h`<p class="calm">${view === "open" ? "沒有待處理的事" : "沒有符合的紀錄"}</p>`);
  $("#main").classList.toggle("one", !!key && !!cur);
  paint($("#iOne"), cur ? issueOne(cur) : "");
  S.shown = location.hash; S.cur = cur;
}
function issueOne(i) {
  const report = i.level === "REPORT", page = report && pageOf(i), first = i.papers[0], down = i.level === "ERROR" && i.last > (i.last_ok || 0);
  const now = Date.now() / 1000, span = now - i.first, rel = i.related.map((k) => S.issues.find((x) => x.key === k)).filter(Boolean);
  return h`<button type="button" class="back" data-back>${ico("back")}問題</button>
    <p class="kind ${i.level.toLowerCase()}">${LEVEL[i.level] || i.level}${i.task && h`<span>${taskName(i.task)}</span>`}${i.again > 0 && h`<span class="hot">處理後又發生 ${i.again} 次</span>`}${!i.open && i.level !== "WARNING" && h`<span>已處理</span>`}</p>
    ${report ? h`<blockquote>${i.message}</blockquote>` : h`<h2>${why(i).title}</h2>${why(i).tip && h`<p class="tip">${why(i).tip}</p>`}`}
    <div class="acts">${report && first && h`<a class="btn main" href="${readerLink(first.id, page)}" target="_blank" rel="noopener">${page ? `打開第 ${page} 頁` : "打開這篇論文"}${ico("open")}</a>`}${
      i.level !== "WARNING" && (i.open ? h`<button type="button" class="btn${report ? "" : " main"}" data-done="${i.key}">處理好了<kbd>E</kbd></button>` : h`<button type="button" class="btn" data-undone="${i.key}">放回待處理</button>`)}${why(i).fix && h`<a class="btn" href="#models">到模型設定</a>`}</div>
    <dl class="kv">${report ? h`<dt>誰</dt><dd>${i.users.map((u) => userChip(u))}</dd><dt>時間</dt><dd>${when(i.last)}<small>${ago(i.last)}</small></dd>`
      : h`<dt>次數</dt><dd>${num(i.count)}</dd><dt>最近一次</dt><dd>${when(i.last)}<small>${ago(i.last)}</small></dd>${i.count > 1 && h`<dt>第一次</dt><dd>${when(i.first)}</dd>`}${
        i.level === "ERROR" && i.task && h`<dt>最後成功</dt><dd class="${down ? "hot" : ""}">${i.last_ok ? when(i.last_ok) : "沒有紀錄"}<small>${down ? "還沒恢復" : "已經恢復"}</small></dd>`}<dt>影響的人</dt><dd>${i.users.length ? i.users.map((u) => userChip(u, u.count)) : "背景工作"}</dd>`}
      ${i.papers.length > 0 && h`<dt>論文</dt><dd class="pap">${i.papers.slice(0, 6).map((p) => h`<button type="button" class="plain" data-paper="${p.id}">${p.title || "（已刪除）"}</button>`)}${i.papers.length > 6 && h`<small>另外 ${i.papers.length - 6} 篇</small>`}</dd>`}</dl>
    ${!report && i.count > 1 && h`<h3>發生時間</h3><div class="marks" role="img" aria-label="發生時間分布，共 ${i.count} 次">${i.times.slice(0, 400).map((t) => h`<i style="left:${(100 * (1 - (now - t) / span)).toFixed(2)}%"></i>`)}</div><p class="ends"><span>${when(i.first)}</span><span>現在</span></p>`}
    ${report && h`<h3>同一時間這個人遇到的錯誤</h3>${rel.length ? h`<div class="rel">${rel.map((r) => issueRow(r, href("issues", { ...S.q, i: r.key })))}</div>` : h`<p class="calm">前後兩小時沒有錯誤紀錄</p>`}`}
    ${!report && h`<h3>原始訊息<button type="button" class="plain" data-copy>複製</button></h3><pre tabindex="0">${i.message}${i.detail && `\n\n${i.detail}`}</pre>`}`;
}
const userChip = (u, n) => local() ? h`<span class="chip">${u.name}</span>` : h`<button type="button" class="chip" data-user="${u.id}">${u.name}${n > 1 && h`<b>${n}</b>`}</button>`;

async function setDone(key, done) {
  const i = S.issues.find((x) => x.key === key), was = i.handled;
  const save = (until) => api("issues", { method: "PUT", body: { key, until } });
  try {
    await save(done ? i.last : null);
    toast(done ? "已標成處理好，再發生會自己回來" : "已放回待處理", async () => { await save(done ? was : i.last); route(); });
    if (done && S.page === "issues") {  // 直接接著看下一件
      const rest = S.issues.filter((x) => x.open && x !== i);
      if ((S.q.view || "open") === "open" && !S.q.task && !S.q.user) swap({ i: innerWidth > 900 ? rest[0]?.key : undefined });
    }
    await route();
  } catch (e) { toast(`沒有存成功：${e.message}`); }
}

/* ---------------- 用量 ---------------- */
const metric = () => METRIC[S.q.by] ? S.q.by : "tokens";
async function loadUsage(fresh) {
  const d = days(), pick = ["task", "model", "user", "paper"].filter((k) => S.q[k] !== undefined), qs = (keys) => new URLSearchParams([["days", d], ...keys.map((k) => [k, S.q[k]])]);
  const [r, all] = await Promise.all([api(`usage?${qs([...pick, ...(S.q.t ? ["t"] : [])])}`), pick.length ? api(`usage?${qs([])}`) : null]);
  if (!fresh()) return;
  S.usage = { r, base: all?.series || r.series, pick }; paintUsage();
}
const tall = (v, max) => v ? `max(4px, calc((100% - 24px) * ${(v / max).toFixed(4)}))` : "0";
function paintUsage() {
  const { r, base, pick } = S.usage, d = r.days, m = metric(), [name, fmt] = METRIC[m], t = r.total, step = d === 1 ? 3600 : 86400;
  const at = r.series.findIndex((s) => String(s.t) === S.q.t), max = Math.max(...base.map((s) => s[m])), last = base.length - 1;
  const inn = (t.input || 0) + (t.cache_write || 0) + (t.cache_read || 0), hit = inn ? Math.round(100 * t.cache_read / inn) : null;
  const label = { task: taskName, model: modelName, user: (v) => r.by_user.find((u) => u.id === v)?.who || v || "（背景）", paper: (v) => r.top_papers.find((p) => p.id === v)?.title || v };
  if (!$("#uHead")) $("#main").innerHTML = h`<header class="top" id="uHead"></header><section class="bars" id="uBars"></section><div class="ranks" id="uRanks"></div>`;
  paint($("#uHead"), h`<h1>用量</h1>${seg("單位", m, { tokens: "Tokens", cost: "花費", calls: "次數" })}${seg("期間", d, RANGE)}<a class="btn" href="/api/console/usage/export?days=${d}" download>${ico("down")}CSV</a>`);
  if (!base.some((s) => s.calls)) { paint($("#uBars"), h`<p class="calm">這段期間還沒有模型呼叫</p>`); paint($("#uRanks"), ""); return; }
  const every = (d === 1 ? 3 : d <= 7 ? 1 : d <= 30 ? 3 : 10) * (innerWidth < 700 && d !== 7 ? 2 : 1);
  paint($("#uBars"), h`<div class="sum"><div class="big"><span id="uWhen"></span><strong id="uBig"></strong><small id="uPrev"></small></div>
      <dl class="side"><div><dt>輸入</dt><dd>${short(inn)}</dd></div><div><dt>輸出</dt><dd>${short(t.output)}</dd></div><div><dt>快取命中</dt><dd>${hit === null ? "—" : `${hit}%`}</dd></div></dl>
      ${(pick.length > 0 || at >= 0) && h`<div class="tags">${at >= 0 && h`<button type="button" class="tag" data-drop="t">${slotName(+S.q.t, step)}${ico("close")}</button>`}${pick.map((k) => h`<button type="button" class="tag" data-drop="${k}">${label[k](S.q[k])}${ico("close")}</button>`)}</div>`}</div>
    <div class="cols tall${at >= 0 ? " picked" : ""}" style="--n:${base.length}">${base.map((b, i) => h`<div class="col${i === last ? " now" : ""}" role="button" aria-pressed="${i === at}" tabindex="${i === (at < 0 ? last : at) ? 0 : -1}" data-i="${i}" data-k="u${i}" aria-label="${slotName(b.t, step)}，${name} ${fmt(r.series[i][m])}">
      <span class="up"><u>${b[m] === max && fmt(max)}</u><i class="bg" style="height:${tall(b[m], max)}"></i>${pick.length > 0 && h`<i style="height:${tall(r.series[i][m], max)}"></i>`}</span><em>${i % every === last % every ? step === 3600 ? hm(b.t) : md(b.t) : ""}</em></div>`)}</div>`);
  $("#uBars").classList.toggle("some", pick.length > 0);
  const show = (i) => {
    const whole = i < 0; $("#uBars .side").classList.toggle("off", i !== at);  // 旁邊的細項是目前選的範圍，滑到別天時先收起來
    $("#uWhen").textContent = whole ? `最近 ${RANGE[d]}` : slotName(base[i].t, step);
    $("#uBig").textContent = fmt(whole ? t[m] : r.series[i][m]);
    $("#uPrev").innerHTML = whole ? r.previous ? h`${BEFORE[d]}同期 <b>${fmt(r.previous[m])}</b>` : "" : pick.length ? h`全部 <b>${fmt(base[i][m])}</b>` : i === last ? "到目前為止" : "";
  };
  show(at); scrub($("#uBars"), show, () => show(at), (i) => go("usage", { ...S.q, t: i === at ? undefined : base[i].t }));
  const rank = (title, key, rows, id, text, open) => {
    const list = rows.slice().sort((a, b) => b[m] - a[m]), top = Math.max(...list.map((x) => x[m] || 0), 0) || 1, whole = list.reduce((a, x) => a + (x[m] || 0), 0) || 1;
    return h`<section><h2>${title}</h2>${list.length ? h`<ul>${list.slice(0, 8).map((x) => { const v = id(x), on = S.q[key] === String(v);
      return h`<li><button type="button" class="rank" data-pick="${key}" data-v="${v}" data-k="${key}${v}" aria-pressed="${on}"><span>${text(x)}</span><b>${fmt(x[m])}</b>${key !== "paper" && h`<small>${Math.round(100 * (x[m] || 0) / whole)}%</small>`}<i style="--v:${(x[m] || 0) / top}"></i></button>${open && open(x)}</li>`; })}</ul>` : h`<p class="calm">沒有資料</p>`}</section>`;
  };
  paint($("#uRanks"), h`${rank("功能", "task", r.by_task, (x) => x.task, (x) => taskName(x.task))}${rank("模型", "model", r.by_model, (x) => x.model, (x) => modelName(x.model))}${
    !local() && rank("使用者", "user", r.by_user, (x) => x.id, (x) => x.who)}${rank("論文", "paper", r.top_papers, (x) => x.id, (x) => x.title || "（已刪除）")}`);
}

/* ---------------- 紀錄：每次模型呼叫排多久、想多久、寫多久、怎麼結束（docs/timeouts.md） ---------------- */
const ENDED = { ok: "完成", cut: "再找一次", stopped: "停止或離開", silent: "回應逾時", busy: "排隊逾時", error: "失敗" };
const sec = (n) => n == null ? "—" : n < .05 ? "0 秒" : n < 10 ? `${n.toFixed(1)} 秒` : `${num(n)} 秒`;
async function loadCalls(fresh) {
  const d = Math.min(days(), 30), { task, bad } = S.q, r = await api(`calls?${new URLSearchParams({ days: d, task: task || "", bad: !!bad })}`);
  if (!fresh()) return;
  if (!$("#cHead")) $("#main").innerHTML = h`<header class="top" id="cHead"></header><section class="log" id="cTasks"></section><section class="log" id="cList"></section>`;
  paint($("#cHead"), h`<h1>紀錄</h1>${seg("期間", d, { 1: "24 小時", 7: "7 天", 30: "30 天" })}`);
  const n = (v) => h`<td class="n${v ? " hot" : " dim"}">${v || "0"}</td>`;
  paint($("#cTasks"), r.tasks.length ? h`<table><thead><tr><th>功能</th><th class="n">呼叫</th><th class="n">排隊</th><th class="n">第一個回應</th><th class="n">最慢的 5%</th><th class="n">最長停頓</th><th class="n">回應逾時</th><th class="n">排隊逾時</th><th class="n">失敗</th><th class="n">停止或離開</th></tr></thead><tbody>${r.tasks.map((t) => h`<tr${t.task === task ? h` class="on"` : ""}><td><button type="button" class="plain" data-task="${t.task}" data-k="t${t.task}" aria-pressed="${t.task === task}">${taskName(t.task)}</button></td><td class="n">${num(t.calls)}</td><td class="n">${sec(t.queued)}</td><td class="n">${sec(t.first)}</td><td class="n">${sec(t.first95)}</td><td class="n">${sec(t.gap)}</td>${n(t.silent)}${n(t.busy)}${n(t.error)}<td class="n dim">${t.stopped}</td></tr>`)}</tbody></table>
    <p class="note">「排隊」是最慢那 5% 的時間。超過這些就會停：排隊 ${sec(r.limits.queue)}、等第一個回應 ${sec(r.limits.first)}、寫到一半沒動靜 ${sec(r.limits.idle)}、改寫查詢全部 ${sec(r.limits.helper)}。</p>` : h`<p class="calm">這段期間還沒有模型呼叫</p>`);
  const max = Math.max(1, ...r.recent.map((c) => c.secs || 0)), w = (v) => `${(100 * Math.max(0, v) / max).toFixed(2)}%`;
  const bar = (c) => {  // 逾時的：最後卡住的那一段用熱色
    const q = c.queued || 0, rest = c.secs - q, f = c.first ?? rest, t = (c.text ?? rest) - f, stuck = c.result === "silent" ? c.first == null ? f : c.gap : 0, wr = rest - f - t - (c.first == null ? 0 : stuck);
    const part = (k, v, name) => v > 0 && h`<i class="${k}" style="width:${w(v)}" title="${name} ${sec(v)}"></i>`;
    return h`<span class="span" role="img" aria-label="${[["排隊", q], ["等", c.first == null && stuck ? 0 : f], ["思考", t], ["寫", wr], ["卡住", stuck]].filter(([, v]) => v > 0).map(([k, v]) => `${k} ${sec(v)}`).join("，")}">${part("q", q, "排隊")}${c.first == null && stuck ? "" : part("f", f, "等第一個回應")}${part("t", t, "思考")}${part("w", wr, "寫")}${part("bad", stuck, "卡住")}</span>`; };
  paint($("#cList"), h`<div class="chead"><h2>最近的呼叫</h2><div class="tabs" role="group" aria-label="篩選"><button type="button" data-bad="" data-k="b0" aria-pressed="${!bad}">全部</button><button type="button" data-bad="1" data-k="b1" aria-pressed="${!!bad}">只看出事的</button></div>
      ${task && h`<div class="tags"><button type="button" class="tag" data-drop="task">${taskName(task)}${ico("close")}</button></div>`}<p class="key"><span class="q">排隊</span><span class="f">等第一個回應</span><span class="t">思考</span><span class="w">寫</span><span class="bad">卡住</span></p></div>
    ${r.recent.length ? h`<table class="calls"><thead><tr><th>時間</th><th>功能</th><th>誰</th><th>模型</th><th class="wide">花在哪</th><th class="n">總共</th><th>結果</th></tr></thead><tbody>${r.recent.map((c) => h`<tr><td><time>${when(c.ts)}</time></td><td>${taskName(c.task)}</td><td>${c.background ? "背景" : c.who || "—"}</td><td class="dim">${modelName(c.model)}</td><td class="wide">${bar(c)}</td><td class="n">${sec(c.secs)}</td><td class="${["silent", "busy", "error"].includes(c.result) ? "hot" : c.result === "ok" ? "dim" : ""}">${ENDED[c.result] || c.result}</td></tr>`)}</tbody></table>` : h`<p class="calm">${bad ? "沒有出事的呼叫" : "沒有紀錄"}</p>`}`);
}

/* ---------------- 模型：誰用哪個模型。只送出有改的欄位 ---------------- */
const FIELD = { preset: "服務商", provider: "協定", base_url: "網址", api_key: "金鑰", anthropic_api_key: "金鑰", model: "主力模型", fast_model: "輕量模型", vlm_model: "看圖模型", vlm_base_url: "看圖網址", vlm_api_key: "看圖金鑰",
  ocr_enabled: "掃描辨識", ocr_model: "掃描辨識模型", ocr_base_url: "掃描辨識網址", ocr_api_key: "掃描辨識金鑰", embed_model: "語意檢索模型", embed_base_url: "語意檢索網址", embed_api_key: "語意檢索金鑰", rerank_model: "重新排序模型", rerank_base_url: "重新排序網址", rerank_api_key: "重新排序金鑰",
  align_embed_url: "LaBSE 網址", align_embed_model: "LaBSE 模型", align_embed_api_key: "LaBSE 金鑰", target_lang: "回答語言", reasoning: "推理強度", context_tokens: "Context 上限", max_tokens: "輸出上限", concurrency: "同時請求數",
  s2_lookup: "Semantic Scholar", s2_api_key: "Semantic Scholar 金鑰", allow_private_urls: "內網位址", allow_user_keys: "自帶金鑰", allow_signup: "自行註冊", oidc_label: "登入按鈕文字" };
const TEAM = new Set(["allow_user_keys"]);
const cv = (k) => S.draft[k] !== undefined ? S.draft[k] : baseOf(k);
function baseOf(k) {
  const c = S.cfg.config, p = S.cfg.policies, r = S.cfg.resolved;
  if (k in p) return p[k] ?? "";
  if (k === "ocr_enabled") return r.ocr_enabled;
  if (k === "provider") return c.provider || r.provider;
  if (k === "reasoning") return c.reasoning || (["auto", "off", "low", "medium", "high"].includes(r.reasoning) ? r.reasoning : "auto");
  return c[k] ?? "";
}
/** 這個功能沒有另外指定時會用哪個模型。 */
function inherit(t) {
  const c = S.cfg, main = cv("model") || c.resolved.model, fast = cv("fast_model") || (S.draft.fast_model === "" ? "" : c.resolved.fast_model);
  return c.fast_tasks.includes(t) && fast ? fast : main;
}
const ownTasks = () => S.draft.task_models || S.own;
const isClaude = () => cv("provider") === "anthropic";

async function loadModels(fresh) {
  const c = await api("config");
  if (!fresh()) return;
  setCfg(c); paintModels();
}
function setCfg(c) {
  S.cfg = c;
  const r = c.resolved, base = (t) => t === "align" ? c.tasks.translate : c.fast_tasks.includes(t) && r.fast_model ? r.fast_model : r.model;
  S.own = Object.fromEntries(Object.entries(c.tasks).filter(([t, m]) => m && m !== base(t)));
}
const input = (k, o = {}) => h`<input id="f-${k}" data-f="${k}" type="${o.type || "text"}" value="${o.secret ? "" : cv(k)}" placeholder="${o.ph || ""}" autocomplete="off" spellcheck="false"${o.min ? h` min="${o.min}" max="${o.max}"` : ""}${o.list ? h` list="${o.list}"` : ""}${o.label ? h` aria-label="${o.label}"` : ""}>`;
const secret = (k, inheritFrom) => { const c = S.cfg.config; return h`<span class="join">${input(k, { secret: 1, type: "password", ph: S.draft[k] === "__CLEAR__" ? "儲存後清除" : S.draft[k] ? "已填新金鑰，還沒儲存" : c[`has_${k}`] ? `已設定 ${c[k]}` : inheritFrom || "還沒設定", label: FIELD[k] })}${c[`has_${k}`] && h`<button type="button" class="plain" data-clear="${k}">清除</button>`}</span>`; };
const toggle = (k, text, hint) => h`<label class="sw"><input type="checkbox" role="switch" data-f="${k}"${cv(k) ? h` checked` : ""}><span><b>${text}</b>${hint && h`<small>${hint}</small>`}</span></label>`;
const field = (k, ctl, hint) => h`<div class="fld"><label for="f-${k}">${FIELD[k]}</label>${ctl}${hint && h`<small>${hint}</small>`}</div>`;

function wires() {
  const c = S.cfg, r = c.resolved, own = ownTasks(), text = Object.keys(c.tasks), main = cv("model") || r.model, env = (k) => !c.config[k] && r[k] ? `${r[k]}（環境變數）` : "";
  const fastSet = !!(cv("fast_model") || (S.draft.fast_model !== "" && r.fast_model)), vlm = cv("vlm_model") || main, ocr = cv("ocr_model") || vlm;
  const using = (f) => text.filter((t) => !(t in own) && c.fast_tasks.includes(t) === f).map(taskName).join("、");
  return [
    { k: "model", name: "主力", does: using(false), ph: env("model") || "例如 claude-sonnet-5-5", m: main, set: !!main },
    { k: "fast_model", name: "輕量", does: using(true), ph: main ? `沿用 ${modelName(main)}` : "沿用主力", m: cv("fast_model") || main, set: fastSet },
    ...Object.entries(own).map(([t, m]) => ({ t, name: taskName(t), does: "單獨指定", m, set: true })),
    { add: 1 },
    { k: "vlm_model", name: "看圖", does: "框選圖表與公式", ph: `沿用 ${modelName(main) || "主力"}`, m: vlm, set: !!cv("vlm_model"), more: ["vlm_base_url", "vlm_api_key"] },
    { k: "ocr_model", name: "掃描辨識", does: "掃描版 PDF", ph: `沿用 ${modelName(vlm) || "看圖"}`, m: ocr, set: !!cv("ocr_model"), sw: "ocr_enabled", off: !cv("ocr_enabled") && "關閉，掃描版讀不到字", more: ["ocr_base_url", "ocr_api_key"] },
    { k: "embed_model", name: "語意檢索", does: "長論文先找相關段落", ph: "不用，改成關鍵字檢索", m: cv("embed_model"), set: !!cv("embed_model"), off: !cv("embed_model") && !r.embed_model && " ", more: ["embed_base_url", "embed_api_key"] },
    { k: "rerank_model", name: "重新排序", does: "把找到的段落再排一次", ph: "不用", m: cv("rerank_model"), set: !!cv("rerank_model"), off: !cv("rerank_model") && " ", more: ["rerank_base_url", "rerank_api_key"], untested: 1 },
    { k: "align_embed_model", name: "LaBSE 對齊", does: "原文與譯文逐句對應", ph: cv("align_embed_url") ? "labse" : "不用，選字時改問輕量模型", m: cv("align_embed_url") && (cv("align_embed_model") || "labse"), set: !!cv("align_embed_url"), off: !cv("align_embed_url") && " ", more: ["align_embed_url", "align_embed_api_key"], untested: 1 },
  ];
}
/** 連線測試的結果是按模型回來的：同一個模型的列共用。 */
function tested(w) {
  const r = S.test; if (!r || w.untested || w.off || !w.m) return null;
  const roles = { vlm_model: r.vlm, ocr_model: r.ocr?.same_as ? r[r.ocr.same_as] : r.ocr, embed_model: r.embed };
  return w.k in roles ? roles[w.k] : Object.values(r).find((x) => x?.model && x.model === w.m) || null;
}
const wireState = (w) => { const r = tested(w); return S.testing && w.m && !w.off && !w.untested ? ["busy", "測試中"] : !r ? ["", w.off ? w.off.trim() : w.untested && w.m && S.test ? "這項不會測" : ""] : r.ok ? ["ok", `${num(r.ms)} ms`] : ["bad", "連不上"]; };
function wireRow(w) {
  if (w.add) { const left = Object.keys(S.cfg.tasks).filter((t) => !(t in ownTasks())); return left.length > 0 && h`<div class="wr add"><select id="addTask" aria-label="單獨指定一個功能的模型"><option value="">單獨指定一個功能…</option>${left.map((t) => h`<option value="${t}">${taskName(t)}</option>`)}</select></div>`; }
  const [cls, txt] = wireState(w), bad = cls === "bad" && tested(w), said = bad && wires().find((x) => !x.add && tested(x) === bad) , cause = bad && why({ level: "ERROR", message: bad.error }), id = w.t ? `t-${w.t}` : w.k;
  return h`<div class="wr ${cls}${w.off ? " off" : w.set ? "" : " same"}" data-w="${id}">
    <div class="wn"><b>${w.name}</b><small>${w.does}</small></div>
    <i class="wl" aria-hidden="true"></i>
    ${w.t ? h`<span class="join"><input data-task="${w.t}" value="${w.m}" list="modelList" aria-label="${w.name}的模型" autocomplete="off" spellcheck="false"><button type="button" class="plain" data-untask="${w.t}">取消</button></span>` : input(w.k, { ph: w.ph, label: `${w.name}的模型`, list: "modelList" })}
    <span class="ws">${txt}</span>
    ${w.more ? h`<button type="button" class="plain url" data-more="${w.k}" aria-expanded="${S.more === w.k}">${w.more.some((k) => cv(k) || S.cfg.config[`has_${k}`]) ? "自己的網址" : "另設網址"}</button>` : h`<span></span>`}
    ${bad && said.k === w.k && said.t === w.t && h`<p class="werr" title="${bad.error}">${cause.title}。${cause.tip || ""}</p>`}
    ${w.more && S.more === w.k && h`<div class="wm">${w.sw && toggle(w.sw, "掃描版 PDF 自動辨識文字")}${w.more.map((k) => field(k, k.endsWith("key") ? secret(k, "沿用上一層的金鑰") : input(k, { ph: S.cfg.resolved[k] ? `沿用 ${S.cfg.resolved[k]}` : "沿用主要網址" })))}</div>`}</div>`;
}
function paintModels() {
  const c = S.cfg, r = c.resolved, mode = c.auth_mode, claude = isClaude(), key = claude && !c.config.has_api_key ? "anthropic_api_key" : claude && c.config.has_anthropic_api_key ? "anthropic_api_key" : "api_key", custom = !cv("preset") || cv("preset") === "custom";
  const known = [...new Set([r.model, r.fast_model, r.vlm_model, ...Object.values(c.tasks), ...c.presets.flatMap((p) => [p.default_model, p.fast_model])].filter(Boolean))];
  if (!$("#mBody")) $("#main").innerHTML = h`<header class="top"><h1>模型</h1><p class="lead" id="mLead"></p><button type="button" class="btn" id="mTest">測試連線</button></header><div id="mBody"></div><div id="mSave" class="save" hidden></div>`;
  paint($("#mBody"), h`<datalist id="modelList">${known.map((m) => h`<option value="${m}">`)}</datalist>
    <section class="set"><div class="sh"><h2>連到哪裡</h2></div><div class="grid">
      ${field("preset", h`<select id="f-preset" data-f="preset">${[["", "自訂"], ...c.presets.filter((p) => p.id !== "custom").map((p) => [p.id, p.label])].map(([v, t]) => h`<option value="${v}"${v === (custom ? "" : cv("preset")) ? h` selected` : ""}>${t}</option>`)}</select>`)}
      ${custom && field("provider", h`<select id="f-provider" data-f="provider"><option value="openai"${!claude ? h` selected` : ""}>OpenAI 相容</option><option value="anthropic"${claude ? h` selected` : ""}>Anthropic</option></select>`)}
      ${!claude && field("base_url", input("base_url", { ph: r.base_url || "https://…/v1" }))}
      ${field(key, secret(key, r.base_url && !c.config.base_url ? "用環境變數的金鑰" : ""))}</div></section>
    <section class="set"><div class="sh"><h2>誰用哪個模型</h2><p>虛線是沿用上一層</p></div><div class="wires">${wires().map(wireRow)}</div></section>
    <section class="set"><div class="sh"><h2>怎麼回答</h2></div><div class="grid">
      ${field("target_lang", h`${input("target_lang", { ph: r.target_lang, list: "langs" })}<datalist id="langs"><option value="繁體中文（台灣用語）"><option value="English"><option value="日本語"><option value="简体中文"></datalist>`)}
      ${field("reasoning", h`<select id="f-reasoning" data-f="reasoning">${Object.entries({ auto: "自動", off: "關閉", low: "低", medium: "中", high: "高" }).map(([v, t]) => h`<option value="${v}"${v === cv("reasoning") ? h` selected` : ""}>${t}</option>`)}</select>`, "模型不支援時會自動略過")}
      ${field("context_tokens", input("context_tokens", { type: "number", min: 1024, max: 10000000, ph: r.context_tokens }), "論文放得進去就整篇送")}
      ${field("max_tokens", input("max_tokens", { type: "number", min: 128, max: 200000, ph: r.max_tokens }))}
      ${field("concurrency", input("concurrency", { type: "number", min: 1, max: 64, ph: r.concurrency }), "常被限流就調小")}</div></section>
    <section class="set"><div class="sh"><h2>外部資料與存取</h2></div><div class="grid one">
      ${toggle("s2_lookup", "用 Semantic Scholar 查書目", "引用卡片與相關論文")}${cv("s2_lookup") && field("s2_api_key", secret("s2_api_key", "選填，沒有金鑰常被限流"))}
      ${toggle("allow_private_urls", "可以連到內網與本機", "模型放在自己機器上就要打開；對外開放的站建議關掉")}
      ${mode !== "local" && toggle("allow_user_keys", "使用者可以用自己的金鑰")}${mode === "password" && toggle("allow_signup", "開放自行註冊")}
      ${mode === "oidc" && field("oidc_label", input("oidc_label", { ph: "以 SSO 登入" }))}</div></section>`);
  syncSave();
}
/** 打字時只更新線與狀態，不重畫輸入框。 */
function syncWires() {
  for (const w of wires()) {
    if (w.add) continue;
    const el = $(`[data-w="${w.t ? `t-${w.t}` : w.k}"]`), [cls, txt] = wireState(w); if (!el) continue;
    el.className = `wr ${cls}${w.off ? " off" : w.set ? "" : " same"}`;
    $(".ws", el).textContent = txt; $(".wn small", el).textContent = w.does;
    if (!w.t) $("input", el).placeholder = w.ph;
  }
}
const dirty = () => Object.keys(S.draft).length;
function syncSave() {
  const names = [...new Set(Object.keys(S.draft).map((k) => k === "task_models" ? "單獨指定的功能" : FIELD[k]))];
  $("#navDirty").hidden = !names.length;
  if (!$("#mSave")) return;
  $("#mSave").hidden = !names.length;
  $("#mSave").innerHTML = h`<p><b>還沒儲存</b>${names.join("、")}</p><button type="button" class="btn" id="mDrop">放棄</button><button type="button" class="btn main" id="mKeep">儲存</button>`;
  $("#mTest").textContent = names.length ? "用新設定測試" : "測試連線"; $("#mTest").disabled = !!S.testing;
  const bad = S.test && !S.test.mock && wires().filter((w) => tested(w) && !tested(w).ok).length;
  $("#mLead").textContent = S.testing ? "" : !S.cfg.effective.llm_configured && !names.length ? "還沒接上模型" : S.test?.mock ? "MOCK 模式，不會真的連線" : S.test ? bad ? `${bad} 項連不上` : "全部連得上" : "";
  $("#mLead").classList.toggle("hot", !!bad);
}
function setField(k, v) {
  const n = ["context_tokens", "max_tokens", "concurrency"].includes(k) ? (v === "" ? null : +v) : v, b = baseOf(k);
  if (n === b || (n === null && b === "") || (k.endsWith("_key") && n === "")) delete S.draft[k]; else S.draft[k] = n;
  S.test = null;
}
function setTask(t, m) {
  const next = { ...ownTasks() }; if (m === null) delete next[t]; else next[t] = m;
  const full = Object.fromEntries(Object.keys(S.cfg.tasks).map((x) => [x, next[x] || ""]));
  if (JSON.stringify(Object.entries(next).sort()) === JSON.stringify(Object.entries(S.own).sort())) delete S.draft.task_models; else S.draft.task_models = next;
  S.full = full; S.test = null;
}
const body = () => ({ ...S.draft, ...(S.draft.task_models && { task_models: S.full }) });
async function testModels() {
  S.testing = true; S.test = null; syncWires(); syncSave();
  try { S.test = await api("test-llm", { method: "POST", body: body() }); } catch (e) { toast(`測試沒有跑完：${e.message}`); }
  S.testing = false;
  if (S.page === "models") paintModels();
}
async function saveModels() {
  if ([...$$("#mBody input[type=number]")].some((i) => !i.reportValidity())) return;
  $("#mKeep").disabled = true;
  try {
    setCfg(await api("config", { method: "PUT", body: body() }));
    S.draft = {}; S.over = await api("overview"); toast("已儲存，馬上生效"); paintModels();
  } catch (e) { toast(`沒有存成功：${e.message}`); $("#mKeep").disabled = false; }
}

/* ---------------- 使用者 ---------------- */
async function loadUsers(fresh) {
  const u = await api("users");
  if (!fresh()) return;
  S.users = u; paintUsers();
  if (S.q.u) openUser(S.q.u);
}
function paintUsers() {
  const max = Math.max(1, ...S.users.map((u) => u.tokens_30d)), rows = S.users.slice().sort((a, b) => a.disabled - b.disabled || (b.last_used || 0) - (a.last_used || 0));
  const active = S.users.filter((u) => u.last_used > Date.now() / 1000 - 7 * 86400).length;
  $("#main").innerHTML = h`<header class="top"><h1>使用者</h1><p class="lead">${S.users.length} 人，最近 7 天有 ${active} 人在用</p>${S.over.auth_mode === "password" && h`<button type="button" class="btn main" data-newuser>${ico("plus")}新增使用者</button>`}</header>
    <div class="tw"><table><thead><tr><th>名稱</th><th>最後使用</th><th class="n">論文</th><th class="n">30 天 Tokens</th><th class="n">估算花費</th><th>身分</th></tr></thead><tbody>${rows.map((u) => h`<tr data-user="${u.id}" class="${u.disabled ? "out" : ""}">
      <td><button type="button" class="plain" data-k="u${u.id}"><b>${u.name}</b><small>${u.email || u.id}</small></button></td><td>${u.last_used ? ago(u.last_used) : "還沒用過"}</td><td class="n">${num(u.papers_count)}</td>
      <td class="n use"><span><i style="--v:${u.tokens_30d / max}"></i>${short(u.tokens_30d)}</span></td><td class="n">${usd(u.cost_30d)}</td><td>${[u.disabled && "已停用", u.effective_admin && "管理員", u.using_custom_llm && "自己的金鑰"].filter(Boolean).join("，")}</td></tr>`)}</tbody></table></div>`;
}
async function openUser(id) {
  if (!S.users) S.users = await api("users");
  const u = S.users.find((x) => x.id === id); if (!u) return toast("找不到這個使用者，可能已經刪除");
  const me = id === S.me, mine = (S.issues || []).filter((i) => i.users.some((x) => x.id === id));
  drawer(h`<h2 id="drawerHead">${u.name}</h2><p class="dim">${u.email && h`${u.email}<br>`}<code>${u.id}</code></p>
    <dl class="kv"><dt>最後使用</dt><dd>${u.last_used ? `${when(u.last_used)}` : "還沒用過"}</dd><dt>論文</dt><dd>${num(u.papers_count)} 篇</dd><dt>最近 30 天</dt><dd>${num(u.calls_30d)} 次，${short(u.tokens_30d)} tokens，${usd(u.cost_30d)}</dd><dt>金鑰</dt><dd>${u.using_custom_llm ? "用自己的" : "用站上的"}</dd></dl>
    <div class="acts"><a class="btn" href="${href("usage", { days: 30, user: id })}">看用量</a><a class="btn" href="${href("issues", { user: id })}">看問題 <b>${mine.length || ""}</b></a></div>
    <h3>身分</h3>${u.env_admin ? h`<p class="dim">管理員，由伺服器的 ADMIN_USERS 指定，這裡改不了</p>` : h`<label class="sw"><input type="checkbox" role="switch" data-role="${id}"${u.role === "admin" ? h` checked` : ""}${me ? h` disabled` : ""}><span><b>管理員</b><small>看得到所有人的用量與問題，也能改模型</small></span></label>`}
    ${u.has_password && h`<h3>密碼</h3><form class="line" data-pw="${id}"><input type="password" minlength="8" required autocomplete="new-password" aria-label="新密碼" placeholder="新密碼，至少 8 碼"><button class="btn">重設</button></form>`}
    ${!me && h`<h3>停用與刪除</h3><label class="sw"><input type="checkbox" role="switch" data-off="${id}"${u.disabled ? h` checked` : ""}><span><b>停用</b><small>立刻登出，資料都留著</small></span></label>
      <form class="line del" data-del="${id}"><p>刪除會一起刪掉 ${num(u.papers_count)} 篇論文、筆記和對話，無法復原。</p><input required autocomplete="off" aria-label="輸入帳號確認刪除" placeholder="輸入帳號 ${u.id}"><button class="btn danger" disabled>刪除</button></form>`}`);
}
async function patchUser(id, change, done) {
  try { await api(`users/${encodeURIComponent(id)}`, { method: "PATCH", body: change }); toast(done); S.users = await api("users"); if (S.page === "users") paintUsers(); return true; }
  catch (e) { toast(`沒有存成功：${e.message}`); openUser(id); return false; }
}
const newUser = () => drawer(h`<h2 id="drawerHead">新增使用者</h2><form class="stack" data-new><label>帳號<input name="username" required maxlength="120" autocomplete="off"></label><label>名稱<input name="name" required maxlength="120" autocomplete="off"></label><label>Email（選填）<input name="email" type="email" autocomplete="off"></label>
  <label>密碼，至少 8 碼<input name="password" type="password" minlength="8" required autocomplete="new-password"></label><label class="sw"><input type="checkbox" role="switch" name="admin"><span><b>管理員</b></span></label><p class="hot" role="alert"></p><button class="btn main">建立</button></form>`);

/* ---------------- 側邊抽屜：使用者、論文診斷 ---------------- */
function drawer(html) {
  $("#drawer").innerHTML = h`<button type="button" class="x" data-x aria-label="關閉">${ico("close")}</button>${html}`;
  if (!$("#drawer").open) $("#drawer").showModal();
}
async function openPaper(pid) {
  drawer(h`<h2 id="drawerHead">論文診斷</h2><p class="calm">讀取中</p>`);
  try {
    const p = await api(`papers/${encodeURIComponent(pid)}`), tr = p.cache.translated_pages;
    const bar = (name, a, b, text) => h`<div class="mt"><span>${name}</span><b>${text || `${num(a)} / ${num(b)}`}</b><i style="--v:${b ? Math.min(1, a / b) : 0}"></i></div>`;
    drawer(h`<h2 id="drawerHead">${p.title || p.filename}</h2><p class="dim">${p.owner}，${when(p.created)} 匯入<br><code>${p.id}</code></p>
      <div class="acts"><a class="btn main" href="${readerLink(p.id)}" target="_blank" rel="noopener">打開（唯讀）${ico("open")}</a><a class="btn" href="${href("usage", { days: 30, paper: p.id })}">看用量</a></div>
      <h3>處理到哪裡</h3>${bar("翻譯", tr, p.num_pages)}${bar("可檢索的段落", p.chunks_embedded, p.chunks, p.chunks && !p.chunks_embedded ? `${num(p.chunks)} 段，關鍵字` : "")}${p.scanned_pages > 0 && bar("掃描頁辨識", p.ocr_pages, p.scanned_pages)}${bar("摘要", p.cache.summary ? 1 : 0, 1, p.cache.summary ? "有" : "還沒有")}
      <h3>最近的呼叫</h3>${p.usage.length ? h`<table class="mini"><tbody>${p.usage.slice(0, 8).map((x) => h`<tr><td>${taskName(x.task)}</td><td>${modelName(x.model)}</td><td class="n">${usd(x.cost)}</td><td class="n">${ago(x.ts)}</td></tr>`)}</tbody></table>` : h`<p class="calm">還沒有</p>`}
      <h3>這篇的紀錄</h3>${p.events.length ? h`<table class="mini"><tbody>${p.events.slice(0, 12).map((e) => h`<tr><td class="${e.level === "ERROR" ? "hot" : ""}">${LEVEL[e.level] || e.level}</td><td>${why(e).title}</td><td class="n">${ago(e.ts)}</td></tr>`)}</tbody></table>` : h`<p class="calm">沒有錯誤或回報</p>`}`);
  } catch (e) { drawer(h`<h2 id="drawerHead">論文診斷</h2><p>${e.status === 404 ? "這篇論文已經刪除" : e.message}</p>`); }
}

/* ---------------- 找人或論文 ---------------- */
let findSeq = 0, findTimer;
const openFinder = () => { $("#findQ").value = ""; $("#findOut").innerHTML = ""; $("#finder").showModal(); };
$("#findBtn").onclick = openFinder;
$("#findQ").oninput = () => { clearTimeout(findTimer); findTimer = setTimeout(async () => {
  const q = $("#findQ").value.trim(), seq = ++findSeq;
  if (!q) { $("#findOut").innerHTML = ""; return; }
  const r = await api(`find?q=${encodeURIComponent(q)}`).catch((e) => ({ users: [], papers: [], error: e.message }));
  if (seq !== findSeq) return;
  const row = (attr, id, a, b) => h`<button type="button" role="option" tabindex="-1" ${new Safe(attr)}="${id}"><b>${a}</b><small>${b}</small></button>`;
  $("#findOut").innerHTML = r.users.length + r.papers.length ? h`${r.users.map((u) => row("data-user", u.id, u.name, u.email || u.id))}${r.papers.map((p) => row("data-paper", p.id, p.title || p.filename, p.who))}` : h`<p class="calm">${r.error || "找不到"}</p>`;
  hit(0);
}, 150); };
function hit(i) { const all = $$("#findOut [role=option]"); all.forEach((b, n) => { b.setAttribute("aria-selected", n === i); b.id = `hit${n}`; }); if (all[i]) { all[i].scrollIntoView({ block: "nearest" }); $("#findQ").setAttribute("aria-activedescendant", `hit${i}`); } }
$("#findQ").onkeydown = (e) => {
  const all = $$("#findOut [role=option]"), i = all.findIndex((b) => b.ariaSelected === "true");
  if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); hit((i + (e.key === "ArrowDown" ? 1 : all.length - 1)) % (all.length || 1)); }
  if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); all[i]?.click(); }  // 不擋的話，同一下 Enter 會按到抽屜的關閉鈕
};

/* ---------------- 事件：全部委派，重畫不用重綁 ---------------- */
const PAGES = { overview: { load: loadOverview }, issues: { load: loadIssues }, usage: { load: loadUsage }, calls: { load: loadCalls }, models: { load: loadModels }, users: { load: loadUsers } };
document.addEventListener("click", (e) => {
  const el = e.target.closest("button, a, tr[data-user]"); if (!el) return; const d = el.dataset;
  const user = d.user ?? el.closest("tr[data-user]")?.dataset.user;
  if (el.closest("#drawer") && el.tagName === "A" && !el.target) $("#drawer").close();
  if (user !== undefined || d.paper !== undefined) { $("#finder").close(); d.paper !== undefined ? openPaper(d.paper) : openUser(user); }
  else if (d.days) { localStorage.setItem("lantern.console.days", d.days); go(S.page, { ...S.q, days: d.days, t: undefined }); }
  else if (d.metric) { swap({ by: d.metric }); paintUsage(); }
  else if (d.done) setDone(d.done, true); else if (d.undone) setDone(d.undone, false);
  else if (d.act === "ping") { el.disabled = true; api("notify-test", { method: "POST" }).then(() => toast("送出了，去群組看一下"), (x) => toast(x.message)).finally(() => { el.disabled = false; }); }
  else if (d.bad !== undefined) go("calls", { ...S.q, bad: d.bad || undefined });
  else if (d.task !== undefined && S.page === "calls") go("calls", { ...S.q, task: d.task === S.q.task ? undefined : d.task });
  else if (d.view) go("issues", { ...S.q, view: d.view, i: undefined });
  else if (d.drop) go(S.page, { ...S.q, [d.drop]: undefined, i: undefined });
  else if ("back" in d) go("issues", { ...S.q, i: undefined });
  else if ("copy" in d) navigator.clipboard.writeText($("#iOne pre").textContent).then(() => toast("已複製"), () => toast("瀏覽器不讓複製，請自己選取"));
  else if (d.pick) go("usage", { ...S.q, [d.pick]: S.q[d.pick] === d.v ? undefined : d.v });
  else if ("x" in d) $("#drawer").close();
  else if ("newuser" in d) newUser();
  else if (d.more) { S.more = S.more === d.more ? null : d.more; paintModels(); }
  else if (d.clear) { S.draft[d.clear] = "__CLEAR__"; S.test = null; paintModels(); }
  else if (d.untask) { setTask(d.untask, null); paintModels(); }
  else if (el.id === "mTest") testModels(); else if (el.id === "mKeep") saveModels();
  else if (el.id === "mDrop") { S.draft = {}; S.test = null; paintModels(); }
});
document.addEventListener("input", (e) => {
  const { f, task, del } = { ...e.target.dataset, del: e.target.closest("[data-del]")?.dataset.del };
  if (del !== undefined) $("[data-del] button").disabled = e.target.value !== del;
  else if (task) { setTask(task, e.target.value.trim()); syncWires(); syncSave(); }
  else if (f && e.target.matches("input:not([type=checkbox])")) { setField(f, f.endsWith("_key") ? e.target.value.trim() : e.target.value.trim()); syncWires(); syncSave(); }
});
document.addEventListener("change", (e) => {
  const t = e.target, { f, role, off } = t.dataset;
  if (role) patchUser(role, { role: t.checked ? "admin" : "user" }, t.checked ? "已設成管理員" : "已取消管理員");
  else if (off) patchUser(off, { disabled: t.checked }, t.checked ? "已停用" : "已恢復");
  else if (t.id === "addTask" && t.value) { const v = t.value; setTask(v, inherit(v)); paintModels(); const i = $(`[data-task="${v}"]`); i.focus(); i.select(); }
  else if (f === "preset") {
    const p = S.cfg.presets.find((x) => x.id === t.value);
    setField("preset", t.value || "custom");
    if (p) for (const [k, v] of [["provider", p.provider], ["base_url", p.base_url || ""], ["model", p.default_model], ["fast_model", p.fast_model || ""], ["context_tokens", p.context_tokens]]) if (v !== undefined) setField(k, v);
    paintModels();
  } else if (f && t.matches("select, [type=checkbox]")) { setField(f, t.type === "checkbox" ? t.checked : t.value); paintModels(); }
});
document.addEventListener("submit", async (e) => {
  e.preventDefault(); const f = e.target, { pw, del } = f.dataset;
  if (pw) { if (await patchUser(pw, { password: $("input", f).value }, "已重設密碼")) f.reset(); }
  else if (del) {
    try { const r = await api(`users/${encodeURIComponent(del)}`, { method: "DELETE" }); $("#drawer").close(); toast(`已刪除，連同 ${r.deleted_papers} 篇論文`); S.users = await api("users"); if (S.page === "users") paintUsers(); }
    catch (err) { toast(`沒有刪除：${err.message}`); }
  } else if ("new" in f.dataset) {
    const v = Object.fromEntries(new FormData(f));
    try { await api("users", { method: "POST", body: { username: v.username, name: v.name, email: v.email, password: v.password, role: v.admin ? "admin" : "user" } }); $("#drawer").close(); toast("已建立，把帳號和密碼交給對方就能登入"); S.users = await api("users"); paintUsers(); }
    catch (err) { $("[role=alert]", f).textContent = err.message; }
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); if (!$("#finder").open) openFinder(); return; }
  if (S.page !== "issues" || $("dialog[open]") || e.target.matches("input, select, textarea") || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key.toLowerCase() === "e" && S.cur?.open) setDone(S.cur.key, true);
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    const all = $$("#iList .iss"), i = all.findIndex((a) => a.ariaCurrent === "true"), to = all[i + (e.key === "ArrowDown" ? 1 : -1)];
    if (to && !e.target.closest("pre")) { e.preventDefault(); to.focus(); location.replace(to.href); to.scrollIntoView({ block: "nearest" }); }
  }
});
$$("dialog").forEach((d) => d.addEventListener("click", (e) => { if (e.target === d) d.close(); }));
$("#drawer").addEventListener("close", () => { if (S.q.u) swap({ u: undefined }); });
addEventListener("beforeunload", (e) => { if (dirty()) e.preventDefault(); });
addEventListener("hashchange", route);
let wide; addEventListener("resize", () => { clearTimeout(wide); wide = setTimeout(() => { if (S.page === "overview" && S.pulse && $("#flow")) drawFlow($("#flow"), S.pulse); }, 120); });

const THEMES = { "": "跟隨系統", light: "淺色", dark: "深色" };
function theme(t) { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; $("#themeName").textContent = THEMES[t]; }
const saved = () => { const t = localStorage.getItem("lantern.theme"); return t in THEMES ? t : ""; };
$("#themeBtn").onclick = () => { const all = Object.keys(THEMES), t = all[(all.indexOf(saved()) + 1) % 3]; t ? localStorage.setItem("lantern.theme", t) : localStorage.removeItem("lantern.theme"); theme(t); };
theme(saved());

/* 每 15 秒更新總覽；其他頁只更新待處理數。分頁沒在看就不問 */
let beat = 0;
setInterval(async () => {
  if (document.hidden) return;
  if (S.page === "overview" && $("#flow")) return route();
  if (++beat % 4 === 0) { if (S.page === "issues") return route(); S.issues = await api("issues").catch(() => S.issues); mark(); }
}, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden && ["overview", "issues"].includes(S.page)) route(); });

try {
  const [over, me, issues, pulse] = await Promise.all([api("overview"), fetch("/api/me").then((r) => r.json()), api("issues"), api("pulse?days=1")]);
  Object.assign(S, { over, me: me.id, issues, pulse });
  $("#ver").textContent = `v${over.version}`;
  $('[data-nav="users"]').hidden = local();
  mark();
} catch (e) { S.over = { effective: {} }; }
route();
