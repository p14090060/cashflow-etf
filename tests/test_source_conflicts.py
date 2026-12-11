# -*- coding: utf-8 -*-
"""第 3 批：來源不一致 → TG 通知（只提醒、不覆蓋）的演練測試。

不連網、不真的發 Telegram：直接呼叫 daily_check.check_source_conflicts 檢查訊息內容與
同日去重簽章；另外確認它不會改動 _base 的內容（不覆蓋）。
"""
import copy
import datetime
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import daily_check  # noqa: E402

TODAY = datetime.date(2026, 12, 12)


def base_with(conflicts, aum=None):
    return {"fetch_sources": {
        "frequency_policy": {"conflicts": conflicts, "unresolved": 0, "pending": []},
        "aum_conflicts": aum or [],
    }}


FREQ_CONFLICT = {"code": "0053", "name": "元大科技市值", "chosen": "不配息",
                 "chosen_source": "legacy_manual", "other": "年配", "other_source": "sitca_etf_statement"}
AUM_CONFLICT = {"code": "0050", "mis_scale": 1101000000000, "emega_scale": 1000000000000,
                "diff_pct": 10.1, "kept": "mis_all_etf"}


class SourceConflictNoticeTest(unittest.TestCase):
    def test_frequency_conflict_message_keeps_original_value(self):
        base = base_with([FREQ_CONFLICT])
        before = copy.deepcopy(base)
        lines, sigs = daily_check.check_source_conflicts(base, {}, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("0053", lines[0])
        self.assertIn("保留 不配息", lines[0])
        self.assertIn("另有 年配", lines[0])
        self.assertIn("未覆蓋", lines[0])
        self.assertIn("0053", sigs)
        self.assertEqual(base, before)            # 只提醒，不改資料

    def test_aum_conflict_message(self):
        lines, sigs = daily_check.check_source_conflicts(base_with([], [AUM_CONFLICT]), {}, TODAY)
        self.assertEqual(len(lines), 1)
        self.assertIn("規模 0050", lines[0])
        self.assertIn("11010.0 億", lines[0])
        self.assertIn("10000.0 億", lines[0])
        self.assertIn("10.10%", lines[0])
        self.assertEqual(list(sigs), ["0050"])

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


if __name__ == "__main__":
    unittest.main()
