/* 介面語言：中文和英文（docs/languages.md）。中文字串就是鍵，英文在 en.js；沒翻到的照樣顯示中文（tests/test_i18n.py 會抓漏）。
 * 回答和翻譯用哪種語言是另一回事，由伺服器決定。UI 是 boot.js 選好的：選過的 → 瀏覽器的語言清單裡有中文就中文 → 英文。 */
const UI = document.documentElement.dataset.ui, LOCALE = UI === "en" ? "en" : "zh-TW";

/** T("清除對話")，或夾著值的 T`共 ${n} 篇`（鍵是「共 {0} 篇」）。結尾的 #cite 只給翻譯分辨用，不會顯示：T("引用#cite")。
 *  英文可以寫 {0|paper|papers}：第 0 個值是 1 就用前面那個。 */
function T(s, ...v) {
  const key = typeof s === "string" ? s : s.reduce((a, x, i) => `${a}{${i - 1}}${x}`);
  const to = (UI === "en" && EN[key]) || key.replace(/#[a-z]+$/, "");
  return to.replace(/\{(\d)(?:\|([^|}]*)\|([^|}]*))?\}/g, (_, i, one, many) => (one === undefined ? v[i] : +v[i] === 1 ? one : many));
}

/** 伺服器回的訊息：先找一模一樣的，再找夾著值的（「規劃：{0}」）。都沒有就照原樣。 */
const SAYS = UI === "en" ? Object.keys(EN_SERVER).filter((k) => k.includes("{0}")).map((k) =>
  [new RegExp(`^${k.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{\d\}/g, "([^]*)")}$`), k]) : [];
function said(msg) {
  if (UI !== "en" || typeof msg !== "string") return msg;
  if (EN_SERVER[msg] || EN[msg]) return EN_SERVER[msg] || EN[msg];
  for (const [re, k] of SAYS) {
    const m = re.exec(msg);
    if (m) return EN_SERVER[k].replace(/\{(\d)\}/g, (_, i) => said(m[+i + 1]));
  }
  return msg;
}

/** 寫死在 HTML 裡的中文。data-ctx：同一個中文在這裡是別的意思（T 的 #）。 */
if (UI === "en") {
  const put = (el, s) => { const key = s.trim(), ctx = el.closest("[data-ctx]")?.dataset.ctx, to = (ctx && EN[`${key}#${ctx}`]) || EN[key]; return to ? s.replace(key, () => to) : s; };
  const walk = document.createTreeWalker(document.documentElement, NodeFilter.SHOW_TEXT, (n) => (/^(SCRIPT|STYLE)$/.test(n.parentElement.tagName) || !/[^\x00-\x7f]/.test(n.data) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT));
  while (walk.nextNode()) walk.currentNode.data = put(walk.currentNode.parentElement, walk.currentNode.data);
  for (const a of ["title", "aria-label", "placeholder", "alt"]) for (const el of document.querySelectorAll(`[${a}]`)) el.setAttribute(a, put(el, el.getAttribute(a)));
}
document.documentElement.dataset.ready = "";
