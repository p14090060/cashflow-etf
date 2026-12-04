"""no_price 裡的裸數字代碼（上櫃收盤暫缺）在之後的執行用同一資料日收盤價補算。

2026-12-03 TPEx 逾時，00406A 的 7 檔上櫃股進了 no_price、被前端標成海外持股。
測試用的收盤價是假值，只驗證搬移與重算邏輯。
"""
import copy
import datetime
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import fetch_active_etf as fa  # noqa: E402

ROW = {
    "price_date": "20261203",
    "no_price": [
        {"code": "1815", "name": "富喬工業", "delta_shares": 2000},
        {"code": "6274", "name": "台燿科技", "delta_shares": -1000},
        {"code": "TWLO US", "name": "Twilio", "delta_shares": 50},
        {"code": "9999", "name": "查不到", "delta_shares": 10},
    ],
    "flow": [{"code": "2330", "name": "台積電", "delta_shares": 1000, "amount": 1000000.0}],
    "buy": 1000000.0, "sell": 0, "changed": 1,
}


TODAY = datetime.date(2026, 12, 5)


def fake(ds, closes):
    return lambda day: (ds, closes)


class RepriceTest(unittest.TestCase):
    def test_moves_bare_codes_with_same_day_price(self):
        r = copy.deepcopy(ROW)
        got = fa.reprice_no_price(r, today=TODAY, closes_for=fake("20261203", {"1815": 100.0, "6274": 50.0, "TWLO": 1.0}))
        self.assertEqual(got, ["1815", "6274"])
        self.assertEqual([x["code"] for x in r["no_price"]], ["TWLO US", "9999"])
        self.assertEqual([x["code"] for x in r["flow"]], ["2330", "1815", "6274"])
        self.assertEqual(r["changed"], 3)
        self.assertEqual(r["buy"], 1200000.0)
        self.assertEqual(r["sell"], -50000.0)

    def test_other_day_price_not_used(self):
        r = copy.deepcopy(ROW)
        self.assertEqual(fa.reprice_no_price(r, today=TODAY, closes_for=fake("20261202", {"1815": 100.0})), [])
        self.assertEqual(r, ROW)

    def test_still_missing_is_noop(self):
        r = copy.deepcopy(ROW)
        self.assertEqual(fa.reprice_no_price(r, today=TODAY, closes_for=fake("20261203", {"2330": 1.0})), [])
        self.assertEqual(r, ROW)

    def test_no_price_date_or_foreign_only(self):
        r = copy.deepcopy(ROW); r.pop("price_date")
        self.assertEqual(fa.reprice_no_price(r, today=TODAY, closes_for=fake("20261203", {"1815": 1.0})), [])
        r = {"price_date": "20261203", "no_price": [{"code": "NVDA", "delta_shares": 5}], "flow": []}
        called = []
        self.assertEqual(fa.reprice_no_price(r, today=TODAY, closes_for=lambda d: called.append(d) or ("20261203", {})), [])
        self.assertEqual(called, [])  # 全海外不發請求

    def test_stale_record_not_retried(self):
        r = copy.deepcopy(ROW)
        called = []
        got = fa.reprice_no_price(r, today=datetime.date(2026, 12, 18),
                                  closes_for=lambda d: called.append(d) or ("20261203", {"1815": 1.0}))
        self.assertEqual((got, called, r), ([], [], ROW))

    def test_published_00406A_record(self):
        d = json.load(open(os.path.join(ROOT, "data", "active_flow.json"), encoding="utf-8"))
        r = copy.deepcopy(d["etfs"]["00406A"])
        codes = [x["code"] for x in r.get("no_price") or []]
        closes = {c: 10.0 for c in codes}
        got = fa.reprice_no_price(r, today=TODAY, closes_for=fake(r["price_date"], closes))
        self.assertEqual(sorted(got), sorted(codes))
        self.assertEqual(r["no_price"], [])
        self.assertEqual(r["changed"], len(r["flow"]))


if __name__ == "__main__":
    unittest.main()
