"""TWSE 官方重建歷史的拆分觀測（全離線）。

事故：2026-12-17 00972 野村日本動能高息 Yahoo 一年歷史被截斷 → 改走 TWSE 官方日線（240 筆、
「無分割證據已核對」）。但官方 DataFrame 沒有 Stock Splits 欄，fetch_etf 把拆分觀測記成 None，
yield_selfcalc 判「窗口內單位變更無法確認」→ 殖利率 0、yield_basis 消失（前一天靠日曆官方金額顯示 4.11%）。

修正：無拆分路徑（已核分割表「查無資料」）→ []；含已核拆分或非官方重建 → None（不變）。

執行：python tests/test_twse_history_split_obs.py
"""
import datetime as dt, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import pandas as pd                          # noqa: E402
import twse_history as T                     # noqa: E402
import yield_selfcalc as Y                   # noqa: E402
from test_twse_history_pending import build, dividends, CODE, NAME   # noqa: E402

EVENTS = [{"ex_date": d, "amount": a, "source": "TWSE ETFortune"} for d, a in
          [("2026-03-17", "0.27"), ("2026-06-16", "0.22"), ("2026-09-16", "0.22"), ("2026-12-16", "0.22")]]
AS_OF = dt.date(2026, 12, 17)


class SplitObservation(unittest.TestCase):
    def test_official_no_split_is_empty_list(self):
        h = build(dividends())
        self.assertNotIn("split", h.attrs["twse_history"])
        self.assertEqual(T.observed_split_dates(h), [])

    def test_official_with_split_proof_stays_unknown(self):
        h = build(dividends())
        h.attrs["twse_history"]["split"] = {"ratio": 4.0, "resume": "2026-06-18"}
        self.assertIsNone(T.observed_split_dates(h))

    def test_non_official_frame_stays_unknown(self):
        self.assertIsNone(T.observed_split_dates(pd.DataFrame({"Close": [1.0]})))
        self.assertIsNone(T.observed_split_dates(None))

    def test_yield_computes_with_official_observation(self):
        obs = T.observed_split_dates(build(dividends()))
        r = Y.compute(EVENTS, 21.43, "季配", AS_OF, observed=obs)
        self.assertIsNone(r["unknown_reason"])
        self.assertEqual(r["annualized_rate"], round(0.22 * 4 / 21.43 * 100, 2))
        self.assertEqual(r["trailing_rate"], round(0.93 / 21.43 * 100, 2))
        # 舊行為（None）照樣判無法確認——修正只補官方已核的觀測，不放寬 compute
        self.assertEqual(Y.compute(EVENTS, 21.43, "季配", AS_OF, observed=None)["unknown_reason"],
                         "窗口內單位變更無法確認")


if __name__ == "__main__":
    unittest.main()
