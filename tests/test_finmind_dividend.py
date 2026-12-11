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

    def test_coverage_needs_366_days(self):
        c = fd.DividendCache(Path(tempfile.mkdtemp()) / "d.json")
        c.days = {"2025-12-10": {}, "2026-12-10": {}}
        self.assertTrue(c.coverage_ok(TODAY))
        c.days = {"2026-01-01": {}}
        self.assertFalse(c.coverage_ok(TODAY))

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


if __name__ == "__main__":
    unittest.main()
