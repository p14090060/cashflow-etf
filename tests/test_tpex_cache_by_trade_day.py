"""closes_on：同一交易日的櫃買收盤一輪只抓一次（以交易日快取，非查詢日）。

2026-12-21 週一 09:00：closes_on(12-21) 與 closes_on(12-18) 都解析到 20261218，
第一次 TPEx 成功、第二次同日逾時 → 6 檔 ETF 的上櫃持股進 no_price。
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_active_etf as F  # noqa: E402


class TpexCacheByTradeDay(unittest.TestCase):
    def setUp(self):
        self.saved = (F.fetch_twse_closes, F.fetch_tpex_closes,
                      dict(F._CLOSES_CACHE), dict(F._TPEX_CACHE))
        F._CLOSES_CACHE.clear()
        F._TPEX_CACHE.clear()
        F.fetch_twse_closes = lambda max_lookback=6, end=None: ("20261218", {"2330": 1000.0})
        self.tpex_calls = []
        self.plan = []

        def fake_tpex(ds):
            self.tpex_calls.append(ds)
            return self.plan.pop(0)
        F.fetch_tpex_closes = fake_tpex

    def tearDown(self):
        F.fetch_twse_closes, F.fetch_tpex_closes = self.saved[:2]
        F._CLOSES_CACHE.clear(); F._CLOSES_CACHE.update(self.saved[2])
        F._TPEX_CACHE.clear(); F._TPEX_CACHE.update(self.saved[3])

    def test_same_trade_day_fetched_once(self):
        self.plan = [{"3105": 123.5}, {}]      # 第二次若真的打出去會是逾時（空）
        a = F.closes_on(datetime.date(2026, 12, 21))
        b = F.closes_on(datetime.date(2026, 12, 18))
        self.assertEqual(self.tpex_calls, ["20261218"])
        self.assertEqual(a[1]["3105"], 123.5)
        self.assertEqual(b, ("20261218", {"2330": 1000.0, "3105": 123.5}))

    def test_failure_not_cached_retried_next_query_day(self):
        self.plan = [{}, {"3105": 123.5}]
        a = F.closes_on(datetime.date(2026, 12, 21))
        b = F.closes_on(datetime.date(2026, 12, 18))
        self.assertEqual(self.tpex_calls, ["20261218", "20261218"])
        self.assertNotIn("3105", a[1])
        self.assertEqual(b[1]["3105"], 123.5)


if __name__ == "__main__":
    unittest.main()
