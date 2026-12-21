"""聯博 adapter：00423A／00425A 已登錄（ISIN 依 TWSE ISIN 一覽表），且沿用同一套解析。"""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_active_etf as F  # noqa: E402


def _isin_ok(isin):
    """ISIN 檢查碼（Luhn on letters→digits）。"""
    digits = "".join(str(int(c, 36)) for c in isin[:-1])
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 0:
            n *= 2
            n = n - 9 if n > 9 else n
        total += n
    return (10 - total % 10) % 10 == int(isin[-1])


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class AbFunds(unittest.TestCase):
    def test_registered_with_valid_isin(self):
        self.assertEqual(F.AB_FUNDS["00423A"], ("TW00000423A5", "主動聯博全球高息"))
        self.assertEqual(F.AB_FUNDS["00425A"], ("TW00000425A0", "主動聯博未來龍頭"))
        for t, (isin, _) in F.AB_FUNDS.items():
            self.assertTrue(isin.startswith("TW000" + t), t)
            self.assertTrue(_isin_ok(isin), isin)

    def test_parse_and_skip_without_equity(self):
        bodies = {
            "TW00000404A5": {"domesticHoldings": [{"holdingCategory": "holdings-section-equity",
                             "asOfDate": "12/18/2026",
                             "holdings": [{"holdingCode": "2330", "holding": "台積電", "holdingShares": "1000"}]}]},
            "TW00000423A5": {"domesticHoldings": [{"holdingCategory": "holdings-section-equity",
                             "asOfDate": "12/18/2026",
                             "holdings": [{"holdingCode": "NVDA US", "holding": "NVIDIA", "holdingShares": 50}]}]},
            "TW00000425A0": {"domesticHoldings": []},
        }
        saved = (F.urllib.request.urlopen, F.time.sleep)
        F.time.sleep = lambda s: None
        F.urllib.request.urlopen = lambda req, timeout=None, context=None: _Resp(
            json.dumps(bodies[req.full_url.split("/")[-2]]).encode())
        try:
            out = F.fetch_ab(None)
        finally:
            F.urllib.request.urlopen, F.time.sleep = saved
        self.assertEqual(set(out), {"00404A", "00423A"})
        self.assertEqual(out["00423A"]["data_date"], "2026-12-18")
        self.assertEqual(out["00423A"]["holdings"]["NVDA US"]["shares"], 50)


if __name__ == "__main__":
    unittest.main()
