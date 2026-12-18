"""daily_check 殖利率歸零通知：畫面仍有 yield_basis 配息率時不推播（2026-12-18 00929 誤報）。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from daily_check import yld_zero_alert  # noqa: E402

ROW = {"code": "00929", "name": "復華台灣科技優息", "yld": 0, "yld_source": "none",
       "yield_basis": {"method": "trailing_12m", "rate": 13.75}}


class YldZeroAlert(unittest.TestCase):
    def test_00929_after_ex_date_not_alerted(self):
        self.assertIsNone(yld_zero_alert(ROW, 20.21))

    def test_no_basis_still_alerted(self):
        row = dict(ROW, yield_basis=None)
        self.assertIn("殖利率歸零", yld_zero_alert(row, 20.21))

    def test_zero_basis_still_alerted(self):
        row = dict(ROW, yield_basis={"rate": 0})
        self.assertIn("殖利率歸零", yld_zero_alert(row, 5.0))

    def test_no_change_no_alert(self):
        self.assertIsNone(yld_zero_alert(dict(ROW, yld=19.9), 20.21))
        self.assertIsNone(yld_zero_alert(dict(ROW, yield_basis=None), 0))


if __name__ == "__main__":
    unittest.main()
