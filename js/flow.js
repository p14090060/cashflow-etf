// flow.js — 主動式 ETF 持股異動 treemap
// 從 index.html 行 846–1128 原樣搬出（2026-10-03 拆檔，未改內容）
// ⚠ 一律用傳統 <script> 載入，不要加 type="module"：
//   HTML 裡有 15 個行內 onclick 需要這些函式掛在 window 上。
let _flowData = null, _flowCells = [], _flowSel = null;
let _rankSorted = [];   // 排行頁當前榜單，搜尋定位用

// loading / ok / failed：成分 Tab 只在 ok 時出現，loading 與 failed 都不顯示
let _flowStatus = 'loading';
// Holdings-change scope only. General product data are retained.
function _flowInScope(code) { return !/^\d{5}D$/.test(code); }

// 首頁「主動 ETF 資金流向」卡的計數：最新一份 PCF 真的有持股異動的檔數（不是跨 ETF 彙總，只計數）。
// 只算：本次有抓到、PCF 有前進、異動就是這一份（flow_to＝data_date）、且有台股或海外異動；沿用舊紀錄的不算。
function homeFlowCount(d) {
  const etfs = (d && d.etfs) || {};
  let total = 0, n = 0; const days = [];
  for (const [code, e] of Object.entries(etfs)) {
    if (!_flowInScope(code) || !e || e.reason === 'not_applicable') continue;
    total++;
    if (e.fetched !== false && e.advanced === true && e.flow_to && e.flow_to === e.data_date
        && ((e.flow && e.flow.length) || (e.no_price && e.no_price.length))) { n++; days.push(e.data_date); }
  }
  days.sort();
  return { total: total, changed: n, from: days[0] || null, to: days[days.length - 1] || null };
}
function renderHomeFlowStat() {
  const el = document.getElementById('homeFlowStat');
  if (!el) return;
  const c = _flowData ? homeFlowCount(_flowData) : null;
  if (!c || !c.total) { el.hidden = true; el.textContent = ''; return; }
  const md = s => s.slice(5).replace('-', '/');
  el.textContent = c.changed
    ? c.total + ' 檔中 ' + c.changed + ' 檔有換股・資料 ' + md(c.from) + (c.to !== c.from ? '～' + md(c.to) : '')
    : '追蹤 ' + c.total + ' 檔・最新 PCF 皆無換股';
  el.hidden = false;
}

function fetchFlow() {
  // 先試同源相對路徑（GitHub Pages 上最新、本機開檔也能測），失敗再退 raw
  const ok = r => { if (!r.ok) throw 0; return r.json(); };
  return fetch('data/active_flow.json?t=' + Date.now()).then(ok)
    .catch(() => fetch('https://raw.githubusercontent.com/p14090060/cashflow-etf/main/data/active_flow.json?t=' + Date.now()).then(ok))
    .then(d => { _flowData = d; _flowStatus = 'ok'; renderHomeFlowStat(); detailOnFlowUpdate(); if (_flowLayerOn) _flowLayerRender(); else if (typeof Category !== "undefined") Category.onFlowData(); return d; })
    .catch(() => { _flowStatus = 'failed'; detailOnFlowUpdate(); return null; });
}

// Squarified treemap：把 items 依 value 填滿 (x,y,w,h)，盡量接近正方形
function squarify(items, x, y, w, h) {
  const out = [], total = items.reduce((s, i) => s + i.value, 0);
  if (!total || w <= 0 || h <= 0) return out;
  const scale = (w * h) / total;
  const nodes = items.map(i => Object.assign({}, i, { area: i.value * scale }));

  const worst = (row, len) => {
    const s = row.reduce((a, b) => a + b.area, 0);
    const mx = Math.max.apply(null, row.map(r => r.area));
    const mn = Math.min.apply(null, row.map(r => r.area));
    return Math.max((len * len * mx) / (s * s), (s * s) / (len * len * mn));
  };

  let rx = x, ry = y, rw = w, rh = h, i = 0;
  while (i < nodes.length && rw > 0.5 && rh > 0.5) {
    const vertical = rw >= rh;              // 寬 > 高：在左側疊一整欄
    const len = vertical ? rh : rw;
    const row = [nodes[i]];
    let j = i + 1;
    while (j < nodes.length && worst(row.concat([nodes[j]]), len) <= worst(row, len)) {
      row.push(nodes[j]); j++;
    }
    const thick = row.reduce((a, b) => a + b.area, 0) / len;
    let off = 0;
    for (const n of row) {
      const side = n.area / thick;
      out.push(Object.assign({}, n, vertical
        ? { x: rx, y: ry + off, w: thick, h: side }
        : { x: rx + off, y: ry, w: side, h: thick }));
      off += side;
    }
    if (vertical) { rx += thick; rw -= thick; }
    else          { ry += thick; rh -= thick; }
    i = j;
  }
  return out;
}

const _oku = v => (Math.abs(v) / 1e8).toFixed(1) + '億';
// price_date 原始值是 YYYYMMDD（20261008），畫面上和 data_date 一樣用 YYYY-MM-DD；其他格式原樣顯示
const _flowYmd = s => /^\d{8}$/.test(String(s)) ? String(s).replace(/^(\d{4})(\d{2})(\d{2})$/, '$1-$2-$3') : String(s);

// ── 資料日＋本期狀態、比較區間（持股異動頁與 Detail 共用同一套判斷）──
// 狀態只講欄位證實得了的事，順序不可對調：
//   沒取得新資料優先於一切（手上那份有沒有異動，不代表最新一份）；尚無基準、日期矛盾、欄位不明都不說「無異動」。
// 「上次」是另一件事：只看異動日是否早於資料日。
const _flowDay = v => {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return null;
  const t = Date.parse(v + 'T00:00:00Z');
  return !isNaN(t) && new Date(t).toISOString().slice(0, 10) === v ? v : null;
};
const _flowMd = (d, withYear) => (withYear ? d : d.slice(5)).replace(/-/g, '/');
function flowStatus(e, updated) {
  // 期貨／債券部位（00986D）：股票資料日是舊歷史，不能拿來當狀態；只列官方部位的日期
  const ne = e.non_equity_changes || e.non_equity_status;
  if (ne || e.reason === 'not_applicable') {
    const nd = _flowDay(ne && (ne.to || ne.as_of));
    return { kind: 'na', old: false, span: '', line: '官方資料' + (nd
        ? ' ' + _flowMd(nd, typeof updated === 'string' && updated.slice(0, 4) !== nd.slice(0, 4)) : '日不明')
      + '・' + (e.fetched === true ? '' : '本次未取得新資料，') + '不適用股票持股異動' };
  }
  const dd = _flowDay(e.data_date), from = _flowDay(e.flow_from), to = _flowDay(e.flow_to), seen = _flowDay(e.first_seen);
  const has = !!((e.flow && e.flow.length) || _npRows(e).length);
  const old = !!(has && dd && to && to < dd);
  let kind, text;
  if (e.fetched === false)                                { kind = 'missing';   text = '本次未取得新資料'; }
  else if (e.fetched !== true || !dd || e.anomaly)        { kind = 'unknown';   text = '本期狀態待確認'; }
  else if (e.reason === 'no_basis')                       { kind = 'baseline';  text = has ? '剛重建比對基準，尚無法比較' : '首次比對基準，尚無法比較'; }
  else if (!['ok', 'not_updated'].includes(e.reason))     { kind = 'unknown';   text = '本期狀態待確認'; }
  else if (has && !to || to && to > dd)                   { kind = 'unknown';   text = '日期不一致，本期狀態待確認'; }
  else if (has && to === dd)                              { kind = 'changed';   text = '本期有異動'; }
  // 剛建立基準的 ETF，同一份資料下一輪會變成 not_updated：從來沒比較過，不能說無異動（00419A／00421A 發生過）
  else if (!to && e.advanced !== true && !(seen && dd > seen)) { kind = 'baseline'; text = '首次比對基準，尚無法比較'; }
  else if (to === dd)                                     { kind = 'unknown';   text = '本期狀態待確認'; }
  // 這輪投信沒出新的（not_updated）：可能是同一份重跑，也可能中途重建過基準、從沒比較過，欄位分不出來。
  // 只講紀錄上的事實，不說「已更新」也不說「無異動」
  else if (e.advanced !== true)                           { kind = 'norecord';  text = '目前沒有新異動紀錄'; }
  else                                                    { kind = 'unchanged'; text = '已更新，本期無異動'; }
  // 年份：資料日與檔案更新日跨年、或比較區間與資料日不同年 → 顯示年份
  const upY = typeof updated === 'string' && /^\d{4}-/.test(updated) ? updated.slice(0, 4) : null;
  const ddY = !!(dd && upY && dd.slice(0, 4) !== upY);
  let span = '';
  if (has) {
    if (from && to && from < to) {
      const y = new Set([from, to, dd || to, upY ? upY + '-' : to].map(d => d.slice(0, 4))).size > 1;
      span = '比較區間 ' + _flowMd(from, y) + '→' + _flowMd(to, y);
    } else span = '比較區間日期不明';
  }
  return { kind: kind, old: old, span: span, line: (dd ? '持股資料 ' + _flowMd(dd, ddY) : '持股資料日不明') + '・' + text };
}
// 首屏三處一起寫，避免切換 ETF 時殘留上一檔的區間或「上次」標籤
function _flowHead(line, span, old) {
  // 舊快取的 index.html 沒有區間與標籤節點：略過，不讓整頁掛掉
  const set = (id, t) => { const el = document.getElementById(id); if (el) el.textContent = t; return el; };
  set('flowMeta', line);
  const sp = set('flowSpan', span || '');
  if (sp) sp.hidden = !span;
  set('flowBuyLb', old ? '上次加碼' : '加碼');
  set('flowSellLb', old ? '上次減碼' : '減碼');
}

// 取前 keep 檔，其餘併成「其他 N 檔」
function _trim(list, keep) {
  if (list.length <= keep) return list.slice();
  const head = list.slice(0, keep), tail = list.slice(keep);
  const sum = tail.reduce((s, x) => s + Math.abs(x.amount), 0);
  head.push({ code: '', name: '其他 ' + tail.length + ' 檔', amount: sum, top_etf: '', _agg: true });
  return head;
}

// 目前 ETF 的寫入目標（PHASE5_PLAN §3.4.3）：Flow 層開著 → 該層 ui.code（replace，不新增 history、不碰 folder.ui）；
// 分類原生 flow → 既有 folder.ui.code。
function flowSelect(code) {
  _flowSel = code;
  if (_flowLayerOn) Router.updateUi({ code: code }, 'flow');
  else if (typeof Category !== "undefined") Category.setFlowCode(code);
  renderFlow();
}

// ── Active Flow 快速搜尋（PO Change #3，PHASE5_PLAN §8.4）──
// selector 的第二種操作方式：範圍＝chips 同一份清單（_flowData.etfs），比對沿用 rank.js 的 _matchEtf，
// 選取直接 flowSelect(code)（與點 chip 相同，不寫新 history）。展開狀態與 query 只在記憶體，不進 Router。
let _flowQOpen = false;
const _FLOWQ_MAX = 8;
function _flowQEl(id) { return document.getElementById(id); }
function _flowQEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));
}
function _flowQSync() {
  const btn = _flowQEl('flowQBtn'), box = _flowQEl('flowQBox');
  if (!btn || !box) return;
  const ok = _flowStatus === 'ok' && !!_flowData;
  btn.disabled = !ok;
  if (!ok) _flowQOpen = false;
  box.hidden = !_flowQOpen;
  btn.setAttribute('aria-expanded', String(_flowQOpen));
}
function _flowQItems() {
  const all = (_flowData && _flowData.etfs) || {};
  return Object.keys(all).filter(_flowInScope).map(c => {
    const etf = (typeof ETFS !== 'undefined' && ETFS) ? ETFS.find(e => e.code === c) : null;
    return { code: c, name: all[c].name || (etf && etf.name) || '' };
  });
}
function flowQSearch() {
  const input = _flowQEl('flowQ'), list = _flowQEl('flowQList');
  if (!input || !list) return;
  const q = (input.value || '').trim().toUpperCase();
  if (!q) { list.innerHTML = ''; return; }
  const hits = _flowQItems().map(e => ({ e, s: _matchEtf(e, q) })).filter(x => x.s > 0)
    .sort((a, b) => b.s - a.s || a.e.code.localeCompare(b.e.code)).slice(0, _FLOWQ_MAX);
  list.innerHTML = hits.length
    ? hits.map(h => '<button type="button" class="flow-q-item" data-code="' + _flowQEsc(h.e.code) + '">' +
        '<b>' + _flowQEsc(h.e.code) + '</b><span>' + _flowQEsc(h.e.name) + '</span></button>').join('')
    : '<div class="flow-q-empty">找不到「' + _flowQEsc(input.value.trim()) + '」——這裡只找有持股異動資料的主動式 ETF</div>';
}
function flowQOpen() {
  if (_flowStatus !== 'ok' || !_flowData) return;
  _flowQOpen = true;
  _flowQSync();
  _flowQEl('flowQ').focus({ preventScroll: true });
  flowQSearch();
}
function flowQClose(focusBtn) {
  _flowQOpen = false;
  _flowQSync();
  if (focusBtn) _flowQEl('flowQBtn').focus({ preventScroll: true });
}
function flowQToggle() { if (_flowQOpen) flowQClose(true); else flowQOpen(); }
function flowQPick(code) {
  flowSelect(code);        // 與點 chip 完全相同：寫入目標依 §3.4.3、replace 不 push
  flowQClose(true);
}
// Flow 真正關閉（Flow 層關閉，或分類原生離開持股異動）→ 清空 query、恢復預設收起
function flowSearchReset() {
  const input = _flowQEl('flowQ'), list = _flowQEl('flowQList');
  if (input) input.value = '';
  if (list) list.innerHTML = '';
  _flowQOpen = false;
  _flowQSync();
}
(function () {
  const list = _flowQEl('flowQList'), head = _flowQEl('flowHead'), box = _flowQEl('flowQBox'), input = _flowQEl('flowQ');
  if (!list || !head || !box || !input) return;
  list.addEventListener('click', function (ev) {
    const b = ev.target.closest('.flow-q-item');
    if (b) flowQPick(b.dataset.code);
  });
  input.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Enter') return;
    ev.preventDefault();
    const first = _flowQEl('flowQList').querySelector('.flow-q-item');
    if (first) flowQPick(first.dataset.code);
  });
  // Esc（Blocking）：搜尋開啟時只關搜尋，不讓 Router 的 document keydown 關掉整個 Flow
  const onEsc = function (ev) {
    if (ev.key !== 'Escape' || !_flowQOpen) return;
    ev.stopPropagation();
    ev.preventDefault();
    flowQClose(true);
  };
  head.addEventListener('keydown', onEsc);
  box.addEventListener('keydown', onEsc);
})();

// ── Source-aware Flow 層（PHASE5_PLAN §3.4.2）──
// 持股異動內容節點（#page-check）只有一份：Flow 層顯示時移進 #flowLayer，關閉時移回 #catFlowHost。
// 來源畫面（Tools／排行／Detail）不卸載、不重繪，只被覆蓋，所以分頁、捲動、輸入自然保留；這裡不碰 window 捲動。
let _flowLayerOn = false;
function flowLayerVisible() { return _flowLayerOn; }
function _flowLayerRender() {
  renderFlow(_flowSel || undefined);
  // 從 Tools 卡進入且尚未選過時沿用 renderFlow 的預設選取，記到該層（setUi 只寫記憶體，不寫 history）
  if (_flowData && _flowSel) Router.setUi({ code: _flowSel }, 'flow');
}
function flowLayerShow(ui, overDetail) {
  const layer = document.getElementById('flowLayer');
  const node = document.getElementById('page-check');
  if (!layer || !node) return;
  layer.classList.toggle('over-detail', !!overDetail);
  const code = (ui && ui.code) || null;
  const wasOn = _flowLayerOn;
  if (!wasOn) {
    document.getElementById('flowLayerBody').appendChild(node);
    layer.hidden = false;
    layer.scrollTop = 0;
    _flowLayerOn = true;
  }
  if (!wasOn || (code && code !== _flowSel)) {
    if (code) _flowSel = code;
    _flowLayerRender();
  }
}
function flowLayerHide() {
  if (!_flowLayerOn) return;
  _flowLayerOn = false;
  const layer = document.getElementById('flowLayer');
  const host = document.getElementById('catFlowHost');
  const node = document.getElementById('page-check');
  if (host && node) host.appendChild(node);
  if (layer) { layer.hidden = true; layer.classList.remove('over-detail'); }
  flowSearchReset();
}

// 選取的代碼捲到選擇列中間附近：只調整 #flowChips 的 scrollLeft，不捲 window
function _flowChipIntoView() {
  const box = document.getElementById('flowChips');
  const a = box && box.querySelector('.flow-chip.active');
  if (!a || box.scrollWidth <= box.clientWidth) return;
  const want = a.offsetLeft - (box.clientWidth - a.offsetWidth) / 2;
  box.scrollLeft = Math.max(0, Math.min(box.scrollWidth - box.clientWidth, want));
}

// 海外持股（美股、日股…）查不到台股收盤價，算不出金額也畫不進 treemap。
// 但 PCF 本來就寫了增減股數，條列出來至少看得到「買賣了什麼、幾股」。
// 舊版 active_flow.json 的 no_price 是純字串陣列（只有代碼），要能一起吃，
// 否則 Action 還沒重跑之前這塊會整個爆掉。
// 彭博市場別代碼，**不是 ISO 國碼**，這兩套長得像但對不起來。
// 2026-10-02 實測全部持股共出現 14 種，每一種都拿成分股本身的身分核對過：
//   300757 CH = ROBOTECHNIK，深圳創業板的中國 A 股 → 陸，不是瑞士
//   （舊表照 ISO 把 CH 當瑞士，畫面上會把中國股標成「瑞」）
//   SDLF LN = 標準人壽（英）、UCG IM = 裕信（義）、ABN NA = 荷蘭銀行（荷）
//   AMUN FP = 東方匯理（法）、IFX GY = 英飛凌（德）、CABK SM = 凱克薩（西）
//   BOCHGR GA = 賽普勒斯銀行（掛雅典）、KBC BB = 比利時聯合金融（比）
//   009150 KS / KP = 三星電機，兩家投信寫法不同，都是韓國
// 舊表裡的 KR/GB/DE/FR/NL/CA/AU/SG/TW 是 ISO 碼，實測一次都沒出現過，已刪。
// 認不得的會原樣顯示代碼（見 _npList 的 || mkt），不會壞掉。
const _NP_MKT = { US:'美', JP:'日', HK:'港', CH:'陸', KS:'韓', KP:'韓',
                  LN:'英', GY:'德', FP:'法', IM:'義', NA:'荷', SM:'西',
                  GA:'希', BB:'比' };

function _npRows(e) {
  return (e.no_price || []).map(x =>
    (typeof x === 'string') ? { code: x, name: '', delta_shares: null } : x);
}

// 裸數字代碼（1815、3105…）可能是上櫃收盤暫缺的台股，也可能是東京裸四碼（6981 村田），
// 單憑代碼分不出來，所以只要清單裡有這種碼就不能宣稱「海外」，改用中性說法。
// 2026-12-03 TPEx 逾時，00406A 的 7 檔上櫃股就被標成「海外持股異動」。
function _npAllForeign(rows) {
  return rows.every(r => !/^\d{4,6}[A-Z]?$/.test(String(r.code || '').trim()));
}

function _npList(rows) {
  const body = rows.map(r => {
    // 統一投信給 Bloomberg 格式「TWLO US」「285A JP」，摩根給純代號「NVDA」，
    // 兩種都要認得：結尾是兩個大寫字母才當市場別切掉。
    const sp = String(r.code || '').trim().split(' ');
    let mkt = '';
    if (sp.length > 1 && sp[sp.length - 1].length === 2) mkt = sp.pop();
    const tick = sp.join(' ');
    const d = r.delta_shares;
    // 台股慣例：紅=加碼、綠=減碼，與 treemap 同一套語言
    const clr = (d == null) ? 'var(--dim)' : (d > 0 ? 'var(--vivid-up)' : 'var(--vivid-dn)');
    // 只靠 +/- 和顏色太弱：字小、又跟金額的呈現方式不一樣。直接寫出來。
    const txt = (d == null) ? '有異動'
              : (d > 0 ? '加碼 +' : '減碼 -') + Math.abs(d).toLocaleString() + ' 股';
    return '<div class="np-row">' +
      '<div class="np-id">' + tick +
        (mkt ? '<span class="np-mkt">' + (_NP_MKT[mkt] || mkt) + '</span>' : '') + '</div>' +
      '<div class="np-name">' + (r.name || '') + '</div>' +
      '<div class="np-d" style="color:' + clr + '">' + txt + '</div>' +
      '</div>';
  }).join('');
  return '<div class="np-wrap">' +
    '<div class="np-hd">' + (_npAllForeign(rows) ? '海外持股異動' : '查無收盤價的持股異動') +
      ' <b>' + rows.length + '</b> 檔　' +
      '查無報價來源，只列增減股數（紅加碼、綠減碼）</div>' +
    '<div class="np-list">' + body + '</div></div>';
}

// 空狀態一律走這裡：順手把框框縮起來，免得每個 return 點都要記得加 class
function _tmEmpty(box, html, cls) {
  box.classList.add('tm-slim');
  box.innerHTML = '<div class="tm-empty' + (cls ? ' ' + cls : '') + '">' + html + '</div>';
}

// ── treemap 格內字色（CP7）：依「token 色 × 透明度 疊在 treemap 底色上」的實際底色，取黑或白中對比較高者；
//    中間調格（黑白都 < 4.6）小字加淡底襯（.tm-weak-l／-d）。面積→透明度邏輯不變，只決定字色。
//    讀的是「當下」主題的 token，所以換主題時要重算（flowRecolor）。
// CP7 Visual Gate（PO：treemap 紅綠不可氧化）：格子底色不再用「token 色 × 透明度」疊在卡片底上（低透明度會混進灰／黑底而變磚紅、灰綠），
//   改為同一色相、高飽和度，只用「明度」表現深淺；data-a（面積→層級）語意不變，仍是 0.30～0.85。
//   [色相, 飽和度%, 最小格明度%, 最大格明度%]——light 小格淺、大格深；dark 小格深、大格亮。
const _TM_HSL = {
  light: { buy: [0, 84, 62, 44], sell: [142, 72, 50, 30] },
  dark:  { buy: [0, 74, 34, 52], sell: [142, 70, 24, 40] },
};
function _flowFill(side, a) {
  const t = document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
  const [h, sat, l0, l1] = _TM_HSL[t][side === 'buy' ? 'buy' : 'sell'];
  const k = Math.max(0, Math.min(1, (a - 0.30) / 0.55));
  const S = sat / 100;
  const rgb = L => { const f = n => { const kk = (n + h / 30) % 12, c = S * Math.min(L, 1 - L); return Math.round(255 * (L - c * Math.max(-1, Math.min(kk - 3, 9 - kk, 1)))); }; return [f(0), f(8), f(4)]; };
  // 對比保護（CP7 Visual Gate：取代文字後的羽化底襯）：中間調格黑白字都 < 4.6 時，同色相往暗調整明度直到白字 ≥ 4.6，
  // 讓每一格都能直接用乾淨的黑／白字，不再需要文字底襯。色相與飽和度不變，只是少數中間調格稍深。
  let L = (l0 + (l1 - l0) * k) / 100, c = rgb(L);
  while (L > 0.05 && _tmWeak(c)) { L -= 0.01; c = rgb(L); }
  return c;
}
function _tmLum(v) { const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }; return 0.2126 * f(v[0]) + 0.7152 * f(v[1]) + 0.0722 * f(v[2]); }
function _tmWeak(v) { const L = _tmLum(v); return 1.05 / (L + 0.05) < 4.6 && (L + 0.05) / (_tmLum([13, 17, 23]) + 0.05) < 4.6; }
function _flowInkCtx() {
  const lum = v => { const f = c => { c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }; return 0.2126 * f(v[0]) + 0.7152 * f(v[1]) + 0.0722 * f(v[2]); };
  const Ld = lum([13, 17, 23]);
  return function (side, a) {
    const L = lum(_flowFill(side, a));
    const w = 1.05 / (L + 0.05), d = (L + 0.05) / (Ld + 0.05);
    return w >= d ? ['#ffffff', w < 4.6] : ['#0d1117', d < 4.6];
  };
}
function _flowWeakCls(ink, weak) { return weak ? (ink === '#ffffff' ? ' tm-weak tm-weak-l' : ' tm-weak tm-weak-d') : ''; }
// 換主題時就地重算每格字色與底襯（不重畫 treemap：ETF、選取、搜尋 query、捲動、面積與透明度都不動）
function flowRecolor() {
  const box = document.getElementById('treemap');
  if (!box) return;
  const cells = box.querySelectorAll('.tm-cell[data-side]');
  if (!cells.length) return;
  const inkFor = _flowInkCtx(box);
  cells.forEach(c => {
    const [ink, weak] = inkFor(c.dataset.side, +c.dataset.a);
    c.style.background = 'rgb(' + _flowFill(c.dataset.side, +c.dataset.a).join(',') + ')';   // 底色也依主題重算（只換色，面積與層級不動）
    c.style.color = ink;
    c.classList.remove('tm-weak', 'tm-weak-l', 'tm-weak-d');
    if (weak) c.classList.add(...(_flowWeakCls(ink, weak).trim().split(' ')));
  });
}
document.addEventListener('etf:themechange', flowRecolor);

// 非股票部位狀態（00986D，PO 2026-11-07）：與 json_safe.check_non_equity_status 同一套判定，無效就當沒有
const _NE_FUNDS = { '00986D': 'ETF25' };
function _flowNonEquity(code, e, updated) {
  const s = e && e.non_equity_status;
  if (!s || typeof s !== 'object' || !_NE_FUNDS[code]) return null;
  const keys = Object.keys(s).sort().join(',');
  const day = v => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v) && !isNaN(Date.parse(v + 'T00:00:00Z'))
    && new Date(Date.parse(v + 'T00:00:00Z')).toISOString().slice(0, 10) === v;
  const src = s.source || {};
  const ok = keys === 'as_of,code,format,sections,source,status' && s.format === 'non-equity-pcf/v1' && s.code === code
    && s.status === 'not_applicable' && JSON.stringify(s.sections) === '["futures","bonds","funds"]'
    && day(s.as_of) && typeof updated === 'string' && s.as_of <= updated.slice(0, 10)
    && Object.keys(src).sort().join(',') === 'sha256,url'
    && src.url === 'https://www.fhtrust.com.tw/api/assetsExcel/' + _NE_FUNDS[code] + '/' + s.as_of.replace(/-/g, '')
    && typeof src.sha256 === 'string' && /^[0-9a-f]{64}$/.test(src.sha256);
  return ok ? s : null;
}

// 有效非股票狀態：不畫舊股票 treemap／買賣合計／持股數，只講官方資料日與不適用股票 Flow
function _flowRenderNonEquity(box, e, s) {
  _flowHead('官方持股為期貨、債券與基金部位');
  document.getElementById('flowBuy').textContent = '—';
  document.getElementById('flowSell').textContent = '—';
  document.getElementById('flowCover').textContent =
    '資料來源：' + e.issuer + '投信官網持股檔　官方資料日 ' + s.as_of;
  document.getElementById('flowTip').textContent = e.fetched === true
    ? 'ℹ 官方非股票資料已取得（' + s.as_of + '）：沒有可採的股票或正數基金單位，不適用股票持股異動'
    : '⚠ 本次自動抓取未取得新資料，以下沿用先前保存的狀態（官方資料日 ' + s.as_of + '）';
  document.getElementById('flowForeign').innerHTML = '';
  document.getElementById('flowNote').hidden = true;
  _tmEmpty(box, e.name + ' 目前持有期貨、債券與基金部位，沒有股票可比較<br>'
    + '（官方資料日 ' + s.as_of + '，不適用股票持股異動）');
}

// 00986D 三區部位增減（non_equity_changes）：與 json_safe.check_non_equity_changes 同一套判定，無效就當沒有
const _NE_SEC = [['bonds', '債券面額增減', '面額'], ['futures', '期貨口數增減', '口'], ['funds', '基金單位增減', '單位']];
function _flowNeChanges(code, e, updated) {
  const c = e && e.non_equity_changes;
  if (!c || typeof c !== 'object' || !_NE_FUNDS[code]) return null;
  const day = v => typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v)
    && new Date(Date.parse(v + 'T00:00:00Z') || NaN).toString() !== 'Invalid Date'
    && new Date(Date.parse(v + 'T00:00:00Z')).toISOString().slice(0, 10) === v;
  const int = v => typeof v === 'number' && Number.isInteger(v);
  const src = c.source || {};
  const partial = c.format === 'non-equity-changes/v2';
  if (Object.keys(c).sort().join(',') !== 'bonds,code,format,from,funds,futures,source,status,to' || !['non-equity-changes/v1', 'non-equity-changes/v2'].includes(c.format)
      || c.code !== code || !day(c.to) || typeof updated !== 'string' || c.to > updated.slice(0, 10)
      || Object.keys(src).sort().join(',') !== 'sha256,url'
      || src.url !== 'https://www.fhtrust.com.tw/api/assetsExcel/' + _NE_FUNDS[code] + '/' + c.to.replace(/-/g, '')
      || typeof src.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(src.sha256)) return null;
  if (partial && c.funds !== null) return null;
  if (c.status === 'baseline') return (c.from === null && _NE_SEC.every(([k]) => partial && k === 'funds' ? c[k] === null : Array.isArray(c[k]) && !c[k].length)) ? c : null;
  if (c.status !== 'compared' || !day(c.from) || c.from >= c.to) return null;
  for (const [k] of _NE_SEC) {
    if (partial && k === 'funds') continue;
    if (!Array.isArray(c[k])) return null;
    const seen = new Set();
    for (const r of c[k]) {
      const keys = 'after,before,code,delta,name' + (k === 'bonds' ? ',currency' : '');
      if (!r || typeof r !== 'object' || Object.keys(r).sort().join(',') !== keys.split(',').sort().join(',')) return null;
      if (typeof r.code !== 'string' || !r.code || seen.has(r.code) || typeof r.name !== 'string') return null;
      if (![r.before, r.after, r.delta].every(int) || r.before < 0 || r.after < 0 || r.delta !== r.after - r.before || !r.delta) return null;
      if (k === 'bonds' && !(typeof r.currency === 'string' && /^[A-Z]{3}$/.test(r.currency))) return null;
      seen.add(r.code);
    }
  }
  return c;
}

// 三區條列：前後官方資料日、代碼／名稱、前值→後值、差額與單位。只講部位增減，不稱買賣、不算金額
function _flowRenderNeChanges(box, e, c) {
  const esc = _flowQEsc, n = v => v.toLocaleString();
  _flowHead(c.funds === null ? '官方期貨與債券部位；基金單位未提供或缺比較基準' : '官方持股為期貨、債券與基金部位');
  document.getElementById('flowBuy').textContent = '—';
  document.getElementById('flowSell').textContent = '—';
  document.getElementById('flowCover').textContent = '資料來源：' + e.issuer + '投信官網持股檔　官方資料日 '
    + (c.from ? c.from + ' → ' : '') + c.to;
  const total = _NE_SEC.reduce((s, [k]) => s + (Array.isArray(c[k]) ? c[k].length : 0), 0);
  const tips = [];
  if (e.fetched !== true) tips.push('⚠ 本次自動抓取未取得新資料，以下沿用先前保存的部位增減（官方資料日 ' + c.to + '）');
  if (c.status === 'baseline') tips.push('ℹ 建立基準（官方資料日 ' + c.to + '），尚無可比較前值');
  else if (!total) tips.push('ℹ ' + c.from + ' → ' + c.to + ' 已取得且可比較的部位數量相同');
  else tips.push('ℹ ' + c.from + ' → ' + c.to + ' 部位數量增減 ' + total + ' 列');
  if (c.funds === null) tips.push('基金單位未提供或缺比較基準，不當成零、不推算清空');
  document.getElementById('flowTip').textContent = tips.join('　');
  const note = document.getElementById('flowNote');
  note.hidden = false;
  note.innerHTML = '⚠ 以下為兩份官方持股檔的<b>部位數量差</b>，不是確認的買進／賣出，也不代表經理人主動加碼或減碼；'
    + '申購贖回、債券到期、期貨轉倉、公司行動都可能造成增減。期貨不同月份合約分列，不併計。';
  document.getElementById('flowForeign').innerHTML = c.status === 'compared' && (total || c.funds === null) ? _NE_SEC.map(([k, title, unit]) => {
    const rows = c[k];
    if (rows === null) return '<details class="np-wrap ne-sec" data-sec="funds"><summary class="np-hd">基金單位無法比較</summary><div class="np-list">本期或前期官方檔未提供基金區段，不視為零部位。</div></details>';
    const body = rows.length ? rows.map(r => {
      const u = k === 'bonds' ? ' ' + esc(r.currency) : ' ' + unit;
      const clr = r.delta > 0 ? 'var(--vivid-up)' : 'var(--vivid-dn)';
      // 窄螢幕上名稱與前後值換到第二行整列顯示，不被省略號截掉
      return '<div class="np-row ne-row" style="flex-wrap:wrap" data-sec="' + k + '" data-code="' + esc(r.code) + '">'
        + '<div class="np-id">' + esc(r.code) + '</div>'
        + '<div class="np-name" style="order:3;flex-basis:100%;white-space:normal">' + esc(r.name) + '<br><span style="color:var(--dim)">' + (k === 'bonds' ? '面額' + u + ' ' : '')
        + n(r.before) + ' → ' + n(r.after) + (k === 'bonds' ? '' : u) + '</span></div>'
        + '<div class="np-d" style="margin-left:auto;color:' + clr + '">部位' + (r.delta > 0 ? '增加 +' : '減少 -') + n(Math.abs(r.delta)) + u + '</div></div>';
    }).join('') : '<div class="np-row"><div class="np-name">本區公告部位數量相同</div></div>';
    return '<details class="np-wrap ne-sec" data-sec="' + k + '"' + (rows.length ? ' open' : '') + '><summary class="np-hd">'
      + title + ' <b>' + rows.length + '</b> 列（' + c.from + ' → ' + c.to + '）</summary><div class="np-list">' + body + '</div></details>';
  }).join('') : '';
  _tmEmpty(box, e.name + ' 持有期貨、債券與基金部位，不適用股票持股異動<br>'
    + (c.status === 'baseline' ? '（官方資料日 ' + c.to + '：建立基準，尚無可比較前值）'
       : !total ? '（' + c.from + ' → ' + c.to + '：已取得且可比較的部位數量相同）' : '（部位增減見下方條列）'));
}

function renderFlow(code) {
  if (code) _flowSel = code;
  const box = document.getElementById('treemap');
  if (!box) return;
  const draw = () => {
    const d = _flowData;
    if (!d) { _flowHead('持股資料載入失敗'); _tmEmpty(box, '持股異動資料載入失敗'); return; }

    const all = d.etfs || {};
    const codes = Object.keys(all).filter(_flowInScope).sort();
    if (!codes.length) { _tmEmpty(box, '目前沒有可用的主動式 ETF 資料'); return; }

    // 預設選異動金額最大的那檔，最有得看
    if (!_flowSel || !codes.includes(_flowSel)) {
      _flowSel = codes.slice().sort((a, b) =>
        (Math.abs(all[b].buy) + Math.abs(all[b].sell)) - (Math.abs(all[a].buy) + Math.abs(all[a].sell)))[0];
    }
    const e = all[_flowSel];

    // F2：單列橫向選擇器（PHASE5_PLAN §8.3）。button 才能用鍵盤／讀屏操作；選取項標 aria-pressed
    document.getElementById('flowChips').innerHTML = codes.map(c =>
      '<button type="button" class="flow-chip' + (c === _flowSel ? ' active' : '') + '" data-code="' + c + '"'
      + ' aria-pressed="' + (c === _flowSel) + '" onclick="flowSelect(\'' + c + '\')">' + c + '</button>').join('');
    _flowChipIntoView();
    _flowQSync();
    document.getElementById('flowSelName').textContent = e.name || _flowSel;
    const nc = _flowNeChanges(_flowSel, e, d.updated);
    if (nc) { _flowRenderNeChanges(box, e, nc); return; }
    const ne = _flowNonEquity(_flowSel, e, d.updated);
    if (ne) { _flowRenderNonEquity(box, e, ne); return; }

    const st = flowStatus(e, d.updated);
    _flowHead(st.line, st.span, st.old);
    // 全海外持股的 ETF 換再多也算不出金額，顯示「+0.0億」會被讀成「沒動作」
    const hasAmt = !!(e.buy || e.sell);
    document.getElementById('flowBuy').textContent  = hasAmt ? '+' + _oku(e.buy || 0)  : '—';
    document.getElementById('flowSell').textContent = hasAmt ? '-' + _oku(e.sell || 0) : '—';
    // 資料日與本期狀態在 ETF 名稱下方（flowMeta），這裡不重複
    document.getElementById('flowCover').textContent =
      '資料來源：' + e.issuer + '投信官網公告 PCF（申購買回清單）' +
      (e.holdings != null ? '　持股 ' + e.holdings + ' 檔' : '') +
      (e.price_date ? '　金額以 ' + _flowYmd(e.price_date) + ' 收盤價換算' : '') +
      '　PCF 公告通常落後行情 1~2 天';
    const npRows = _npRows(e), np = npRows.length;
    const tips = [];
    // 「沒取得新資料／本期無異動」已移到 ETF 名稱下方（flowStatus），原本在圖下方、手機首屏看不到。
    // flow_to 晚於 data_date（統一投信同一天查兩次日期不同，程式保留較早的資料日）：
    // 不能再說「最新 PCF 持股無異動」——下面的異動就是比資料日更新的那份，照原始日期並列。
    const toAhead = !!(e.flow_to && e.data_date && e.flow_to > e.data_date);
    if (toAhead)
      tips.push('⚠ 投信公告的資料日（' + e.data_date + '）早於異動比較區間（'
                + e.flow_from + ' → ' + e.flow_to + '），兩者日期不一致，以下依原始資料呈現');
    // 全池同步等比例增減＝申購贖回造成的規模變動，不是經理人換股，一定要講明
    if (e.scale_pct != null)
      tips.push('⚠ ' + (st.kind === 'changed' ? '本期' : '這次比較') + '幾乎所有持股同步變動 ' + (e.scale_pct > 0 ? '+' : '') + e.scale_pct +
                '%，屬基金規模增減（申購／贖回），非經理人選股');
    // 混合型 ETF（00997A 51 檔裡只有 4 檔台股）的金額只涵蓋台股那幾檔，
    // 不標的話會被當成整檔基金的動作。np 與 tips 都在上面才宣告，
    // 這段一定要放在它們之後——const 有 TDZ，寫前面是 ReferenceError 整頁掛掉。
    if (np && (e.changed || 0) > 0)
      tips.push(_npAllForeign(npRows)
        ? '※ 上方金額僅計台股部分，海外持股見下方藍色清單'
        : '※ 上方金額僅計查得到收盤價的持股，其餘見下方藍色清單');
    document.getElementById('flowTip').textContent = tips.join('　');
    // 一定要在所有 early return 之前畫。no_basis 與「rows 空」那兩條路徑都會
    // 提前 return，寫在後面的話，全海外持股那幾檔反而永遠看不到清單。
    document.getElementById('flowForeign').innerHTML = np ? _npList(npRows) : '';

    // 說明框跟著下面實際畫出來的東西走。什麼都沒有還留著「面積＝金額」，
    // 等於在解釋一張不存在的圖；全海外那幾檔連面積都沒有，只有股數。
    // 和 flowForeign 一樣，必須寫在所有 early return 之前。
    const hasTree = (e.flow || []).length > 0;
    const noteEl  = document.getElementById('flowNote');
    noteEl.hidden = !(hasTree || np);
    noteEl.innerHTML = hasTree
      ? '⚠ 金額為<b>兩份公開 PCF 快照相減的推估值</b>，不等同基金實際成交；'
        + '除權息、股票分割、成分股調整都可能造成假訊號。'
        + '面積＝金額，<b>紅加碼、綠減碼</b>（台股慣例）。'
      : '⚠ 增減股數為<b>兩份公開 PCF 快照相減的推估值</b>，不等同基金實際成交；'
        + '除權息、股票分割、成分股調整都可能造成假訊號。';

    if (st.kind === 'baseline' && !hasTree && !np) {      // 有上次紀錄就照畫，不和上方的「上次加碼」互相矛盾
      _tmEmpty(box, '這檔還沒有前一份持股可比對<br>' +
        '（' + e.issuer + '投信官網沒有歷史查詢，要等下一份 PCF 公告）');
      return;
    }
    const rows = e.flow || [];
    if (!rows.length) {
      // 全海外持股的 ETF（00989A、00402A…）換股時 rows 會是空的——不是沒動，
      // 是查不到台股收盤價算不出金額。這兩種要分開講，否則畫面會自相矛盾：
      // 上面提示「另有 N 檔海外持股有異動」，下面卻寫「持股與前一份相同」。
      if (np) {
        _tmEmpty(box, '這次異動的 ' + np + ' 檔'
          + (_npAllForeign(npRows) ? '都是海外持股，無台股報價' : '都查不到收盤價') + '，換算不出金額<br>'
          + '明細見下方清單', 'sea');
      } else {
        _tmEmpty(box, e.name + ' 目前沒有可顯示的調整紀錄<br>'
          + (st.kind === 'unchanged' ? '（持股與前一份相同）' : '（本期狀態見上方）'));
      }
      return;
    }

    // 一定要在量尺寸之前還原高度。還掛著 tm-slim 的話 height:auto，
    // clientHeight 量到的是上一次空狀態的高度，treemap 會被畫扁。
    box.classList.remove('tm-slim');
    const W = box.clientWidth, H = box.clientHeight;
    const buys  = _trim(rows.filter(s => s.amount > 0), 14);
    const sells = _trim(rows.filter(s => s.amount < 0).map(s => Object.assign({}, s, { amount: -s.amount })), 12);
    const bSum = buys.reduce((s, x) => s + x.amount, 0);
    const sSum = sells.reduce((s, x) => s + x.amount, 0);
    const tot  = bSum + sSum;
    if (!tot) { _tmEmpty(box, '這段比較區間無金額異動'); return; }

    let sellW = Math.round(W * sSum / tot);
    sellW = Math.max(0, Math.min(W, sellW));
    const cells = []
      .concat(squarify(sells.map(s => ({ d: s, value: s.amount })), 0, 0, sellW, H).map(c => (c.side = 'sell', c)))
      .concat(squarify(buys .map(s => ({ d: s, value: s.amount })), sellW, 0, W - sellW, H).map(c => (c.side = 'buy', c)));

    _flowCells = cells.map(c => c.d);          // 點擊時用索引查回原始資料
    // CP7 fix：格內字色依實際底色決定（見 _flowInk）；換主題時由 flowRecolor() 就地重算，不重畫
    const _inkFor = _flowInkCtx(box);
    box.innerHTML = cells.map((c, idx) => {
      const s = c.d, big = Math.min(c.w, c.h);
      // 台股慣例：紅=加碼(正)、綠=減碼(負)。與 App 其他頁的 --up/--dn、retClr 一致，
      // 不要改成歐美的綠漲紅跌，同一個 App 用兩套相反的顏色語言會讓人讀反。
      const alpha = +(0.30 + Math.min(0.55, c.w * c.h / (W * H) * 3)).toFixed(2);
      const bg = 'rgb(' + _flowFill(c.side, alpha).join(',') + ')';   // CP7 Visual Gate：乾淨紅綠，層級＝明度（見 _flowFill）
      const [ink, weak] = _inkFor(c.side, alpha);
      const fs   = Math.max(11, Math.min(19, big / 4.0));   // 手機上 9px 太小，下限拉到 11
      const show = c.w > 42 && c.h > 26;
      const sub  = c.w > 58 && c.h > 46;
      return '<div class="tm-cell' + _flowWeakCls(ink, weak) + '" data-side="' + c.side + '" data-a="' + alpha + '" style="left:' + c.x.toFixed(1) + 'px;top:' + c.y.toFixed(1) +
        'px;width:' + c.w.toFixed(1) + 'px;height:' + c.h.toFixed(1) + 'px;background:' + bg + ';color:' + ink + '"' +
        ' onclick="flowTap(' + idx + ')">' +
        (show ? '<div class="tm-name" style="font-size:' + fs.toFixed(0) + 'px">' + s.name + '</div>' : '') +
        (sub  ? '<div class="tm-amt"  style="font-size:' + (fs * .78).toFixed(0) + 'px">' + _oku(s.amount) + '</div>' : '') +
        (sub && s.delta_shares ? '<div class="tm-etf" style="font-size:' + (fs * .66).toFixed(0) + 'px">' +
          (s.delta_shares > 0 ? '+' : '') + Math.round(s.delta_shares / 1000) + '張</div>' : '') +
        '</div>';
    }).join('');
  };

  if (_flowData) draw(); else fetchFlow().then(draw);
}

function flowTap(idx) {
  const s = _flowCells[idx];
  const tip = document.getElementById('flowTip');
  if (!s || !tip) return;
  if (s._agg) { tip.textContent = s.name + '　合計 ' + _oku(s.amount); return; }
  const dir = s.amount > 0 ? '加碼' : '減碼';
  tip.textContent = s.code + ' ' + s.name + '　' + dir + ' ' + _oku(s.amount) +
    '　' + (s.delta_shares > 0 ? '+' : '') + (s.delta_shares || 0).toLocaleString() + ' 股';
}

// PHASE3_PLAN §9.2 F-d：視窗尺寸、方向、visualViewport（鍵盤開關、可視區平移）變動時，持股異動可見就重繪。
// 低高度時 treemap 的高度也會跟著變，只聽 window.resize 不夠。
function flowRedrawIfVisible() {
  if (_flowLayerOn || (typeof Category !== "undefined" && Category.isFlowVisible())) renderFlow();
}
window.addEventListener('resize', flowRedrawIfVisible);
window.addEventListener('orientationchange', flowRedrawIfVisible);
if (window.visualViewport) {
  window.visualViewport.addEventListener('resize', flowRedrawIfVisible);
  window.visualViewport.addEventListener('scroll', flowRedrawIfVisible);
}

