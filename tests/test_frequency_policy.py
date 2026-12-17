# -*- coding: utf-8 -*-
"""第 3 批：配息頻率「官方優先、不再推測」的人工確認表／TPEx 解析（離線單元測試）。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import frequency_policy as fp  # noqa: E402


class ManualTableTest(unittest.TestCase):
    def test_owner_verified_codes(self):
        self.assertEqual(set(fp.MANUAL_CONFIRMED),
                         {"009814", "00986D", "009813", "0057", "00660", "0053", "00985A",
                          "009804"})   # 009804：PO 2026-12-17 定案半年配→季配
        for code, row in fp.MANUAL_CONFIRMED.items():
            self.assertIn(row["frequency"], fp.FREQ_VALUES)
            # 每一檔都要有來源與查證日，不能只是填一個頻率
            self.assertTrue(row["source"])
            self.assertTrue(row["url"].startswith("https://"))
            self.assertRegex(row["checked_at"], r"\d{4}-\d{2}-\d{2}")

    def test_009813_is_half_year_not_no_distribution(self):
        self.assertEqual(fp.manual_frequency("009813")["frequency"], "半年配")
        self.assertNotEqual(fp.manual_frequency("009813")["frequency"], "不配息")

    def test_00985a_changed_to_half_year_with_official_source(self):
        row = fp.manual_frequency("00985A")
        self.assertEqual(row["frequency"], "半年配")
        self.assertEqual(fp.FREQ_PER_YEAR[row["frequency"]], 2)          # 年化係數 2
        # 官方：115-07-23 生效、115-09-22 施行，由每年變更為每半年
        self.assertIn("115-09-22", row["source"])
        self.assertIn("每半年", row["source"])
        self.assertTrue(row["url"].startswith("https://doc.twse.com.tw/"))
        # 2026 年已實際配息一次（除息 2026-10-19、發放 2026-11-13、2.15 元）
        self.assertEqual(row["last_distribution"]["ex_date"], "2026-10-19")
        self.assertEqual(row["last_distribution"]["pay_date"], "2026-11-13")
        self.assertEqual(row["last_distribution"]["amount"], 2.15)

    def test_0053_no_distribution_keeps_history_note_and_sources(self):
        row = fp.manual_frequency("0053")
        self.assertEqual(row["frequency"], "不配息")
        # 不配息＝金額端不猜，程式會把 est／div_next 歸零
        self.assertEqual(row["amount_state"], "official_no_distribution")
        self.assertIn("2016–2025", row["amount_note"])
        self.assertIn("2025-12-12", row["amount_note"])
        self.assertIn("3.0 元", row["amount_note"])
        # 官方來源：受益人會議（2026-10-08）＋金管會 115-11-18 函，2026-11-20 生效
        self.assertIn("受益人會議", row["source"])
        self.assertIn("金管會", row["source"])
        self.assertIn("2026-11-20", row["source"])
        self.assertTrue(row["url"].startswith("https://wwwc.twse.com.tw/"))

    def test_0057_00660_annual_but_official_no_distribution_amounts(self):
        for code in ("0057", "00660"):
            row = fp.manual_frequency(code)
            self.assertEqual(row["frequency"], "年配")
            # 頻率 ≠ 有沒有配錢：金額 0／不予分配，不猜
            self.assertEqual(row["amount_state"], "official_no_distribution")
            self.assertIn("不予分配", row["amount_note"])

    def test_manual_lookup_returns_copy(self):
        a = fp.manual_frequency("0057")
        a["frequency"] = "月配"
        self.assertEqual(fp.manual_frequency("0057")["frequency"], "年配")

    def test_evidence_for_manual_keeps_source(self):
        e = fp.evidence_for_manual("00986D")
        self.assertEqual(e["frequency"], "月配")
        self.assertIn("復華", e["source"])


class AliasTest(unittest.TestCase):
    def test_two_payments_per_year_is_half_year(self):
        self.assertEqual(fp.normalize_frequency("一年兩次配息"), "半年配")
        self.assertEqual(fp.normalize_frequency("每年兩次"), "半年配")
        self.assertEqual(fp.normalize_frequency("半年配息"), "半年配")

    def test_other_aliases_and_prefixes(self):
        self.assertEqual(fp.normalize_frequency("月配/不含收益平準金"), "月配")
        self.assertEqual(fp.normalize_frequency("不分級別/分配(季配)"), "季配")
        self.assertEqual(fp.normalize_frequency("收益不分配"), "不配息")
        self.assertIsNone(fp.normalize_frequency("配息"))          # 不認得就不猜
        self.assertIsNone(fp.normalize_frequency(None))


class TpexParseTest(unittest.TestCase):
    def test_explicit_dividend_info(self):
        doc = json.dumps({"stockNo": "00986D", "dividendInfo": "月配/不含收益平準金",
                          "listingDate": "2026.04.15", "issuer": "復華投信"})
        freq, detail = fp.parse_tpex_product(doc, "00986D")
        self.assertEqual(freq, "月配")
        self.assertEqual(detail["dividendInfo"], "月配/不含收益平準金")

    def test_null_dividend_info_is_not_inferred_from_history(self):
        doc = json.dumps({"stockNo": "009814", "dividendInfo": None,
                          "dividend": [{"date": "2026/11/12", "count": "0.043"}]})
        freq, why = fp.parse_tpex_product(doc, "009814")
        self.assertIsNone(freq)
        self.assertIn("未填", why)

    def test_identity_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            fp.parse_tpex_product(json.dumps({"stockNo": "0053", "dividendInfo": "年配"}), "0056")

    def test_resolve_uses_get_and_never_guesses(self):
        ok = fp.resolve_tpex_frequency("00986D",
                                       get=lambda url: json.dumps({"stockNo": "00986D", "dividendInfo": "月配"}).encode())
        self.assertEqual(ok["status"], "verified")
        self.assertEqual(ok["frequency"], "月配")

        def boom(url):
            raise OSError("offline")
        bad = fp.resolve_tpex_frequency("00986D", get=boom)
        self.assertEqual(bad["status"], "unresolved")
        self.assertNotIn("frequency", bad)


class NoInferenceTest(unittest.TestCase):
    def test_old_yfinance_frequency_inference_is_gone(self):
        src = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
        # 舊根因：用 yfinance 配息筆數推頻率（per_year／months／est 三段）
        for marker in ("yfinance 股利歷史（拉長到 3 年）", "per_year  = n / max", "est = min(per_year, months)"):
            self.assertNotIn(marker, src)
        # 查不到時必須是「待確認」，不是靠猜
        self.assertIn("待確認", src)
        self.assertIn("frequency_policy", src)


class BaseAppliedTest(unittest.TestCase):
    """人工確認表要真的反映在已發布的 data/_base.json（重生後的最終值）。"""

    def test_base_0053_and_00985a_reflect_manual_table(self):
        base = json.loads((ROOT / "data" / "_base.json").read_text(encoding="utf-8"))
        rows = {e["code"]: e for e in base.get("etfs") or []}
        a = rows["0053"]
        self.assertEqual(a["div_freq"], "不配息")
        self.assertEqual(a["div_freq_source"], fp.MANUAL_SOURCE)
        # 不配息＝不該有預估金額與未來除息日（不拿歷史 3.0 元或 yfinance 預設值猜）
        self.assertEqual(a["est"], 0)
        self.assertIsNone(a["div_next"])
        b = rows["00985A"]
        self.assertEqual(b["div_freq"], "半年配")
        self.assertEqual(b["div_freq_source"], fp.MANUAL_SOURCE)


if __name__ == "__main__":
    unittest.main()
