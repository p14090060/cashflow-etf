# -*- coding: utf-8 -*-
"""第 3 批：FinMind 除權息整表快取（離線單元測試）。"""
import datetime
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import finmind_dividend as fd  # noqa: E402

TODAY = datetime.date(2026, 12, 12)


def rows(*items):
    return [{"stock_id": c, "date": d, "CashEarningsDistribution": a,
             "CashExDividendTradingDate": ex} for c, d, a, ex in items]


class CacheTest(unittest.TestCase):
    def test_merge_keeps_only_positive_valid_rows_and_etf_codes(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        n = fd.merge_day(c, "2026-07-27", rows(
            ("0050", "2026-07-27", 0.6, "2026-07-21"),
            ("2330", "2026-07-27", 5.0, "2026-06-12"),      # 非 0 開頭個股：不收
            ("0056", "2026-07-27", 0, "2026-07-21"),        # 金額 0：不收
            ("00929", "2026-07-27", 0.1, ""),               # 除息日空：不收
            ("00940", "2026-07-27", 0.05, "2026/07/21"),    # 日期格式不符：不收
        ))
        self.assertEqual(n, 1)
        self.assertEqual(c.events("0050"), [{"ex_date": "2026-07-21", "amount": 0.6,
                                             "announce_date": "2026-07-27"}])
        self.assertEqual(c.events("0056"), [])

    def test_same_ex_date_conflict_returns_none(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        fd.merge_day(c, "2026-07-27", rows(("0050", "2026-07-27", 0.6, "2026-07-21")))
        fd.merge_day(c, "2026-08-01", rows(("0050", "2026-08-01", 0.7, "2026-07-21")))
        self.assertIsNone(c.events("0050"))

    @staticmethod
    def _fill(cache, start, end, empty=False):
        d = start
        target = cache.empty_dates if empty else None
        while d <= end:
            if empty:
                target.append(d.isoformat())
            else:
                cache.days[d.isoformat()] = {}
            d += datetime.timedelta(days=1)

    def test_full_window_coverage_is_ok(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        self._fill(c, TODAY - datetime.timedelta(days=fd.TRAILING_DAYS), TODAY)
        self.assertTrue(c.coverage_ok(TODAY))
        self.assertEqual(c.coverage_gaps(TODAY), [])

    def test_gap_in_the_middle_is_not_full_coverage(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        self._fill(c, TODAY - datetime.timedelta(days=fd.TRAILING_DAYS), TODAY)
        del c.days["2026-06-15"]
        self.assertFalse(c.coverage_ok(TODAY))
        self.assertIn("2026-06-15", c.coverage_gaps(TODAY))

    def test_interrupted_backfill_with_old_last_day_is_not_full_coverage(self):
        # 只完成前面幾天：first_date 夠舊，但 last_date 停在很久以前 → 不能當整年都有覆蓋
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        self._fill(c, TODAY - datetime.timedelta(days=fd.TRAILING_DAYS), TODAY - datetime.timedelta(days=90))
        self.assertFalse(c.coverage_ok(TODAY))
        self.assertTrue(any(g.startswith("stale:") for g in c.coverage_gaps(TODAY)))

    def test_empty_dates_count_as_checked(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        start = TODAY - datetime.timedelta(days=fd.TRAILING_DAYS)
        self._fill(c, start, TODAY - datetime.timedelta(days=1))
        c.empty_dates.append(TODAY.isoformat())      # 今天已查、無公告
        self.assertTrue(c.coverage_ok(TODAY))

    def test_small_tail_lag_is_tolerated(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        self._fill(c, TODAY - datetime.timedelta(days=fd.TRAILING_DAYS),
                   TODAY - datetime.timedelta(days=fd.MAX_LAG_DAYS))
        self.assertTrue(c.coverage_ok(TODAY))

    def test_save_and_load_roundtrip(self):
        path = Path(tempfile.mkdtemp()) / "d.json"
        c = fd.DividendCache(path)
        fd.merge_day(c, "2026-07-27", rows(("0050", "2026-07-27", 0.6, "2026-07-21")))
        c.save()
        c2 = fd.DividendCache(path)
        self.assertEqual(c2.events("0050")[0]["amount"], 0.6)


class SourceTest(unittest.TestCase):
    def test_day_mode_is_read_only(self):
        path = Path(tempfile.mkdtemp()) / "d.json"
        src = fd.DividendSource(evening=False, codes={"0050"}, cache=fd.DividendCache(path),
                                now_fn=lambda: TODAY)
        src.refresh()                       # 日間輪：不得打 FinMind、不得寫檔
        self.assertFalse(path.exists())

    def test_backfill_plans_do_not_plan_empty_dates(self):
        path = Path(tempfile.mkdtemp()) / "d.json"
        cache = fd.DividendCache(path)
        cache.days = {"2026-12-01": {}}
        cache.empty_dates = ["2026-12-02"]
        src = fd.DividendSource(evening=True, codes={"0050"}, cache=cache, now_fn=lambda: TODAY)
        mode, dates = src._plan()
        self.assertEqual(mode, "backfill")
        planned = {d.isoformat() for d in dates}
        self.assertNotIn("2026-12-02", planned)
        self.assertLessEqual(len(dates), fd.CALL_CAP)

    def test_empty_today_is_not_recorded_as_checked(self):
        """當天還沒過完，0 列不能記成「已查、無公告」；前一天的 0 列照常記。"""
        cache = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        old = {(TODAY - datetime.timedelta(days=i)).isoformat(): {} for i in range(2, 80)}
        cache.days = dict(old)
        saved = (fd.fm.fetch_dataset, fd.fm.get_token, fd.fm.time.sleep)
        fd.fm.fetch_dataset = lambda ds, start_date=None: ([], None)
        fd.fm.get_token = lambda: "FAKE"
        fd.fm.time.sleep = lambda s: None
        try:
            fd.DividendSource(evening=True, codes={"0050"}, cache=cache, now_fn=lambda: TODAY).refresh()
        finally:
            fd.fm.fetch_dataset, fd.fm.get_token, fd.fm.time.sleep = saved
        self.assertNotIn(TODAY.isoformat(), cache.empty_dates)
        self.assertIn((TODAY - datetime.timedelta(days=1)).isoformat(), cache.empty_dates)


if __name__ == "__main__":
    unittest.main()
