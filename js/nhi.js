// ── 工具 → 二代健保：幾張內不扣（PO 2026-12-15）──────────────────────────
// 資料：data/nhi_supplement.json（scripts/fetch_nhi_supplement.py；最近一次實際配發的每單位金額＋股利／利息所得占比，附 MOPS 出處）
// 計算：股利所得、利息所得各自「單次 ≥ 20,000 元」才扣 2.11%。起扣單位數＝ceil(20000 ÷ (每單位金額 × 占比))，取兩者中較早達標者；
//       起扣張數＝ceil(單位數 ÷ 1000)；「N 張內不扣」＝起扣張數 − 1。全部用整數運算，避免浮點把剛好整除的情況多算一張。
// 搜尋：🔍 展開輸入框，輸入代碼或名稱即篩選；搜得到但沒有結果者列原因（nhiReason）。
// 排序：不扣（台股型且兩項占比皆 0）在前、同群依成交量；其餘依「約多少錢以內不扣」由大到小。只排 class＝domestic（台股型）；
//       海外型另列一段不給張數；無法判斷國內／海外者不列。文案只寫事實，不寫划算／建議。
let NHI_DOC;                      // undefined＝讀取中；null＝讀不到
let _nhiInfoOpen = false;
let _nhiFind = '', _nhiFindOpen = false;   // 搜尋（PO 2026-12-16）：只存記憶體，與排行頁 🔍 同模式

function _nhiSyncFind() {
  const fb = document.getElementById('nhiFindBox'), b = document.getElementById('nhiFindBtn');
  if (!fb || !b) return;
  fb.hidden = !_nhiFindOpen;
  b.setAttribute('aria-expanded', String(_nhiFindOpen));
  b.classList.toggle('on', _nhiFindOpen || !!_nhiFind);
}
function nhiToggleFind() {
  _nhiFindOpen = !_nhiFindOpen;
  _nhiSyncFind();
  if (_nhiFindOpen) document.getElementById('nhiFind').focus({ preventScroll: true });
}
function findInNhi() {
  _nhiFind = (document.getElementById('nhiFind').value || '').trim();
  document.getElementById('nhiFindClear').hidden = !_nhiFind;
  if (_nhiFind) _nhiFindOpen = true;
  _nhiSyncFind();
  renderNhi();
}
function clearNhiFind() {
  document.getElementById('nhiFind').value = '';
  _nhiFind = '';
  document.getElementById('nhiFindClear').hidden = true;
  _nhiSyncFind();
  renderNhi();
}
// 代碼完全相同 3／代碼開頭 2／代碼或名稱包含 1（與排行頁 _matchEtf 相同規則）
function _nhiMatch(e, q) {
  const code = String(e.code || '').toUpperCase(), name = String(e.name || '');
  if (code === q) return 3;
  if (code.startsWith(q)) return 2;
  return (code.includes(q) || name.toUpperCase().includes(q)) ? 1 : 0;
}
// 搜得到、但沒有結果的 ETF：一律說明原因，不讓使用者以為漏掉（PO 2026-12-16）
function nhiReason(e) {
  if (e.div_frequency === '不配息') return '此檔不配息，不會因配息被扣二代健保';
  const d = NHI_DOC && NHI_DOC.etfs[e.code];
  if (!d || !d.period || !nhiView(e.code)) return '尚無配息組成資料（尚未配息，或還沒取得投信公告），暫無法估算';
  // 上櫃：有櫃買資產類別（債券、多資產、混合持股等）照實列出；還沒取得類別才說缺來源
  if (d.class === 'unknown') return '無法判斷配息來自國內或海外，暫無法估算'
    + (!e.otc ? '' : d.category ? '（櫃買分類：' + d.category + '）' : '（上櫃 ETF 尚未取得分類）');
  if (!(e.price > 0)) return '目前沒有參考價格，暫無法換算張數';
  return '暫無法估算';
}

function _nhiLoad() {
  const ok = r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); };
  return fetch('data/nhi_supplement.json?t=' + Date.now()).then(ok)
    .catch(() => fetch('https://raw.githubusercontent.com/p14090060/cashflow-etf/main/data/nhi_supplement.json?t=' + Date.now()).then(ok))
    .then(d => { NHI_DOC = (d && d.schema === 1 && d.etfs && typeof d.etfs === 'object') ? d : null; renderNhi(); })
    .catch(() => { NHI_DOC = null; renderNhi(); });
}

// 十進位字串 → [整數, 小數位數]；格式不符回 null
function _nhiDec(s) {
  const m = /^(\d+)(?:\.(\d+))?$/.exec(typeof s === 'string' ? s : '');
  if (!m) return null;
  const f = m[2] || '';
  return [BigInt(m[1] + f), f.length];
}
// 單一所得類別的起扣單位數；占比 0 → null（不會扣）
function _nhiStartUnits(amount, pct) {
  const a = _nhiDec(amount), p = _nhiDec(pct);
  if (!a || !p || a[0] <= 0n) return undefined;
  if (p[0] === 0n) return null;
  // 每單位該類所得 = a/10^af × p/10^pf / 100 → 單位數 ≥ 20000 × 100 × 10^(af+pf) ÷ (a × p)
  const num = 2000000n * (10n ** BigInt(a[1] + p[1])), den = a[0] * p[0];
  return (num + den - 1n) / den;
}
function nhiView(code) {
  const e = NHI_DOC && NHI_DOC.etfs[code], p = e && e.period;
  if (!p) return null;
  const ud = _nhiStartUnits(p.amount, p.dividend_pct), ui = _nhiStartUnits(p.amount, p.interest_pct);
  if (ud === undefined || ui === undefined) return null;
  const mon = /^\d{4}-(\d{2})-\d{2}$/.exec(p.ex_dividend_date || '');
  const base = { cls: e.class, period: mon ? (+mon[1]) + ' 月' : '', p: p };
  // 「不扣」只給台股型：海外型／無法判斷者即使上期占比 0，也可能含大陸地區來源所得（健保視同國內），不下結論（PO 2026-12-15）
  if (ud === null && ui === null && e.class === 'domestic') return Object.assign(base, { exempt: true });
  if (e.class !== 'domestic') return Object.assign(base, { exempt: false, lots: null });
  const units = [ud, ui].filter(x => x !== null).reduce((m, x) => x < m ? x : m);
  const lots = (units + 999n) / 1000n;
  return Object.assign(base, { exempt: false, lots: Number(lots), safe: Number(lots) - 1 });
}
function _nhiWan(lots, price) {
  const v = lots * 1000 * price / 10000;
  if (v >= 10000) return (Math.round(v / 100) / 100).toString() + ' 億';
  return (v >= 100 ? Math.round(v).toLocaleString('zh-TW') : (Math.round(v * 10) / 10).toString()) + ' 萬';
}
function nhiText(v, price) {
  if (v.exempt) return '⭐ 依上期組成估算：不扣';
  if (v.safe <= 0) return '1 張起就會扣';
  return v.safe.toLocaleString('zh-TW') + ' 張內不扣' + (price > 0 ? '<span class="nhi-wan">（約 ' + _nhiWan(v.safe, price) + '元）</span>' : '');
}

function renderNhi() {
  const rowsEl = document.getElementById('nhiRows');
  if (!rowsEl) return;
  const esc = typeof _rankEsc === 'function' ? _rankEsc : (s => String(s));
  const state = document.getElementById('nhiState'), osEl = document.getElementById('nhiOverseas');
  if (!NHI_DOC || typeof ETFS === 'undefined' || !Array.isArray(ETFS)) {
    state.textContent = NHI_DOC === null ? '二代健保資料暫時讀不到，請稍後再試' : '資料讀取中…';
    rowsEl.innerHTML = ''; osEl.innerHTML = '';
    return;
  }
  const items = [], overseas = [];
  for (const e of ETFS) {
    if (!e || !(e.price > 0)) continue;
    const v = nhiView(e.code);
    if (!v) continue;
    if (v.exempt || v.lots != null) items.push({ e: e, v: v, amt: v.exempt ? Infinity : v.safe * 1000 * e.price });
    else if (v.cls === 'overseas') overseas.push({ e: e, v: v });
  }
  items.sort((a, b) => (b.v.exempt - a.v.exempt) || (a.v.exempt ? (b.e.cur_vol || 0) - (a.e.cur_vol || 0) : b.amt - a.amt)
    || (a.e.code < b.e.code ? -1 : 1));
  if (!_nhiFind) state.textContent = items.length ? '目前 ' + items.length + ' 檔有資料・依最近一次實際配息計算，下一期可能不同' : '目前沒有可計算的資料';
  const row = (x, rank) => {
    const e = x.e, code = esc(e.code), name = esc(e.name), cls = rank === 1 ? 'gold' : rank === 2 ? 'silver' : rank === 3 ? 'bronze' : '';
    return `<div class="rank-row nhi-row" data-code="${code}">
      <button type="button" class="rank-hit" aria-label="${rank ? '第 ' + rank + ' 名 ' : ''}${code} ${name}，查看詳細資料"></button>
      <div class="rank-main">
        ${rank ? `<div class="rank-no ${cls}">${rank}</div>` : '<div class="rank-no"></div>'}
        <div class="rank-etf"><div class="rank-code">${code}</div><div class="rank-name">${name}</div></div>
        <div class="rank-price">${e.price}</div>
        <div class="nhi-freq">${esc(e.div_frequency || e.div_freq || '不明')}</div>
      </div>
      <div class="nhi-sub">
        <div class="nhi-res${x.v.exempt ? ' exempt' : ''}">${rank || !x.os ? nhiText(x.v, e.price) : '海外型：股利多屬海外所得，通常不扣'}</div>
        <div class="nhi-period">依 ${esc(x.v.period)}配息計算</div>
      </div>
    </div>`;
  };
  overseas.sort((a, b) => (b.e.cur_vol || 0) - (a.e.cur_vol || 0));
  if (_nhiFind) {
    // 搜尋：只列符合的；名次維持全榜名次。沒有結果者列原因。
    const q = _nhiFind.toUpperCase(), by = (a, b) => b.s - a.s;
    const hi = items.map((x, i) => ({ x: x, r: i + 1, s: _nhiMatch(x.e, q) })).filter(h => h.s).sort(by);
    const ho = overseas.map(x => ({ x: x, s: _nhiMatch(x.e, q) })).filter(h => h.s).sort(by);
    const shown = new Set(hi.concat(ho).map(h => h.x.e.code));
    const hw = ETFS.filter(e => e && e.code && !shown.has(e.code)).map(e => ({ e: e, s: _nhiMatch(e, q) })).filter(h => h.s).sort(by);
    const why = h => `<div class="rank-row nhi-row" data-code="${esc(h.e.code)}">
      <button type="button" class="rank-hit" aria-label="${esc(h.e.code)} ${esc(h.e.name)}，查看詳細資料"></button>
      <div class="rank-main"><div class="rank-no"></div>
        <div class="rank-etf"><div class="rank-code">${esc(h.e.code)}</div><div class="rank-name">${esc(h.e.name)}</div></div>
        <div class="rank-price">${h.e.price > 0 ? h.e.price : '--'}</div>
        <div class="nhi-freq">${esc(h.e.div_frequency || h.e.div_freq || '不明')}</div>
      </div>
      <div class="nhi-sub"><div class="nhi-why">${esc(nhiReason(h.e))}</div></div>
    </div>`;
    const n = hi.length + ho.length + hw.length;
    state.textContent = n ? '「' + _nhiFind + '」符合 ' + n + ' 檔' : '找不到「' + _nhiFind + '」，試試代碼或名稱關鍵字';
    rowsEl.innerHTML = hi.map(h => row(h.x, h.r)).join('') + ho.map(h => row(Object.assign({ os: true }, h.x), 0)).join('') + hw.map(why).join('');
    osEl.innerHTML = '';
    return;
  }
  rowsEl.innerHTML = items.map((x, i) => row(x, i + 1)).join('');
  osEl.innerHTML = overseas.length ? '<div class="nhi-os-title">海外型 ETF（不列排行）</div>'
    + '<div class="nhi-os-note">配息中的股利多屬海外來源所得，通常不扣二代健保；若含大陸地區來源所得仍可能扣費，實際以收益分配通知書為準。</div>'
    + overseas.map(x => row(Object.assign({ os: true }, x), 0)).join('') : '';
}

function nhiToggleInfo() {
  _nhiInfoOpen = !_nhiInfoOpen;
  document.getElementById('nhiInfo').hidden = !_nhiInfoOpen;
  const b = document.getElementById('nhiInfoBtn');
  b.setAttribute('aria-expanded', String(_nhiInfoOpen));
  b.classList.toggle('on', _nhiInfoOpen);
}

['nhiRows', 'nhiOverseas'].forEach(id => {
  const el = document.getElementById(id);
  if (el) el.addEventListener('click', ev => {
    const r = ev.target.closest('.rank-row');
    if (r && ev.target.closest('.rank-hit')) openDetail(r.dataset.code);
  });
});
_nhiLoad();
