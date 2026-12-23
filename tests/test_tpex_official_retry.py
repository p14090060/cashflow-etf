"""fetch_etf.fetch_tpex_official_rows：連線例外時同一天再試一次，才往前一天找。

2026-12-22 21:39（run 51071473717）：20261222 單次逾時就退回 20261221，
21 檔上櫃 ETF 由「收盤已確認」變回未確認。
"""
import ast
import datetime
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OK = {"3264": {"status": "traded", "price": 148.0}}


class _FixedNow(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 22, 21, 39, tzinfo=tz)      # 週二


class _Dt:
    datetime, timedelta, timezone = _FixedNow, datetime.timedelta, datetime.timezone


class _Time:
    def __init__(self):
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)


class TpexOfficialRetry(unittest.TestCase):
    def _run(self, plan):
        tree = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if getattr(n, "name", "") == "fetch_tpex_official_rows")
        self.urls, self.time = [], _Time()

        def get(url):
            self.urls.append(url.split("date=")[1][:10])
            step = plan[len(self.urls) - 1]
            if isinstance(step, Exception):
                raise step
            return step
        ns = {"datetime": _Dt, "time": self.time, "_official_get": get,
              "tpex_rows_from_response": lambda resp, ds: resp}
        exec(compile(ast.Module([fn], []), "fetch_etf.py", "exec"), ns)
        return ns["fetch_tpex_official_rows"]()

    def test_timeout_then_same_day_success(self):
        self.assertEqual(self._run([TimeoutError("t"), OK]), ("20261222", OK))
        self.assertEqual(self.urls, ["2026/12/22", "2026/12/22"])

    def test_success_single_request(self):
        self.assertEqual(self._run([OK]), ("20261222", OK))
        self.assertEqual((len(self.urls), self.time.slept), (1, []))

    def test_no_data_goes_back_without_retry(self):
        self.assertEqual(self._run([None, OK]), ("20261221", OK))
        self.assertEqual((self.urls, self.time.slept), (["2026/12/22", "2026/12/21"], []))

    def test_two_failures_then_previous_day(self):
        self.assertEqual(self._run([TimeoutError("a"), ConnectionResetError("b"), OK]), ("20261221", OK))
        self.assertEqual(self.urls, ["2026/12/22", "2026/12/22", "2026/12/21"])

    def test_all_fail_is_bounded(self):
        self.assertEqual(self._run([TimeoutError("x")] * 20), (None, {}))
        self.assertEqual(len(self.urls), 8)               # 4 個工作日 × 2 次

    def test_time_is_imported(self):
        tree = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8"))
        names = {a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names}
        self.assertIn("time", names)


if __name__ == "__main__":
    unittest.main()
