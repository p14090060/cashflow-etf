# -*- coding: utf-8 -*-
"""第 3 批：TWSE MIS all_etf.txt 淨值／單位數／自算溢價／自算規模（離線單元測試）。

樣本列的數值是 2026-12-12 實抓 all_etf.txt 的真實內容（0050／009814／0057），
只保留本模組用到的欄位；不合法的列用來驗「跳過要計數，不靜默少列」。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mis_all_etf as m  # noqa: E402


def payload(rows, extra_group=None):
    groups = [{"msgArray": rows, "refURL": "https://example.invalid/", "rtcode": "0000"}]
    if extra_group:
        groups.append({"msgArray": extra_group})
    return json.dumps({"a1": groups}, ensure_ascii=False).encode("utf-8")


ROWS = [
    {"a": "0050", "b": "元大台灣50", "c": 26820500000, "d": 109000000, "e": 86.15, "f": 86.06,
     "g": 0.1, "h": "90.9100", "i": "20261211", "j": "13:30:45", "k": "1"},
    # 單位數帶千分位字串（009814 真實格式）
    {"a": "009814", "b": "富邦標普500", "c": "152,076,000", "d": "0", "e": "10.79", "f": "10.80",
     "g": "-0.09", "h": "10.79", "i": "20261211", "j": "17:05:00", "k": "3"},
    {"a": "0057", "b": "富邦摩台", "c": "1,527,000", "d": "0", "e": "258.65", "f": "255.86",
     "g": "1.09", "h": "270.43", "i": "20261211", "j": "17:05:00", "k": "1"},
]
BAD = [
    {"a": "bad!", "b": "壞代號", "c": 1, "e": 10.0, "f": 10.0, "h": 10.0, "i": "20261211"},   # bad_code
    {"a": "1234", "b": "壞日期", "c": 1, "e": 10.0, "f": 10.0, "h": 10.0, "i": "2026-12-11"},  # bad_date
    {"a": "009801", "b": "壞單位", "c": "x", "e": 10.0, "f": 10.0, "h": 10.0, "i": "20261211"},  # bad_units
    {"a": "009802", "b": "壞淨值", "c": 1000, "e": 10.0, "f": 0, "h": 10.0, "i": "20261211"},  # bad_nav
    {"a": "009803", "b": "壞前日淨值", "c": 1000, "e": 10.0, "f": 10.0, "h": 0, "i": "20261211"},  # bad_prev_nav
]


class ParseTest(unittest.TestCase):
    def test_rows_and_self_calculated_fields(self):
        rows = m.parse_all_etf(payload(ROWS))
        self.assertEqual(set(rows), {"0050", "009814", "0057"})
        r = rows["0050"]
        self.assertEqual(r["units"], 26820500000)
        self.assertEqual(r["nav"], 86.06)
        self.assertEqual(r["prev_nav"], 90.91)
        # 溢價＝(MIS 現價 − 盤中預估淨值) / 盤中預估淨值，自己算
        self.assertAlmostEqual(r["premium"], round((86.15 - 86.06) / 86.06 * 100, 2))
        # 規模＝發行單位數 × 前日淨值
        self.assertEqual(r["scale"], int(round(26820500000 * 90.91)))

    def test_units_with_thousands_separator(self):
        rows = m.parse_all_etf(payload(ROWS))
        self.assertEqual(rows["009814"]["units"], 152076000)
        self.assertEqual(rows["0057"]["units"], 1527000)
        self.assertEqual(rows["009814"]["scale"], int(round(152076000 * 10.79)))

    def test_bad_rows_are_counted_not_silently_dropped(self):
        stats = {}
        rows = m.parse_all_etf(payload(BAD), stats)
        self.assertEqual(rows, {})
        self.assertEqual(stats["rows"], 5)
        self.assertEqual(stats["skipped"], 5)
        self.assertEqual(stats["reasons"],
                         {"bad_code": 1, "bad_date": 1, "bad_units": 1, "bad_nav": 1, "bad_prev_nav": 1})

    def test_duplicate_code_is_counted(self):
        stats = {}
        rows = m.parse_all_etf(payload(ROWS + [ROWS[0]]), stats)
        self.assertEqual(len(rows), 3)
        self.assertEqual(stats["reasons"].get("duplicate_code"), 1)

    def test_bad_payload_rejected(self):
        with self.assertRaises(ValueError):
            m.parse_all_etf(b'{"msgArray": []}')
        with self.assertRaises(ValueError):
            m.parse_all_etf(b"not json")


class FetchTest(unittest.TestCase):
    def test_fetch_uses_injected_get(self):
        rows, stats, err = m.fetch_all_etf(get=lambda url: payload(ROWS))
        self.assertIsNone(err)
        self.assertEqual(len(rows), 3)
        self.assertGreaterEqual(stats["rows"], 3)

    def test_fetch_failure_is_reported_not_raised(self):
        def boom(url):
            raise OSError("offline")
        rows, stats, err = m.fetch_all_etf(get=boom)
        self.assertEqual(rows, {})
        self.assertIn("OSError", err)


class AumConflictTest(unittest.TestCase):
    def test_over_10_percent_is_reported(self):
        self.assertIsNone(m.aum_conflict("0050", 1100, 1000))   # 剛好 10% 不算超過
        c = m.aum_conflict("0050", 1101, 1000)
        self.assertIsNotNone(c)
        self.assertEqual(c["diff_pct"], 10.1)
        self.assertEqual(c["kept"], "mis_all_etf")

    def test_within_10_percent_is_quiet(self):
        self.assertIsNone(m.aum_conflict("0050", 1099, 1000))
        self.assertIsNone(m.aum_conflict("0050", 0, 1000))
        self.assertIsNone(m.aum_conflict("0050", None, 1000))


if __name__ == "__main__":
    unittest.main()
