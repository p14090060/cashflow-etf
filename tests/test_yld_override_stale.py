"""2026-05 填的固定殖利率不得再蓋掉自算公式（PO 2026-12-08：年化＝最新一次配息×官方頻率÷現價）。

2026-12-23 巡檢：00728 固定顯示 0.9%，同一份 market.json 的官方除息事件近一年為 9.8%。
"""
import ast
import datetime as dt
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import yield_selfcalc as calc  # noqa: E402

STALE = ("00928 006201 00940 006208 00881 00912 00701 00702 00717 00771 00882 00907 00770 00911 00913 "
         "00923 00830 00904 00714 00733 00728 00690 00731 00896 00917").split()


def overrides():
    """只讀字面值，不匯入 fetch_etf（匯入會連外）。"""
    for node in ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "_YLD_OVERRIDE":
            return ast.literal_eval(node.value)
    raise AssertionError("_YLD_OVERRIDE not found")


class StaleOverride(unittest.TestCase):
    def test_may_values_removed(self):
        self.assertEqual(sorted(set(STALE) & set(overrides())), [])

    def test_later_verified_values_kept(self):
        self.assertEqual(set(overrides()), {"00984D", "00985D", "00998A", "00840B", "00980D"})

    def test_formula_for_006208(self):
        """官方事件 2026-07-16 4.75、2026-11-17 3.88；半年配，收盤 196.15。"""
        out = calc.compute([("2026-07-16", 4.75), ("2026-11-17", 3.88)], 196.15, "半年配",
                           dt.date(2026, 12, 23), observed=())
        self.assertEqual((out["annualized_rate"], out["trailing_rate"]), (3.96, 4.4))


if __name__ == "__main__":
    unittest.main()
