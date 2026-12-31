"""傘型子基金公告只寫子基金名稱時的身分核對（原件 2026-12-31 取自證交所；月報全名取自既存 SITCA 原件）。"""
import datetime
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

FIX = ROOT / "tests/fixtures/twse_umbrella_notices_20261231"
TODAY = datetime.date(2026, 12, 31)
CASES = {"00972": ("A00032", "季配"), "00982D": ("A00010", "月配"), "00983D": ("A00010", "月配")}
SITCA = of.parse_sitca((ROOT / "tests/fixtures/automatic_policy_recovery/sitca_202609.html").read_bytes(), "202609", TODAY)["rows"]


def full(code):
    return SITCA[code][0][1]


def decide(code, name, body=None):
    company, freq = CASES[code]
    url = "https://www.twse.com.tw/zh/ETFortune/announcement?company=%s&date=20261214&seq=1&fund=%s&type=distribution" % (company, code)
    return of.parse_distribution_decision(body or (FIX / (code + ".html")).read_bytes(), code, name, freq, url, TODAY)


class UmbrellaIdentity(unittest.TestCase):
    def test_real_notices_identified(self):
        """修正前三檔都是 ValueError（parse_failed）、每輪占一份讀取額度；修正後認得是實際配發公告、讀完離開佇列。"""
        for code in CASES:
            with self.subTest(code=code), self.assertRaises(of.ActualNoticeNotDecision):
                decide(code, full(code))

    def test_other_fund_rejected(self):
        for code, other in (("00982D", "00983D"), ("00983D", "00982D"), ("00972", "00971")):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "full fund name mismatched"):
                decide(code, full(other))

    def test_short_name_must_be_exact(self):
        u = "野村美日ETF傘型基金之日本價值動能高息ETF基金"
        ok = lambda subject: of._identity_in(u, subject)
        self.assertTrue(ok("「野村日本價值動能高息ETF證券投資信託基金」公告"))
        self.assertTrue(ok("「野村美日ETF傘型證券投資信託基金之日本價值動能高息ETF證券投資信託基金」公告"))   # 全名照舊
        for bad in ("「日本價值動能高息ETF基金」公告",                       # 沒有投信名
                    "「國泰日本價值動能高息ETF基金」公告",                   # 別家投信
                    "「野村日本價值動能高息ETF基金B」公告",                  # 多字
                    "野村日本價值動能高息ETF基金公告",                       # 沒有「」
                    "「野村日本價值動能高息ETF基金」與「野村甲基金」公告"):  # 兩個名稱
            with self.subTest(bad=bad):
                self.assertFalse(ok(bad))

    def test_non_umbrella_unchanged(self):
        self.assertFalse(of._identity_in("統一台灣高息動能ETF基金", "「台灣高息動能ETF基金」公告"))
        self.assertTrue(of._identity_in("統一台灣高息動能ETF基金", "「統一台灣高息動能ETF證券投資信託基金」公告"))

    def test_short_names_unique_across_statement(self):
        """月報全部基金：任何傘型簡寫都不會等於另一檔的全名或簡寫。"""
        ident = lambda x: of._norm(x).replace("證券投資信託", "")
        owner = {}
        for code, rows in SITCA.items():
            for _, name, _ in rows:
                for n in {ident(name)} | of._umbrella_short_names(ident(name)):
                    owner.setdefault(n, set()).add(ident(name))
        self.assertEqual({n: v for n, v in owner.items() if len(v) > 1}, {})


if __name__ == "__main__":
    unittest.main()
