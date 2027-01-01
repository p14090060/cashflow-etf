"""2027-01-01：公會月報分類寫「一年兩次配息／其他」時，基金身分不可跟著頻率一起當成查無。

事故：00930、00701、00692、00892、00907、006208、00881 的配息公告每輪都抓、每輪 identity_missing，
永遠留在佇列並占用每輪 4 份的詳頁額度。月報的代號、簡稱、全名其實都有，只是分類不是單一明確頻率。
修補只拆開身分與頻率：sitca_policy（頻率採用）不變，金額採用仍需 policy_source 身分。
"""
import datetime
import hashlib
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

FX = ROOT / "tests" / "fixtures"
SITCA = (FX / "automatic_policy_recovery" / "sitca_202609.html").read_bytes()
TODAY = datetime.date(2026, 12, 20)
NOTICES = {}
for _line in (FX / "twse_semiannual_notices_20270101" / "MANIFEST.txt").read_text(encoding="utf-8").splitlines():
    if not _line.startswith("#"):
        _sha, _file, _url = _line.split()
        _body = (FX / "twse_semiannual_notices_20270101" / _file).read_bytes()
        assert hashlib.sha256(_body).hexdigest() == _sha, _file
        NOTICES[_file[:-5]] = (_url, _body)
NAMES = {"006208": "富邦台50", "00881": "國泰台灣科技龍頭", "00892": "富邦台灣半導體"}


def statement():
    st = of.parse_sitca(SITCA, "202609", TODAY)
    st.update(url=of.SITCA_URL.format(ym="202609"), sha256=hashlib.sha256(SITCA).hexdigest())
    return st


def run(code, st, name=None, body=None):
    url, original = NOTICES[code]
    info = {code: {"name": NAMES[code], "frequency": "半年配", "_todo": False}}
    state = {}

    def get(u):
        if u == url:
            return original if body is None else body
        if "offset=0&" in u:
            return ('<a href="%s">x</a>' % url.replace("&", "&amp;")).encode()
        return b"<html></html>"
    etfs = [{"code": code, "name": name or NAMES[code], "div_freq": "半年配"}]
    return of.recover_distribution_decisions(etfs, info, state, st, TODAY, 1797724800.0, get=get), info, state


class SitcaIdentityTest(unittest.TestCase):
    def test_real_notices_leave_queue_without_touching_data(self):
        for code in NOTICES:
            with self.subTest(code=code):
                out, info, state = run(code, statement())
                self.assertEqual([e[1] for e in out["result_events"]], ["actual_not_adopted"])
                self.assertIn(code, state["distribution_checked_date"])
                self.assertEqual((out["adopted"], out["results"], out["identity_adopted"]), ([], [], []))
                self.assertEqual(info, {code: {"name": NAMES[code], "frequency": "半年配", "_todo": False}})

    def test_frequency_policy_unchanged(self):
        st = statement()
        for code, name in dict(NAMES, **{"00930": "永豐ESG低碳高息", "00907": "永豐優息存股"}).items():
            self.assertEqual(of.sitca_policy(code, name, st, TODAY)[0], "absent")
            self.assertEqual(of.sitca_identity(code, name, st, TODAY), st["rows"][code][0][1])

    def test_same_answer_as_policy_for_every_verified_row(self):
        st = statement()
        for code, rows in st["rows"].items():
            status, _, detail = of.sitca_policy(code, rows[0][0], st, TODAY)
            if status == "verified" and len(rows) == 1:
                self.assertEqual(of.sitca_identity(code, rows[0][0], st, TODAY), detail["full_name"])

    def test_identity_still_refused(self):
        st = statement()
        short, full, cls = st["rows"]["00881"][0]
        self.assertIsNone(of.sitca_identity("00881", "國泰科技龍頭", st, TODAY))            # 簡稱不符
        self.assertIsNone(of.sitca_identity("00000X", short, st, TODAY))                    # 表內沒有
        self.assertIsNone(of.sitca_identity("00881", short, st, datetime.date(2027, 3, 1)))  # 月報過期
        for extra in ((short, "另一檔基金", cls), (short, full, "不分級別/分配(季配)"), ("別的簡稱", full, cls)):
            st["rows"]["00881"] = [(short, full, cls), extra]                               # 多列矛盾
            self.assertIsNone(of.sitca_identity("00881", short, st, TODAY))
        st["rows"]["00881"] = [(short, "", cls)]                                            # 全名空白
        self.assertIsNone(of.sitca_identity("00881", short, st, TODAY))

    def test_mismatch_stays_queued(self):
        out, _, state = run("00881", statement(), name="國泰科技龍頭")
        self.assertEqual([e[1] for e in out["result_events"]], ["identity_missing"])
        self.assertNotIn("00881", state["distribution_checked_date"])

    def test_notice_of_another_fund_is_not_accepted(self):
        out, info, state = run("00881", statement(), body=NOTICES["00892"][1])
        self.assertNotIn("actual_not_adopted", [e[1] for e in out["result_events"]])
        self.assertNotIn("00881", state["distribution_checked_date"])
        self.assertNotIn("distribution_status", info["00881"])


if __name__ == "__main__":
    unittest.main()
