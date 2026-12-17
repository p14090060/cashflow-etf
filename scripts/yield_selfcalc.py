# -*- coding: utf-8 -*-
"""scripts/yield_selfcalc.py — 殖利率自算（第 3 批）。

PO 2026-12-08 拍板：
  - 近一年＝過去 12 個月**實際配息**合計 ÷ 現價（資料用 FinMind 除權息整表；ETFortune 備援）。
  - 年化＝**最新一次配息** × 官方頻率 ÷ 現價。
  - 未滿一年照樣顯示年化（只要有一次實際配息），不因為上市未滿一年就留空。
  - 官方頻率不明（待確認）→ 年化不算（分子有了、倍數沒有，不猜倍數）。

單位變更（拆分）沿用 scripts/yield_comparison.py 的已核清單與觀測規則：窗口內有未核實的
單位變更 → 「近一年」不成立（回 unknown），不做逐列猜比例；已核變更才把變更前金額換算。
本模組不寫檔、不發通知。
"""
import datetime as dt

import yield_comparison as yc

FREQ_PER_YEAR = {"月配": 12, "雙月配": 6, "季配": 4, "半年配": 2, "年配": 1}
LATEST_MONTHS = 24          # 「最新一次」允許回看 24 個月（年配 ETF 的節奏誤差），超過＝沒有近期配息


def _events(events):
    """接受 [{ex_date,amount,…}] 或 [(ex_date,amount)]，回依除息日排序的 dict 清單。"""
    out = []
    for ev in events or []:
        if isinstance(ev, dict):
            ex, amt = ev.get("ex_date"), ev.get("amount")
        elif isinstance(ev, (list, tuple)) and len(ev) >= 2:
            ex, amt = ev[0], ev[1]
        else:
            continue
        try:
            d = dt.date.fromisoformat(str(ex))
            a = float(amt)
        except (TypeError, ValueError):
            continue
        if a <= 0:
            continue
        out.append({"ex_date": d.isoformat(), "amount": str(a)})
    out.sort(key=lambda x: x["ex_date"])
    return out


def compute(events, price, frequency, as_of, verified=(), records=(), observed=None, prior=None):
    """回傳 dict：trailing_rate／trailing_cash／annualized_rate／latest_amount／latest_ex_date／
    periods_per_year／unit_changes／unknown_reason。

    - trailing_rate：None＝「近一年」不成立（窗口內單位變更無法確認／沒有可用事件）
    - annualized_rate：None＝沒有近期實際配息，或官方頻率待確認／不配息
    """
    out = {"trailing_rate": None, "trailing_cash": None, "annualized_rate": None,
           "latest_amount": None, "latest_ex_date": None, "periods_per_year": None,
           "unit_changes": None, "unknown_reason": None}
    try:
        price = float(price)
    except (TypeError, ValueError):
        out["unknown_reason"] = "沒有有效價格"
        return out
    if price <= 0:
        out["unknown_reason"] = "沒有有效價格"
        return out
    as_of = as_of if isinstance(as_of, dt.date) else dt.date.fromisoformat(str(as_of))
    start = yc.window_start(as_of)
    ordered = _events(events)
    if not ordered:
        out["unknown_reason"] = "沒有配息事件"
        return out
    adjusted, applied = yc._apply_unit_changes(ordered, tuple(verified or ()), tuple(records or ()),
                                               observed, start, as_of)
    out["unit_changes"] = applied
    if adjusted is None:
        out["unknown_reason"] = "窗口內單位變更無法確認"
        return out
    per = FREQ_PER_YEAR.get(frequency)

    trailing = [e for e in adjusted if start.isoformat() <= e["ex_date"] <= as_of.isoformat()]
    if trailing:
        cash = sum(float(e["amount"]) for e in trailing)
        out["trailing_cash"] = round(cash, 6)
        out["trailing_rate"] = round(cash / price * 100, 2)

    # 年化：最新一次實際配息（除息日 ≤ as_of）在最近 24 個月內，乘官方頻率
    floor = (as_of.replace(year=as_of.year - 2) if as_of.month == 2 and as_of.day == 29
             else as_of - dt.timedelta(days=int(LATEST_MONTHS * 30.44))).isoformat()
    past = [e for e in adjusted if floor <= e["ex_date"] <= as_of.isoformat()]
    if past:
        latest = past[-1]
        # 改制（prior＝{"frequency","last_ex_date"}，例 009804 半年配→季配）：最新一次仍是舊制那期 → 用舊頻率年化，
        # 不拿半年配金額×4。新制第一次配息後自動改用新頻率。
        if (isinstance(prior, dict) and FREQ_PER_YEAR.get(prior.get("frequency"))
                and isinstance(prior.get("last_ex_date"), str) and latest["ex_date"] <= prior["last_ex_date"]
                and per and frequency not in (None, "", "不明", "待確認", "不配息")):
            per = FREQ_PER_YEAR[prior["frequency"]]
        out["latest_amount"] = round(float(latest["amount"]), 6)
        out["latest_ex_date"] = latest["ex_date"]
        out["periods_per_year"] = per
        if per and frequency not in (None, "", "不明", "待確認", "不配息"):
            out["annualized_rate"] = round(float(latest["amount"]) * per / price * 100, 2)
    return out
