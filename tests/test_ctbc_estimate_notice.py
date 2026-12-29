"""2026-12-29：中信「收益分配評價結果」預估公告要讀得懂。

事故：第1項寫「於評價日(115/12/15)依本基金淨資產價值進行收益分配之評價」，不在已知句型內，
官方預估金額整份被丟掉 → 日曆退回第三方預估，之後的實際配發公告也找不到可承接的前一份。
"""
import datetime
import hashlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "twse_estimate_notices_20261229"
ROWS = [l.split() for l in (FIX / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()[1:]]
URLS = {Path(name).stem: url for _, name, url in ROWS}
NAMES = {"00406A": "中國信託台灣收益成長主動式ETF基金", "00963": "中國信託全球高股息ETF基金"}


def raw(code):
    return (FIX / (code + ".html")).read_bytes()


def parse(code, body=None, name=None):
    return of.parse_distribution_notice(raw(code) if body is None else body, code, name or NAMES[code], URLS[code])


class CtbcEstimateTest(unittest.TestCase):
    def test_fixtures_unchanged(self):
        for sha, name, _ in ROWS:
            self.assertEqual(hashlib.sha256((FIX / name).read_bytes()).hexdigest(), sha)

    def test_real_originals(self):
        want = {"00406A": ("2026-12-15", "2026-12-30", "2027-01-04", "2027-01-28", 0.138),
                "00963": ("2026-11-30", "2026-12-14", "2026-12-16", "2027-01-13", 0.1)}
        for code, w in want.items():
            with self.subTest(code):
                n = parse(code)
                f = n["fields"]
                self.assertEqual(n["stage"], "estimate")
                self.assertEqual((f["valuation_date"], f["cash_publish_date"], f["ex_date"], f["pay_date"], f["estimate_amount"]), w)

    def test_contradictions_are_rejected(self):
        t = raw("00406A").decode("utf-8")
        cases = {"第1項評價日與第9項不同": ("評價日(115/12/15)", "評價日(115/12/14)"),
                 "第9項公布日與第2項不同": ("將於115/12/30計算", "將於115/12/31計算"),
                 "未達標準": ("評價結果已達收益分配標準", "評價結果未達收益分配標準"),
                 "沒有預估金額": ("預估配發金額為新臺幣0.138元", "預估配發金額另行公告"),
                 "主旨日期不同": ("民國115/12/15", "民國115/11/15")}
        for label, (a, b) in cases.items():
            with self.subTest(label):
                bad = t.replace(a, b)
                self.assertNotEqual(bad, t)
                with self.assertRaises(ValueError):
                    parse("00406A", bad.encode("utf-8"))

    def test_wrong_fund_rejected(self):
        with self.assertRaises(ValueError):
            parse("00406A", name=NAMES["00963"])

    def _two_rounds(self, company=26):
        code, url = "00406A", URLS["00406A"]
        url = url.replace("A00026", "A%05d" % company)
        link = ('<a href="%s">x</a>' % url.replace("&", "&amp;")).encode()
        reads = []

        def get(u):
            if "announcementList" in u:
                return link if "offset=0&" in u else b"<html></html>"
            reads.append(u)
            return raw(code)
        info = {code: {"name": code, "policy_source": {"full_name": NAMES[code]}}}
        state = {k: {code: v} for k, v in {
            "distribution_queue_date": 20261215, "distribution_queue_seq": 1, "distribution_queue_company": company,
            "distribution_checked_date": 20261215, "distribution_checked_seq": 1, "distribution_checked": 1797577618.0,
            "distribution_parser_version": 3}.items()}
        with patch.object(of, "policy_source_problem", return_value=None), \
                patch.object(of, "trusted_fund_identity", return_value=(NAMES[code], "月配")), \
                patch.object(of, "known_policy", return_value="月配"):
            for _ in range(2):
                of.recover_distribution_decisions([{"code": code, "name": code, "div_freq": "月配"}], info, state, None,
                                                  datetime.date(2026, 12, 29), 1798506503.0, get=get)
        return reads, info

    def test_other_issuers_read_by_v3_are_not_reread(self):
        self.assertEqual(self._two_rounds(company=16)[0], [])

    def test_already_read_notice_is_reread_once_and_stored(self):
        """上一版讀過但丟掉的同一份公告，升版後重讀一次並存成預估；再下一輪不重讀。"""
        code = "00406A"
        reads, info = self._two_rounds()
        self.assertEqual(reads, [URLS[code]])
        periods = info[code]["distribution_result"]["periods"]
        self.assertEqual([p["estimate"]["fields"]["estimate_amount"] for p in periods], [0.138])


if __name__ == "__main__":
    unittest.main()
