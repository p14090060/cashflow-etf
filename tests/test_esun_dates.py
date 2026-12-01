"""00413A 玉山 parse_esun 日期判斷（全離線）。

事故：2026-11-26／11-30／12-01 收盤後的排程，玉山已公告下一交易日 PCF
（CNavDt＝當天、CPcfdate＝下一交易日），舊判斷 `pcf > today` 把有效資料拒用，
00413A 卡在 11-27。

執行：python tests/test_esun_dates.py
"""
import json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_active_etf as F     # noqa: E402


def body(nav, pcf, rows=None):
    rows = rows if rows is not None else [["2330", "台積電", "1,000", "10.00"], ["2454", "聯發科", "2,000", "5.00"]]
    return json.dumps({"StatusCode": 0, "Entries": {
        "CFundId": "54", "CFullName": "玉山臺灣關鍵科技主動式ETF", "CFundShortName": "主動玉山關鍵科技",
        "CNavDt": nav + "T00:00:00", "CPcfdate": pcf + "T00:00:00",
        "DynamicTableData": [{"TableTitle": "股票", "Columns": [{"Name": c} for c in F._ESUN_COLS], "Rows": rows}],
    }}).encode("utf-8")


class EsunDates(unittest.TestCase):
    def ok(self, nav, pcf, today, asked=None):
        return F.parse_esun("00413A", body(nav, pcf), asked, today=today)

    def bad(self, nav, pcf, today, asked=None):
        with self.assertRaises(ValueError):
            F.parse_esun("00413A", body(nav, pcf), asked, today=today)

    def test_evening_next_day_pcf_accepted(self):
        # run 46653552369（台北 12-01 21:29）實際回應
        r = self.ok("2026-12-01", "2026-12-02", "2026-12-01")
        self.assertEqual(r["data_date"], "2026-12-01")
        self.assertEqual(len(r["holdings"]), 2)

    def test_friday_evening_over_weekend(self):
        self.ok("2026-11-27", "2026-11-30", "2026-11-27")

    def test_morning_same_day_pcf(self):
        self.ok("2026-11-27", "2026-11-30", "2026-11-30")

    def test_future_data_date_rejected(self):
        self.bad("2026-12-02", "2026-12-03", "2026-12-01")

    def test_pcf_not_after_nav_rejected(self):
        self.bad("2026-12-01", "2026-12-01", "2026-12-01")
        self.bad("2026-12-02", "2026-12-01", "2026-12-02")

    def test_gap_too_large_rejected(self):
        self.bad("2026-11-01", "2026-11-20", "2026-11-20")

    def test_asked_mismatch_still_rejected(self):
        self.bad("2026-11-27", "2026-11-30", "2026-12-01", asked="2026-12-01")
        self.ok("2026-11-27", "2026-11-30", "2026-12-01", asked="2026-11-30")


if __name__ == "__main__":
    unittest.main(verbosity=2)
