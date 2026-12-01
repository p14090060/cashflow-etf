"""TWSE 官方一年歷史回補：配息清單出現「已公告除息日、金額未公布」列（全離線）。

事故：00972 野村日本動能高息 2026-11-30 起配息日曆出現 2026-12-16 除息、金額待公告。
12-01 13:10Z fetch 的 [HISTORY-TWSE-DIAG] 00972 → 階段=驗證、「官方配息歷史含無效列」，
整條官方一年日線（11-24／11-25 都曾成功回補 240 筆）被拒用，指標退回 insufficient_history。
同一 dividendList 頁在 fetch_dividend_calendar 以 '-'／'' 為合法空值（尚未公布）。

只放行「除息日晚於官方末日且金額為合法空值」的列；已過除息日仍無金額、亂碼金額照舊拒用。

執行：python tests/test_twse_history_pending.py
"""
import datetime as dt, json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import twse_history as T     # noqa: E402

CODE, NAME = "00972", "野村日本動能高息"
TODAY = OFFICIAL = dt.date(2026, 12, 1)
PRICE = 20.0


def month_json(m):
    rows, d = [], m
    while d.month == m.month and d <= OFFICIAL:
        if d.weekday() < 5:
            rows.append(["%d/%02d/%02d" % (d.year - 1911, d.month, d.day), "1,000", "20,000",
                         "20.00", "20.00", "20.00", "20.00", " 0.00", "10", ""])
        d += dt.timedelta(days=1)
    return json.dumps({"stat": "OK", "date": m.strftime("%Y%m01"),
                       "title": f"{m.year - 1911}年{m.month:02d}月 {CODE} {NAME} 各日成交資訊",
                       "fields": T.MONTH_FIELDS, "data": rows, "total": len(rows)}, ensure_ascii=False).encode()


PROFILE = (f'<b id="stkNo">{CODE}</b><div class="etf-info">{NAME}</div><div class="etf-result">'
           '<table><tr><th>停止買賣日期</th><th>分割(反分割)</th><th>恢復買賣日期</th><th>分割(反分割)比率(註1)</th></tr>'
           '<tr><td>查無資料</td></tr></table>'
           '<table><tr><th>收益分配發放日</th><th>配息（每1受益權益單位）</th></tr><tr><td>查無資料</td></tr></table>').encode()


def dividends(*rows):
    head = "".join(f"<th>{h}</th>" for h in ["證券代號", "證券簡稱", "除息交易日", "收益分配基準日", "收益分配發放日",
                                             "收益分配金額(每1受益權益單位)"])
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><tr>{head}</tr>{body}</table>".encode()


def build(div, today=TODAY):
    months = {m: month_json(m) for m in T.month_starts(today - dt.timedelta(days=365), OFFICIAL)}
    return T.build_history(months, PROFILE, div, CODE, NAME, today, OFFICIAL, PRICE)


class PendingDividendRow(unittest.TestCase):
    def test_no_rows_baseline(self):
        self.assertGreater(len(build(dividends())), 200)

    def test_future_pending_dash_is_not_bad(self):
        for amt in ("-", ""):
            h = build(dividends([CODE, NAME, "115年12月16日", "115年12月05日", "116年01月12日", amt]))
            self.assertGreater(len(h), 200, amt)
            self.assertEqual(h.attrs["twse_history"]["cash_events"], [])

    def test_future_pending_without_pay_date(self):
        self.assertGreater(len(build(dividends([CODE, NAME, "115年12月16日", "115年12月05日", "", "-"]))), 200)

    def test_past_ex_date_without_amount_still_rejected(self):
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年11月17日", "115年11月05日", "115年12月10日", "-"]))

    def test_ex_date_on_official_day_without_amount_still_rejected(self):
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年12月01日", "115年11月20日", "115年12月20日", "-"]))

    def test_future_garbled_amount_still_rejected(self):
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年12月16日", "115年12月05日", "116年01月12日", "待定"]))

    def test_future_bad_date_still_rejected(self):
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年13月16日", "115年12月05日", "116年01月12日", "-"]))

    def test_ex_date_passed_after_official_day_still_rejected(self):
        # 官方末日 12-01、今天 12-03：12-02 除息已過仍無金額 → 拒用（不在視窗內也不放行）
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年12月02日", "115年11月20日", "115年12月20日", "-"]),
                  today=dt.date(2026, 12, 3))

    def test_future_after_today_with_lagged_official_day(self):
        h = build(dividends([CODE, NAME, "115年12月16日", "115年12月05日", "116年01月12日", "-"]),
                  today=dt.date(2026, 12, 3))
        self.assertGreater(len(h), 200)

    def test_future_pending_bad_pay_date_still_rejected(self):
        with self.assertRaisesRegex(T.Unusable, "無效列"):
            build(dividends([CODE, NAME, "115年12月16日", "115年12月05日", "116年13月12日", "-"]))


if __name__ == "__main__":
    unittest.main()
