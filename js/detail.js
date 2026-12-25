// detail.js — ETF 詳細頁（Phase 2，依 PHASE2_PLAN.md Rev.3）
// ⚠ 傳統 <script>，不加 type="module"：行內 onclick 需要這些函式掛在 window 上。
// 頂層名稱一律 _dt / dt 開頭，避免和其他傳統 script 的全域 let/const 撞名。

let _curEtfCode = null;      // 目前 Detail 的代碼
let _detailOpen = false;     // 等同 #gsPanel 可見
let _detailTab = 'overview';
let _dtSkeleton = false;     // 骨架只在一次開啟中建一次，股數輸入框因此保留
let _dtLayerId = null;       // 面板目前代表的 Router detail 層 id（CP4 fix：[detail, flow, detail] 共用同一個面板）

const _DT_TABS = [['overview', '總覽'], ['dividend', '配息'], ['perf', '績效'], ['holdings', '成分']];

// ── 小工具 ───────────────────────────────────────────────
function _dtEsc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, ch =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
}
function _dtToday() { return new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10); }
function _dtDays(fromIso, toIso) {
  return Math.round((Date.parse(toIso + 'T00:00:00Z') - Date.parse(fromIso + 'T00:00:00Z')) / 86400000);
}
function _dtPct(v) {
  if (v == null || isNaN(v)) return '--';
  return (v > 0 ? '+' : '') + Number(v).toFixed(1) + '%';
}
function _dtNum(v, d) { return (v == null || isNaN(v)) ? '--' : Number(v).toFixed(d); }
function _dtRow(lbl, valHtml) {
  return '<div class="dt-row"><span class="dt-lbl">' + lbl + '</span><span class="dt-val">' + valHtml + '</span></div>';
}
function _dtEl(id) { return document.getElementById(id); }
function _dtEtf() { return ETFS.find(e => e.code === _curEtfCode) || null; }
function _dtCal() { return CALENDAR.find(c => c.code === _curEtfCode) || null; }
function _dtFlow() {
  if (_flowStatus !== 'ok' || !_flowData || !_flowData.etfs) return null;
  return _flowData.etfs[_curEtfCode] || null;
}
function _dtSlot(name, html) {
  const el = document.querySelector('#gsPanelBody [data-slot="' + name + '"]');
  if (el) el.innerHTML = html;
}

// 殖利率顯示：只有 yld_verified 才給數字，其餘照實說明狀態
// D-053：有效官方本期不分配→本期無；yld_pending 優先於新上市；已核實真 0→0.0%；其餘無可計算→待確認
function _dtYld(e) {
  if ((e.div_frequency || '') === '不配息') return '不配息';
  const y = (typeof e.yld === 'number' && isFinite(e.yld)) ? e.yld : null;
  if (e.yld_verified === true && y != null && y > 0) return y.toFixed(1) + '%';
  if (y != null && y > 0) return '待核實';
  if (typeof distNoDistView === 'function' && distNoDistView(e)) return '本期無';
  const ev = typeof evalDateLabel === 'function' ? evalDateLabel(e) : null;   // 已核四檔評價日
  if (ev) return ev;
  if (e.yld_pending === true) return '待公告';
  if (e.new_listing) return '待配息評價';
  if (y === 0 && e.yld_verified === true) return '0.0%';
  return '待確認';
}

// R2：_dtYld 是否真的走到 evalDateLabel 分支（不配息／正值／有效本期無優先；不遞迴呼叫 _dvView）
function _dtEvalAdopted(e) {
  if ((e.div_frequency || '') === '不配息') return false;
  if (typeof e.yld === 'number' && isFinite(e.yld) && e.yld > 0) return false;
  if (typeof distNoDistView === 'function' && distNoDistView(e)) return false;
  return true;
}

// D-053：個股頁完整說明（只用 distNoDistView 已驗過的欄位；文字一律跳脫，連結只用驗證後的 TWSE 公告網址）
function _dtNoDistHtml(e) {
  const v = typeof distNoDistView === 'function' ? distNoDistView(e) : null;
  if (!v) return '';
  return _dtRow('本期收益分配', '<span data-dist="no-distribution">官方公告本期不分配收益</span>'
    + '<div class="dt-sub">收益分配評價日 ' + _dtEsc(v.valuation) + '（公告日 ' + _dtEsc(v.announced)
    + '）；只代表這一次評價結果，不是永久不配息，至 ' + _dtEsc(v.until) + ' 為止有效。'
    + '來源：<a href="' + _dtEsc(v.srcUrl) + '" target="_blank" rel="noopener noreferrer">' + _dtEsc(v.srcName) + '</a></div>');
}

// D-054：除息日必須是真字串、完整 YYYY-MM-DD、真實日曆日期，才可比較／算天數／試算
function _dtValidIso(s) {
  if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return false;
  const y = +s.slice(0, 4), m = +s.slice(5, 7), d = +s.slice(8, 10);
  const t = new Date(Date.UTC(y, m - 1, d));
  return t.getUTCFullYear() === y && t.getUTCMonth() === m - 1 && t.getUTCDate() === d;
}
// 有事件但日期不合法：不顯示原始值、不標官方、不試算、不拿其他日期補
function _dvBadDate() {
  return { st: 'DX', label: '資料待確認', date: null, dateNote: '日期待確認',
           amount: null, amtNote: '—', calc: false, calcNote: '除息日期待確認，暫不試算' };
}

// ── 配息判定（PHASE2_PLAN.md Rev.3 第 2.2 節，依序檢查，命中即停止）──
// 週末一律非交易日；休市日只在 trading-calendar 有涵蓋的年度判斷（年度外回 unknown → 只看週末）
function _dtNonTrading(iso) {
  const k = typeof twDayKind === 'function' ? twDayKind(iso) : 'unknown';
  if (k === 'weekend' || k === 'holiday') return true;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || '');
  if (!m) return false;
  const dow = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])).getUTCDay();
  return dow === 0 || dow === 6;
}
function _dvView(e, c) {
  const today = _dtToday();
  if (c && c.source === 'official' && !_dtValidIso(c.iso_date)) return _dvBadDate();
  const offIso = c && c.source === 'official' ? c.iso_date : null;

  if (offIso && offIso >= today) {
    let amt = c.amt > 0 ? c.amt : null;
    // R1-F4／F5：同一除息日已核的官方實際配發結果（market distribution_result）且金額相同 → 才稱官方實際配發金額。
    // 本機制寫入的日曆金額（DIST_RESULT_CAL_SOURCE）對不上、或該期已未知（衝突／更正／對撞）→ 金額未知、不試算。
    const bound = typeof distActualFor === 'function' ? distActualFor(e, offIso) : null;
    if (bound && (amt == null || bound.amount === amt)) {
      return { st: 'O1', label: '官方公告', date: offIso, past: false, amount: bound.amount,
               amtNote: '官方實際配發金額（TWSE 收益分配公告，已核對同一除息日）', calc: true, calcNote: '依官方公告金額試算' };
    }
    if (c.amount_source === (typeof DIST_RESULT_CAL_SOURCE === 'string' ? DIST_RESULT_CAL_SOURCE : '')) amt = null;
    // 投信預估（官方公告的預估）：同代號同除息日已核公告；明示非實際配發、附公告來源；試算依投信預估金額
    if (amt != null && typeof calIsOfficialEstimate === 'function' && calIsOfficialEstimate(c)) {
      return { st: 'O1', label: '官方公告', date: offIso, past: false, amount: amt, estimate: true, estLabel: '投信預估',
               srcUrl: c.official_estimate.source_url,
               amtNote: calOfficialEstText(c, today) + '，正式金額公告後以正式金額為準',
               calc: true, calcNote: '依投信預估金額試算（非實際配發金額）' };
    }
    // 全池第三方預估：同一除息事件的第三方網站金額，明示預估、來源與查核時間；試算明講依預估，不稱官方
    if (amt != null && typeof calIsEstimate === 'function' && calIsEstimate(c)) {
      return { st: 'O1', label: '官方公告', date: offIso, past: false, amount: amt, estimate: true,
               amtNote: calEstText(c) + '，官方公告後以官方金額為準',
               calc: true, calcNote: '依預估金額試算（非官方公告金額）' };
    }
    // 2026-12-15（PO 核准）：TWSE 金額（bulk dividendList 依除息日逐列；逐檔查詢 fetch_twse_per_etf 也只採同代號同除息日）
    // 與 MOPS 實際配發，在資料端都已綁定同一除息日（後端 _cal_amount_official 已據此計入殖利率）→ 稱官方公告金額。
    // 「（保留前值）」仍走下方參考金額說明（沿用前一輪結果，保守處理）。
    if (amt != null && /^(TWSE|TWSE × FinMind 核實|TWSE（FinMind 差異 [0-9]+%）|MOPS)$/.test(String(c.amount_source || ''))) {
      return { st: 'O1', label: '官方公告', date: offIso, past: false, amount: amt,
               amtNote: '官方公告金額（' + (String(c.amount_source).startsWith('MOPS') ? '公開資訊觀測站' : '證交所 ETF 配息清單') + '，同一除息日）',
               calc: true, calcNote: '依官方公告金額試算' };
    }
    // D4：source=official 只代表除息日是官方公告；現有欄位證明不了金額是「本次」官方公告金額
    // （TWSE 逐檔查詢不綁除息日、保留前值、FinMind 只比數值），一律稱參考金額並寫出來源（說明見 render.js calAmtSrcText）
    const srcTxt = typeof calAmtSrcText === 'function' ? calAmtSrcText(c) : '金額來源：' + (c.amount_source || '未標示');
    return { st: 'O1', label: '官方公告', date: offIso, past: false, amount: amt,
             amtNote: amt == null ? (c.amt > 0 ? '金額待確認' : '金額待公告') : '參考金額（' + srcTxt + '；未能確認為本次官方公告金額）',
             calc: amt != null, calcNote: amt == null && c.amt > 0 ? '金額待確認，暫不試算' : '依參考金額試算' };
  }
  if (offIso) {
    return { st: 'O2', label: '官方公告日已過', date: offIso, past: true, amount: null,
             amtNote: '—', calc: false, calcNote: '公告日已過，等待下次公告' };
  }
  if (e.div_frequency === '不配息') {
    return { st: 'N', label: '此檔不配息', date: null, dateNote: '—', amount: null,
             amtNote: '—', calc: false, calcNote: '不配息，無可試算的配息' };
  }
  // R1-F5：四檔登錄的此次評價日已有精確綁定、無衝突的官方實際配發結果，而日曆沒有這次官方事件 → 用該事件，沿用既有「官方公告」標籤
  const bp = typeof evalBoundPeriod === 'function' ? evalBoundPeriod(e) : null;
  if (bp && _dtValidIso(bp.ex_date)) {
    if (bp.ex_date >= today) {
      return { st: 'O1', label: '官方公告', date: bp.ex_date, past: false, amount: bp.amount,
               amtNote: '官方實際配發金額（TWSE 收益分配公告）', calc: true, calcNote: '依官方公告金額試算' };
    }
    return { st: 'O2', label: '官方公告日已過', date: bp.ex_date, past: true, amount: null,
             amtNote: '—', calc: false, calcNote: '公告日已過，等待下次公告' };
  }
  // 2026-12-22 PO：官方公告本期不分配（有效）→ 配息分頁直接說明，不寫成「待公告」
  if (typeof distNoDistView === 'function' && distNoDistView(e)) {
    return { st: 'ND', label: '本期不分配', date: null, dateNote: '官方公告本期不分配', amount: null,
             amtNote: '—', calc: false, calcNote: '官方公告本期不分配，暫不試算' };
  }
  if (e.yld_pending === true || (e.new_listing && e.div_next == null)) {
    // R2：四檔登錄且總覽 _dtYld 實際採用 evalDateLabel 時，主狀態標籤沿用同一結果（待配息評價／待公告）。
    // 除息日、金額仍未知（date／amount null、calc false），dateNote／amtNote 仍描述個別欄位「待公告」。
    const evl = typeof evalDateLabel === 'function' ? evalDateLabel(e) : null;
    const lbl = (evl && _dtYld(e) === evl && _dtEvalAdopted(e)) ? evl : '待公告';
    return { st: 'P', label: lbl, date: null, dateNote: '待公告', amount: null,
             amtNote: '待公告', calc: false, calcNote: '配息尚未公告' };
  }
  // est 與 div_next 同源：兩者都來自同一次 calc_div_forecast（div_next 有值），
  // 且沒有被官方金額覆寫（mis_fetcher.py:546-548）。此判斷是由 calendar 欄位推定。
  if (e.div_next != null && !_dtValidIso(e.div_next)) return _dvBadDate();
  const paired = e.div_next != null && !(c && c.amount_source && c.amt > 0);
  // 依歷史推算的日期落在週末或休市日 → 不可能是除息日，不顯示日期與倒數，等投信公告（00406A 推成 2027-01-02 週六）
  if (e.div_next != null && e.div_next >= today && _dtNonTrading(e.div_next)) {
    return { st: 'E3', label: '待投信公告', date: null, dateNote: '推算日落在非交易日，等投信公告',
             amount: null, amtNote: '—', calc: false, calcNote: '除息日待投信公告，暫不試算' };
  }
  if (e.div_next != null && e.div_next >= today) {
    const ok = paired && e.est > 0;
    return { st: 'E1', label: '依歷史推算', date: e.div_next, past: false,
             amount: ok ? e.est : null,
             amtNote: ok ? '歷史配息金額（yfinance，未經官方核實）' : '金額不可用（無法確認與日期同源）',
             calc: ok, calcNote: '依歷史配息金額試算，不代表下次實際配息' };
  }
  if (e.div_next != null) {
    return { st: 'E2', label: '推算日已過', date: null, dateNote: '推算日已過，資料待更新',
             amount: null, amtNote: '—', calc: false, calcNote: '推算日已過，資料待更新' };
  }
  return { st: 'U', label: '資料不足', date: null, dateNote: '資料不足', amount: null,
           amtNote: '—', calc: false, calcNote: '無可靠的除息日' };
}

// ── 各 Tab 內容 ──────────────────────────────────────────
function _dtHeadHtml(e) {
  const sig = unitPending(e) ? '<span class="' + UNIT_PENDING_CLS + '">' + UNIT_PENDING_LABEL + '</span>'
    : historyLabel(e) ? '<span class="' + HIST_LABEL_CLS + '">' + historyLabel(e) + '</span>'
    : (s => '<span class="' + s.cls + '">' + s.label + '</span>')(sigView(e) || { label: '偏貴', cls: 'sig-dear' });
  return '<div class="dt-headrow"><span class="dt-px">' + _dtNum(e.price, 2) + '</span>' + sig + '</div>';
}

function _dtOverviewHtml(e) {
  const maD = e.maD == null ? '--'
    : '<span class="' + (e.maD >= 0 ? 'dt-up' : 'dt-dn') + '">' + _dtPct(e.maD) + '</span>';
  return _dtRow('60MA 偏離', maD)
    + _dtRow('20MA', _dtNum(e.ma20, 2))
    + _dtRow('60MA', _dtNum(e.ma60, 2))
    + _dtRow('RSI', _dtNum(e.rsi, 0))
    + _dtRow('量比', _dtNum(e.vol_ratio, 2))
    + _dtRow('熱度', _dtNum(e.heat, 0))
    + _dtYieldRows(e)
    + '<div class="dt-note">訊號依價格與均線等指標計算，為狀態描述，非買賣建議。</div>';
}

// 兩種口徑分開列：既有殖利率（成交量榜、試算沿用）與殖利率排行的年化配息率，算法不同，不共用名稱
function _dtYieldRows(e) {
  const yv = typeof yieldView === 'function' ? yieldView(e) : null;
  return _dtRow(yv ? '殖利率（原算法）' : '殖利率', _dtEsc(_dtYld(e)))
    + (yv ? _dtRow('年化配息率（' + yv.label + '）', '<span data-yield-rate>' + _dtEsc(yv.text) + '</span>') : '')
    + (t => t ? _dtRow(totalReturnLabel(t), '<span data-total-return class="' + (t.v < 0 ? 'dt-dn' : t.v > 0 ? 'dt-up' : '') + '">' + totalReturnPct(t) + '</span>') : '')(totalReturnView(e))
    + (deepDrop(e) ? '<div class="dt-note" data-deep-drop>含息跌幅超過 30%，不列入首頁價格合理區。</div>' : '');
}

function _dtDivHtml(e) {
  const dv = _dvView(e, _dtCal());
  const today = _dtToday();
  let dateTxt = dv.date || dv.dateNote || '—';
  if (dv.date && !dv.past) {
    const d = _dtDays(today, dv.date);
    dateTxt += d === 0 ? '（今日）' : '（' + d + ' 天後）';
  }
  const verified = e.div_todo === false;
  let h = _dtRow('配息方式', _dtEsc(e.div_frequency || '--')
            + ' <span class="dt-tag">' + (verified ? '人工核實' : '配息資料尚待補齊') + '</span>')
        + _dtRow('除息日', _dtEsc(dateTxt) + ' <span class="dt-tag">' + _dtEsc(dv.label) + '</span>')
        + _dtRow('金額', (dv.amount != null ? '<b>' + (dv.estimate ? (dv.estLabel || '預估') + ' ' + Number(dv.amount).toFixed(3) : dv.amount) + ' 元／股</b>' : '—')
            + '<div class="dt-sub">' + _dtEsc(dv.amtNote)
            + (dv.srcUrl ? ' <a href="' + _dtEsc(dv.srcUrl) + '" target="_blank" rel="noopener">公告原文</a>' : '') + '</div>')
        + _dtYieldRows(e)
        + _dtNoDistHtml(e);
  if ('div_months' in e) {
    const m = e.div_months;
    h += _dtRow('配息月份', m && m.length ? m.join('、') + ' 月' : '資料不足');
  }
  // 2026-12-15（PO 核准）移除「歷史平均每次配息」：div_avg_per_share 是 dividend_info 的下次除息預估欄位
  // （常為舊值或峰值），不是歷史平均；85 檔中 42 檔與實際近期平均差 >20%。逐期實際金額見下方「配息率計算依據」。
  if ('div_category' in e) h += _dtRow('分類', _dtEsc(e.div_category || '--'));
  if (!('div_months' in e)) h += '<div class="dt-note">此檔未建立配息分類資料</div>';
  if (typeof yieldBasisHtml === 'function') h += yieldBasisHtml(e);
  return h;
}

function _dtPerfHtml(e) {
  // 00986D 發行價非 10 元、基準未核實：fetch／mis 已把 ret1y 保留未知，標籤不再寫「以面額 10 元計」
  const r1y = !e.new_listing ? '近一年'
            : (e.code === '00986D' && e.ret1y == null) ? '上市以來（基準待確認）' : '上市以來（以面額 10 元計，未含息）';
  let h = _dtRow('近 5 個交易日', _dtPct(e.ret5d))
        + _dtRow('近約 1 個月（22 個交易日）', _dtPct(e.ret1m))
        + _dtRow(r1y, _dtPct(e.ret1y));
  const hasRange = e.low52 != null && e.high52 != null && e.price != null && e.high52 > e.low52;
  if (hasRange) {
    const pos = Math.min(97, Math.max(3, (e.price - e.low52) / (e.high52 - e.low52) * 100));
    h += '<div class="dt-sec">52 週區間</div>'
       + '<div class="range-track"><div class="range-fill" style="width:' + pos + '%"></div>'
       + '<div class="range-dot" style="left:' + pos + '%"></div></div>'
       + '<div class="range-lbl"><span>低 ' + e.low52 + '</span><span>高 ' + e.high52 + '</span></div>';
  } else {
    h += '<div class="dt-sec">52 週區間</div><div class="dt-note">資料不足</div>';
  }
  const months = e.ret_months || [];
  const allNull = !months.length || months.every(v => v == null);
  h += '<div class="dt-sec">近 6 段報酬</div>'
     + (allNull ? '<div class="dt-note">資料不足</div>'
                : '<div class="mini-bars dt-bars">' + miniBars(months) + '</div>')
     + '<div class="dt-note">每段約 22 個交易日（非日曆月），最右為最近一段；灰色短柱＝該段資料缺漏。</div>';
  return h;
}

function _dtHoldingsHtml(fe) {
  const flow = fe.flow || [];
  const np = _npRows(fe);
  const hasPrev = !!(flow.length || np.length);
  const notes = [];
  // 與 flow.js 持股異動頁同一套判斷（D1／D2）：fetched:false 只講得到證實的事；
  // flow_to 晚於 data_date 時不能說「無異動」；其餘條件互斥，避免同一檔疊出互相矛盾的兩則
  const toAhead = !!(fe.flow_to && fe.data_date && fe.flow_to > fe.data_date);
  if (fe.fetched === false && fe.manual === true) {
    notes.push('這檔由人工下載官網檔案更新，不是每天都有新資料；目前資料日 ' + (fe.data_date || '-'));
  } else if (fe.fetched === false) {
    notes.push('本次自動抓取未取得新資料，以下沿用先前保存的資料（資料日 ' + (fe.data_date || '-') + '）');
  }
  if (toAhead) {
    notes.push('投信公告的資料日（' + fe.data_date + '）早於異動比較區間（'
               + fe.flow_from + ' → ' + fe.flow_to + '），兩者日期不一致，以下依原始資料呈現');
  } else if (fe.fetched === false) {
    // 已在上面說明，不再疊加 PCF 狀態推論
  } else if (fe.flow_to && fe.data_date && fe.flow_to !== fe.data_date) {
    notes.push('最新 PCF（資料日 ' + fe.data_date + '）持股無異動，以下為最近一次有持股異動的紀錄');
  } else if (fe.reason === 'not_updated' && fe.advanced === false) {
    notes.push((fe.data_date || '') + ' 之後尚未有新的 PCF');
  }
  if (fe.scale_pct != null) {
    notes.push('本期持股同步變動 ' + (fe.scale_pct > 0 ? '+' : '') + fe.scale_pct
              + '%，屬基金規模增減（申購／贖回），非經理人選股');
  }

  let state;
  if (fe.reason === 'no_basis') {
    state = '尚無前一份持股可比對';
  } else if (!flow.length) {
    // flow.js 舊快取沒有 _npAllForeign 時一律走中性說法，不宣稱海外
    const npForeign = typeof _npAllForeign === 'function' && _npAllForeign(np);
    state = np.length ? (npForeign ? '本次異動皆為海外持股，無台股報價換算金額'
                                   : '本次異動皆查不到收盤價，無法換算金額')
                      : '最新 PCF（資料日 ' + (fe.data_date || '--') + '）持股與前一份相同';
  } else {
    const up = flow.filter(x => x.amount > 0).length;
    state = '持股異動紀錄：' + flow.length + ' 檔台股（加碼 ' + up + ' 檔、減碼 ' + (flow.length - up) + ' 檔）';
  }

  const hasAmt = !!(fe.buy || fe.sell);
  let h = _dtRow('投信', _dtEsc(fe.issuer || '--'))
        + _dtRow('資料日', _dtEsc(fe.data_date || '--'))
        // _flowYmd 在 flow.js；舊快取的 flow.js 沒有它時退回原值，不讓 Detail 整頁掛掉
        + (fe.price_date ? _dtRow('金額換算日', _dtEsc(typeof _flowYmd === 'function' ? _flowYmd(fe.price_date) : fe.price_date)) : '')
        + _dtRow('加碼／減碼', hasAmt
            ? '<span class="dt-up">加碼 +' + _oku(fe.buy || 0) + '</span>　<span class="dt-dn">減碼 -' + _oku(fe.sell || 0) + '</span>'
            : '—')
        + (fe.last_change_date ? _dtRow('最近持股異動日', _dtEsc(fe.last_change_date)) : '')
        + _dtRow('持股檔數', _dtEsc(fe.holdings != null ? fe.holdings : '--'));
  h += '<div class="dt-note"><b>' + _dtEsc(state) + '</b></div>';
  notes.forEach(n => { h += '<div class="dt-note">⚠ ' + _dtEsc(n) + '</div>'; });
  if (hasAmt) h += '<div class="dt-note">金額為兩份 PCF 快照相減的推估值，不等同基金實際成交。</div>';
  if (np.length) h += '<div class="dt-note">另有 ' + np.length + ' 檔'
    + ((typeof _npAllForeign === 'function' && _npAllForeign(np)) ? '海外持股異動，無台股報價' : '持股異動查不到收盤價')
    + '，無法換算金額，完整清單見主動頁。</div>';
  if (_flowInScope(fe.code || _curEtfCode)) h += '<button class="gs-flow-btn" onclick="detailGoFlow(\'' + _dtEsc(fe.code || _curEtfCode) + '\')">查看完整持股異動 ›</button>';
  return h;
}

// ── 骨架與更新 ───────────────────────────────────────────
function _dtBuild() {
  _dtEl('gsPanelBody').innerHTML =
    '<div data-slot="head"></div>' +
    '<div class="dt-tabs">' + _DT_TABS.map(t =>
      '<button class="dt-tab" data-tab="' + t[0] + '" onclick="detailTab(\'' + t[0] + '\')">' + t[1] + '</button>'
    ).join('') + '</div>' +
    '<section class="dt-pane" data-pane="overview"><div data-slot="overview"></div></section>' +
    '<section class="dt-pane" data-pane="dividend"><div data-slot="dividend"></div>' +
      '<div class="dt-calc"><div class="dt-sec">算算我可以領多少？</div>' +
      '<div class="input-row"><span class="input-lbl">我持有</span>' +
      '<input class="num-input" id="dtSharesIn" type="number" min="1" step="1" value="10">' +
      '<span class="input-lbl">張</span></div>' +
      '<div id="dtCalcOut" class="calc-out"></div></div>' +
      '<div class="dt-note">試算為參考值，未扣稅費，非投資建議。</div></section>' +
    '<section class="dt-pane" data-pane="perf"><div data-slot="perf"></div></section>' +
    '<section class="dt-pane" data-pane="holdings"><div data-slot="holdings"></div></section>' +
    '<div class="dt-foot">本站資訊僅供參考，非個別標的買賣建議。</div>';
  _dtEl('dtSharesIn').addEventListener('input', () => { _dtCalc(); _dtSaveUi(true); });   // 張數也記進該層 ui
  _dtEl('dtSharesIn').addEventListener('focus', () => {
    setTimeout(() => _dtEl('dtSharesIn').scrollIntoView({ block: 'center' }), 300);
  });
  _dtSkeleton = true;
}

// 往下捲超過一點就收起頂部區域；回到頂部才出現。
// 收合會讓捲動視窗變高（+頂部高度）、內容變短（−標題列）。若收合後的最大捲動量
// 小於目前位置，瀏覽器會把 scrollTop 壓回 0，接著又展開，形成閃動。
// 所以只有在收合後位置仍在範圍內時才收合；展開只看使用者真的回到頂部。
function _dtSyncCollapse() {
  if (!_detailOpen) return;
  const body = document.body;
  const panel = _dtEl('gsPanel');
  const st = panel.scrollTop;
  if (!body.classList.contains('dt-collapsed')) {
    if (st <= 4) return;
    const hdr = document.querySelector('.app-hdr');
    const ttl = panel.querySelector('.gs-panel-hd');
    const hdrH = hdr ? hdr.offsetHeight : 0;
    const ttlH = ttl ? ttl.offsetHeight : 0;
    const maxAfter = (panel.scrollHeight - ttlH) - (panel.clientHeight + hdrH);
    if (st <= maxAfter) body.classList.add('dt-collapsed');
  } else if (st <= 0) {
    body.classList.remove('dt-collapsed');
    _gsSyncAll();
  }
}

function _dtSyncTabs() {
  if (!_dtSkeleton) return;
  const hasFlow = !!_dtFlow();
  if (_detailTab === 'holdings' && !hasFlow) _detailTab = 'overview';
  const body = _dtEl('gsPanelBody');
  body.querySelectorAll('.dt-tab').forEach(b => {
    const k = b.getAttribute('data-tab');
    b.hidden = (k === 'holdings' && !hasFlow);
    b.classList.toggle('on', k === _detailTab);
  });
  body.querySelectorAll('.dt-pane').forEach(p => {
    p.hidden = p.getAttribute('data-pane') !== _detailTab;
  });
}

function _dtCalc() {
  if (!_dtSkeleton) return;
  const out = _dtEl('dtCalcOut');
  const e = _dtEtf();
  if (!e) { out.innerHTML = '<div class="dt-note">計算停用：這檔目前不在清單中</div>'; return; }
  const dv = _dvView(e, _dtCal());
  if (!dv.calc) { out.innerHTML = '<div class="dt-note">計算停用：' + _dtEsc(dv.calcNote) + '</div>'; return; }
  const n = parseInt(_dtEl('dtSharesIn').value, 10) || 0;
  if (n <= 0) { out.innerHTML = '<div class="dt-note">請輸入持有張數</div>'; return; }
  const fmt = v => Math.round(v).toLocaleString();
  let h = '<div class="calc-row"><span class="calc-lbl">單次可領</span>'
        + '<span class="calc-val">' + fmt(dv.amount * n * 1000) + ' 元</span></div>'
        + '<div class="dt-note">' + _dtEsc(dv.calcNote) + '</div>';
  if (e.yld_verified === true && e.yld > 0) {
    h += '<div class="calc-row"><span class="calc-lbl">預估年化領回（殖利率 ' + e.yld + '%）</span>'
       + '<span class="calc-val sm">' + fmt(e.yld / 100 * e.price * n * 1000) + ' 元</span></div>';
  }
  h += '<div class="calc-row"><span class="calc-lbl">' + n + ' 張市值約</span>'
     + '<span class="calc-val sm">' + fmt(e.price * n * 1000) + ' 元</span></div>';
  out.innerHTML = h;
}

// Detail 標題列 ♡（PHASE4_PLAN §3.2）：獨立同步，不經 Router、不重建內容；missing ETF 也要更新
function _dtSyncFav() {
  favBtnSync(_dtEl('dtFav'), _detailOpen ? _curEtfCode : null);
}

function detailPatch() {
  if (!_detailOpen || !_dtSkeleton) return;
  _dtSyncFav();                                   // 在 !e 的 early return 之前
  const e = _dtEtf();
  _dtEl('gsPanelTitle').innerHTML = '<b>' + _dtEsc(_curEtfCode) + '</b>' + (e ? '　<span class="etf-name">' + _dtEsc(e.name) + '</span>' : '');
  if (!e) {
    const msg = '<div class="dt-note">' + (ETFS.length ? '這檔目前不在清單中' : '資料暫時無法取得，請稍後按右上角 ↻') + '</div>';
    _dtSlot('head', '');
    _dtSlot('overview', msg);
    _dtSlot('dividend', '');
    _dtSlot('perf', '');
    _dtSlot('holdings', '');
    _dtSyncTabs();
    _dtCalc();
    return;
  }
  _dtSlot('head', _dtHeadHtml(e));
  _dtSlot('overview', _dtOverviewHtml(e));
  _dtSlot('dividend', _dtDivHtml(e));
  _dtSlot('perf', _dtPerfHtml(e));
  const fe = _dtFlow();
  _dtSlot('holdings', fe ? _dtHoldingsHtml(fe) : '');
  _dtSyncTabs();
  _dtCalc();
  _dtSyncCollapse();
}

// ── 開啟／關閉（Phase 3：history 由 js/router.js 統一管理；語意與 Phase 2 相同）──
// openDetail：未開啟 → push 一層；已開啟且代碼不同 → replace 當前 Detail；相同 → 不動。
// closeDetail：關閉頂層 Detail（一次 back）。✕、Back、Esc 都走 router。
function openDetail(code) {
  cancelPendingSearch();
  Router.openDetail(code);
}

function closeDetail() {
  cancelPendingSearch();
  Router.closeDetail();
}

// 只由 router 的 apply() 呼叫：依已確認的 detail 層顯示。
// ui 是該層自己記住的狀態（tab、scrollTop、shares）。
// 以「層 id」判斷是不是同一層（CP4 fix）：Flow 上可再開 Detail 形成 [detail A, flow, detail B]，
// 面板只有一個，若只比代碼，回到 A 時會沿用 B 的張數與分頁（同一檔 A→Flow→A 也一樣）。
// 同一層 → 保留畫面上的即時狀態；不同層 → 依該層 ui 還原（ui 沒記張數時保留輸入框現值，Phase 2 語意）。
function detailShow(code, ui, layerId) {
  const u = ui || {};
  const lid = layerId || null;
  if (_detailOpen && code === _curEtfCode && lid === _dtLayerId) {
    detailPatch();
    _dtSyncCollapse();
    return;
  }
  _dtLayerId = lid;
  if (!_detailOpen) {
    _curEtfCode = code;
    _detailTab = u.tab || 'overview';
    _dtBuild();
    _dtEl('gsPanel').hidden = false;
    _detailOpen = true;
  } else {
    _curEtfCode = code;
    _detailTab = u.tab || 'overview';
  }
  if (u.shares != null) _dtEl('dtSharesIn').value = u.shares;
  _dtEl('gsPanel').scrollTop = 0;
  detailPatch();                                  // 內容要先長出來，捲動位置才夾得住
  _dtEl('gsPanel').scrollTop = u.scrollTop || 0;
  _dtSyncCollapse();
}

// 目前頂層是不是這一檔的 Detail 層（只有這時才寫 ui，避免把捲動寫到別的層）
function _dtIsMyLayer() {
  if (!_detailOpen || typeof Router === 'undefined') return false;
  const st = Router.state();
  const top = st.stack[st.stack.length - 1];
  return !!top && top.t === 'detail' && top.code === _curEtfCode && (!_dtLayerId || top.id === _dtLayerId);
}

// 把分頁與捲動記進目前 Detail 層，Back → Forward 時還原。
// 捲動是高頻事件：先更新記憶體快取（Router.setUi），history 寫入合併成 150ms 一次；
// flush=true 立即寫入（分頁切換、離開頁面前）。
let _dtSaveTimer = null;
function _dtSaveUi(flush) {
  if (!_dtIsMyLayer()) return;
  const patch = { tab: _detailTab, scrollTop: _dtEl('gsPanel').scrollTop };
  if (_dtSkeleton) patch.shares = _dtEl('dtSharesIn').value;
  if (flush) {
    clearTimeout(_dtSaveTimer); _dtSaveTimer = null;
    Router.updateUi(patch);
    return;
  }
  Router.setUi(patch);
  clearTimeout(_dtSaveTimer);
  _dtSaveTimer = setTimeout(() => _dtSaveUi(true), 150);
}

function hideDetail() {
  _detailOpen = false;
  _dtLayerId = null;
  _dtSkeleton = false;
  _dtEl('gsPanel').hidden = true;
  if (document.body.classList.contains('dt-collapsed')) {
    document.body.classList.remove('dt-collapsed');
    _gsSyncAll();
  }
}

function detailTab(k) {
  _detailTab = k;
  _dtSyncTabs();
  _dtSyncCollapse();
  _dtSaveUi(true);
}

function detailGoFlow(code) {
  if (!_flowInScope(code)) return;
  _dtSaveUi(true);   // 進 Flow 前把這一層的分頁／捲動／張數寫定，Back 回來依此還原
  gsClear();
  openFlow(code);
}

// 資料更新時只補內容（Router.onMarketUpdate 會處理首次還原）
function detailOnMarketUpdate() {
  detailPatch();
}

function detailOnFlowUpdate() {
  if (!_detailOpen) return;
  detailPatch();
}

document.getElementById('dtFav').addEventListener('click', function () {
  if (_detailOpen && _curEtfCode) watchToggle(_curEtfCode);
});
WatchStore.subscribe(function () { if (_detailOpen) _dtSyncFav(); });

document.getElementById('gsPanel').addEventListener('scroll', function () {
  _dtSyncCollapse();
  _dtSaveUi(false);
}, { passive: true });
// 離開頁面（重新整理、關閉分頁）前，把還在等待合併的捲動寫入 history
window.addEventListener('pagehide', function () { if (_dtSaveTimer) _dtSaveUi(true); });
