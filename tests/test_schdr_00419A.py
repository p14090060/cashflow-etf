"""00419A 施羅德 parse_schdr（全離線，用 2026-12-02T17:37:35Z 實際回應當 fixture）。

執行：python tests/test_schdr_00419A.py
"""
import copy, json, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_active_etf as F     # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "schdr_00419A_20261202T173735Z.json"
RAW = json.loads(FIX.read_text(encoding="utf-8"))
RAW2 = json.loads((ROOT / "tests" / "fixtures" / "schdr_00419A_20261208_cash_margin.json").read_text(encoding="utf-8"))
TODAY = "2026-12-03"


def enc(d):
    return json.dumps(d, ensure_ascii=False).encode("utf-8")


def sec(d):
    return d["fxPcfSubscriptionRedemptionSection"]


def money(n):
    return f'<span class="number "><span class="monetary">{n:,}</span></span>'


class Schdr(unittest.TestCase):
    def parse(self, d, today=TODAY):
        return F.parse_schdr("00419A", enc(d), today=today)

    def bad(self, mutate, today=TODAY):
        d = copy.deepcopy(RAW)
        mutate(d)
        with self.assertRaises(ValueError):
            self.parse(d, today)

    # ── 正向 ──
    def test_real_response(self):
        r = self.parse(RAW)
        self.assertEqual(r["data_date"], "2026-12-02")
        self.assertEqual(r["announce_date"], "2026-12-03")
        self.assertEqual(r["issuer"], "施羅德")
        self.assertEqual(len(r["holdings"]), 34)
        self.assertEqual(sum(v["shares"] for v in r["holdings"].values()), 175000)
        self.assertEqual(r["holdings"]["6223"], {"name": "旺矽", "shares": 2000})
        self.assertTrue(all("." not in c for c in r["holdings"]))   # .TW／.TWO 後綴已去掉

    def test_specific_returns_empty(self):
        import datetime
        self.assertEqual(F.fetch_schdr(datetime.date(2026, 12, 1), specific=True), {})

    def test_registered(self):
        self.assertIn(F.fetch_schdr, F.ADAPTERS)
        self.assertIn("00419A", F.STRICT_DATE_GUARD)

    # ── 反向：任一不符就整筆拒用 ──
    def test_amount_sum_mismatch(self):
        def m(d):
            r = sec(d)["holdings"]["groups"][0]["rows"][0]
            r[3] = money(9_210_000)
        self.bad(m)

    def test_cash_mismatch(self):
        self.bad(lambda d: sec(d)["holdings"]["groups"][1]["rows"][0].__setitem__(2, money(35_393_699)))

    def test_asof_inconsistent(self):
        self.bad(lambda d: sec(d)["subscriptionRedemption"]["items"][1].__setitem__("asOfDate", "01.12.2026"))

    def test_announce_not_after_data_date(self):
        def m(d):
            sec(d)["subscriptionRedemption"]["heading"] = "申購買回清單公告日: 02.12.2026"
        self.bad(m)

    def test_data_date_in_future(self):
        self.bad(lambda d: None, today="2026-12-01")

    def test_month_day_swapped(self):
        # 12.02.2026 若被當成 MM.DD 會變 12-02；DD.MM 下是 2 月 12 日 → 與公告日不合理，必須拒用
        def m(d):
            for it in sec(d)["subscriptionRedemption"]["items"][:3]:
                it["asOfDate"] = "12.02.2026"
        self.bad(m)

    def test_bad_date_format(self):
        def m(d):
            for it in sec(d)["subscriptionRedemption"]["items"][:3]:
                it["asOfDate"] = "2026-12-02"
        self.bad(m)

    def test_duplicate_code(self):
        def m(d):
            rows = sec(d)["holdings"]["groups"][0]["rows"]
            rows[1] = list(rows[1]); rows[1][0] = rows[0][0]
        self.bad(m)

    def test_columns_changed(self):
        self.bad(lambda d: sec(d)["holdings"]["groups"][0]["columns"].__setitem__(2, "張數"))

    def test_fractional_shares(self):
        self.bad(lambda d: sec(d)["holdings"]["groups"][0]["rows"][0].__setitem__(2, money(2000) .replace("2,000", "2,000.5")))

    def test_missing_section(self):
        self.bad(lambda d: d.pop("fxPcfSubscriptionRedemptionSection"))

    def test_overseas_suffix_kept_raw(self):
        d = copy.deepcopy(RAW)
        sec(d)["holdings"]["groups"][0]["rows"][0][0] = "6981.T"
        r = self.parse(d)
        self.assertIn("6981.T", r["holdings"])      # 不會被當成台股 6981
        self.assertNotIn("6981", r["holdings"])

    # ── 2026-12-08：現金表改名「現金及保證金」──
    def test_cash_margin_title_real_response(self):
        r = self.parse(RAW2, today="2026-12-08")
        self.assertEqual(r["data_date"], "2026-12-07")
        self.assertEqual(r["announce_date"], "2026-12-08")
        self.assertEqual(len(r["holdings"]), 34)
        self.assertEqual(sum(v["shares"] for v in r["holdings"].values()), 175000)

    def test_cash_margin_mismatch_rejected(self):
        d = copy.deepcopy(RAW2)
        sec(d)["holdings"]["groups"][1]["rows"][0][2] = money(35_355_393)
        with self.assertRaises(ValueError):
            self.parse(d, today="2026-12-08")

    def test_both_cash_titles_rejected(self):
        def m(d):
            g = copy.deepcopy(sec(d)["holdings"]["groups"][1])
            g["title"] = "現金及保證金"
            sec(d)["holdings"]["groups"].append(g)
        self.bad(m)

    def test_unknown_cash_title_rejected(self):
        self.bad(lambda d: sec(d)["holdings"]["groups"][1].__setitem__("title", "現金"))

    # ── 跨日比對：首日只建基準，換日才出異動 ──
    def test_build_flow_cross_day(self):
        a = self.parse(RAW)
        d = copy.deepcopy(RAW)
        s = sec(d)
        s["subscriptionRedemption"]["heading"] = "申購買回清單公告日: 04.12.2026"
        for it in s["subscriptionRedemption"]["items"][:3]:
            it["asOfDate"] = "03.12.2026"
        b = self.parse(d, today="2026-12-03")
        b["holdings"] = dict(b["holdings"], **{"6223": {"name": "旺矽", "shares": 3000}})
        prev = {"etfs": {"00419A": a}}
        cur = {"etfs": {"00419A": b}}
        orig = F.closes_on
        F.closes_on = lambda day, max_lookback=6: (day.isoformat(), {"6223": 4600.0})
        try:
            f = F.build_flow(prev, cur)["00419A"]
        finally:
            F.closes_on = orig
        self.assertTrue(f["advanced"])
        self.assertEqual(f["basis_date"], "2026-12-02")
        self.assertEqual(f["data_date"], "2026-12-03")
        self.assertEqual(f["changed"], 1)
        self.assertEqual(f["buy"], 1000 * 4600)


if __name__ == "__main__":
    unittest.main()
