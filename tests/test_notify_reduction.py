"""daily_check 通知減量（PO 2026-12-13 核准）的離線測試。

1. 同一天同樣內容只發一次（送達回執才算發過；隔天、內容變了照發）
2. 週末／休市日不發「N 檔本次沒抓到」（交易日照發；前一天留下的休市標記不採信）
3. 殖利率 >20% 防呆改看近一年實際 yld_trailing（沒有才退回 yld）

不連網、不發 Telegram。執行：python -m pytest tests/test_notify_reduction.py -q
"""
import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import daily_check as DC   # noqa: E402
from json_safe import validate_daily_state   # noqa: E402

TZ8 = datetime.timezone(datetime.timedelta(hours=8))


def ts(y, m, d, hh=9, mm=0):
    return datetime.datetime(y, m, d, hh, mm, tzinfo=TZ8).timestamp()


SAT_0822 = ts(2026, 12, 12, 8, 22)
SAT_0851 = ts(2026, 12, 12, 8, 51)
MON_0900 = ts(2026, 12, 14, 9, 0)
LINE_A = "• 00929 復華台灣科技優息：殖利率 20.61% 異常（>20%）"
LINE_B = "• 有 7 檔本次沒抓到，沿用舊資料：00400A、00409A"


class DedupeToday(unittest.TestCase):
    def deliver(self, state, keys, now):
        DC._apply_ack(state, {DC.NOTIFIED_LINE_KEY: keys}, now=now)

    def test_first_run_sends_everything(self):
        fresh, keys = DC.dedupe_today([LINE_A, LINE_B], {}, SAT_0822)
        self.assertEqual(fresh, [LINE_A, LINE_B])
        self.assertEqual(len(keys), 2)

    def test_same_day_rerun_after_delivery_is_quiet(self):
        state = {}
        _, keys = DC.dedupe_today([LINE_A, LINE_B], state, SAT_0822)
        self.deliver(state, keys, SAT_0822)
        fresh, keys2 = DC.dedupe_today([LINE_A, LINE_B], state, SAT_0851)
        self.assertEqual((fresh, keys2), ([], []))

    def test_not_delivered_means_resend(self):
        """沒送達（沒寫回執）→ 下一輪照發，寧可重複也不壓掉。"""
        state = {}
        DC.dedupe_today([LINE_A], state, SAT_0822)
        fresh, _ = DC.dedupe_today([LINE_A], state, SAT_0851)
        self.assertEqual(fresh, [LINE_A])

    def test_changed_content_is_sent(self):
        state = {}
        _, keys = DC.dedupe_today([LINE_B], state, SAT_0822)
        self.deliver(state, keys, SAT_0822)
        changed = LINE_B.replace("7 檔", "6 檔")
        fresh, _ = DC.dedupe_today([LINE_B, changed], state, SAT_0851)
        self.assertEqual(fresh, [changed])

    def test_next_day_sends_again(self):
        state = {}
        _, keys = DC.dedupe_today([LINE_A], state, SAT_0822)
        self.deliver(state, keys, SAT_0822)
        fresh, _ = DC.dedupe_today([LINE_A], state, MON_0900)
        self.assertEqual(fresh, [LINE_A])

    def test_day_boundary_is_taipei_not_utc(self):
        """台北 07:30（UTC 前一天 23:30）與同一天 15:00 是同一天。"""
        state = {}
        _, keys = DC.dedupe_today([LINE_A], state, ts(2026, 12, 14, 7, 30))
        self.deliver(state, keys, ts(2026, 12, 14, 7, 30))
        fresh, _ = DC.dedupe_today([LINE_A], state, ts(2026, 12, 14, 15, 0))
        self.assertEqual(fresh, [])

    def test_duplicate_lines_in_one_batch_collapse(self):
        fresh, keys = DC.dedupe_today([LINE_A, LINE_A], {}, SAT_0822)
        self.assertEqual((fresh, len(keys)), ([LINE_A], 1))

    def test_state_keeps_daily_state_contract_and_prunes(self):
        state = {"yld_prev": {"0050": 3.1}}
        _, keys = DC.dedupe_today([LINE_A], state, ts(2026, 12, 1))
        self.deliver(state, keys, ts(2026, 12, 1))
        _, keys = DC.dedupe_today([LINE_B], state, SAT_0822)
        self.deliver(state, keys, SAT_0822)
        validate_daily_state(state)                       # {欄位: {鍵: 數值}} 契約不變
        DC.prune_notified(state, SAT_0851)
        self.assertEqual(list(state[DC.NOTIFIED_LINE_KEY].values()), [SAT_0822])   # 12-01 那筆已過保存期
        validate_daily_state(state)

    def test_garbage_state_is_ignored(self):
        fresh, _ = DC.dedupe_today([LINE_A], {DC.NOTIFIED_LINE_KEY: "bad"}, SAT_0822)
        self.assertEqual(fresh, [LINE_A])
        DC.prune_notified({DC.NOTIFIED_LINE_KEY: "bad"}, SAT_0822)   # 不丟例外


class NonTradingDay(unittest.TestCase):
    SAT = datetime.date(2026, 12, 12)
    MON = datetime.date(2026, 12, 14)

    def test_weekend(self):
        self.assertTrue(DC._non_trading_today({}, self.SAT))
        self.assertTrue(DC._non_trading_today(None, datetime.date(2026, 12, 13)))

    def test_weekday_holiday_written_today(self):
        mkt = {"is_holiday": True, "updated": "2026-12-14 08:57"}
        self.assertTrue(DC._non_trading_today(mkt, self.MON))

    def test_weekday_with_leftover_weekend_holiday_flag_is_trading(self):
        """週一 09:00 market.json 可能還是週六寫的（is_holiday:true）→ 不採信，當交易日。"""
        mkt = {"is_holiday": True, "updated": "2026-12-12 08:57"}
        self.assertFalse(DC._non_trading_today(mkt, self.MON))

    def test_normal_weekday(self):
        self.assertFalse(DC._non_trading_today({"is_holiday": False, "updated": "2026-12-14 09:10"}, self.MON))
        self.assertFalse(DC._non_trading_today({}, self.MON))


class ActiveBatchKept(unittest.TestCase):
    def setUp(self):
        self.saved = (DC.load, DC._fmtqik_trading_days)
        DC._fmtqik_trading_days = lambda y, m: None       # 不連網；退回日曆天門檻
        etfs = {}
        for i, code in enumerate(("00400A", "00409A", "00418A", "00990A")):
            etfs[code] = {"name": code, "issuer": "x", "data_date": "2026-12-11", "fetched": False,
                          "first_seen": "2026-09-01", "last_change_date": "2026-12-11"}
        etfs["00981A"] = {"name": "ok", "issuer": "y", "data_date": "2026-12-11", "fetched": True,
                          "first_seen": "2026-09-01", "last_change_date": "2026-12-11"}
        self.mkt = {"twse_price_check_date": "20261211"}
        self.data = {str(DC.ACTIVE_FLOW): {"updated": "2026-12-12 08:51", "etfs": etfs}}
        DC.load = lambda p: self.mkt if str(p) == str(DC.MARKET) else self.data.get(str(p))
        self.min = DC.ACTIVE_MIN_ETFS
        DC.ACTIVE_MIN_ETFS = 1

    def tearDown(self):
        DC.load, DC._fmtqik_trading_days = self.saved
        DC.ACTIVE_MIN_ETFS = self.min

    def kept_lines(self, today):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return [i for i in DC.check_active_flow(today) if "本次沒抓到" in i]

    def test_saturday_is_quiet(self):
        self.assertEqual(self.kept_lines(datetime.date(2026, 12, 12)), [])

    def test_trading_day_still_alerts(self):
        got = self.kept_lines(datetime.date(2026, 12, 14))
        self.assertEqual(len(got), 1)
        self.assertIn("有 4 檔本次沒抓到", got[0])

    def test_weekday_holiday_from_today_market_is_quiet(self):
        self.mkt = {"twse_price_check_date": "20261211", "is_holiday": True, "updated": "2026-12-14 08:30"}
        self.assertEqual(self.kept_lines(datetime.date(2026, 12, 14)), [])


class YieldAlert(unittest.TestCase):
    def test_uses_trailing_when_present(self):
        e = {"code": "00929", "name": "復華台灣科技優息", "yld": 20.61, "yld_trailing": 12.74}
        self.assertIsNone(DC.yield_alert(e))

    def test_trailing_over_20_still_alerts(self):
        e = {"code": "00901", "name": "x", "yld": 25.66, "yld_trailing": 25.66}
        self.assertIn("25.66% 異常（>20%，近一年實際）", DC.yield_alert(e))

    def test_falls_back_to_yld_without_trailing(self):
        self.assertIn("22.34% 異常（>20%）", DC.yield_alert({"code": "00930", "name": "y", "yld": 22.34}))
        self.assertIn("異常", DC.yield_alert({"code": "00930", "name": "y", "yld": 22.34, "yld_trailing": None}))
        self.assertIsNone(DC.yield_alert({"code": "0056", "name": "z", "yld": 15.0}))
        self.assertIsNone(DC.yield_alert({"code": "0056", "name": "z", "yld": None}))

    def test_trailing_bool_not_treated_as_number(self):
        self.assertIn("異常", DC.yield_alert({"code": "a", "name": "b", "yld": 21, "yld_trailing": True}))


class WiredIntoMain(unittest.TestCase):
    """main() 太大不直接跑；確認三處接線都在（防日後重構時被拿掉）。"""
    def test_source_wiring(self):
        src = (ROOT / "scripts" / "daily_check.py").read_text(encoding="utf-8")
        self.assertIn("issues, _k1 = dedupe_today(issues, state, now_ts)", src)
        self.assertIn("active_issues, _k2 = dedupe_today(active_issues, state, now_ts)", src)
        self.assertIn("conflict_lines, _k3 = dedupe_today(conflict_lines, state, now_ts)", src)
        self.assertIn("ACK.setdefault(NOTIFIED_LINE_KEY, []).extend(_k1 + _k2 + _k3)", src)
        self.assertIn("prune_notified(state, now_ts)", src)
        self.assertIn("line = yield_alert(e)", src)
        # 「發通知」區塊要在 dedupe 之後
        self.assertLess(src.index("issues, _k1 = dedupe_today"), src.index('lines.append("🚨 ETF存股雷達 資料異常")'))


if __name__ == "__main__":
    unittest.main(verbosity=2)
