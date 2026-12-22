"""2026-12-22：實際配發公告（本期有配息）不可再以 parse_failed 永遠卡在公告佇列。

事故：各投信「實際配發」公告第2項是「每受益權單位配發金額」，句型不在 notice_fields 支援清單時，
會落到只認第2項「現金收益公布日期」的不分配解析器 → ValueError → 留在佇列重讀，占用每輪 4 份的額度。
修補：讀得懂「已達收益分配標準」的實際配發公告算讀完；不採用任何數值，壞檔／身分不符仍留佇列。
"""
import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "twse_actual_notices_20261222"
TODAY = datetime.date(2026, 12, 22)
URLS = {Path(l.split()[1]).stem: l.split()[2] for l in (FIX / "MANIFEST.txt").read_text(encoding="utf-8").splitlines()[1:]}
NAMES = {"00951": ("台新日本半導體ETF基金", "年配"), "00952": ("凱基優選台灣AI50ETF基金", "月配"),
         "00961": ("富蘭克林華美臺灣ESG永續高息ETF基金", "月配"), "009808": ("華南永昌台灣優選50ETF基金", "季配"),
         "00730": ("富邦道瓊臺灣優質高息30ETF基金", "月配"), "00401A": ("摩根台灣鑫收益主動式ETF基金", "月配"),
         "00919": ("群益台灣精選高息ETF基金", "季配")}
PAID, ITEM2 = "已達收益分配標準", "2.每受益權單位配發金額"
AMOUNT = "每受益權單位配發金額:新台幣0.06元。"  # 00961 原件第2項內容


def body(code):
    return (FIX / (code + ".html")).read_bytes()


def decide(code, raw, name=None):
    return of.parse_distribution_decision(raw, code, name or NAMES[code][0], NAMES[code][1], URLS[code], TODAY)


def recover(code, raw, state=None):
    link = '<a href="%s">x</a>' % URLS[code].replace("&", "&amp;")
    reads = []

    def get(url):
        if "announcementList" in url:
            return link.encode() if "offset=0&" in url else b"<html></html>"
        reads.append(url)
        assert url == URLS[code], url
        return raw
    state = {} if state is None else state
    info = {code: {"name": code, "policy_source": {"full_name": NAMES[code][0]}}}
    with patch.object(of, "policy_source_problem", return_value=None), \
            patch.object(of, "known_policy", return_value=NAMES[code][1]):
        out = of.recover_distribution_decisions([{"code": code, "name": code, "div_freq": NAMES[code][1]}],
                                                info, state, None, TODAY, 1797923000.0, get=get)
    return out, state, info, reads


class ActualNoticeTest(unittest.TestCase):
    def test_real_originals_are_read_but_not_adopted(self):
        for code in NAMES:
            with self.subTest(code), self.assertRaises(of.ActualNoticeNotDecision):
                decide(code, body(code))

    def test_queue_is_released_without_adopting_any_value(self):
        for code in NAMES:
            with self.subTest(code):
                out, state, info, reads = recover(code, body(code))
                self.assertEqual(len(reads), 1)
                self.assertEqual([e[1] for e in out["result_events"]], ["actual_not_adopted"])
                self.assertEqual((out["adopted"], out["results"]), ([], []))
                self.assertEqual(set(info[code]), {"name", "policy_source"})
                self.assertEqual(state["distribution_checked_date"][code], state["distribution_queue_date"][code])
                self.assertEqual(state["distribution_parser_version"][code], of.NOTICE_PARSER_VERSION)
                _, _, _, again = recover(code, body(code), state)      # 下一輪不再占額度
                self.assertEqual(again, [])

    def test_unclear_or_contradicting_text_stays_queued(self):
        raw = body("00961").decode("utf-8")
        self.assertEqual((raw.count(PAID) > 0, raw.count(ITEM2)), (True, 1))
        for label, bad in {"未達標": raw.replace(PAID, "未達收益分配標準"),
                           "沒有達標字樣": raw.replace(PAID, "收益分配"),
                           "同時寫不予分配": raw.replace(PAID, PAID + "，決定不予分配"),
                           "第2項不明": raw.replace(ITEM2, "2.其他事項"),
                           "第2項不予分配": raw.replace(AMOUNT, "每受益權單位配發金額:本次決定不予分配。"),
                           "第2項0元": raw.replace(AMOUNT, "每受益權單位配發金額:新台幣0元。"),
                           "第2項不適用": raw.replace(AMOUNT, "每受益權單位配發金額:不適用。"),
                           "第2項預估": raw.replace(AMOUNT, "每受益權單位配發金額:預估新台幣0.06元。"),
                           "第2項更正": raw.replace(AMOUNT, "每受益權單位配發金額:新台幣0.06元(更正)。"),
                           "主旨預估": raw.replace("實際配發金額", "預估配發金額"),
                           "主旨修正": raw.replace("實際配發金額", "實際配發金額修正公告"),
                           "主旨未達": raw.replace("實際配發金額", "未達標準"),
                           "第1項取消": raw.replace(PAID, PAID + "，惟取消本次收益分配"),
                           "第1項暫緩": raw.replace(PAID, PAID + "，暫緩分配"),
                           "第1項不配發": raw.replace(PAID, PAID + "，不配發收益"),
                           "第1項否定": raw.replace(PAID, "尚未符合" + PAID),
                           "非第17款": raw.replace("</small>17<small>", "</small>9<small>")}.items():
            with self.subTest(label):
                self.assertNotEqual(bad, raw)
                out, state, _, _ = recover("00961", bad.encode("utf-8"))
                self.assertIn(("00961", "parse_failed", "ValueError"), out["result_events"])
                self.assertNotIn("00961", state["distribution_checked_date"])

    def test_wrong_fund_or_broken_page_is_still_rejected(self):
        for raw, name in ((body("00961"), "別檔基金"), (b"<html>maintenance</html>", None)):
            with self.assertRaises(ValueError) as cm:
                decide("00961", raw, name)
            self.assertNotIsInstance(cm.exception, of.DecisionNotApplicable)


if __name__ == "__main__":
    unittest.main()
