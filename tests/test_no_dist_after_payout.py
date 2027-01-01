"""2027-01-01：「本期不分配」之後已有實際配息，除息日過後舊紀錄不得復活（全離線）。

配息日曆只留未來除息日，除息隔天那筆就消失。一年兩次、間隔不等的基金（富邦系 7 月／11 月）
7 月那期若公告不分配，有效期到 12 月底；11 月照常配息後，日曆一清，舊紀錄就會變回有效。
執行：python -m pytest -q tests/test_no_dist_after_payout.py
"""
import copy
import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mis_fetcher as mf  # noqa: E402
from daily_check import no_distribution_note  # noqa: E402

TODAY = datetime.date(2026, 12, 1)
INFO = {"frequency": "半年配", "distribution_status": {
    "status": "no_distribution_this_period", "code": "006208", "valuation_date": "2026-06-30",
    "announced_date": "2026-07-01", "valid_until": "2026-12-29",
    "source": {"name": "TWSE ETFortune官方公告", "url": "https://www.twse.com.tw/zh/ETFortune/announcement"
               "?company=A00010&date=20260701&seq=1&fund=006208&type=distribution"}}}


def entry(ex="2026-11-17"):
    return {"code": "006208", "name": "富邦台50", "price": 200.0, "yield_basis": {
        "method": "trailing_12m", "as_of": "2026-12-01", "window_start": "2025-12-02", "listing_date": "2012-07-17",
        "source_sha256": "c" * 64, "frequency": "半年配", "periods_per_year": 2, "annual_cash": "3.88",
        "price": 200.0, "rate": 3.88 / 200.0 * 100,
        "events": [{"ex_date": ex, "pay_date": "2026-12-10", "amount": "3.88",
                    "source": "TWSE ETFortune", "source_name": "富邦台50", "future": False}]}}


def note(e, cal=None, today=TODAY):
    return no_distribution_note("006208", INFO, cal, today, mf._paid_events(e, today))


class AfterPayout(unittest.TestCase):
    def test_premise_old_record_valid_without_evidence(self):
        self.assertIsNotNone(no_distribution_note("006208", INFO, None, TODAY)[0])

    def test_paid_after_valuation_stops_old_record(self):
        n, why = note(entry())
        self.assertIsNone(n)
        self.assertIn("2026-11-17", why)

    def test_ex_date_on_or_before_valuation_keeps_record(self):
        for ex in ("2026-06-30", "2026-03-20"):
            self.assertIsNotNone(note(entry(ex))[0], ex)

    def test_future_event_is_not_a_payout(self):
        e = entry("2026-12-15")
        e["yield_basis"]["events"][0]["future"] = True
        self.assertIsNotNone(note(e)[0])

    def test_missing_or_broken_basis_falls_back_to_calendar_only(self):
        bad = entry()
        bad["yield_basis"]["rate"] = 99
        for e in (bad, {"code": "006208", "price": 200.0}):
            self.assertEqual(mf._paid_events(e, TODAY), [])
            self.assertIsNotNone(note(e)[0])

    def test_entry_not_mutated(self):
        e = entry()
        before = copy.deepcopy(e)
        mf._paid_events(e, TODAY)
        self.assertEqual(e, before)

    def test_main_passes_events(self):
        src = (ROOT / "scripts" / "mis_fetcher.py").read_text(encoding="utf-8")
        self.assertIn("_dcal, today, _paid_events(e, today))", src)


if __name__ == "__main__":
    unittest.main()
