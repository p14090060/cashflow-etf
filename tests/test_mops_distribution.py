"""第 2 批（本次配息）：上櫃 MOPS 分配收益公告（t108sb30／t108sb19）＋發放日＋投信預估被實際金額覆蓋。

證據文件都是 2026-12-12 直接抓回來的真實回應，只裁掉與本批無關的列（結構、表頭、按鈕原文都保留）：
- tests/fixtures/mops/list_20261212.html：上櫃「分配收益公告」清單（含 00840B／00985D／00955／00986D 與一檔非母體代號）
- tests/fixtures/mops/detail_*.html：四份詳頁，其中 00985D 11-02（預估）→11-16（實際）是同一除息日的
  「先預估、後被正式公告覆蓋」實例（公告日 11/02 → 11/16，除息日同為 2026-11-18）。
"""
import datetime
import importlib.util
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mops_distribution as md          # noqa: E402
import fetch_dividend_calendar as cal   # noqa: E402
import json_safe                        # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "mops"
TODAY = datetime.date(2026, 12, 12)
TODAY_STR = TODAY.isoformat()
NOW = datetime.datetime(2026, 12, 12, 8, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
TZ = datetime.timezone(datetime.timedelta(hours=8))


def fixture(name):
    return (FIX / name).read_text(encoding="utf-8")


def detail_get(docs):
    """測試替身：清單回 fixture，詳頁依 (COMP, DATE1, SEQ_NO) 回文件。"""
    calls = []

    def get(url, params):
        calls.append((url, dict(params)))
        if url == md.LIST_AJAX:
            return fixture("list_20261212.html").encode("utf-8")
        key = (params.get("COMP"), params.get("DATE1"), params.get("SEQ_NO"))
        if key not in docs:
            raise AssertionError("unexpected detail %r" % (key,))
        return fixture(docs[key]).encode("utf-8")
    return get, calls


D00840B_EST = {("A00041", "20261201", "9"): "detail_00840B_20261201_9.html"}
D00840B_ACT = {("A00041", "20261113", "6"): "detail_00840B_20261113_6.html"}
D00985D_EST = {("A00031", "20261102", "2"): "detail_00985D_20261102_2.html"}
D00985D_ACT = {("A00031", "20261116", "2"): "detail_00985D_20261116_2.html"}
D00955_EST = {("A00026", "20261201", "8"): "detail_00955_20261201_8.html"}


class ListParseTest(unittest.TestCase):
    def test_real_list_rows_and_button_params(self):
        rows = md.parse_list(fixture("list_20261212.html"))
        by = {(r["code"], r["announced"], r["seq"]): r for r in rows}
        r = by[("00840B", "2026-12-01", 9)]
        self.assertEqual(r["name"], "凱基IG精選15+")
        # 參數照「詳細資料」按鈕原文取，端點也是按鈕原文（白名單）
        self.assertEqual(r["action"], md.DETAIL_AJAX)
        self.assertEqual((r["comp"], r["date1"], r["seq_no"], r["typek"], r["skind"]),
                         ("A00041", "20261201", "9", "pub", "F"))
        self.assertIn("00942B", {r["code"] for r in rows})     # 非母體代號也在清單裡，由呼叫端過濾

    def test_header_mismatch_is_rejected(self):
        doc = fixture("list_20261212.html").replace("交易證券", "交易標的")
        with self.assertRaises(ValueError):
            md.parse_list(doc)

    def test_non_list_page_is_rejected(self):
        with self.assertRaises(ValueError):
            md.parse_list("<html><body>維護中</body></html>")

    def test_detail_request_rejects_foreign_endpoint(self):
        rows = md.parse_list(fixture("list_20261212.html"))
        bad = dict(rows[0], action="https://example.com/mops/web/ajax_t108sb19")
        with self.assertRaises(ValueError):
            md.detail_request(bad)


class DetailParseTest(unittest.TestCase):
    def test_estimate_stage(self):
        p = md.parse_detail(fixture("detail_00840B_20261201_9.html"), "00840B")
        self.assertEqual(p["stage"], "estimate")
        self.assertEqual(p["amount"], 0.13)
        self.assertEqual((p["ex_dividend_date"], p["pay_date"], p["record_date"]),
                         ("2026-12-16", "2027-01-13", "2026-12-22"))
        self.assertEqual(p["cash_publish_date"], "2026-12-14")
        self.assertEqual(p["announcement_no"], 9)

    def test_actual_stage(self):
        p = md.parse_detail(fixture("detail_00985D_20261116_2.html"), "00985D")
        self.assertEqual(p["stage"], "actual")
        self.assertEqual(p["amount"], 0.061)
        self.assertEqual((p["ex_dividend_date"], p["pay_date"]), ("2026-11-18", "2026-12-15"))

    def test_identity_is_the_trading_security_code(self):
        with self.assertRaises(ValueError):
            md.parse_detail(fixture("detail_00985D_20261116_2.html"), "00840B")

    def test_alternate_currency_spelling_and_batch_amount(self):
        """台新 009807 寫「新台幣 0.6 元」；同段還有「每壹仟個受益權單位…新台幣 600 元」，
        只能取每受益權單位那一個。"""
        p = md.parse_detail(fixture("detail_009807_20261112_12.html"), "009807")
        self.assertEqual((p["stage"], p["amount"]), ("actual", 0.6))
        self.assertEqual((p["ex_dividend_date"], p["pay_date"]), ("2026-11-16", "2026-12-04"))

    def test_send_amount_wording(self):
        """永豐 00888 寫「每受益權單位將發放新臺幣 1.5 元」（發放，不是配發）。"""
        p = md.parse_detail(fixture("detail_00888_20261022_1.html"), "00888")
        self.assertEqual((p["stage"], p["amount"]), ("actual", 1.5))

    def test_missing_pay_date_is_rejected(self):
        doc = fixture("detail_00840B_20261201_9.html").replace(
            "收益分配發放日", "收益分配日")
        with self.assertRaises(ValueError):
            md.parse_detail(doc, "00840B")

    def test_pay_date_before_ex_date_is_rejected(self):
        doc = fixture("detail_00985D_20261116_2.html").replace("115年12月15日", "115年11月01日")
        with self.assertRaises(ValueError):
            md.parse_detail(doc, "00985D")


class RoundTest(unittest.TestCase):
    def test_caps_are_one_list_request_and_four_details(self):
        codes = {"00840B", "00985D", "00955", "00986D", "00942B", "006201"}

        def get(url, params):
            if url == md.LIST_AJAX:
                return fixture("list_20261212.html").encode("utf-8")
            return fixture("detail_00985D_20261102_2.html").encode("utf-8")   # 故意回錯檔，只看請求次數

        res = md.fetch_round(codes, TODAY, seen={}, get=get, now=NOW)
        self.assertTrue(res["ok"])
        self.assertEqual(res["meta"]["list_requests"], 1)
        self.assertEqual(res["meta"]["detail_requests"], md.DETAIL_MAX_LIMIT)   # 4 篇上限，不多打
        self.assertEqual(md.DETAIL_MAX_LIMIT, 4)
        self.assertEqual(md.LIST_MAX_REQUESTS, 2)

    def test_three_pool_codes_adopt_with_pay_date(self):
        get, calls = detail_get({**D00840B_EST, **D00985D_EST, **D00955_EST})
        res = md.fetch_round({"00840B", "00985D", "00955"}, TODAY, seen={}, get=get, now=NOW)
        got = {e["code"]: e for e in res["entries"]}
        self.assertEqual(set(got), {"00840B", "00955"})      # 00985D 12-01 那筆沒給文件 → 暫時失敗、狀態不推進
        self.assertEqual(got["00840B"]["pay_date"], "2027-01-13")
        self.assertEqual(got["00955"]["amount"], 1.1)
        self.assertEqual(res["checked"].get("00840B"), [20261201, 9])
        self.assertEqual(res["meta"]["detail_requests"], 3)         # 3 檔待辦 → 3 篇，未超過 4 篇上限
        self.assertLessEqual(res["meta"]["detail_requests"], md.DETAIL_MAX_LIMIT)
        self.assertEqual(len([c for c in calls if c[0] == md.DETAIL_AJAX]), 3)

    def test_seen_announcements_are_not_requested_again(self):
        get, calls = detail_get({**D00985D_EST, **D00955_EST})
        res = md.fetch_round({"00840B", "00955"}, TODAY,
                             seen={"00840B": [20261201, 9]}, get=get, now=NOW)
        requested = [c[1].get("COMP") for c in calls if c[0] == md.DETAIL_AJAX]
        self.assertNotIn("A00041", requested)
        self.assertIn("A00026", requested)
        self.assertTrue(res["ok"])

    def test_published_meta_state_is_honoured(self):
        """已發布的 _meta.mops_checked（JSON list）必須真的跳過同一份公告，否則每輪都重讀 4 篇。"""
        seen = md.checked_map({"mops_checked": {"00840B": [20261201, 9]}})
        self.assertEqual(seen, {"00840B": (20261201, 9)})
        get, calls = detail_get({**D00985D_EST, **D00955_EST})
        res = md.fetch_round({"00840B", "00955"}, TODAY, seen=seen, get=get, now=NOW)
        self.assertEqual(res["meta"]["queue"], 1)
        self.assertNotIn("A00041", [c[1].get("COMP") for c in calls if c[0] == md.DETAIL_AJAX])

    def test_list_failure_keeps_state(self):
        def get(url, params):
            raise OSError("down")
        res = md.fetch_round({"00840B"}, TODAY, seen={}, get=get, now=NOW)
        self.assertFalse(res["ok"])
        self.assertEqual(res["checked"], {})
        self.assertEqual(res["entries"], [])

    def test_identity_mismatch_is_not_retried(self):
        # 清單裡 00840B 最新一筆指向 00985D 的詳頁 → 身分不符，記一筆事件且不再重試同一份
        get, _ = detail_get({("A00041", "20261201", "9"): "detail_00985D_20261116_2.html"})
        res = md.fetch_round({"00840B"}, TODAY, seen={}, get=get, now=NOW)
        self.assertEqual(res["entries"], [])
        self.assertEqual(res["checked"], {"00840B": [20261201, 9]})
        self.assertTrue(any(e[1] == "detail_rejected" for e in res["events"]))


def entry_from(fixture_name, code):
    return md.parse_detail(fixture(fixture_name), code)


def with_evidence(m, **extra):
    m = dict(m)
    m.update({"announced_date": "2026-01-01", "seq": 1,
              "url": md.DETAIL_AJAX, "request_params": md.detail_request({"action": md.DETAIL_AJAX, "comp": "A00041",
                                                                          "date1": "20261201", "seq_no": "9",
                                                                          "typek": "pub", "skind": "F"})[1],
              "sha256": "0" * 64, "checked_at": "2026-12-12T08:00:00+08:00"})
    m.update(extra)
    return m


class MergeTest(unittest.TestCase):
    def test_estimate_then_actual_overrides_same_ex_date(self):
        """預估（11-02 公告）→ 實際（11-16 公告）：同一除息日、金額相同，來源改為官方實際金額。"""
        events = []
        cands = {}
        est = with_evidence(entry_from("detail_00985D_20261102_2.html", "00985D"),
                            announced_date="2026-11-02", seq=2)
        self.assertEqual(cal.apply_mops(cands, est, "主動貝萊德優投等ETF", "2026-11-03", events), "adopted")
        self.assertEqual(cands["00985D"]["amount_source"], md.ESTIMATE_SOURCE)
        self.assertEqual(cands["00985D"]["amount_period"], "2026-11-18")
        self.assertEqual(cands["00985D"]["pay_date"], "2026-12-15")
        act = with_evidence(entry_from("detail_00985D_20261116_2.html", "00985D"),
                            announced_date="2026-11-16", seq=2)
        self.assertEqual(cal.apply_mops(cands, act, "主動貝萊德優投等ETF", "2026-11-17", events),
                         "estimate_overridden")
        self.assertEqual(cands["00985D"]["amount_source"], md.ACTUAL_SOURCE)
        self.assertNotIn("amount_period", cands["00985D"])
        kinds = [e[1] for e in events]
        self.assertIn("mops_estimate_overridden", kinds)
        detail = [e[2] for e in events if e[1] == "mops_estimate_overridden"][0]
        self.assertIn("預估公告 2026-11-02", detail)
        self.assertIn("實際公告 2026-11-16", detail)          # 時間順序留在事件裡

    def test_actual_is_not_overwritten_by_later_estimate(self):
        events = []
        cands = {}
        cal.apply_mops(cands, with_evidence(entry_from("detail_00840B_20261113_6.html", "00840B"),
                                            announced_date="2026-11-13", seq=6),
                       "凱基IG精選15+", "2026-11-14", events)
        before = json.dumps(cands["00840B"], sort_keys=True)
        est = with_evidence(entry_from("detail_00840B_20261201_9.html", "00840B"),
                            announced_date="2026-12-01", seq=9)
        self.assertEqual(cal.apply_mops(cands, est, "凱基IG精選15+", "2026-11-14", events), "kept_period")
        self.assertEqual(json.dumps(cands["00840B"], sort_keys=True), before)

    def test_twse_official_wins_and_pay_date_is_filled(self):
        events = []
        cands = {"00840B": {"code": "00840B", "name": "凱基IG精選15+", "ex_dividend_date": "2026-12-16",
                            "amount": 0.5, "amount_source": "TWSE"}}
        est = with_evidence(entry_from("detail_00840B_20261201_9.html", "00840B"),
                            announced_date="2026-12-01", seq=9)
        self.assertEqual(cal.apply_mops(cands, est, "凱基IG精選15+", TODAY_STR, events), "kept_twse")
        self.assertEqual(cands["00840B"]["amount"], 0.5)
        self.assertEqual(cands["00840B"]["pay_date"], "2027-01-13")
        self.assertEqual(cands["00840B"]["amount_source"], "TWSE")

    def test_past_ex_date_is_not_adopted(self):
        events = []
        cands = {}
        act = with_evidence(entry_from("detail_00840B_20261113_6.html", "00840B"),
                            announced_date="2026-11-13", seq=6)
        self.assertEqual(cal.apply_mops(cands, act, "凱基IG精選15+", TODAY_STR, events), "ignored_past")
        self.assertEqual(cands, {})

    def test_nearest_future_period_wins(self):
        events = []
        cands = {}
        est = with_evidence(entry_from("detail_00840B_20261201_9.html", "00840B"),
                            announced_date="2026-12-01", seq=9)
        cal.apply_mops(cands, est, "凱基IG精選15+", TODAY_STR, events)
        far = dict(est, ex_dividend_date="2027-03-17", announced_date="2027-03-01", seq=1)
        self.assertEqual(cal.apply_mops(cands, far, "凱基IG精選15+", TODAY_STR, events), "kept_period")
        self.assertEqual(cands["00840B"]["ex_dividend_date"], "2026-12-16")


class TwsePayDateTest(unittest.TestCase):
    def test_bulk_row_keeps_pay_date(self):
        html = ("<tr><td>00940</td><td>元大台灣價值高息</td><td>115年12月10日</td>"
                "<td>115年12月16日</td><td>116年01月04日</td><td>0.06</td></tr>"
                "<tr><td>00918</td><td>大華優利高填息30</td><td>115年12月18日</td>"
                "<td>115年12月26日</td><td>116年01月13日</td><td></td></tr>")
        rows = {r["code"]: r for r in cal._parse_twse_html(html)}
        self.assertEqual(rows["00940"]["pay_date"], "2027-01-04")
        self.assertEqual(rows["00940"]["record_date"], "2026-12-16")
        self.assertEqual(rows["00940"]["amount"], 0.06)
        self.assertEqual(rows["00918"]["pay_date"], "2027-01-13")
        self.assertIsNone(rows["00918"]["amount"])            # 空白＝金額未定，不是 0


class ValidationTest(unittest.TestCase):
    def calendar_with(self, entry):
        return {"_meta": {"last_updated": TODAY_STR}, "etfs": {"00840B": entry}}

    def mops_entry(self, stage="estimate"):
        cands = {}
        name = "detail_00840B_20261201_9.html"
        m = with_evidence(entry_from(name, "00840B"), announced_date="2026-12-01", seq=9)
        if stage == "actual":
            m = with_evidence(entry_from("detail_00840B_20261113_6.html", "00840B"),
                              announced_date="2026-11-13", seq=6)
        return cal.mops_calendar_entry(m, "凱基IG精選15+")

    def test_mops_row_passes_contract(self):
        json_safe.validate_dividend_calendar(self.calendar_with(self.mops_entry("estimate")))
        json_safe.validate_dividend_calendar(self.calendar_with(self.mops_entry("actual")))

    def test_source_stage_mismatch_is_rejected(self):
        bad = dict(self.mops_entry("actual"), amount_source=md.ESTIMATE_SOURCE)
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(self.calendar_with(bad))

    def test_identity_mismatch_is_rejected(self):
        bad = json.loads(json.dumps(self.mops_entry("estimate")))
        bad["mops_evidence"]["identity"]["code"] = "00985D"
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(self.calendar_with(bad))

    def test_bad_pay_date_is_rejected(self):
        bad = dict(self.mops_entry("estimate"), pay_date="2026-13-01")
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(self.calendar_with(bad))

    def test_carry_keeps_valid_row_and_drops_tampered(self):
        good = self.mops_entry("estimate")
        good.update({"name": "凱基IG精選15+"})
        bad = json.loads(json.dumps(good))
        bad["mops_evidence"]["sha256"] = "zz"
        pool = {"00840B", "00955"}
        cands = {}
        kept = cal.carry_mops({"00840B": good, "00955": bad}, cands, pool, TODAY_STR, "2028-12-31")
        self.assertEqual(kept, ["00840B"])
        self.assertIn("00840B", cands)


class MarketRowTest(unittest.TestCase):
    def test_build_calendar_carries_pay_date(self):
        spec = importlib.util.spec_from_file_location("mis_row_mod", ROOT / "scripts" / "mis_fetcher.py")
        M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(M)
        # 日期相對「今天」產生：build_calendar 以實際 today 濾掉過去的除息日，
        # 寫死日期會在該日過後變成必紅測試（2026-12-17 起 CI 紅燈即此原因）。
        ex = datetime.date.today() + datetime.timedelta(days=5)
        pay = ex + datetime.timedelta(days=28)
        row = {"code": "00840B", "name": "凱基IG精選15+", "ex_dividend_date": ex.isoformat(),
               "pay_date": pay.isoformat(), "amount": 0.13, "amount_source": md.ESTIMATE_SOURCE,
               "amount_period": ex.isoformat()}
        rows = M.build_calendar([], {"00840B": row}, {}, {})
        self.assertEqual(rows[0]["pay_date"], pay.isoformat())
        json_safe._check_calendar("market.json", rows)          # 既有 market 日曆列契約仍通過


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ── 第 3 批順手強化：COMP 格式放寬／清單跳過計數／_meta 契約 ──────────────

class CompWidthTest(unittest.TestCase):
    """第一金投信 COMP=5801（4 位數）、ETN COMP=000980（6 位數）都是真實按鈕格式。"""

    def test_detail_request_accepts_non_a_comp(self):
        base = dict(md.parse_list(fixture("list_20261212.html"))[0])
        for comp in ("A00041", "5801", "000980", "AB12"):
            url, params = md.detail_request(dict(base, comp=comp, action=md.DETAIL_AJAX))
            self.assertEqual(params["COMP"], comp)

    def test_detail_request_rejects_bad_comp(self):
        base = dict(md.parse_list(fixture("list_20261212.html"))[0])
        for comp in ("", "123", "123456789", "A00-41"):
            with self.assertRaises(ValueError):
                md.detail_request(dict(base, comp=comp, action=md.DETAIL_AJAX))


def _mops_entry(comp="5801"):
    return {
        "code": "00840B", "name": "凱基IG精選15+",
        "ex_dividend_date": "2026-12-16", "pay_date": "2027-01-13", "amount": 0.13,
        "amount_source": md.ACTUAL_SOURCE,
        "mops_evidence": {
            "identity": {"code": "00840B", "name": "凱基IG精選15+", "market": "otc"},
            "url": md.DETAIL_AJAX, "sha256": "a" * 64,
            "request_params": {"step": "2", "firstin": "1", "colorchg": "1", "TYPEK": "pub",
                               "SKIND": "F", "COMP": comp, "DATE1": "20261201", "SEQ_NO": "9"},
            "announced_date": "2026-12-01", "seq": 9, "stage": "actual",
            "checked_at": "2026-12-12T08:00:00+08:00",
            "record_date": None, "cash_publish_date": None,
        },
    }


class CompContractTest(unittest.TestCase):
    def test_calendar_contract_accepts_5801_and_etn_comp(self):
        for comp in ("A00041", "5801", "000980"):
            self.assertIsNone(md.mops_calendar_problem("00840B", _mops_entry(comp)))

    def test_calendar_contract_rejects_bad_comp(self):
        for comp in ("123", "123456789", "a00041"):
            self.assertIsNotNone(md.mops_calendar_problem("00840B", _mops_entry(comp)))


class ListSkipCountTest(unittest.TestCase):
    def test_rows_with_broken_button_are_counted_and_explained(self):
        doc = fixture("list_20261212.html").replace("document.fm1.COMP.value='" + "A00041" + "';",
                                                    "document.fm1.COMP.value='" + "A00041" + "'", 1)
        stats = {}
        rows = md.parse_list(doc, stats)
        self.assertEqual(stats["rows"], len(rows))
        self.assertGreaterEqual(stats["skipped"], 1)
        self.assertIn("button_html_unmatched", stats["reasons"])

    def test_skips_are_reported_in_fetch_round_attempts(self):
        doc = fixture("list_20261212.html").replace("document.fm1.COMP.value='" + "A00041" + "';",
                                                    "document.fm1.COMP.value='" + "A00041" + "'", 1)
        result = md.fetch_round({"00840B"}, TODAY, get=lambda url, params: doc.encode("utf-8"))
        first = result["attempts"][0]
        self.assertGreaterEqual(first.get("skipped", 0), 1)
        self.assertIn("button_html_unmatched", first.get("skip_reasons", {}))
        self.assertEqual(result["meta"]["list_skipped"], first["skipped"])


def _valid_calendar():
    return {
        "_meta": {
            "identity": {"source": "SITCA 投信投顧公會 ETF 基本資料月報", "requests": 1,
                         "attempts": [{"url": "https://www.sitca.org.tw/x", "status": "received"}],
                         "report_month": "202610", "report_updated": "2026-11-13",
                         "codes": 348, "verified": 200, "absent": 100, "conflict": 48, "mismatch": []},
            "mops_round": {"ok": True, "list_requests": 1, "list_request_limit": 2,
                           "detail_requests": 2, "detail_limit": 4, "queue": 5, "attempted": [],
                           "carried": ["00840B"], "events": [[None, "list_failed", "x"]],
                           "attempts": [{"url": md.LIST_AJAX, "status": "received", "rows": 8}]},
            "mops_checked": {"00840B": [20261201, 9]},
        },
        "etfs": {"00840B": {"name": "凱基IG精選15+", "ex_dividend_date": "2026-12-16", "amount": 0.13}},
    }


class CalendarMetaContractTest(unittest.TestCase):
    def test_valid_meta_passes(self):
        json_safe.validate_dividend_calendar(_valid_calendar())

    def test_old_calendar_without_new_meta_blocks_still_passes(self):
        obj = _valid_calendar()
        obj["_meta"] = {"last_updated": "2026-12-11"}
        json_safe.validate_dividend_calendar(obj)

    def test_identity_block_is_checked(self):
        obj = _valid_calendar()
        obj["_meta"]["identity"]["requests"] = 3
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(obj)

    def test_mops_round_limit_cannot_be_raised(self):
        obj = _valid_calendar()
        obj["_meta"]["mops_round"]["detail_limit"] = 5
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(obj)

    def test_mops_checked_format_is_checked(self):
        obj = _valid_calendar()
        obj["_meta"]["mops_checked"] = {"00840B": ["20261201", 9]}
        with self.assertRaises(json_safe.DataInvalid):
            json_safe.validate_dividend_calendar(obj)
