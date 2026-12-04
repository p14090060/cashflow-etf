"""fetch_tpex_closes：連線例外最多再試一次；成功時只送一次請求。"""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_active_etf as F  # noqa: E402

BODY = json.dumps({"tables": [{"data": [["3105", "穩懋", "123.5"], ["6274", "台燿", "1,050.00"], ["X", "壞列", "--"]]}]}).encode()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TpexRetry(unittest.TestCase):
    def setUp(self):
        self.saved = (F.urllib.request.urlopen, F.time.sleep)
        F.time.sleep = lambda s: None
        self.calls = []

    def tearDown(self):
        F.urllib.request.urlopen, F.time.sleep = self.saved

    def _plan(self, plan):
        def fake(req, timeout=None, context=None):
            self.calls.append(req.full_url)
            step = plan[len(self.calls) - 1]
            if isinstance(step, Exception):
                raise step
            return _Resp(step)
        F.urllib.request.urlopen = fake

    def test_success_single_request(self):
        self._plan([BODY])
        self.assertEqual(F.fetch_tpex_closes("20261203"), {"3105": 123.5, "6274": 1050.0})
        self.assertEqual(len(self.calls), 1)
        self.assertIn("date=2026/12/03", self.calls[0])

    def test_timeout_then_success(self):
        self._plan([TimeoutError("The read operation timed out"), BODY])
        self.assertEqual(F.fetch_tpex_closes("20261203"), {"3105": 123.5, "6274": 1050.0})
        self.assertEqual(len(self.calls), 2)

    def test_two_failures_gives_empty_and_stops(self):
        self._plan([TimeoutError("t1"), ConnectionResetError(104, "reset"), BODY])
        self.assertEqual(F.fetch_tpex_closes("20261203"), {})
        self.assertEqual(len(self.calls), 2)   # 最多 2 次，不會無限重試

    def test_bad_date_no_request(self):
        self._plan([BODY])
        self.assertEqual(F.fetch_tpex_closes("2026-12-03"), {})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
