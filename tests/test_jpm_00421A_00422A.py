"""摩根 00421A／00422A parse_jpm_strict（全離線，用 2026-12-11 PO 本機抓的實際回應當 fixture）。

執行：python tests/test_jpm_00421A_00422A.py
"""
import copy, datetime, json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_active_etf as F     # noqa: E402

FIX = ROOT / "tests" / "fixtures"
RAW = {t: json.loads((FIX / f"jpm_{t}_20261211.json").read_bytes().decode("utf-8-sig"))
       for t in ("00421A", "00422A")}
TODAY = "2026-12-11"


def enc(d):
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def rows(d):
    return d["fundData"]["holdings"]["pcfEquityHoldings"]["data"]


class Jpm(unittest.TestCase):
    def parse(self, t, d=None, today=TODAY):
        return F.parse_jpm_strict(t, enc(RAW[t] if d is None else d), today=today)

    def bad(self, t, mutate, today=TODAY):
        d = copy.deepcopy(RAW[t])
        mutate(d)
        with self.assertRaises(ValueError):
            self.parse(t, d, today)

    # ── 正向 ──
    def test_00421A_japan(self):
        r = self.parse("00421A")
        self.assertEqual((r["issuer"], r["data_date"]), ("摩根", "2026-12-10"))
        self.assertEqual(len(r["holdings"]), 121)
        self.assertEqual(r["holdings"]["8306 JP"], {"name": "MITSUBISHI UFJ FINANCIAL GRO", "shares": 25900})
        self.assertIn("285A JP", r["holdings"])
        # 裸四碼一筆都不能留下（會撞台股代碼）
        self.assertFalse([k for k in r["holdings"] if not k.endswith(" JP")])

    def test_00422A_europe_same_ticker_kept_apart(self):
        r = self.parse("00422A")
        self.assertEqual(r["data_date"], "2026-12-10")
        self.assertEqual(len(r["holdings"]), 222)          # 222 列全收，SAN／UNI 沒互相覆蓋
        self.assertEqual(r["holdings"]["SAN ES0113900J37"]["name"], "BANCO SANTANDER SA")
        self.assertEqual(r["holdings"]["SAN FR0000120578"]["name"], "SANOFI")
        self.assertIn("UNI IT0004810054", r["holdings"])
        self.assertIn("UNI ES0180907000", r["holdings"])
        self.assertEqual(r["holdings"]["ASML NL0010273215"]["shares"], 219)
        # 前端 _npList：結尾兩碼才當市場別；ISIN 12 碼不會被誤判成市場
        self.assertFalse([k for k in r["holdings"] if len(k.split(" ")[-1]) == 2])

    def test_no_tw_price_collision(self):
        # 所有 key 都不是台股代碼格式 → build_flow 一律進 no_price，不會拿台股收盤價算錢
        for t in RAW:
            for k in self.parse(t)["holdings"]:
                self.assertIsNone(F.re.fullmatch(r"\d{4,6}[A-Z]?", k), k)

    def test_registered(self):
        self.assertIn(F.fetch_jpm, F.ADAPTERS)
        for t in ("00421A", "00422A"):
            self.assertIn(t, F.STRICT_DATE_GUARD)
            self.assertNotIn(t, F.JPM_FUNDS)               # 既有兩檔維持原解析
        self.assertEqual(F.fetch_jpm(datetime.date(2026, 12, 9), specific=True), {})

    def test_existing_funds_untouched(self):
        self.assertEqual(F.JPM_FUNDS, {"00401A": ("TW00000401A1", "主動摩根台灣鑫收"),
                                       "00989A": ("TW00000989A5", "主動摩根美國科技")})

    def test_first_run_is_baseline_only(self):
        # no_basis 路徑不查收盤價
        cur = {"etfs": {"00421A": self.parse("00421A")}}
        f = F.build_flow({"etfs": {}}, cur)["00421A"]
        self.assertEqual((f["advanced"], f["reason"], f["changed"]), (False, "no_basis", 0))

    def test_next_day_change_goes_to_no_price(self):
        a = self.parse("00421A")
        d = copy.deepcopy(RAW["00421A"])
        for r in rows(d):
            r["navDate"] = "2026-12-11"
        d["fundData"]["holdings"]["pcfEquityHoldings"]["effectiveDate"] = "2026-12-11"
        rows(d)[0]["shares"] += 100
        b = self.parse("00421A", d, today="2026-12-11")
        # 假設台股剛好也有 8306：裸碼就會被拿台股價算錢；加了 JP 之後不會
        orig = F.closes_on
        F.closes_on = lambda day: ("20261211", {"8306": 50.0, "7203": 10.0})
        try:
            f = F.build_flow({"etfs": {"00421A": a}}, {"etfs": {"00421A": b}})["00421A"]
        finally:
            F.closes_on = orig
        self.assertTrue(f["advanced"])
        np = {x["code"] if isinstance(x, dict) else x: x for x in f.get("no_price") or []}
        self.assertIn("8306 JP", np)
        self.assertEqual(f["flow"], [])                     # 沒有任何一筆被當成台股算金額

    # ── 反向：任一不符就整筆拒用 ──
    def test_wrong_fund(self):
        self.bad("00421A", lambda d: d["fundData"]["shareClass"].update(cusip="TW00000422A7"))

    def test_swapped_response(self):
        with self.assertRaises(ValueError):
            F.parse_jpm_strict("00421A", enc(RAW["00422A"]), today=TODAY)

    def test_no_fund_data(self):
        self.bad("00421A", lambda d: d.update(fundData=None, error={"errorMessage": "Country/Role combination is not supported by FMA"}))

    def test_future_date(self):
        self.bad("00421A", lambda d: None, today="2026-12-09")

    def test_bad_date(self):
        self.bad("00421A", lambda d: d["fundData"]["holdings"]["pcfEquityHoldings"].update(effectiveDate=None))

    def test_row_date_mismatch(self):
        self.bad("00422A", lambda d: rows(d)[5].update(navDate="2026-12-09"))

    def test_empty(self):
        self.bad("00422A", lambda d: d["fundData"]["holdings"]["pcfEquityHoldings"].update(data=[]))

    def test_bad_shares(self):
        for v in (0, -5, 1.5, "100", None, True):
            self.bad("00421A", lambda d, v=v: rows(d)[0].update(shares=v))

    def test_missing_isin_for_europe(self):
        self.bad("00422A", lambda d: rows(d)[0].update(securityIsin=None))

    def test_missing_ccy(self):
        self.bad("00421A", lambda d: rows(d)[0].update(tradingCcy=None))

    def test_duplicate_after_keying(self):
        self.bad("00421A", lambda d: rows(d).append(copy.deepcopy(rows(d)[0])))


if __name__ == "__main__":
    unittest.main(verbosity=1)
