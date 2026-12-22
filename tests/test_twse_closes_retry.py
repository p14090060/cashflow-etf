"""fetch_twse_closes：連線例外同一天最多再試一次，才往前一天找；休市不重試。

2026-12-22 09:00 fetch（run 50940482295）：
[TWSE] 20261221 失敗: <urlopen error [Errno -3] Temporary failure in name resolution>
[TWSE] 收盤價來源 20261218（1390 檔）
"""
import datetime
import io
import json
import os
import sys
import unittest
import urllib.error

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_active_etf as F  # noqa: E402

DAY = datetime.date(2026, 12, 21)          # 週一
DNS = urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
CLOSED = json.dumps({"stat": "很抱歉，沒有符合條件的資料!"}).encode()


def body(price):
    row = ["2330", "台積電", "", "", "", "", "", "", price]
    return json.dumps({"stat": "OK", "tables": [{}] * 8 + [{"data": [row]}]}).encode()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TwseRetry(unittest.TestCase):
    def setUp(self):
        self.saved = (F.urllib.request.urlopen, F.time.sleep)
        F.time.sleep = lambda s: None
        self.dates = []

    def tearDown(self):
        F.urllib.request.urlopen, F.time.sleep = self.saved

    def _plan(self, plan):
        def fake(req, timeout=None, context=None):
            self.dates.append(req.full_url.split("date=")[1][:8])
            step = plan[len(self.dates) - 1]
            if isinstance(step, Exception):
                raise step
            return _Resp(step)
        F.urllib.request.urlopen = fake

    def test_success_single_request(self):
        self._plan([body("1,000.00")])
        self.assertEqual(F.fetch_twse_closes(end=DAY), ("20261221", {"2330": 1000.0}))
        self.assertEqual(self.dates, ["20261221"])

    def test_transient_failure_keeps_same_day(self):
        self._plan([DNS, body("1000"), body("900")])
        self.assertEqual(F.fetch_twse_closes(end=DAY), ("20261221", {"2330": 1000.0}))
        self.assertEqual(self.dates, ["20261221", "20261221"])

    def test_two_failures_then_previous_day(self):
        self._plan([DNS, TimeoutError("t"), body("900")])
        self.assertEqual(F.fetch_twse_closes(end=DAY), ("20261218", {"2330": 900.0}))
        self.assertEqual(self.dates, ["20261221", "20261221", "20261218"])

    def test_market_closed_not_retried(self):
        self._plan([CLOSED, body("900")])
        self.assertEqual(F.fetch_twse_closes(end=DAY), ("20261218", {"2330": 900.0}))
        self.assertEqual(self.dates, ["20261221", "20261218"])


if __name__ == "__main__":
    unittest.main()
