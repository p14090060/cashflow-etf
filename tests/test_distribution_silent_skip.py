"""2026-12-11：配息公告詳頁「讀到但沒判讀」不可再完全不留痕跡。

事故：00936／00962（11-12 起）、00981A（12-03 起）每輪都抓詳頁，但沒有已核身分（無 policy_source、
SITCA 未驗到）→ identity() 回 None → continue，result_events 全空，log 看不出原因。
修補只加事件紀錄，不改判讀、佇列、額度或採用條件。
"""
import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

TODAY = datetime.date(2026, 12, 11)
NOTICE = ("https://www.twse.com.tw/zh/ETFortune/announcement?"
          "company=A00047&date=20261211&seq=1&fund=00936&type=distribution")
LIST0 = "https://www.twse.com.tw/zh/ETFortune/announcementList?offset=0&type=distribution"


def make_get(detail=b"<html>notice</html>"):
    calls = []

    def get(url):
        calls.append(url)
        if url == LIST0:
            return ('<a href="%s">x</a>' % NOTICE.replace("&", "&amp;")).encode()
        if "announcementList" in url:
            return b"<html></html>"
        if url == NOTICE:
            return detail
        raise AssertionError("unexpected request " + url)
    return get, calls


def run(info_map, get):
    state = {}
    etfs = [{"code": "00936", "name": "台新永續高息中小", "div_freq": "月配"}]
    out = of.recover_distribution_decisions(etfs, info_map, state, None, TODAY, 1796973370.0, get=get)
    return out, state


class SilentSkipTest(unittest.TestCase):
    def test_identity_missing_is_recorded_and_stays_queued(self):
        get, calls = make_get()
        out, state = run({}, get)
        self.assertIn(NOTICE, calls)                                  # 詳頁確實有讀
        self.assertIn(("00936", "identity_missing", "20261211-1"), out["result_events"])
        self.assertEqual(out["adopted"], [])
        self.assertEqual(out["results"], [])
        # 行為不變：仍留在佇列、未標記已判讀
        self.assertEqual(state["distribution_queue_date"]["00936"], 20261211)
        self.assertNotIn("00936", state["distribution_checked_date"])
        self.assertNotIn("00936", state["distribution_parser_version"])

    def test_frequency_missing_is_recorded(self):
        get, _ = make_get()
        with patch.object(of, "policy_source_problem", return_value=None), \
                patch.object(of, "known_policy", return_value=None), \
                patch.object(of, "parse_distribution_notice", side_effect=of.NoticeNotApplicable("x")):
            out, state = run({"00936": {"policy_source": {"full_name": "台新永續高息中小基金"}}}, get)
        self.assertIn(("00936", "frequency_missing", "20261211-1"), out["result_events"])
        self.assertNotIn("00936", state["distribution_checked_date"])

    def test_parse_failure_is_recorded(self):
        get, _ = make_get()
        with patch.object(of, "policy_source_problem", return_value=None), \
                patch.object(of, "known_policy", return_value="月配"), \
                patch.object(of, "parse_distribution_notice", side_effect=of.NoticeNotApplicable("x")), \
                patch.object(of, "parse_distribution_decision", side_effect=KeyError("boom")):
            out, state = run({"00936": {"policy_source": {"full_name": "台新永續高息中小基金"}}}, get)
        self.assertIn(("00936", "parse_failed", "KeyError"), out["result_events"])
        self.assertNotIn("00936", state["distribution_checked_date"])

    def test_read_failure_adds_no_event(self):
        def get(url):
            if url == NOTICE:
                raise OSError("down")
            return make_get()[0](url)
        out, _ = run({}, get)
        self.assertEqual(out["result_events"], [])                    # 讀取失敗已記在 attempts，不重複
        self.assertTrue(any(a["status"] == "failed" for a in out["attempts"]))

    def test_daily_check_only_logs_new_events(self):
        # 其他測試可能在 sys.modules 留下 json_safe 替身；這裡用真的模組載入，結束後還原
        with patch.dict(sys.modules):
            for m in ("json_safe", "daily_check", "official_frequency"):
                sys.modules.pop(m, None)
            sys.path.insert(0, str(ROOT / "scripts"))
            import daily_check
            self._check_daily(daily_check)

    def _check_daily(self, daily_check):
        decisions = {"result_events": [("00936", "identity_missing", "20261211-1"),
                                       ("00962", "frequency_missing", "20261211-1"),
                                       ("00981A", "parse_failed", "KeyError")]}
        issues = daily_check.apply_distribution_results(decisions, {}, {}, {})
        self.assertFalse(issues)                                      # 只印 [DIST-RESULT]，不產生通知


if __name__ == "__main__":
    unittest.main()
