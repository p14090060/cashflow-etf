# -*- coding: utf-8 -*-
"""第 3 批：殖利率自算（近一年實際／年化）離線單元測試。"""
import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import yield_selfcalc as ys  # noqa: E402

AS_OF = datetime.date(2026, 12, 12)


def ev(*pairs):
    return [{"ex_date": d, "amount": a} for d, a in pairs]


class TrailingAndAnnualizedTest(unittest.TestCase):
    def test_mature_fund_two_payments(self):
        r = ys.compute(ev(("2026-01-22", "1.0"), ("2026-07-21", "0.6")), 86.15, "半年配", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertEqual(r["trailing_cash"], 1.6)
        self.assertAlmostEqual(r["trailing_rate"], round(1.6 / 86.15 * 100, 2))
        # 年化＝最新一次 0.6 × 半年配 2 次 ÷ 現價
        self.assertEqual(r["latest_amount"], 0.6)
        self.assertEqual(r["latest_ex_date"], "2026-07-21")
        self.assertAlmostEqual(r["annualized_rate"], round(0.6 * 2 / 86.15 * 100, 2))

    def test_under_one_year_still_shows_annualized(self):
        r = ys.compute(ev(("2026-09-15", "0.5")), 10.0, "季配", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertEqual(r["trailing_rate"], 5.0)
        self.assertEqual(r["annualized_rate"], 20.0)      # 不因未滿一年留空

    def test_pending_frequency_does_not_guess_multiplier(self):
        r = ys.compute(ev(("2026-09-15", "0.5")), 10.0, "待確認", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertEqual(r["trailing_rate"], 5.0)
        self.assertIsNone(r["annualized_rate"])
        self.assertIsNone(r["periods_per_year"])

    def test_no_distribution_policy(self):
        r = ys.compute(ev(("2026-09-15", "0.5")), 10.0, "不配息", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertIsNone(r["annualized_rate"])

    def test_latest_outside_trailing_window_still_annualized(self):
        # 年配 ETF 的最近一次在 14 個月前：近一年沒有實際配息，但年化仍用最新一次
        r = ys.compute(ev(("2025-10-01", "2.0")), 50.0, "年配", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertIsNone(r["trailing_rate"])
        self.assertEqual(r["annualized_rate"], 4.0)       # 2.0 × 1 ÷ 50

    def test_no_recent_payment_means_no_annualized(self):
        r = ys.compute(ev(("2016-07-01", "1.685")), 258.65, "年配", AS_OF,
                       verified=(), records=(), observed=[])
        self.assertIsNone(r["annualized_rate"])           # 0057 的 2016 年舊金額不拿來當年化
        self.assertIsNone(r["latest_amount"])

    def test_missing_price(self):
        r = ys.compute(ev(("2026-09-15", "0.5")), 0, "季配", AS_OF, observed=[])
        self.assertIsNone(r["trailing_rate"])
        self.assertIsNone(r["annualized_rate"])


class UnitChangeTest(unittest.TestCase):
    def test_verified_change_adjusts_pre_change_amounts(self):
        r = ys.compute(ev(("2025-12-20", "8.0"), ("2026-09-01", "1.0")), 20.0, "季配", AS_OF,
                       verified=[{"date": "2026-06-01", "ratio": "8"}], records=(), observed=[])
        # 2025-12-20 的 8 元是分割前單位 → 換算成 1 元
        self.assertEqual(r["trailing_cash"], 2.0)
        self.assertEqual(r["unit_changes"][0]["ratio"], "8")

    def test_unverified_change_makes_trailing_unknown(self):
        r = ys.compute(ev(("2025-12-20", "8.0")), 20.0, "季配", AS_OF,
                       verified=(), records=(), observed=[datetime.date(2026, 6, 1)])
        self.assertIsNone(r["trailing_rate"])
        self.assertIn("單位變更", r["unknown_reason"])


if __name__ == "__main__":
    unittest.main()
