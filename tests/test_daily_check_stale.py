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


class FinMindCacheStale(unittest.TestCase):
    """2026-12-27 起（PO item 7 選 C）price_date 有官方收盤證據時＝官方收盤日，
    逐檔 price_date 恆等於 twse_price_check_date、看不出歷史價來源停住——
    整批停住改看 fetch_sources 的 FinMind 快取最後日。"""
    DAYS = {D(2026, 12, d) for d in (17, 18, 21, 22, 23)}

    def setUp(self):
        self.saved = DC._fmtqik_trading_days
        DC._fmtqik_trading_days = calendar_from(self.DAYS)

    def tearDown(self):
        DC._fmtqik_trading_days = self.saved

    def run_check(self, last, cache_last, stale_global=0, per_file=None, with_cache=True):
        """per_file=None：全部檔都有官方證據（新語意：price_date＝最後交易日）。"""
        if per_file is None:
            per_file = [(last, 209)]
        etfs = [{"code": f"{d}-{i}", "price_date": d} for d, n in per_file for i in range(n)]
        base = {"twse_price_check_date": last, "etfs": etfs}
        if with_cache:
            base["fetch_sources"] = {
                "sources": {"finmind_cache": {"last_date": cache_last}},
                "history_bridge": {"gates": {"stale_global": stale_global}}}
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return DC.check_history_stale(base)

    def cache_alerts(self, issues):
        return [i for i in issues if "FinMind" in i]

    def test_incident_replay_new_semantics_alerts(self):
        """12-23 事故在新語意下重播：現價有官方收盤覆蓋、price_date 全是官方日，
        但快取停在 12-21 → 仍要叫（否則就是漏報）。"""
        got = self.run_check("20261223", "2026-12-21")
        self.assertEqual(len(self.cache_alerts(got)), 1, got)
        self.assertIn("2026-12-21", got[0])
        self.assertIn("2 個交易日", got[0])

    def test_cache_fresh_or_one_day_not_alert(self):
        """快取跟到最後交易日、或只落後 1 個交易日（15:00 輪正常節奏）→ 不叫。"""
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "2026-12-23")), [])
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "2026-12-22")), [])

    def test_bridge_disabled_not_alert(self):
        """gates.stale_global > 0：橋接整輪停用、歷史價已降 yfinance（fresh）→ 不叫。"""
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "2026-12-17", stale_global=209)), [])

    def test_cache_newer_than_official_not_alert(self):
        """快取最後日新於最後交易日（TWSE 抓到較舊日的邊角情況）→ 不叫。"""
        self.assertEqual(self.cache_alerts(self.run_check("20261221", "2026-12-23")), [])

    def test_missing_cache_record_only_per_file(self):
        """沒有 finmind_cache 紀錄（FinMind 來源層沒跑）→ 只剩逐檔檢查，不崩潰。"""
        got = self.run_check("20261223", None, with_cache=False,
                             per_file=[("2026-12-21", 209), ("2026-12-23", 3)])
        self.assertEqual(len(got), 1)
        self.assertIn("209 檔", got[0])

    def test_per_file_part_still_works(self):
        """快取新鮮＋10 檔無官方證據停在舊日 → 逐檔檢查照叫（只叫一次）。"""
        got = self.run_check("20261223", "2026-12-23",
                             per_file=[("2026-12-23", 200), ("2026-12-17", 10)])
        self.assertEqual(len(got), 1, got)
        self.assertIn("10 檔", got[0])

    def test_calendar_unavailable_fallback(self):
        """交易日曆抓不到：退回日曆天 >4 才叫（不在假日誤報）。"""
        DC._fmtqik_trading_days = lambda y, m: None
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "2026-12-20")), [])
        got = self.cache_alerts(self.run_check("20261223", "2026-12-17"))
        self.assertEqual(len(got), 1, got)
        self.assertIn("日曆天", got[0])

    def test_bad_cache_date_ignored(self):
        """快取最後日格式壞掉 → 當沒有這個訊號，不崩潰。"""
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "abc")), [])
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "")), [])
        self.assertEqual(self.cache_alerts(self.run_check("20261223", "2026-13-99")), [])



class HistDateStale(unittest.TestCase):
    """2026-12-28：price_date 被官方收盤日蓋掉後，逐檔改看 hist_date。"""
    DAYS = {D(2026, 12, d) for d in (16, 17, 18, 21, 22, 23)}

    def setUp(self):
        self.saved = DC._fmtqik_trading_days
        DC._fmtqik_trading_days = calendar_from(self.DAYS)

    def tearDown(self):
        DC._fmtqik_trading_days = self.saved

    def run_check(self, hist_date, cache_last, stale_global=0, n=209):
        etfs = [{"code": str(i), "price_date": "2026-12-23", "hist_date": hist_date} for i in range(n)]
        base = {"twse_price_check_date": "20261223", "etfs": etfs, "fetch_sources": {
            "sources": {"finmind_cache": {"last_date": cache_last}},
            "history_bridge": {"gates": {"stale_global": stale_global}}}}
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return DC.check_history_stale(base)

    def test_bridge_off_and_yfinance_stale_alerts(self):
        got = self.run_check("2026-12-17", "2026-12-16", stale_global=209)
        self.assertEqual(len(got), 1, got)
        self.assertIn("209 檔", got[0])
        self.assertIn("2026-12-17", got[0])

    def test_bridge_off_and_yfinance_fresh_silent(self):
        self.assertEqual(self.run_check("2026-12-23", "2026-12-16", stale_global=209), [])
        self.assertEqual(self.run_check("2026-12-22", "2026-12-16", stale_global=209), [])

    def test_same_cause_alerts_once(self):
        self.assertEqual(len(self.run_check("2026-12-21", "2026-12-21")), 1)

    def test_few_stale_silent(self):
        self.assertEqual(self.run_check("2026-12-17", "2026-12-23", n=9), [])

    def test_missing_hist_date_uses_price_date(self):
        self.assertEqual(self.run_check(None, "2026-12-23"), [])

    def test_wired_end_to_end(self):
        """fetch_etf 寫出 hist_date、json_safe 驗格式、mis_fetcher 不帶進 market.json。"""
        root = Path(DC.__file__).resolve().parent.parent
        self.assertIn('"hist_date": hist_date', (root / "fetch_etf.py").read_text(encoding="utf-8"))
        self.assertIn('_opt_str(code, e, "hist_date", date=True)',
                      (root / "scripts/json_safe.py").read_text(encoding="utf-8"))
        self.assertIn('e.pop("hist_date", None)', (root / "scripts/mis_fetcher.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
