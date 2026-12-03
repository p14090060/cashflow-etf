"""0053 元大科技市值 1 拆 8 已核拆分事件登記（2026-12-03 PO 核准；全離線）。

背景：0053 受益人會議通過分割＋不配息，12-01 為分割前最後交易日、12-02～12-07 暫停交易、12-08 恢復交易。
price_unit.EVENTS 原本只有 00662；未登記時 0053 復牌後的混尺度歷史不受保護（訊號／MA／報酬直接算錯）。

執行：python tests/test_split_0053.py
"""
import datetime as dt, json, re, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import price_unit as P      # noqa: E402
import twse_history as T    # noqa: E402
import json_safe as J       # noqa: E402

HALT, RESUME = dt.date(2026, 12, 2), dt.date(2026, 12, 8)


def window(pre=214.75, post=26.85, end=dt.date(2026, 12, 10)):
    """一年官方日線：拆分前約 215、停牌期間無列、復牌起約 27。"""
    rows, d = [], dt.date(2025, 12, 10)
    while d <= end:
        if d.weekday() < 5 and not (HALT <= d < RESUME):
            rows.append((d, pre if d < RESUME else post, 1000.0))
        d += dt.timedelta(days=1)
    return rows


class Event0053(unittest.TestCase):
    def test_registered_event(self):
        self.assertEqual(T.split_event("0053"),
                         {"code": "0053", "ratio": 8, "halt_from": HALT, "resume": RESUME})

    def test_00662_unchanged(self):
        self.assertEqual(T.split_event("00662"),
                         {"code": "00662", "ratio": 5, "halt_from": dt.date(2026, 11, 11), "resume": dt.date(2026, 11, 17)})

    def test_pinned_event_rejects_wrong_ratio(self):
        bad = dict(T.split_event("0053"), ratio=7)
        with self.assertRaises(T.Unusable):
            T.pinned_event(bad, "0053")

    def test_sources_present(self):
        src = P.EVENTS["0053"]["sources"]
        self.assertTrue(src and all(s["url"].startswith("https://") for s in src))

    def test_event_window(self):
        self.assertFalse(P.event_active("0053", "2026-12-01"))
        self.assertTrue(P.event_active("0053", "2026-12-02"))
        self.assertTrue(P.event_active("0053", "2026-12-08"))

    def test_split_normalize_continuous(self):
        out = T.split_normalize(window(), [], T.split_event("0053"), dt.date(2026, 12, 10))
        pre = [c for d, c, _ in out if d < RESUME]
        self.assertAlmostEqual(pre[-1], 214.75 / 8)
        self.assertIsNone(P.history_unit_break(out))

    def test_split_normalize_rejects_row_during_halt(self):
        w = sorted(window() + [(dt.date(2026, 12, 3), 214.75, 10.0)])
        with self.assertRaises(T.Unusable):
            T.split_normalize(w, [], T.split_event("0053"), dt.date(2026, 12, 10))

    def test_split_normalize_before_resume_not_used(self):
        with self.assertRaises(T.Unusable):
            T.split_normalize(window(end=dt.date(2026, 12, 1)), [], T.split_event("0053"), dt.date(2026, 12, 5))

    def test_base_problem_mixed_units_flagged(self):
        rows = window()
        ma60 = sum(c for _, c, _ in rows[-60:]) / 60
        bad, brk = P.base_problem("0053", rows, 26.85, ma60, as_of="2026-12-10")
        self.assertTrue(bad)
        self.assertEqual(brk, RESUME)

    def test_base_problem_quiet_before_resume(self):
        rows = window(end=dt.date(2026, 12, 1))
        self.assertEqual(P.base_problem("0053", rows, 214.75, 214.75, as_of="2026-12-04"), (False, None))

    def test_existing_official_history_still_valid(self):
        """0053 沒有一般保存條目（已核事件代號不得有 window 條目），現有保存檔照樣通過契約。"""
        doc = json.loads((ROOT / "data" / "_official_history.json").read_text(encoding="utf-8"))
        self.assertNotIn("0053", doc["etfs"])
        T.validate_history_doc(doc, today=dt.date(2026, 12, 3))
        J.validate_official_history(doc)

    def test_current_market_and_base_still_valid(self):
        for name, fn in (("_base.json", J.validate_base), ("market.json", J.validate_market)):
            fn(json.loads((ROOT / "data" / name).read_text(encoding="utf-8")))

    def test_div_freq_no_dividend(self):
        src = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
        self.assertRegex(src, r'"0053"\s*:\s*"不配息"')
        self.assertNotRegex(src, r'"0053"\s*:\s*"年配"')


if __name__ == "__main__":
    unittest.main(verbosity=2)
