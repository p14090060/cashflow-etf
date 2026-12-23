"""mis_fetcher.fetch_mis_market：連線例外時重試一次；有回應就不重試，日期檢查不變。

2026-12-23 run 51217321096／51218957048：ETF 批次逾時後重試成功，大盤只試一次就停在 09:18。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import mis_fetcher as mf  # noqa: E402

TODAY = "20261223"


def resp(z="38500.00", d=TODAY):
    return {"msgArray": [{"c": "t00", "z": z, "y": "38667.49", "d": d, "t": "09:34:00"}]}


class MisIndexRetry(unittest.TestCase):
    def _run(self, *steps):
        with mock.patch.object(mf, "_fetch_url", side_effect=steps) as self.get, \
             mock.patch.object(mf.time, "sleep") as self.sleep, \
             mock.patch.dict(mf.os.environ, {"MIS_PAUSE": "3"}):
            return mf.fetch_mis_market(TODAY)

    def test_timeout_then_success(self):
        out = self._run(TimeoutError("t"), resp())
        self.assertEqual((out["price"], out["mis_time"]), (38500.0, "09:34"))
        self.assertEqual(self.get.call_count, 2)
        self.sleep.assert_called_once_with(3.0)

    def test_success_is_single_request(self):
        self.assertEqual(self._run(resp())["price"], 38500.0)
        self.assertEqual(self.get.call_count, 1)
        self.sleep.assert_not_called()

    def test_two_failures_return_none(self):
        self.assertIsNone(self._run(TimeoutError("a"), ConnectionResetError("b")))
        self.assertEqual(self.get.call_count, 2)

    def test_stale_date_not_retried_nor_used(self):
        self.assertIsNone(self._run(resp(d="20261222")))
        self.assertEqual(self.get.call_count, 1)

    def test_retry_still_checks_date(self):
        self.assertIsNone(self._run(TimeoutError("t"), resp(d="20261222")))

    def test_no_price_not_retried(self):
        self.assertIsNone(self._run(resp(z="-")))
        self.assertEqual(self.get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
