"""盤中行情連續 2 次缺漏 → TG（PO 2026-12-08 核准）。回放 2026-09-15～12-08 全部 2809 版：只在 12-04、12-08 09:10 各發一次，兩次都是真斷線。"""
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import intraday_notify as N


def mk(updated, n_stale, n=30, halt=None):
    day = updated[:10]
    etfs = []
    for i in range(n):
        e = {"code": f"C{i:03d}", "price": 10.0, "quote_src": "MIS", "quote_date": day}
        if i < n_stale:
            e.update(quote_src="TWSE_MI_INDEX", quote_date="2026-12-07")
        etfs.append(e)
    if halt:
        etfs.append({"code": "0053", "price": 25.0, "quote_src": "TWSE_MI_INDEX", "quote_date": "2026-12-01",
                     "trading_halt": halt})
    return {"updated": updated, "etfs": etfs}


class T(unittest.TestCase):
    def test_second_consecutive_run_alerts_once(self):
        a = mk("2026-12-08 09:01", 20); b = mk("2026-12-08 09:10", 20); c = mk("2026-12-08 09:20", 20)
        self.assertIsNone(N.mis_stale_alert([a]))                 # 第 1 次：不發
        msg = N.mis_stale_alert([b, a, mk("2026-12-07 13:30", 0)])
        self.assertIn("20 檔", msg); self.assertIn("2026-12-08 09:01 起", msg)
        self.assertIsNone(N.mis_stale_alert([c, b, a]))           # 第 3 次：同一段斷線不重複

    def test_below_threshold_or_single_blip_silent(self):
        self.assertIsNone(N.mis_stale_alert([mk("2026-12-08 09:10", 9), mk("2026-12-08 09:01", 20)]))
        self.assertIsNone(N.mis_stale_alert([mk("2026-12-08 09:10", 20), mk("2026-12-08 09:01", 0)]))

    def test_previous_day_or_out_of_session_not_consecutive(self):
        self.assertIsNone(N.mis_stale_alert([mk("2026-12-08 09:01", 20), mk("2026-12-07 13:30", 20)]))
        self.assertIsNone(N.mis_stale_alert([mk("2026-12-08 13:35", 20), mk("2026-12-08 13:30", 20)]))
        self.assertIsNone(N.mis_stale_alert([mk("2026-12-08 08:55", 20), mk("2026-12-08 08:45", 20)]))

    def test_halted_and_old_format_not_counted(self):
        halt = {"from": "2026-12-02", "resume": "2026-12-09"}
        self.assertEqual(N.stale_codes(mk("2026-12-08 09:10", 0, halt=halt))[1], [])
        self.assertEqual(N.stale_codes(mk("2026-12-09 09:10", 0, halt=halt))[1], ["0053"])   # 復牌日起要算
        old = {"updated": "2026-10-01 09:10", "etfs": [{"code": "0050", "price": 1.0}]}
        self.assertEqual(N.stale_codes(old), (None, []))
        self.assertEqual(N.stale_codes({"updated": "2026-12-08 09:10", "is_holiday": True, "etfs": []}), (None, []))

    def test_main_sends_and_reports_failure(self):
        hist = [mk("2026-12-08 09:10", 20), mk("2026-12-08 09:01", 20), mk("2026-12-07 13:30", 0)]
        sent = []
        with patch.object(N, "published_history", lambda n=3: hist), \
             patch.object(N.json, "load", lambda f: hist[0]), \
             patch.object(N, "notify", lambda m: sent.append(m) or False):
            self.assertEqual(N.main(), 1)                         # 該送沒送成 → step 紅
        self.assertEqual(len(sent), 1)
        with patch.object(N, "published_history", lambda n=3: hist), \
             patch.object(N.json, "load", lambda f: mk("2026-12-08 09:10", 0)), \
             patch.object(N, "notify", lambda m: sent.append(m) or True):
            self.assertEqual(N.main(), 0)
        self.assertEqual(len(sent), 1)                            # 沒缺漏不讀歷史、不發


def fz(updated, n_frozen, frozen_time, n=60):
    m = mk(updated, 0, n)
    for i, e in enumerate(m["etfs"]):
        e["mis_time"] = frozen_time if i < n_frozen else updated[11:]
    return m


class Frozen(unittest.TestCase):
    """報價日期是今天、時間卻停住：原本的日期比對會記為 0 檔。"""

    def test_date_check_misses_but_frozen_alerts_once(self):
        a = fz("2026-12-23 10:35", 50, "10:10"); b = fz("2026-12-23 10:45", 50, "10:10")
        c = fz("2026-12-23 10:55", 50, "10:10")
        self.assertIsNone(N.mis_stale_alert([b, a]))              # 舊規則看不到
        self.assertIsNone(N.mis_frozen_alert([a]))                # 第 1 次：不發
        msg = N.mis_frozen_alert([b, a, fz("2026-12-23 10:25", 0, "10:10")])
        self.assertIn("50 檔", msg); self.assertIn("2026-12-23 10:35 起", msg)
        self.assertIsNone(N.mis_frozen_alert([c, b, a]))          # 第 3 次：不重複

    def test_thresholds_and_silence(self):
        ok = fz("2026-12-23 10:45", 40, "10:25")
        self.assertEqual(len(N.frozen_codes(ok)[1]), 40)          # 剛好 20 分鐘：算
        self.assertEqual(N.frozen_codes(fz("2026-12-23 10:44", 40, "10:25"))[1], [])   # 19 分鐘：不算
        prev = fz("2026-12-23 10:35", 40, "10:10")
        self.assertIsNotNone(N.mis_frozen_alert([ok, prev]))
        self.assertIsNone(N.mis_frozen_alert([fz("2026-12-23 10:45", 39, "10:10"), prev]))   # 39 檔：不發
        self.assertIsNone(N.mis_frozen_alert([ok, fz("2026-12-23 10:35", 0, "10:10")]))      # 只有一次：不發
        self.assertIsNone(N.mis_frozen_alert([ok, fz("2026-12-22 13:30", 50, "12:00")]))     # 跨日不算連續

    def test_bad_time_out_of_session_and_other_source_ignored(self):
        for t in ("", None, "--", "10:xx"):
            self.assertEqual(N.frozen_codes(fz("2026-12-23 10:45", 50, t))[1], [])
        self.assertEqual(N.frozen_codes(fz("2026-12-23 14:49", 50, "13:30")), (None, []))
        m = mk("2026-12-23 10:45", 50, 60)                        # 不是當日 MIS：歸舊規則，不重複計
        for e in m["etfs"]:
            e["mis_time"] = "09:05" if e["quote_src"] != "MIS" else "10:45"
        self.assertEqual(N.frozen_codes(m)[1], [])

    def test_main_sends_frozen(self):
        hist = [fz("2026-12-23 10:45", 50, "10:10"), fz("2026-12-23 10:35", 50, "10:10")]
        for ok, rc in ((True, 0), (False, 1)):
            sent = []
            with patch.object(N, "published_history", lambda n=3: hist), \
                 patch.object(N.json, "load", lambda f: hist[0]), \
                 patch.object(N, "notify", lambda m: sent.append(m) or ok):
                self.assertEqual(N.main(), rc)
            self.assertEqual(len(sent), 1); self.assertIn("停住", sent[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
