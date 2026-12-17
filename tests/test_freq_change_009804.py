"""009804 聯邦台精彩50 半年配→季配（PO 2026-12-17 定案，全離線）。

實際除息 2025-07-16（0.38）、2026-04-20（0.876）、2026-07-16（1.53）都是半年配；聯邦投信 2026-12 公告改季配。
- 頻率改季配（人工確認表最高優先）
- 年化：最新一次仍是半年配那期 → ×2，不拿 1.53×4（約 33%）冒充季配
- 新制第一次配息後自動 ×4
- 前端加註靠 div_prior_freq（last_ex_date 含以前標「（半年配）」）

執行：python tests/test_freq_change_009804.py
"""
import datetime as dt, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import frequency_policy as F   # noqa: E402
import yield_selfcalc as Y      # noqa: E402

EV = [{"ex_date": d, "amount": a, "source": "TWSE ETFortune"} for d, a in
      [("2025-07-16", "0.38"), ("2026-04-20", "0.876"), ("2026-07-16", "1.53")]]
AS_OF = dt.date(2026, 12, 17)
PRICE = 18.535


class FreqChange(unittest.TestCase):
    def test_manual_frequency_is_quarterly_with_prior(self):
        self.assertEqual(F.manual_frequency("009804")["frequency"], "季配")
        self.assertEqual(F.prior_frequency("009804"), {"frequency": "半年配", "last_ex_date": "2026-07-16"})

    def test_prior_absent_for_others(self):
        self.assertIsNone(F.prior_frequency("0050"))
        self.assertIsNone(F.prior_frequency("00985A"))

    def test_annualize_old_period_with_prior_frequency(self):
        r = Y.compute(EV, PRICE, "季配", AS_OF, observed=[], prior=F.prior_frequency("009804"))
        self.assertEqual(r["periods_per_year"], 2)
        self.assertEqual(r["annualized_rate"], round(1.53 * 2 / PRICE * 100, 2))
        # 近一年＝實際合計，不受頻率影響
        self.assertEqual(r["trailing_rate"], round((0.876 + 1.53) / PRICE * 100, 2))

    def test_without_prior_would_overstate(self):
        r = Y.compute(EV, PRICE, "季配", AS_OF, observed=[])
        self.assertEqual(r["annualized_rate"], round(1.53 * 4 / PRICE * 100, 2))   # 舊行為：約 33%

    def test_first_new_period_uses_new_frequency(self):
        ev = EV + [{"ex_date": "2027-01-18", "amount": "0.5", "source": "TWSE ETFortune"}]
        r = Y.compute(ev, PRICE, "季配", dt.date(2027, 1, 20), observed=[], prior=F.prior_frequency("009804"))
        self.assertEqual(r["periods_per_year"], 4)
        self.assertEqual(r["annualized_rate"], round(0.5 * 4 / PRICE * 100, 2))

    def test_bad_prior_ignored(self):
        for bad in ({"frequency": "亂寫", "last_ex_date": "2026-07-16"}, {"frequency": "半年配"}, "x"):
            r = Y.compute(EV, PRICE, "季配", AS_OF, observed=[], prior=bad)
            self.assertEqual(r["periods_per_year"], 4, bad)

    def test_prior_not_applied_to_non_distributing(self):
        r = Y.compute(EV, PRICE, "待確認", AS_OF, observed=[], prior=F.prior_frequency("009804"))
        self.assertIsNone(r["annualized_rate"])


if __name__ == "__main__":
    unittest.main()
