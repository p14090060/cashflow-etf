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


if __name__ == "__main__":
    unittest.main(verbosity=2)
