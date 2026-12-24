// risk.js — 含息報酬與「跌幅較大」標籤（PO 2026-12-23：跌深的不進首頁價格合理區；殖利率旁一起顯示含息報酬）
// ⚠ 傳統 <script>；只讀 market.json 既有欄位，不改後端 signal、不發請求。
const DEEP_DROP_PCT = -30;   // 含息報酬低於此值，「便宜／合理」改標「跌幅較大」

// 含息報酬：滿一年＝ret1y（還原股價，已含息）；未滿一年 ret1y 只有「現價對面額 10 元」，
// 加回 yield_basis 已除息的每單位配息。有配過息但查不到逐筆金額 → incl:false，照實標未含息，不猜。
function totalReturnView(e) {
  if (!e || typeof e.ret1y !== 'number' || !isFinite(e.ret1y)) return null;
  if (!e.new_listing) return { v: e.ret1y, span: '近一年', incl: true };
  const yv = typeof yieldView === 'function' ? yieldView(e) : null;
  if (yv) {
    const cash = yv.basis.events.reduce((s, x) => s + (x.future ? 0 : +x.amount), 0);
    return { v: Math.round((e.ret1y + cash * 10) * 10) / 10, span: '上市以來', incl: true };   // 每 1 元配息＝面額的 10%
  }
  const paid = e.yield_basis || e.yld > 0 || e.yld_trailing > 0;
  return { v: e.ret1y, span: '上市以來', incl: !paid };
}
function totalReturnLabel(t) { return t.span + (t.incl ? '含息報酬' : '報酬（未含息）'); }
function totalReturnPct(t) { return (t.v > 0 ? '+' : '') + t.v.toFixed(1) + '%'; }

function deepDrop(e) {
  if (!e || (e.signal !== 'cheap' && e.signal !== 'fair')) return false;
  const t = totalReturnView(e);
  return !!t && t.v < DEEP_DROP_PCT;
}

// 全站訊號標籤唯一出口；認不得的 signal → null，由呼叫端用原本的預設
const _SIG_VIEW = { cheap: ['便宜', 'sig-cheap'], fair: ['合理', 'sig-fair'], hot: ['過熱', 'sig-hot'],
                    dear: ['偏貴', 'sig-dear'], bond: ['債券型', 'sig-bond'] };
function sigView(e) {
  if (deepDrop(e)) return { label: '跌幅較大', cls: 'sig-risk' };
  const s = e && _SIG_VIEW[e.signal];
  return s ? { label: s[0], cls: s[1] } : null;
}
