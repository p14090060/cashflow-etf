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


class EsunDateBoundaries(unittest.TestCase):
    """邊界：資料日 vs 今天、公告日－資料日間隔（_ESUN_MAX_GAP＝14，依據見程式註解）。"""

    def ok(self, nav, pcf, today):
        return F.parse_esun("00413A", body(nav, pcf), today=today)

    def bad(self, nav, pcf, today, msg="不合理"):
        with self.assertRaisesRegex(ValueError, msg):
            F.parse_esun("00413A", body(nav, pcf), today=today)

    def test_max_gap_constant(self):
        self.assertEqual(F._ESUN_MAX_GAP, 14)

    def test_data_date_equal_today_accepted(self):
        self.ok("2026-12-01", "2026-12-02", "2026-12-01")

    def test_data_date_one_day_future_rejected(self):
        self.bad("2026-12-02", "2026-12-03", "2026-12-01")

    def test_gap_one_day_accepted(self):
        self.ok("2026-11-30", "2026-12-01", "2026-12-01")

    def test_gap_zero_rejected(self):
        self.bad("2026-11-30", "2026-11-30", "2026-12-01")

    def test_gap_negative_rejected(self):
        self.bad("2026-11-30", "2026-11-27", "2026-12-01")

    def test_real_lunar_new_year_gaps_accepted(self):
        # 證交所公告的封關→開紅盤（依據見 _ESUN_MAX_GAP 註解）
        self.ok("2023-01-17", "2023-01-30", "2023-01-17")   # 13 天，歷史最長
        self.ok("2025-01-22", "2025-02-03", "2025-01-22")   # 12 天
        self.ok("2026-02-11", "2026-02-23", "2026-02-11")   # 12 天
        self.ok("2024-02-05", "2024-02-15", "2024-02-05")   # 10 天

    def test_gap_exactly_max_accepted(self):
        self.ok("2026-02-09", "2026-02-23", "2026-02-09")   # 14 天

    def test_gap_max_plus_one_rejected(self):
        self.bad("2026-02-08", "2026-02-23", "2026-02-08")  # 15 天

    def test_year_boundary(self):
        self.ok("2026-12-31", "2027-01-04", "2026-12-31")

    def test_leap_day(self):
        self.ok("2028-02-28", "2028-02-29", "2028-02-28")

    def test_invalid_calendar_date_rejected(self):
        with self.assertRaises(ValueError):
            F.parse_esun("00413A", body("2026-02-30", "2026-03-02"), today="2026-03-02")
        with self.assertRaises(ValueError):
            F.parse_esun("00413A", body("2026-11-30", "2026-11-31"), today="2026-12-01")

    def test_bad_format_rejected(self):
        b = json.loads(body("2026-11-30", "2026-12-01"))
        b["Entries"]["CNavDt"] = "2026-11-30T08:00:00"
        with self.assertRaisesRegex(ValueError, "格式不符"):
            F.parse_esun("00413A", json.dumps(b).encode(), today="2026-12-01")

    def test_default_today_uses_taipei_date(self):
        # 不傳 today：UTC 12-01 16:30＝台北 12-02 00:30。資料日 12-02 以台北日期判斷不算未來。
        import datetime as real
        from unittest.mock import patch

        class FakeDT(real.datetime):
            @classmethod
            def now(cls, tz=None):
                return real.datetime(2026, 12, 1, 16, 30, tzinfo=real.timezone.utc).astimezone(tz)

        with patch.object(F.datetime, "datetime", FakeDT):
            r = F.parse_esun("00413A", body("2026-12-02", "2026-12-03"))
            self.assertEqual(r["data_date"], "2026-12-02")
            with self.assertRaisesRegex(ValueError, "不合理"):
                F.parse_esun("00413A", body("2026-12-03", "2026-12-04"))


class EsunReverse(unittest.TestCase):
    """反向測試：日期合法時，其他保護仍必須拒用；日期放寬不能連帶放掉它們。"""
    NAV, PCF, TODAY = "2026-12-01", "2026-12-02", "2026-12-01"   # 事故當晚的合法日期組合

    def entries(self, **over):
        b = json.loads(body(self.NAV, self.PCF))
        b["Entries"].update(over)
        return b

    def bad(self, b, msg):
        with self.assertRaisesRegex(ValueError, msg):
            F.parse_esun("00413A", json.dumps(b).encode(), today=self.TODAY)

    def test_status_code_nonzero(self):
        b = self.entries(); b["StatusCode"] = 1
        self.bad(b, "狀態碼")

    def test_identity_mismatch(self):
        self.bad(self.entries(CFundId="55"), "身分不符")
        self.bad(self.entries(CFundShortName="主動玉山其他"), "身分不符")

    def test_stock_table_missing_or_bad_columns(self):
        self.bad(self.entries(DynamicTableData=[]), "股票表")
        b = self.entries(); b["Entries"]["DynamicTableData"][0]["Columns"][2]["Name"] = "張數"
        self.bad(b, "股票表")

    def test_rows_invalid(self):
        b = self.entries(); b["Entries"]["DynamicTableData"][0]["Rows"] = []
        self.bad(b, "沒有持股列")
        b = self.entries(); b["Entries"]["DynamicTableData"][0]["Rows"] = [["2330", "台積電", "0", "1.00"]]
        self.bad(b, "非正")
        b = self.entries(); b["Entries"]["DynamicTableData"][0]["Rows"] = [["2330", "台積電", "1,000", "1"]] * 2
        self.bad(b, "格式不符")

    def test_future_data_date_with_future_pcf_rejected(self):
        # 公告日可在未來，但資料日不行——即使間隔合法
        with self.assertRaisesRegex(ValueError, "不合理"):
            F.parse_esun("00413A", body("2026-12-02", "2026-12-03"), today=self.TODAY)

    def test_pcf_far_future_rejected_even_if_nav_today(self):
        with self.assertRaisesRegex(ValueError, "不合理"):
            F.parse_esun("00413A", body(self.NAV, "2026-12-16"), today=self.TODAY)   # 15 天

    def test_asked_mismatch_on_evening_response(self):
        # 回補查 12-01 卻拿到 12-02 的公告 → 仍拒用（不可因日期放寬而接受錯天）
        with self.assertRaisesRegex(ValueError, "不是所查"):
            F.parse_esun("00413A", body(self.NAV, self.PCF), "2026-12-01", today=self.TODAY)


class EsunFrozenClockRegression(unittest.TestCase):
    """不傳 today（舊介面也能跑）：凍結時鐘在事故當晚，舊程式會因 `pcf > today` 拒用。"""

    def _frozen(self, y, mo, d, h, mi):
        import datetime as real
        from unittest.mock import patch
        tpe = real.timezone(real.timedelta(hours=8))

        class FakeDT(real.datetime):
            @classmethod
            def now(cls, tz=None):
                return real.datetime(y, mo, d, h, mi, tzinfo=tpe).astimezone(tz)

        return patch.object(F.datetime, "datetime", FakeDT)

    def test_incident_evening_run_46653552369(self):
        with self._frozen(2026, 12, 1, 21, 29):
            r = F.parse_esun("00413A", body("2026-12-01", "2026-12-02"))
        self.assertEqual(r["data_date"], "2026-12-01")

    def test_incident_afternoon_run_46370473888(self):
        with self._frozen(2026, 11, 30, 15, 0):
            r = F.parse_esun("00413A", body("2026-11-30", "2026-12-01"))
        self.assertEqual(r["data_date"], "2026-11-30")

    def test_stale_nav_within_cap_is_accepted_by_design(self):
        # 記錄設計：資料日早於今天但間隔在上限內 → 這一層接受；
        # 是否比快照舊由下游 STRICT_DATE_GUARD 擋，不在 parse_esun 判斷。
        with self._frozen(2026, 12, 1, 21, 29):
            r = F.parse_esun("00413A", body("2026-11-20", "2026-12-03"))
        self.assertEqual(r["data_date"], "2026-11-20")


if __name__ == "__main__":
    unittest.main(verbosity=2)
