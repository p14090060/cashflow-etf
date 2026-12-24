"""daily_check 主動式 ETF「全面停更」門檻的交易日邊界測試（全離線）。

門檻 2026-12-12 起由 4 改成 1，語意是「落後 2 個交易日以上才告警」。
這些測試把 TWSE 交易日曆換成假資料、把 data 檔換成記憶體 dict，驗證：
  - 只落後 1 個交易日（含週末、連假）→ 不叫
  - 落後 2 個交易日以上 → 叫
  - 交易日曆抓不到 → 退回舊的日曆天門檻，不在假日誤報

執行：python tests/test_daily_check_stale.py
"""
import datetime
import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import daily_check as DC   # noqa: E402

D = datetime.date

# 2026-09：9/25 中秋、9/28 教師節休市（AI_HANDOFF 既有實測）。
SEP = {D(2026, 9, d) for d in (22, 23, 24, 29, 30)}
# 2026-12：一般週末（12/5、12/6、12/12、12/13 休市）。
DEC = {D(2026, 12, d) for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14)}


def calendar_from(days):
    """把一組交易日包成 _fmtqik_trading_days(year, month) 的假實作。"""
    def fake(year, month):
        got = {d for d in days if d.year == year and d.month == month}
        return got or None
    return fake


class StaleAllThreshold(unittest.TestCase):
    def setUp(self):
        self.saved = (DC.load, DC._fmtqik_trading_days)
        self.data = {}

        def fake_load(path):
            return self.data.get(str(path))
        DC.load = fake_load

    def tearDown(self):
        DC.load, DC._fmtqik_trading_days = self.saved

    def issues(self, base, newest, calendar):
        DC._fmtqik_trading_days = calendar
        self.data = {
            str(DC.ACTIVE_FLOW): {"updated": "2026-12-11 15:11",
                                  "etfs": {"00996A": {
                                      "name": "主動兆豐台灣豐收", "issuer": "兆豐",
                                      "data_date": newest.isoformat(), "fetched": True,
                                      "first_seen": "2026-09-01",
                                      "last_change_date": newest.isoformat()}}},
            str(DC.MARKET): {"twse_price_check_date": base.strftime("%Y%m%d")},
        }
        with redirect_stderr(io.StringIO()):
            return DC.check_active_flow()

    def stale_all(self, issues):
        return [i for i in issues if "全面停更" in i]

    def test_threshold_is_one_trading_day(self):
        self.assertEqual(DC.ACTIVE_STALE_ALL, 1)

    def test_gap_one_weekend_not_alert(self):
        """週五資料、週一盤前／收盤後：只落後 1 個交易日 → 不叫。"""
        got = self.stale_all(self.issues(D(2026, 12, 14), D(2026, 12, 11),
                                         calendar_from(DEC)))
        self.assertEqual(got, [])

    def test_gap_one_consecutive_day_not_alert(self):
        """週二資料對週三（一般盤前）：1 個交易日 → 不叫。"""
        got = self.stale_all(self.issues(D(2026, 12, 11), D(2026, 12, 10),
                                         calendar_from(DEC)))
        self.assertEqual(got, [])

    def test_gap_two_trading_days_alerts(self):
        """落後 2 個交易日（缺 12/11、12/14 的資料）→ 叫。"""
        got = self.stale_all(self.issues(D(2026, 12, 14), D(2026, 12, 10),
                                         calendar_from(DEC)))
        self.assertEqual(len(got), 1, got)
        self.assertIn("2 個交易日", got[0])

    def test_long_holiday_gap_one_not_alert(self):
        """9/24 資料 → 9/29（中秋＋教師節連假後）：日曆天 5 天，但只落後 1 個交易日 → 不叫。"""
        got = self.stale_all(self.issues(D(2026, 9, 29), D(2026, 9, 24),
                                         calendar_from(SEP)))
        self.assertEqual(got, [])

    def test_calendar_unavailable_uses_old_fallback(self):
        """交易日曆抓不到：退回日曆天 > 4 才叫（不因週末／連假誤報）。"""
        cal = lambda year, month: None          # noqa: E731
        # 日曆天 3 天 → 舊門檻不叫
        self.assertEqual(self.stale_all(self.issues(D(2026, 12, 11), D(2026, 12, 8), cal)), [])
        # 日曆天 10 天 → 舊門檻照樣叫（整條停擺仍抓得到）
        got = self.stale_all(self.issues(D(2026, 12, 11), D(2026, 12, 1), cal))
        self.assertEqual(len(got), 1, got)
        self.assertIn("交易日曆不可用", got[0])


class HistoryStale(unittest.TestCase):
    """歷史價整批落後（2026-12-23：209 檔停在 12-21 卻沒有任何提醒）。"""
    DAYS = {D(2026, 12, d) for d in (17, 18, 21, 22, 23)}

    def setUp(self):
        self.saved = DC._fmtqik_trading_days
        DC._fmtqik_trading_days = calendar_from(self.DAYS)

    def tearDown(self):
        DC._fmtqik_trading_days = self.saved

    def run_check(self, last, groups):
        etfs = [{"code": f"{d}-{i}", "price_date": d} for d, n in groups for i in range(n)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return DC.check_history_stale({"twse_price_check_date": last, "etfs": etfs})

    def test_incident_alerts(self):
        got = self.run_check("20261223", [("2026-12-21", 209), ("2026-12-23", 3)])
        self.assertEqual(len(got), 1)
        self.assertIn("209 檔", got[0])
        self.assertIn("2026-12-21", got[0])

    def test_incident_across_weekend_alerts(self):
        self.assertEqual(len(self.run_check("20261221", [("2026-12-17", 209), ("2026-12-21", 2)])), 1)

    def test_normal_afternoon_not_alert(self):
        """15:00 輪：歷史價到前一交易日（含跨週末）屬正常。"""
        self.assertEqual(self.run_check("20261223", [("2026-12-22", 211)]), [])
        self.assertEqual(self.run_check("20261221", [("2026-12-18", 211)]), [])

    def test_up_to_date_or_newer_not_alert(self):
        self.assertEqual(self.run_check("20261222", [("2026-12-22", 100), ("2026-12-23", 111)]), [])

    def test_few_suspended_not_alert(self):
        self.assertEqual(self.run_check("20261223", [("2026-12-17", 9), ("2026-12-23", 203)]), [])
        self.assertEqual(len(self.run_check("20261223", [("2026-12-17", 10), ("2026-12-23", 202)])), 1)

    def test_calendar_unavailable_fallback(self):
        DC._fmtqik_trading_days = lambda y, m: None
        self.assertEqual(self.run_check("20261221", [("2026-12-17", 209)]), [])
        self.assertEqual(len(self.run_check("20261222", [("2026-12-17", 209)])), 1)

    def test_missing_inputs_do_not_crash(self):
        self.assertEqual(self.run_check(None, [("2026-12-17", 209)]), [])
        self.assertEqual(self.run_check("20261223", [(None, 209)]), [])
        self.assertEqual(DC.check_history_stale(None), [])

    def test_main_wires_the_check(self):
        """檢查要真的接進 main 的 issues，且在同日去重之前。"""
        import inspect
        src = inspect.getsource(DC.main)
        self.assertLess(src.index("issues.extend(check_history_stale(current_base))"),
                        src.index("dedupe_today(issues"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
