# -*- coding: utf-8 -*-
"""第 3 批追加：auto_sync_etfs 頻率改走官方優先鏈（離線單元測試）。

驗的是「死端點移除、月份數推測移除、查不到回待確認、既有已核不被覆蓋」，
全程以替身接手 SITCA／TPEx／TWSE，不連網。
"""
import datetime
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import auto_sync_etfs as A   # noqa: E402
import frequency_policy as fp  # noqa: E402

TODAY = datetime.date(2026, 12, 12)


def sitca(code="009999", short="測試ETF", full="測試ETF基金", classification="不分級別/分配(季配)"):
    return {"report_month": "202610", "updated": "2026-11-13",
            "url": "https://www.sitca.org.tw/ROC/SITCA_ETF/etf_statement2.aspx?txtR1=0&txtYM=202610",
            "sha256": "a" * 64, "rows": {code: [(short, full, classification)]}}


def records(code, name="測試ETF", dates=(("2026-07-15", 0.1),)):
    return {code: [{"date": d, "amount": a, "name": name} for d, a in dates]}


class ResolveChainTest(unittest.TestCase):
    def test_manual_confirmed_wins(self):
        budgets = {"tpex": 4, "twse": 4}
        freq, src = A.resolve_official_frequency("009814", "富邦標普500", True, None, TODAY, budgets)
        self.assertEqual((freq, src), ("季配", fp.MANUAL_SOURCE))

    def test_sitca_resolves_unknown(self):
        budgets = {"tpex": 4, "twse": 4}
        freq, src = A.resolve_official_frequency("009999", "測試ETF", False, sitca(), TODAY, budgets)
        self.assertEqual((freq, src), ("季配", fp.SITCA_SOURCE))

    def test_tpex_for_otc_new_listing(self):
        budgets = {"tpex": 4, "twse": 4}
        calls = []

        def tpex(code):
            calls.append(code)
            return {"status": "verified", "frequency": "月配"}

        freq, src = A.resolve_official_frequency("009998", "新上櫃", True, None, TODAY, budgets,
                                                 tpex_resolver=tpex, twse_resolver=lambda c: {"status": "unresolved"})
        self.assertEqual((freq, src), ("月配", fp.TPEX_SOURCE))
        self.assertEqual(calls, ["009998"])
        self.assertEqual(budgets["tpex"], 3)

    def test_listed_new_uses_twse_notice(self):
        budgets = {"tpex": 4, "twse": 4}
        freq, src = A.resolve_official_frequency("009997", "新上市", False, None, TODAY, budgets,
                                                 tpex_resolver=lambda c: {"status": "unresolved"},
                                                 twse_resolver=lambda c: {"status": "verified", "frequency": "半年配"})
        self.assertEqual((freq, src), ("半年配", fp.TWSE_SOURCE))
        self.assertEqual(budgets["twse"], 3)

    def test_manual_confirmed_beats_sitca_for_0053_and_00985a(self):
        """人工確認表（2026-12-12 官方定案）優先於 SITCA 月報；SITCA 舊值不得覆蓋。"""
        # SITCA 202610 對 0053 仍寫年配（修約前舊資訊）；00985A 用年配模擬更舊的月報
        for code, want, sitca_freq in (("0053", "不配息", "年配"), ("00985A", "半年配", "年配")):
            st = sitca(code=code, classification="不分級別/分配(%s)" % sitca_freq)
            budgets = {"tpex": 4, "twse": 4}
            freq, src = A.resolve_official_frequency(code, "測試ETF", False, st, TODAY, budgets)
            self.assertEqual((freq, src), (want, fp.MANUAL_SOURCE))
            self.assertEqual(budgets, {"tpex": 4, "twse": 4})   # 人工確認後不再打 TPEx／TWSE

    def test_unknown_is_pending_not_month_inference(self):
        budgets = {"tpex": 0, "twse": 0}
        freq, src = A.resolve_official_frequency("009996", "神秘ETF", None, None, TODAY, budgets)
        self.assertEqual((freq, src), (fp.PENDING, fp.UNRESOLVED_SOURCE))
        self.assertNotEqual(freq, "季配")          # 三筆不同月份也不准推成季配


class ApplyUpdatesTest(unittest.TestCase):
    def test_existing_unknown_gets_official_frequency_and_evidence(self):
        etfs = {"009999": {"name": "測試ETF", "frequency": "待確認", "months": [], "_todo": True}}
        result = A.apply_frequency_updates(etfs, records("009999"), sitca(), TODAY,
                                           {"009999": False}, {"tpex": 4, "twse": 4})
        self.assertEqual(etfs["009999"]["frequency"], "季配")
        self.assertEqual(etfs["009999"]["policy_source"]["kind"], "sitca_etf_statement")
        self.assertEqual(len(result["updated_freq"]), 1)

    def test_existing_known_is_not_overwritten(self):
        etfs = {"009999": {"name": "測試ETF", "frequency": "半年配", "months": [], "_todo": True}}
        result = A.apply_frequency_updates(etfs, records("009999"), sitca(), TODAY,
                                           {"009999": False}, {"tpex": 4, "twse": 4})
        self.assertEqual(etfs["009999"]["frequency"], "半年配")       # 保留原值
        self.assertEqual(result["conflicts"], [("009999", "半年配", "季配", fp.SITCA_SOURCE)])
        self.assertEqual(result["updated_freq"], [])

    def test_new_etf_gets_official_frequency_not_month_count(self):
        etfs = {}
        hist = records("009998", "新上櫃", dates=(("2026-03-15", 0.1), ("2026-06-15", 0.1), ("2026-09-15", 0.1)))
        result = A.apply_frequency_updates(etfs, hist, None, TODAY, {"009998": True},
                                           {"tpex": 4, "twse": 0},
                                           tpex_resolver=lambda c: {"status": "verified", "frequency": "雙月配"})
        self.assertEqual(etfs["009998"]["frequency"], "雙月配")
        self.assertEqual(etfs["009998"]["months"], [3, 6, 9])         # 月份是事實，不是頻率來源
        self.assertEqual(len(result["new"]), 1)

    def test_new_etf_unresolved_is_pending(self):
        etfs = {}
        hist = records("009996", "神秘ETF", dates=(("2026-03-15", 0.1), ("2026-06-15", 0.1), ("2026-09-15", 0.1)))
        result = A.apply_frequency_updates(etfs, hist, None, TODAY, {"009996": False},
                                           {"tpex": 0, "twse": 0})
        self.assertNotIn("009996", etfs)                              # 查不到就不收錄，不猜
        self.assertEqual(result["unresolved"], [("009996", "神秘ETF")])


class NoDeadSourceTest(unittest.TestCase):
    def test_dead_endpoint_and_month_inference_are_gone(self):
        src = (ROOT / "scripts" / "auto_sync_etfs.py").read_text(encoding="utf-8")
        for marker in ("ETF_SEARCH", "_freq_from_unique_months", "FREQ_KEYWORDS", "fetch_freq_from_twse"):
            self.assertNotIn(marker, src)
        # 走的是既有的官方優先鏈與待確認
        self.assertIn("frequency_policy", src)
        self.assertIn("待確認", src)


if __name__ == "__main__":
    unittest.main()
