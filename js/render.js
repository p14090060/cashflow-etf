// render.js — renderMood、renderAll
// 從 index.html 行 1498–1686 原樣搬出（2026-10-03 拆檔，未改內容）
// ⚠ 一律用傳統 <script> 載入，不要加 type="module"：
//   HTML 裡有 15 個行內 onclick 需要這些函式掛在 window 上。
// ── Mood card ──
// 有效行情時間 "YYYY-MM-DD[ HH:MM]" → "MM/DD[ HH:MM]"
function fmtQuoteTime(t) {
  return t ? t.slice(5, 7) + '/' + t.slice(8, 10) + t.slice(10) : '';
}

// 標語與狀態判斷在 mood.js，天氣在 mood-weather.js（背景取用，失敗就沒有天氣句）。
// 只有「今天的行情」才進漲跌分段；休市、未開盤、過期、缺資料各有自己的說法，不當成盤整。
let _moodUs = null, _moodMarket = null, _moodTimer = null;
function renderMood(market, us) {
  _moodMarket = market;
  _moodUs = us || null;
  drawMood();
  // 行情先畫好，天氣再到背景問；同裝置一小時最多一次由 wxRefresh 把關
  if (typeof wxRefresh === 'function' && !_moodTimer) _moodTimer = setTimeout(() => { _moodTimer = null; wxRefresh(drawMood); }, 1500);
}
// 標語只是點綴：mood.js 沒載入、舊 HTML 缺節點或任何錯誤，都不得中斷 renderAll（排行、價格區在它後面）
function drawMood() {
  try { _drawMood(); } catch (e) {
    console.warn('[ETF] 標語略過：', e);
    const t = document.getElementById('moodText'), s = document.getElementById('moodSub');
    if (t) t.textContent = '大盤標語暫時無法顯示';
    if (s) s.textContent = '';
  }
}
function _drawMood() {
  const now = _twNowSafe();
  const wx = typeof wxCurrent === 'function' && document.getElementById('moodWxText') ? wxCurrent() : null;   // 標不出來源就不用天氣
  const v = moodView(_moodMarket, now, _twKindSafe(now.ymd), wx, _moodUs);
  document.getElementById('moodEmoji').textContent = v.emoji;
  document.getElementById('moodText').textContent  = v.title;
  document.getElementById('moodSub').textContent   = v.sub;
  document.getElementById('moodCta').textContent   = '往下看價格合理區 ▼';
  const wxEl = document.getElementById('moodWx'), wxText = document.getElementById('moodWxText');
  if (wxEl && wxText) { wxEl.hidden = !wx; wxText.textContent = wx ? wx.line : ''; }

  const idxEl = document.getElementById('moodIdx');
  idxEl.className = 'mood-idx flat';
  idxEl.textContent = '';
  if (!v.ok) return;
  const pct = _moodMarket.change_pct, pt = _moodMarket.change_pt;
  idxEl.className = 'mood-idx ' + (pct > 0 ? 'up' : pct < 0 ? 'dn' : 'flat');   // CP7 Visual Gate：紅漲綠跌只看正負，0 為 neutral
  const val = document.createElement('span'), plus = pt >= 0 ? '+' : '';
  val.className = 'mi-val';
  val.textContent = `${pct === 0 ? '' : pt >= 0 ? '▲ ' : '▼ '}${plus}${pt.toFixed(1)} (${plus}${pct.toFixed(2)}%)`;
  idxEl.append('加權 ', val, '・' + v.when);      // 行情時間一律標出，和天氣的觀測時間分開
}

// ── 配息日曆列 → Detail（CP6c，PHASE5_PLAN §3.5）：覆蓋整列的 .cal-hit 按鈕；delegated，renderAll 重畫後仍有效 ──
document.getElementById('calList').addEventListener('click', function (ev) {
  const row = ev.target.closest('.cal-item');
  if (row && ev.target.closest('.cal-hit')) openDetail(row.dataset.code);
});

// ── 首頁（入口大廳，PHASE5_PLAN §2）──
// 價格狀態文字：fair 為「合理」（不是「合理✓」）
const HOME_SIG_LABEL = { cheap:'便宜', fair:'合理', hot:'過熱', dear:'偏貴', bond:'債券型' };
// 部署後短暫的新舊檔錯配（舊 HTML 沒載入 risk.js）：退回原標籤、不顯示含息報酬，不讓整頁載入失敗
if (typeof sigView !== 'function') {
  window.totalReturnView = () => null;
  window.deepDrop = () => false;
  window.sigView = e => e && HOME_SIG_LABEL[e.signal] ? { label: HOME_SIG_LABEL[e.signal], cls: 'sig-' + e.signal } : null;
}
const PZ_SHOW = 10;
let _pzList = [];          // 價格合理區全部符合者（已排序）
let _pzExpanded = false;   // 「查看全部」展開狀態：只在記憶體，30 秒輪詢重繪時保留

function _homeEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]));
}

function renderPriceZone() {
  const n = _pzList.length;
  const list = document.getElementById('pzList');
  const more = document.getElementById('pzMore');
  const cnt  = document.getElementById('pzCount');
  if (n === 0) {
    cnt.textContent = '';
    cnt.hidden = true;
    list.innerHTML = '<div class="home-empty">目前沒有 ETF 符合價格條件</div>';
    more.hidden = true;
    return;
  }
  cnt.hidden = false;
  cnt.textContent = _pzList[0].signal === 'cheap'
    ? '目前共有 ' + n + ' 檔便宜 ETF'
    : '目前沒有便宜 ETF，顯示 ' + n + ' 檔合理 ETF（最多 20 檔）';
  const shown = (_pzExpanded || n <= PZ_SHOW) ? _pzList : _pzList.slice(0, PZ_SHOW);
  list.innerHTML = shown.map(e => {
    const code = _homeEsc(e.code);
    const cls = e.signal === 'cheap' ? 'sig-cheap' : 'sig-fair';
    return '<button class="home-row pz-row" type="button" data-code="' + code + '" onclick="openDetail(\'' + code + '\')">'
      + '<span class="wait-code">' + code + '</span>'
      + '<span class="wait-name">' + _homeEsc(e.name) + '</span>'
      + '<span class="' + cls + '">' + HOME_SIG_LABEL[e.signal] + '</span></button>';
  }).join('');
  more.hidden = n <= PZ_SHOW;
  more.textContent = _pzExpanded ? '收起' : '查看全部 ' + n + ' 檔';
  more.setAttribute('aria-expanded', _pzExpanded ? 'true' : 'false');
}

function homeTogglePz() {
  _pzExpanded = !_pzExpanded;
  renderPriceZone();
}

// ── 配息日曆來源標籤（D4）：除息日來源（source）與金額來源（amount_source）分開講 ──
// source=official 只證明「除息日」是 TWSE 公告。金額目前沒有任何欄位能證明是「本次」官方公告金額：
// amount_source='TWSE' 可能來自 TWSE 逐檔查詢（不綁除息日，可能是前次金額）；「TWSE × FinMind 核實」
// 只代表與 FinMind 最近一筆相差 ≤ 5%，不是同次公告核實；「（保留前值）」是舊金額沿用到新除息日。
// 所以一律講「金額來源」，不講公告金額或核實；來源資訊（差異比例、保留前值）照實改寫保留。
// amount_source 缺值時 mis_fetcher 會回填成 source（'official'／'manual'），那代表金額來源未標示。
// ── 全池第三方預估（2026-11-30）：同基金＋同除息日的第三方網站金額，不是官方公告、也不是本站自行預估 ──
// 來源名、頁面實際欄名（Yahoo「現金股利」／MoneyDJ「配息總額」）與查核時間（台北）照實寫出；官方金額公布後由資料端直接取代。
function calIsEstimate(c) {
  return !!(c && c.amount_state === 'estimate' && c.estimate && c.amt != null);
}
function calEstTime(iso) {
  const t = Date.parse(iso);
  if (!isFinite(t)) return '';
  const d = new Date(t + 8 * 3600000);
  const p = n => String(n).padStart(2, '0');
  return p(d.getUTCMonth() + 1) + '/' + p(d.getUTCDate()) + ' ' + p(d.getUTCHours()) + ':' + p(d.getUTCMinutes());
}
function calEstText(c) {
  const evs = (c.estimate && Array.isArray(c.estimate.evidence)) ? c.estimate.evidence : [];
  const src = evs.map(v => String(v.source) + '「' + String(v.source_term) + '」').join('、') || '來源未標示';
  const last = evs.map(v => v.checked_at).filter(Boolean).sort().pop();
  return '預估金額：' + src + (last ? '，查核 ' + calEstTime(last) : '') + '；非官方公告';
}
// ── 投信預估（2026-11-30）：投信依法在 TWSE 公告的預估配發金額＝官方公告的預估，不是實際配發、也不是第三方 ──
// mis 只在「同代號、同除息日、已核公告原文」時給 amount_state=official_estimate；這裡只再核欄位形狀與公告網址身分。
function calIsOfficialEstimate(c) {
  try {
    const o = c && c.official_estimate;
    if (!c || c.amount_state !== 'official_estimate' || !o || typeof c.amt !== 'number' || !(c.amt > 0)) return false;
    const u = new URL(o.source_url);
    return u.protocol === 'https:' && u.host === 'www.twse.com.tw' && u.pathname === '/zh/ETFortune/announcement'
      && u.searchParams.get('fund') === c.code && u.searchParams.get('type') === 'distribution'
      && u.searchParams.get('date') === String(o.announced_date || '').replace(/-/g, '');
  } catch (_) { return false; }
}
function calOfficialEstText(c, todayIso) {
  const o = c.official_estimate, md = s => String(s || '').slice(5).replace('-', '/');
  const late = todayIso && o.cash_publish_date && todayIso > o.cash_publish_date;
  return '投信預估：TWSE 收益分配公告 ' + md(o.announced_date) + '（評價日 ' + md(o.valuation_date) + '），非實際配發金額'
    + (late ? '；實際金額尚未取得（預定 ' + md(o.cash_publish_date) + ' 公布）' : '');
}
function calAmtSrcText(c) {
  if (calIsOfficialEstimate(c)) return calOfficialEstText(c, new Date().toLocaleDateString('sv-SE'));
  if (calIsEstimate(c)) return calEstText(c);
  const raw = String(c.amount_source || '');
  const kept = /（保留前值）/.test(raw);
  let as = raw.replace(/（保留前值）/g, '');
  if (!as || as === c.source) as = '';
  let t;
  if (!as) t = '金額來源未標示';
  else if (as === 'TWSE × FinMind 核實') t = '金額來源：TWSE，與 FinMind 最近一筆相差 ≤ 5%';
  else if (as === 'FinMind（估算）') t = '金額：FinMind 估算';
  else t = '金額來源：' + as;           // TWSE、TWSE（FinMind 差異 N%）、MoneyDJ、未知來源：原文
  return t + (kept ? '（保留前值，可能是前次金額）' : '');
}
// 日曆標籤：估算照講估算；其餘證明不了本次官方公告的金額一律明示「參考金額」
// （calAmtSrcText 的字串 Detail 也在用，Detail 外層已包「參考金額（…）」，所以只在這裡改寫，不動共用函式）
function calSrcLabel(c) {
  const pre = c.source === 'official' ? '官方除息日｜' : '';
  const as = String(c.amount_source || '');
  if (c.source === 'manual' && (!as || as === 'manual')) return { cls: 'src-estimate', text: '✍ 人工提供資料（參考金額）' };
  if (calIsOfficialEstimate(c)) return { cls: 'src-official', text: '🏛 ' + pre + calOfficialEstText(c, new Date().toLocaleDateString('sv-SE')),
                                         href: c.official_estimate.source_url };
  if (calIsEstimate(c)) return { cls: 'src-estimate', text: '📝 ' + pre + calEstText(c) };
  if (c.source === 'estimate' && !as) return { cls: 'src-estimate', text: '📊 歷史平均估算（非本期公告金額）' };
  if (as === 'FinMind（估算）') return { cls: 'src-estimate', text: '🔍 ' + pre + calAmtSrcText(c) };
  const t = calAmtSrcText(c).replace(/^金額來源未標示/, '參考金額，來源未標示').replace(/^金額來源：/, '參考金額來源：');
  return { cls: 'src-estimate', text: 'ℹ ' + pre + t };
}

// 2026-12-03（PO 卡片改版）：只把「投信預估」那段長說明縮成「官方除息日｜公告原文」；
// 其他來源照 calSrcLabel 原文（去掉開頭圖示）顯示，保留「參考金額」「保留前值」「差異 N%」「非官方公告」等語意。
// 完整說明另放 title（滑鼠停留、無障礙）與 Detail。
function calSrcShort(c) {
  const full = calSrcLabel(c);
  const body = full.text.replace(/^\S+\s/, '');
  const t = calIsOfficialEstimate(c) ? (c.source === 'official' ? '官方除息日' : '') : body;
  return { cls: full.cls, text: t, title: body, href: full.href };
}
// 2026-12-03 PO：卡片加「前次配息」。只用同份資料已核的官方配息事件（yield_basis.events，TWSE 等官方來源，
// 經 yieldView 的有效性檢查）；取本列除息日之前、已除息的最近一期。沒有就不顯示，不補 0、不用 est／平均值。
function calPrev(c) {
  try {
    if (typeof yieldView !== 'function') return null;
    const e = (typeof ETFS !== 'undefined' && Array.isArray(ETFS)) ? ETFS.find(x => x.code === c.code) : null;
    const v = e && yieldView(e);
    if (!v) return null;
    const cut = c.iso_date || new Date().toLocaleDateString('sv-SE');
    const evs = v.basis.events.filter(x => x && !x.future && typeof x.ex_date === 'string' && x.ex_date < cut && Number(x.amount) > 0)
      .sort((a, b) => a.ex_date < b.ex_date ? -1 : 1);
    const p = evs.pop();
    return p ? { amount: Number(p.amount), ex_date: p.ex_date, tag: typeof priorFreqTag === 'function' ? priorFreqTag(e, p.ex_date) : '' } : null;
  } catch (_) { return null; }
}
function calFreq(code) {
  const e = (typeof ETFS !== 'undefined' && Array.isArray(ETFS)) ? ETFS.find(x => x.code === code) : null;
  const f = e && (e.div_frequency || e.div_freq);
  return f && f !== '不明' && f !== '不配息' ? f : '';
}

const LAST_BUY_MAX_STEPS = 31;
function _isoUtc(s) {                 // 嚴格真實日期：2026-02-30 這類會被 JS 自動進位的一律 null
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(typeof s === 'string' ? s : '');
  if (!m) return null;
  const y = +m[1], mo = +m[2], d = +m[3];
  const t = Date.UTC(y, mo - 1, d), x = new Date(t);
  return (x.getUTCFullYear() === y && x.getUTCMonth() === mo - 1 && x.getUTCDate() === d) ? t : null;
}
// 回傳 null（不顯示）｜{ ok:true, ymd:'YYYY-MM-DD' }｜{ ok:false }（待確認）
function calLastBuy(c) {
  if (!c || c.source !== 'official') return null;
  const t0 = _isoUtc(c.iso_date);
  if (t0 == null || _twKindSafe(c.iso_date) !== 'trading') return { ok: false };
  for (let i = 1; i <= LAST_BUY_MAX_STEPS; i++) {
    const ymd = new Date(t0 - i * 86400000).toISOString().slice(0, 10);
    const k = _twKindSafe(ymd);
    if (k === 'trading') return { ok: true, ymd: ymd };
    if (k !== 'weekend' && k !== 'holiday') return { ok: false };
  }
  return { ok: false };
}
function calLastBuyText(c) {
  const r = calLastBuy(c);
  if (!r) return '';
  return '最後買進日 ' + (r.ok ? r.ymd.slice(5).replace('-', '/') : '待確認');
}

// ── Header 資料狀態徽章（D-043）────────────────────────────────
// 「今天」一律用台北日期＋官方年度日曆（trading-calendar.js）判斷，不拿資料裡昨天的 is_holiday 猜今天。
// 只有資料本身是今天的（updated 日期＝台北今天）才沿用 live／收盤語意；舊資料不冒稱 LIVE、不把 updated 當今天的行情日。
// 資料載入失敗時由 boot.js 顯示錯誤，這裡的定時重畫不得蓋掉（_statusErr）。
// D-056 對齊休市日修復：新版 market.json 帶 market_state（live／stale／closed／holiday），
// 只在資料是台北今天產生的才採用；stale →「資料時間 MM/DD HH:MM」（不明寫「資料時間未知」、部分收盤確認加「· 收盤確認 n/N」），
// closed 只在 quote_date＝今天才寫「收盤資料」；沒有 market_state 的舊版檔沿用 updated 規則。
let _statusArgs = null;
let _statusErr = false;
// R1：trading-calendar.js 沒載入／壞掉時不得拋例外中斷 renderAll；台北時鐘自己算，交易日分類一律 unknown
function _twNowSafe(ms) {
  try { if (typeof twNow === 'function') { const r = twNow(ms); if (r && r.ymd) return r; } } catch (e) { /* 走下方純時鐘 */ }
  const t = new Date((ms == null ? Date.now() : ms) + 8 * 3600000);
  return { ymd: t.toISOString().slice(0, 10), min: t.getUTCHours() * 60 + t.getUTCMinutes(), dow: t.getUTCDay() };
}
function _twKindSafe(ymd) {
  try { if (typeof twDayKind === 'function') { const k = twDayKind(ymd); if (['trading', 'holiday', 'weekend', 'unknown'].indexOf(k) >= 0) return k; } }
  catch (e) { /* 視為未知 */ }
  return 'unknown';
}
function statusBadgeText(a, nowMs) {
  const tw = _twNowSafe(nowMs);
  const kind = _twKindSafe(tw.ymd);
  const dataDay = String(a.updatedAt || '').slice(0, 10);
  const dataHm = String(a.updatedAt || '').slice(11, 16);
  const fresh = dataDay === tw.ymd;            // 資料是台北今天產生的
  const short = dataDay ? ' · 資料 ' + dataDay.slice(5).replace('-', '/') : '';
  if (kind === 'weekend' || kind === 'holiday') return { cls: 'status-holiday', text: '今日休市' };
  // R1：未知年度／壞日曆優先於 LIVE——當天的 updated 不能代替「今天已確認是交易日」
  if (kind === 'unknown') return { cls: 'status-closed', text: '今日交易狀態待確認' + short };
  // LIVE 只在盤中（與 mis_fetcher is_trading_hour 相同 09:00～13:50）；盤後仍是盤中旗標 → 只標資料時間，不冒稱 LIVE
  if (tw.min < 9 * 60) return { cls: 'status-closed', text: '待今日開盤' + short };
  const meta = a.meta || null;
  const state = meta && meta.market_state;
  if (state && fresh) {
    if (state === 'stale') {
      let t = meta.quote_time ? '資料時間 ' + fmtQuoteTime(meta.quote_time) : '資料時間未知';
      // 部分 ETF 已有逐檔官方收盤：揭露數量，不把整頁說成已收盤
      const cc = meta.close_confirmed;
      if (cc && cc.etfs > 0) t += ' · 收盤確認 ' + cc.etfs + '/' + cc.total;
      return { cls: 'status-closed', text: t };
    }
    if (state === 'closed' && meta.quote_date === tw.ymd) return { cls: 'status-closed', text: '收盤資料 · ' + meta.quote_date };
    // live 只走下方盤中規則；holiday（官方日曆是交易日）、closed 但行情日不是今天 → 不沿用，落到中性文字
  }
  if (fresh && (!state || state === 'live') && !a.isClosed && !a.isHoliday && tw.min <= 13 * 60 + 50) return { cls: 'status-live', text: 'LIVE · 更新 ' + dataHm };
  if (fresh && (!state || state === 'live') && !a.isClosed && !a.isHoliday && tw.min > 13 * 60 + 50 && kind === 'trading') return { cls: 'status-closed', text: '資料時間 ' + dataDay.slice(5).replace('-', '/') + ' ' + dataHm };
  if (!state && fresh && a.isClosed && !a.isHoliday && dataHm >= '13:30') return { cls: 'status-closed', text: '收盤資料 · ' + dataDay };
  return { cls: 'status-closed', text: '待今日行情' + short };
}
function renderStatusBadge() {
  if (!_statusArgs || _statusErr) return;
  const badge = document.getElementById('statusBadge');
  const r = statusBadgeText(_statusArgs);
  badge.className = 'status-badge ' + r.cls;
  badge.textContent = r.text;
}

// ── renderAll：用資料渲染整頁 ──
// meta：market.json 的 market_state／quote_date／quote_time／close_confirmed（徽章規則見 statusBadgeText）
function renderAll(etfs, cal, updatedAt, market, isClosed, isHoliday, meta) {
  ETFS = etfs;
  CALENDAR = cal;
  _statusArgs = { updatedAt: updatedAt, isClosed: isClosed, isHoliday: isHoliday, meta: meta || null };
  renderStatusBadge();
  renderMood(market, meta && meta.us_market);

  const sigOf = e => sigView(e) || { label: '偏貴', cls: 'sig-dear' };

  // 只從成交量前 100 篩選，避免冷門 ETF 混入
  // RANK_FRESHNESS：只用已就緒的成交量；資料未齊時保留數字並明示暫定，未就緒者不參與排名。
  const _vs = rankVolState(ETFS, _statusArgs);
  const TOP100 = [...ETFS]
    .filter(e => rankVolReady(_vs, e) && e.cur_vol > 0 && e.price > 0)
    .sort((a, b) => (b.cur_vol || 0) - (a.cur_vol || 0))
    .slice(0, 100);

  // ── H4 價格合理區（PHASE5_PLAN §2.4，PO 決策 3、5、8、12、13）──
  // 母體仍是可確認成交量前100、配息型；有便宜只列便宜，沒有便宜才列合理，合理最多20檔。
  const pzEligible = TOP100.filter(e => (e.div_frequency || '') !== '不配息' && !deepDrop(e));   // 跌深的不列（PO 2026-12-23，js/risk.js）
  const cheap = pzEligible.filter(e => e.signal === 'cheap');
  _pzList = cheap.length ? cheap : pzEligible.filter(e => e.signal === 'fair').slice(0, 20);
  renderPriceZone();

  // ── H5 成交量 TOP 10（不稱今日：沒有逐檔交易日）：與排行頁相同，取成交量前 10；整列開 Detail ──
  const top10 = TOP100.slice(0, 10);
  const _prov = !_vs.valid || _vs.pending > 0;
  let tvRankState = document.getElementById('tvRankState');
  if (!tvRankState) { // 舊HTML快取配到新版JS時也能正常顯示提醒。
    tvRankState = document.createElement('div');
    tvRankState.id = 'tvRankState';
    tvRankState.className = 'home-note';
    tvRankState.setAttribute('role', 'status');
    document.getElementById('tvNote').insertAdjacentElement('afterend', tvRankState);
  }
  tvRankState.textContent = top10.length && _prov
    ? '成交量資料尚未齊全，以下為暫定名次。'
    : !top10.length ? (_vs.valid && _vs.pending === 0 ? '目前沒有成交量大於 0 的 ETF。' : '成交量尚未確認，暫不排名。') : '';
  const rankClass = i => _prov ? '' : i===0?'gold':i===1?'silver':i===2?'bronze':'';
  document.getElementById('waitItems').innerHTML = top10.map((e,i) => `
    <button class="hot-item home-row" type="button" data-code="${_homeEsc(e.code)}" onclick="openDetail('${_homeEsc(e.code)}')">
      <span class="hot-rank ${rankClass(i)}"${_prov ? ' title="成交量更新中，名次暫定"' : ''}>${i+1}</span>
      <span class="hr-main">
        <span class="hr-line"><span class="wait-code">${_homeEsc(e.code)}</span><span class="wait-name">${_homeEsc(e.name)}</span></span>
        <span class="hr-sub">
          <span class="hr-px" style="color:var(--warn)">參考價格 ${(+e.price).toFixed(2)}</span>
          ${(y => `<span class="hr-ylbl" style="color:var(--dim)">${y === '待配息評價' ? ' · ' : ' · 年殖利率 '}</span><span style="color:var(--fair);white-space:nowrap">${_homeEsc(y)}</span>`)(rankYldText(e))}
          ${(t => t ? `<span class="hr-tr">${totalReturnLabel(t)} ${totalReturnPct(t)}</span>` : '')(totalReturnView(e))}
        </span>
      </span>
      ${unitPending(e) ? `<span class="${UNIT_PENDING_CLS}">${UNIT_PENDING_LABEL}</span>` : historyLabel(e) ? `<span class="${HIST_LABEL_CLS}">${historyLabel(e)}</span>` : `<span class="${sigOf(e).cls}">${sigOf(e).label}</span>`}
    </button>`).join('');

  const todayStr = new Date().toLocaleDateString('sv-SE'); // YYYY-MM-DD（本地時間）
  const futureCal = cal.filter(c => !c.iso_date || c.iso_date >= todayStr);
  document.getElementById('calList').innerHTML = futureCal.map(c => {
    const isToday    = c.iso_date === todayStr || c.days_until === 0;
    const lbl = c.amt == null ? null : calSrcShort(c);
    const srcHtml = lbl ? `<div class="src-lbl ${lbl.cls}" title="${_homeEsc(lbl.title)}">${_homeEsc(lbl.text)}${lbl.href
      ? `${lbl.text ? '｜' : ''}<a class="cal-src-link" href="${_homeEsc(lbl.href)}" target="_blank" rel="noopener" style="position:relative;z-index:2;pointer-events:auto">公告原文</a>` : ''}</div>` : '<div></div>';
    const pill = isToday
      ? `<div class="soon-pill today-pill">今日除息</div>`
      : c.soon ? `<div class="soon-pill">快配息囉～</div>` : '';
    const amtHtml = c.amt != null
      ? `<div class="cal-amt">${calIsOfficialEstimate(c) ? '<span class="cal-est">投信預估</span> ' : calIsEstimate(c) ? '<span class="cal-est">預估</span> ' : ''}${c.amt.toFixed(3)} 元</div>`
      : `<div class="cal-amt" style="color:var(--dim);font-size:14px;font-weight:400;">待公告</div>`;
    const freq = calFreq(c.code);
    const lb = calLastBuyText(c);
    return `
    <div class="cal-item ${isToday?'today':c.soon?'soon':''}" data-code="${_homeEsc(c.code)}">
      <button type="button" class="cal-hit" aria-label="${_homeEsc(c.code)} ${_homeEsc(c.name)} 配息，查看詳細資料"></button>
      <div class="cal-date"><span class="cal-day">${c.day}</span><span class="cal-mon">${c.mon}</span></div>
      <div class="cal-line"></div>
      <div class="cal-info cal-grid">
        <div class="cal-head"><span class="cal-code2">${c.code}</span>${freq ? `<span class="cal-freq">${_homeEsc(freq)}</span>` : ''}</div>
        <div class="cal-name2">${c.name}</div>
        <div class="cal-lastbuy">${lb}</div>
        <div class="cal-r">${amtHtml}</div>
        <div class="cal-srcrow">${srcHtml}<div class="cal-ulbl">${c.amt != null ? '每單位' : ''}</div></div>
        ${(p => p ? `<div class="cal-prev">前次配息 ${p.amount.toFixed(3)} 元${p.tag || ''}</div>` : '')(calPrev(c))}
        <div></div>
        <div class="cal-pillcell">${pill}</div>
      </div>
    </div>`;
  }).join('');

  renderRank();
  Router.onMarketUpdate();
  if (typeof Watch !== 'undefined') Watch.refresh();   // 自選卡：只換內容，不重排
}

