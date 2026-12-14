# -*- coding: utf-8 -*-
"""第 3 批：來源不一致 → 只記錄＋TG 通知（不覆蓋）的演練測試。

不連網、不真的發 Telegram：直接呼叫 daily_check.check_source_conflicts 檢查訊息內容與
同日去重簽章；另外確認它不會改動 _base 的內容（不覆蓋）。
0053／00985A 的衝突產生端（fetch_etf.detect_div_freq）用 ast 抽出實際函式、外部依賴全部替身
（fetch_etf.py 是頂層直接執行的腳本，import 就會開始抓資料），同樣全程離線。
"""
import ast
import copy
import datetime
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import daily_check  # noqa: E402
import frequency_policy as fp  # noqa: E402

TODAY = datetime.date(2026, 12, 12)


def base_with(conflicts, aum=None):
    return {"fetch_sources": {
        "frequency_policy": {"conflicts": conflicts, "unresolved": 0, "pending": []},
        "aum_conflicts": aum or [],
    }}


# 0053 這組內容 PO 2026-12-13 已定案（daily_check.CONFLICT_ACKED）：照樣記錄、但不再發 TG。
FREQ_CONFLICT_0053 = {"code": "0053", "name": "元大科技市值", "chosen": "不配息",
                      "chosen_source": "manual_confirmed", "other": "年配", "other_source": "sitca_etf_statement"}
# 一般訊息測試用未定案的衝突（同結構、不同代號）。
FREQ_CONFLICT = dict(FREQ_CONFLICT_0053, code="009999", name="測試ETF")
# 00985A 現行 SITCA（202610）已是半年配、與人工確認表一致；這裡模擬 SITCA 尚未更新的情境，
# 確認「保留人工確認值、記錄衝突」照樣成立（不要真的發 TG，本測試只驗訊息內容）。
FREQ_CONFLICT_00985A = {"code": "00985A", "name": "主動野村台灣50", "chosen": "半年配",
                        "chosen_source": "manual_confirmed", "other": "年配", "other_source": "sitca_etf_statement"}
AUM_CONFLICT = {"code": "0050", "mis_scale": 1101000000000, "emega_scale": 1000000000000,
                "diff_pct": 10.1, "kept": "mis_all_etf"}


class SourceConflictNoticeTest(unittest.TestCase):
    def test_frequency_conflict_message_keeps_original_value(self):
        base = base_with([FREQ_CONFLICT])
        before = copy.deepcopy(base)
        lines, sigs = daily_check.check_source_conflicts(base, {}, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("009999", lines[0])
        self.assertIn("保留 不配息", lines[0])
        self.assertIn("另有 年配", lines[0])
        self.assertIn("未覆蓋", lines[0])
        self.assertIn("009999", sigs)
        self.assertEqual(base, before)            # 只提醒，不改資料

    def test_two_conflicts_both_render(self):
        """兩筆未定案的來源衝突都要進 TG 訊息且不覆蓋。"""
        base = base_with([FREQ_CONFLICT, FREQ_CONFLICT_00985A])
        before = copy.deepcopy(base)
        lines, sigs = daily_check.check_source_conflicts(base, {}, TODAY)
        self.assertEqual(len(lines), 2)
        self.assertIn("009999", lines[0])
        self.assertIn("保留 不配息", lines[0])
        self.assertIn("00985A", lines[1])
        self.assertIn("保留 半年配", lines[1])
        self.assertEqual(set(sigs), {"009999", "00985A"})
        self.assertEqual(base, before)

    def test_0053_acked_conflict_is_quiet_but_others_render(self):
        """PO 已定案的 0053（不配息 vs SITCA 年配）不發 TG；同批其他衝突照發，資料不改。"""
        base = base_with([FREQ_CONFLICT_0053, FREQ_CONFLICT_00985A])
        before = copy.deepcopy(base)
        lines, sigs = daily_check.check_source_conflicts(base, {}, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("00985A", lines[0])
        self.assertEqual(set(sigs), {"00985A"})
        self.assertEqual(base, before)

    def test_0053_conflict_with_changed_content_still_notifies(self):
        """反向：0053 只要內容不是定案那組（SITCA 改報別的、或人工值被改、或來源不同）就照發。"""
        for change in ({"other": "半年配"}, {"chosen": "年配"}, {"other_source": "tpex_product"},
                       {"chosen_source": "dividend_info"}):
            lines, sigs = daily_check.check_source_conflicts(base_with([dict(FREQ_CONFLICT_0053, **change)]), {}, TODAY)
            self.assertEqual(len(lines), 1, change)
            self.assertIn("0053", lines[0])
            self.assertIn("0053", sigs)

    def test_aum_conflict_is_log_only(self):
        """PO 2026-12-14：規模兩來源差異只記 log（網站固定採 MIS），不進 TG；同批頻率衝突照發。"""
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            lines, sigs = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT], [AUM_CONFLICT]), {}, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertNotIn("規模", lines[0])
        self.assertEqual(set(sigs), {"009999"})
        log = buf.getvalue()
        self.assertIn("規模 0050", log)
        self.assertIn("11010.0 億", log)
        self.assertIn("10000.0 億", log)
        self.assertIn("10.10%", log)

    def test_same_day_same_conflict_notified_once(self):
        _, sigs = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), {}, TODAY)
        state = {"source_conflict": sigs}
        lines2, sigs2 = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), state, TODAY)
        self.assertEqual(lines2, [])
        self.assertEqual(sigs2, {})

    def test_content_change_renotifies(self):
        _, sigs = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), {}, TODAY)
        state = {"source_conflict": sigs}
        changed = dict(FREQ_CONFLICT, other="半年配")
        lines, sigs2 = daily_check.check_source_conflicts(base_with([changed]), state, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("半年配", lines[0])

    def test_next_day_renotifies_same_conflict(self):
        _, sigs = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), {}, TODAY)
        state = {"source_conflict": sigs}
        lines, _ = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), state, TODAY + datetime.timedelta(days=1))
        self.assertEqual(len(lines), 1)

    def test_missing_blocks_are_quiet(self):
        self.assertEqual(daily_check.check_source_conflicts({}, {}, TODAY), ([], {}))
        self.assertEqual(daily_check.check_source_conflicts(None, {}, TODAY), ([], {}))
        self.assertEqual(daily_check.check_source_conflicts({"fetch_sources": {}}, {}, TODAY), ([], {}))

    def test_signature_is_numeric_for_daily_state_contract(self):
        _, sigs = daily_check.check_source_conflicts(base_with([FREQ_CONFLICT]), {}, TODAY)
        self.assertTrue(all(isinstance(v, int) and not isinstance(v, bool) for v in sigs.values()))
        json.dumps({"source_conflict": sigs})     # 可序列化


FREQ_FUNCS = ("_record_freq_conflict", "_sitca_frequency", "detect_div_freq")


class _FakeOfficial:
    """official_frequency 替身：只回固定的 SITCA 頻率（不解析 HTML、不連網）。"""

    def __init__(self, frequencies):
        self.frequencies = frequencies

    def sitca_policy(self, code, name, st, today):
        freq = self.frequencies.get(code)
        if not freq:
            return "absent", None, "SITCA 月報沒有 %s" % code
        return "verified", freq, {"kind": fp.SITCA_SOURCE, "code": code, "frequency": freq,
                                  "report_month": st.get("report_month"),
                                  "url": "https://www.sitca.org.tw/example"}


class _FakePolicy:
    """frequency_policy 替身：常數照抄真的模組，人工確認表可指定（用來重現修正前狀態）。"""

    MANUAL_SOURCE = fp.MANUAL_SOURCE
    SITCA_SOURCE = fp.SITCA_SOURCE
    TPEX_SOURCE = fp.TPEX_SOURCE
    TWSE_SOURCE = fp.TWSE_SOURCE
    DIVIDEND_INFO_SOURCE = fp.DIVIDEND_INFO_SOURCE
    DIVIDEND_INFO_EVIDENCE_SOURCE = fp.DIVIDEND_INFO_EVIDENCE_SOURCE
    LEGACY_SOURCE = fp.LEGACY_SOURCE
    UNRESOLVED_SOURCE = fp.UNRESOLVED_SOURCE
    PENDING = fp.PENDING

    def __init__(self, manual):
        self.manual = manual

    def manual_frequency(self, code):
        row = self.manual.get(code)
        return dict(row) if row else None


def load_detect(manual=None, legacy=None, sitca=None):
    """抽出 fetch_etf 的三個實際函式，回傳可呼叫的命名空間（含 _FREQ_CONFLICTS）。"""
    tree = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8"))
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in FREQ_FUNCS]
    assert {n.name for n in body} == set(FREQ_FUNCS), "fetch_etf.py 找不到預期的函式"

    ns = {
        "_freq_policy": _FakePolicy(manual or {}),
        "_official": _FakeOfficial(sitca or {}),
        "_SITCA": {"report_month": "202610", "updated": "2026-11-13",
                   "url": "https://www.sitca.org.tw/ROC/SITCA_ETF/etf_statement2.aspx?txtR1=0&txtYM=202610",
                   "sha256": "a" * 64, "rows": {}},
        "_TODAY_TW": TODAY,
        "_CONFIRMED_FREQ": {},
        "_EVIDENCE_FREQ": {},
        "DIV_FREQ": dict(legacy or {}),
        "_FREQ_CONFLICTS": [],
        "_FREQ_STATS": {"manual": 0, "dividend_info": 0, "sitca": 0, "tpex_requests": 0,
                        "twse_requests": 0, "unresolved": 0, "pending": []},
        "_TPEX_FREQ_BUDGET": 0,
        "_TWSE_FREQ_BUDGET": 0,
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns


class FetchDetectConflictTest(unittest.TestCase):
    def test_0053_conflict_recorded_and_value_not_overwritten(self):
        """SITCA 202610 仍寫 0053 年配（修約前舊資訊）→ 保留人工確認的「不配息」並記錄衝突。"""
        ns = load_detect(manual={"0053": fp.manual_frequency("0053")},
                         legacy={"0053": "不配息"}, sitca={"0053": "年配"})
        src, freq, _ = ns["detect_div_freq"]("0053", "元大科技市值")
        self.assertEqual((src, freq), (fp.MANUAL_SOURCE, "不配息"))
        self.assertEqual(len(ns["_FREQ_CONFLICTS"]), 1)
        c = ns["_FREQ_CONFLICTS"][0]
        self.assertEqual((c["code"], c["chosen"], c["other"]), ("0053", "不配息", "年配"))
        self.assertEqual((c["chosen_source"], c["other_source"]), (fp.MANUAL_SOURCE, fp.SITCA_SOURCE))
        self.assertEqual(ns["_FREQ_STATS"]["manual"], 1)

    def test_00985a_with_current_sitca_has_no_conflict(self):
        """SITCA 202610 對 00985A 已是半年配，與人工確認一致 → 不該再產生衝突。"""
        ns = load_detect(manual={"00985A": fp.manual_frequency("00985A")},
                         legacy={"00985A": "半年配"}, sitca={"00985A": "半年配"})
        src, freq, _ = ns["detect_div_freq"]("00985A", "主動野村台灣50")
        self.assertEqual((src, freq), (fp.MANUAL_SOURCE, "半年配"))
        self.assertEqual(ns["_FREQ_CONFLICTS"], [])

    def test_00985a_stale_sitca_still_recorded_not_overwritten(self):
        """若 SITCA 之後仍回舊的「年配」，人工確認的半年配要保留、只記錄衝突。"""
        ns = load_detect(manual={"00985A": fp.manual_frequency("00985A")},
                         legacy={"00985A": "半年配"}, sitca={"00985A": "年配"})
        src, freq, _ = ns["detect_div_freq"]("00985A", "主動野村台灣50")
        self.assertEqual((src, freq), (fp.MANUAL_SOURCE, "半年配"))
        self.assertEqual(len(ns["_FREQ_CONFLICTS"]), 1)
        c = ns["_FREQ_CONFLICTS"][0]
        self.assertEqual((c["chosen"], c["other"]), ("半年配", "年配"))
        self.assertEqual(c["other_source"], fp.SITCA_SOURCE)

    def test_same_conflict_recorded_once(self):
        ns = load_detect(manual={"0053": fp.manual_frequency("0053")},
                         legacy={"0053": "不配息"}, sitca={"0053": "年配"})
        ns["detect_div_freq"]("0053", "元大科技市值")
        ns["detect_div_freq"]("0053", "元大科技市值")
        self.assertEqual(len(ns["_FREQ_CONFLICTS"]), 1)

    def test_baseline_two_conflicts_both_recorded(self):
        """修正前 _base（d1718141）實況：0053 與 00985A 兩筆都只記錄、不覆蓋，且都能進 TG 文字。

        0053：既有「不配息」vs SITCA「年配」。
        00985A：舊手動表「年配」vs SITCA「半年配」（本次已把人工確認表改成半年配而解除，
        這個測試把當時的輸入凍結起來，確認規則當下真的會記錄兩筆）。
        """
        ns = load_detect(manual={"0053": fp.manual_frequency("0053")},
                         legacy={"0053": "不配息", "00985A": "年配"},
                         sitca={"0053": "年配", "00985A": "半年配"})
        ns["detect_div_freq"]("0053", "元大科技市值")
        ns["detect_div_freq"]("00985A", "主動野村台灣50")
        rows = {c["code"]: c for c in ns["_FREQ_CONFLICTS"]}
        self.assertEqual(set(rows), {"0053", "00985A"})
        self.assertEqual((rows["0053"]["chosen"], rows["0053"]["other"]), ("不配息", "年配"))
        self.assertEqual((rows["00985A"]["chosen"], rows["00985A"]["other"]), ("年配", "半年配"))

        # 兩筆都進 daily_check 的 TG 文字（只產生字串，這裡不會真的發送）
        base = {"fetch_sources": {"frequency_policy": {"conflicts": ns["_FREQ_CONFLICTS"]}}}
        lines, sigs = daily_check.check_source_conflicts(base, {}, TODAY)
        # 0053 這組已由 PO 2026-12-13 定案（CONFLICT_ACKED）→ 照樣記錄在 _FREQ_CONFLICTS，但不發 TG
        self.assertEqual(len(lines), 1)
        self.assertIn("00985A", lines[0])
        self.assertEqual(set(sigs), {"00985A"})
        self.assertTrue(all("未覆蓋" in s for s in lines))


if __name__ == "__main__":
    unittest.main()
