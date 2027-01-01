"""自驗 signal：年化殖利率被清成 0 時，不可當成「殖利率 0%」把高股息型的 fair 蓋成 dear。

案例數值取自 main 7d414da 的 data/market.json（2027-01-01 15:06，00930）。
"""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mis_fetcher as M  # noqa: E402

ROW = {
    "code": "00930", "name": "永豐ESG低碳高息", "price": 21.81, "ma20": 20.9, "ma60": 21.76,
    "low52": 16.78, "high52": 26.19, "ret5d": 2.97, "vol_ratio": 0.68, "rsi": 53.5, "maD": 0.2,
    "yld": 0, "yld_source": "none", "yield_basis": {"rate": 11.077487391104997}, "signal": "fair",
}


def verify(**changes):
    row = copy.deepcopy(ROW)
    row.update(changes)
    M.verify_output({"etfs": [row]})
    return row


class VerifySignalClearedYield(unittest.TestCase):
    def test_cleared_yield_uses_displayed_basis(self):
        self.assertEqual(verify()["signal"], "fair")

    def test_wrong_stored_signal_is_still_corrected(self):
        self.assertEqual(verify(signal="cheap")["signal"], "fair")

    def test_published_yield_fields_untouched(self):
        row = verify()
        self.assertEqual((row["yld"], row["yld_source"]), (0, "none"))

    def test_basis_not_above_threshold_stays_dear(self):
        for rate in (5, 4.99):
            self.assertEqual(verify(yield_basis={"rate": rate})["signal"], "dear")

    def test_missing_or_bad_basis_stays_dear(self):
        for basis in (None, {}, {"rate": None}, {"rate": "11"}, {"rate": True},
                      {"rate": float("nan")}, {"rate": float("inf")}, {"rate": -1}):
            self.assertEqual(verify(yield_basis=basis)["signal"], "dear", basis)

    def test_positive_yield_is_not_replaced(self):
        self.assertEqual(verify(yld=4.0, yld_source="verified")["signal"], "dear")

    def test_zero_yield_from_other_sources_is_not_replaced(self):
        for src in ("verified", "error", M.NO_DIST_YLD_SOURCE, None):
            self.assertEqual(verify(yld_source=src)["signal"], "dear", src)

    def test_other_conditions_unchanged(self):
        self.assertEqual(verify(ret5d=5)["signal"], "hot")
        self.assertEqual(verify(vol_ratio=3.1)["signal"], "dear")
        self.assertEqual(verify(price=22.6)["signal"], "dear")
        self.assertEqual(verify(price=19.0)["signal"], "cheap")


if __name__ == "__main__":
    unittest.main()
