"""美股前一晚收盤（那斯達克、費半），只給首頁開盤前標語用（PO 2027-01-01）。

只在台北交易日 05:30～08:59 抓，每次 2 個 yfinance 請求；其他時段不抓、也不輸出。
美股要有「前一晚」（週一為上週五）的收盤才算數：日期不符（美股休市、來源延遲）或任一指數缺值就回 None，
前端退回原本的台股句子，不拿較早的數字頂替。
"""
import datetime
import math

INDICES = (("ixic", "^IXIC"), ("sox", "^SOX"))
WINDOW = (5 * 60 + 30, 9 * 60)      # 美股最晚台北 05:00 收盤（冬令），留 30 分鐘


def expected_date(tw_day):
    """台北交易日開盤前，對應的美股交易日：週一＝上週五，其餘＝前一天。"""
    return tw_day - datetime.timedelta(days=3 if tw_day.weekday() == 0 else 1)


def in_window(now, day_kind):
    return day_kind == "trading" and WINDOW[0] <= now.hour * 60 + now.minute < WINDOW[1]


def pick(rows, want):
    """rows：[(date, close), ...]；最後一筆必須是 want，且有前一筆可比 → 漲跌幅（%）；否則 None。"""
    rows = [(d, c) for d, c in rows if isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) and c > 0]
    if len(rows) < 2 or rows[-1][0] != want or not rows[-2][0] < want or (want - rows[-2][0]).days > 7:
        return None
    pct = round((rows[-1][1] / rows[-2][1] - 1) * 100, 2)
    return pct if abs(pct) < 30 else None


def _history(symbol):
    import yfinance as yf
    h = yf.Ticker(symbol).history(period="10d", auto_adjust=False)
    return [(i.date(), float(c)) for i, c in h["Close"].items()]


def fetch(now, day_kind, prev=None, history=_history):
    """回傳 {"date": "YYYY-MM-DD", "ixic": 漲跌幅, "sox": 漲跌幅} 或 None。prev：上一份已發布的同欄位，日期相同就不重抓。"""
    if not in_window(now, day_kind):
        return None
    want = expected_date(now.date())
    if isinstance(prev, dict) and prev.get("date") == want.isoformat():
        return prev
    out = {"date": want.isoformat()}
    for key, symbol in INDICES:
        try:
            out[key] = pick(history(symbol), want)
        except Exception as e:
            print(f"[US] {symbol} 抓取失敗: {type(e).__name__}: {e}")
            return None
        if out[key] is None:
            print(f"[US] {symbol} 沒有 {want} 的收盤（美股休市或來源未更新），標語用台股句子")
            return None
    print(f"[US] {want} 那斯達克 {out['ixic']:+}%、費半 {out['sox']:+}%")
    return out
