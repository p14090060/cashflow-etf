"""櫃買收盤連線失敗時，改用同輪 fetch_etf.py 已取得的同日官方收盤。

2026-12-22 19:03（run 51041054506）：fetch_etf 取得 20261222 上櫃收盤 1024 檔，
fetch_active_etf 對同一網址 reset＋逾時 → 欣銓 3264、群聯 8299 等進 no_price。
"""
import ast
import datetime
import io
import json
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_active_etf as F  # noqa: E402
import tpex_run_cache as T  # noqa: E402

# 2026-12-22 櫃買收盤真實回應，只裁列數（6 檔有成交＋1 檔當日無成交）
RESP = json.loads((ROOT / "tests/fixtures/tpex_otc_20261222_trimmed.json").read_text(encoding="utf-8"))
WANT = {"3264": 148.0, "8299": 1600.0, "5274": 11800.0, "3105": 575.0, "3491": 1620.0, "6510": 1905.0}


def _real_rows():
    """用 fetch_etf.py 自己的解析函式（只取需要的定義，不執行整支抓取）。"""
    tree = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8"))
    ns = {"re": re, "json": json, "math": math, "datetime": datetime}
    start = next(i for i, n in enumerate(tree.body) if getattr(n, "name", "") == "tpex_rows_from_response")
    keep = [n for n in tree.body[:start + 1]
            if isinstance(n, ast.FunctionDef) or
            (isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "").startswith(("_TPEX", "TPEX", "_DEC_RE", "_SHARE_RE", "_PRICE_MAX")))]
    exec(compile(ast.Module(keep, []), "fetch_etf.py", "exec"), ns)
    return ns["tpex_rows_from_response"](RESP, "20261222")


ROWS = _real_rows()
FAILS = [ConnectionResetError(104, "reset"), TimeoutError("The read operation timed out")]


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TpexRunCache(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = (T.PATH, F.urllib.request.urlopen, F.time.sleep)
        T.PATH = Path(self.tmp.name) / "logs" / "c.json"
        F.time.sleep = lambda s: None
        self.calls = 0

    def tearDown(self):
        T.PATH, F.urllib.request.urlopen, F.time.sleep = self.saved
        self.tmp.cleanup()

    def _net(self, plan):
        def fake(req, timeout=None, context=None):
            step = plan[self.calls]
            self.calls += 1
            if isinstance(step, Exception):
                raise step
            return _Resp(step)
        F.urllib.request.urlopen = fake

    def test_same_day_used_after_two_failures(self):
        self.assertEqual(len(ROWS), 7)
        self.assertEqual(T.save("20261222", ROWS), 6)      # 無成交那檔不存
        self._net(FAILS)
        self.assertEqual(F.fetch_tpex_closes("20261222"), WANT)
        self.assertEqual(self.calls, 2)

    def test_other_day_never_used(self):
        T.save("20261221", ROWS)
        self._net(FAILS)
        self.assertEqual(F.fetch_tpex_closes("20261222"), {})

    def test_network_success_wins(self):
        T.save("20261222", ROWS)
        self._net([json.dumps({"tables": [{"data": [["3264", "欣銓", "150.00"]]}]}).encode()])
        self.assertEqual(F.fetch_tpex_closes("20261222"), {"3264": 150.0})
        self.assertEqual(self.calls, 1)

    def test_missing_or_broken_file(self):
        self.assertEqual(T.load("20261222"), {})
        T.PATH.parent.mkdir()
        for bad in ("{", "[]", '{"date":"20261222"}', '{"date":"20261222","closes":{"3264":"x"}}'):
            T.PATH.write_text(bad, encoding="utf-8")
            self.assertEqual(T.load("20261222"), {}, bad)
        T.PATH.write_text('{"date":"20261222","closes":{"1":0,"2":-1,"3":NaN,"4":5}}', encoding="utf-8")
        self.assertEqual(T.load("20261222"), {"4": 5.0})

    def test_failed_fetch_saves_nothing(self):
        self.assertEqual(T.save(None, {}), 0)
        self.assertFalse(os.path.exists(T.PATH))

    def test_fetch_etf_saves_right_after_fetch(self):
        body = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8")).body
        src = [ast.unparse(n) for n in body]
        i = next(k for k, t in enumerate(src) if t.endswith("= fetch_tpex_official_rows()"))
        self.assertEqual(src[i + 1], "_tpex_run.save(_TPEX_DATE, _TPEX_OFFICIAL_ROWS)")


if __name__ == "__main__":
    unittest.main()
