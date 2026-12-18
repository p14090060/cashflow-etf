"""成交量排行「有量卻被藏起來」偵測（純函式、無網路、不寫檔）。

前端 js/rank.js rankVolState 的同一套規則（Python 版）：MIS 列須 quote_date＝該交易日、
mis_time 在 09:00～13:30 且（同日時）不晚於 updated；官方收盤列可用。不符者不給名次。

只回報「資料本身已有當日成交量、卻會被前端排除」的檔：代表產出端與前端規則對不上，
使用者會看到 ETF 從排行消失（2026-12-18 updated 早於 mis_time → 00406A 等 33 檔消失）。
真的還沒成交（cur_vol=0）、行情停在前一交易日、已核停牌者都不算。
改 js/rank.js rankVolState 時本檔要同步。
"""
import re

_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_UPD = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2})$")
_OFFICIAL = ("TWSE_MI_INDEX", "TPEX_OTC")


def _iso(v):
    return v if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v) else None


def _sess(t):
    return isinstance(t, str) and bool(_HM.match(t)) and "09:00" <= t <= "13:30"


def hidden_with_volume(market):
    """回傳 [{code, name, cur_vol, mis_time, quote_date, reason}]，依成交量大到小。"""
    m = _UPD.match(str(market.get("updated") or ""))
    if not m or not _HM.match(m.group(2)):
        return []                       # updated 壞掉由 json_safe 契約檢查負責，這裡不重複
    up_day, up_hm = m.group(1), m.group(2)
    rows = [e for e in (market.get("etfs") or []) if isinstance(e, dict)]
    day = None
    for e in rows:
        qd = _iso(e.get("quote_date"))
        if e.get("quote_src") in ("MIS",) + _OFFICIAL and qd and qd <= up_day and (day is None or qd > day):
            day = qd
    if day is None:
        return []
    out = []
    for e in rows:
        v = e.get("cur_vol")
        if not (isinstance(v, (int, float)) and v > 0 and (e.get("price") or 0) > 0):
            continue
        if e.get("quote_src") is None or _iso(e.get("quote_date")) != day:
            continue                    # 舊格式／還停在前一交易日：不是本偵測的範圍
        th = e.get("trading_halt") or {}
        if isinstance(th.get("from"), str) and isinstance(th.get("resume"), str) and th["from"] <= day < th["resume"]:
            continue
        src, t = e.get("quote_src"), e.get("mis_time")
        if src in _OFFICIAL:
            continue
        if src != "MIS":
            reason = f"quote_src={src}"
        elif not _sess(t):
            reason = f"mis_time={t!r} 不在 09:00～13:30"
        elif day == up_day and t > up_hm:
            reason = f"mis_time {t} 晚於 updated {up_hm}"
        else:
            continue
        out.append({"code": e.get("code"), "name": e.get("name"), "cur_vol": v,
                    "mis_time": t, "quote_date": day, "reason": reason})
    out.sort(key=lambda x: -x["cur_vol"])
    return out
