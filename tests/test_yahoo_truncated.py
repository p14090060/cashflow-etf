"""Yahoo 一年請求被截斷（筆數 ≥5 但只有最近幾天）→ 改走替代查證，不用截斷資料算指標（PO 2026-12-09 核准；全離線）。

事故：00972 野村日本動能高息（ISIN 上市 2025-01-09）12-08、12-09 15:00 兩輪 Yahoo period=1y 只回約 8 筆，
沒觸發「不足 5 筆」的替代查證 → 被當成新上市：ret1y 以面額算成 123.6%、ma60＝ma20、52 週高低 22.18／22.46、
訊號都只用 8 天。回放 2026-10-15～12-09 共 91 版 _base：「上市滿 395 天卻 new_listing」只有這 2 次，全是 00972。

執行：python tests/test_yahoo_truncated.py
"""
import ast, datetime as dt, re, unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
TODAY = dt.date(2026, 12, 9)
LISTING = {"00972": "2025-01-09", "00420A": "2026-11-19", "0050": "2003-06-30"}


def load():
    ns = {"datetime": dt, "_listing_date": LISTING.get}
    body = [n for n in TREE.body if (isinstance(n, ast.FunctionDef) and n.name == "yahoo_truncated")
            or (isinstance(n, ast.Assign) and any(getattr(t, "id", None) == "YAHOO_TRUNC_DAYS" for t in n.targets))]
    assert len(body) == 2
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns


def hist(first, last=TODAY):
    idx = pd.bdate_range(first, last)
    return pd.DataFrame({"Close": [22.0] * len(idx)}, index=idx)


class Truncated(unittest.TestCase):
    def setUp(self):
        self.f = load()["yahoo_truncated"]

    def test_incident_00972(self):
        why = self.f("00972", hist(dt.date(2026, 11, 28)), TODAY)       # 約 8 筆
        self.assertIsNotNone(why)
        self.assertIn("2025-12-09", why)                                 # 應有起點＝一年前
        self.assertIn("2025-01-09", why)

    def test_full_year_ok(self):
        self.assertIsNone(self.f("00972", hist(dt.date(2025, 12, 10)), TODAY))
        self.assertIsNone(self.f("0050", hist(dt.date(2025, 12, 9)), TODAY))

    def test_boundary_30_days(self):
        expect = TODAY - dt.timedelta(days=365)
        h30 = hist(expect + dt.timedelta(days=30))
        h31 = hist(expect + dt.timedelta(days=31))
        # bdate_range 會把起點推到平日，直接造 index 確保第一筆就是那天
        h30.index = [pd.Timestamp(expect + dt.timedelta(days=30))] + list(h30.index[1:])
        h31.index = [pd.Timestamp(expect + dt.timedelta(days=31))] + list(h31.index[1:])
        self.assertIsNone(self.f("00972", h30, TODAY))                   # 春節等長假留 30 天緩衝
        self.assertIsNotNone(self.f("00972", h31, TODAY))

    def test_new_listing_from_listing_day_ok(self):
        self.assertIsNone(self.f("00420A", hist(dt.date(2026, 11, 19)), TODAY))
        self.assertIsNone(self.f("00420A", hist(dt.date(2026, 12, 1)), TODAY))   # 晚 12 天仍在緩衝內

    def test_no_listing_or_empty_unchanged(self):
        self.assertIsNone(self.f("99999", hist(dt.date(2026, 11, 28)), TODAY))
        self.assertIsNone(self.f("00972", pd.DataFrame(), TODAY))
        self.assertIsNone(self.f("00972", None, TODAY))


class Wiring(unittest.TestCase):
    def test_main_loop(self):
        m = re.search(r"trunc = yahoo_truncated\(code, hist, _hist_today\(\)\) if hist_source == \"yfinance\" else None\n"
                      r"(?:.*\n){2}"
                      r"        if trunc or hist\.empty or len\(hist\) < 5", SRC)
        self.assertIsNotNone(m)
        # 替代查證拿不到 → 走既有「歷史不足」保留路徑，不得落回截斷資料
        self.assertIn('            elif trunc:\n                raise ValueError("insufficient data")\n', SRC)

    def test_threshold(self):
        self.assertEqual(load()["YAHOO_TRUNC_DAYS"], 30)


if __name__ == "__main__":
    unittest.main(verbosity=2)
