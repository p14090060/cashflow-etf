"""ISIN 本輪不完整時，上市日退回已發布的官方歷史保存檔（全離線）。

事故（2026-12-11 09:00 fetch，run 48686516816）：上市／上櫃 ISIN 都「找不到 ETF 區段」。
00420A／009833／009835 已走官方上市以來日線，前一版 _base 條目不帶 listing_date →
「沒有可追溯的上市日」SKIP，_base 少 3 檔被 Gate 整批擋下。
它們的上市日在已發布的 data/_official_history.json（window.kind="listing"）裡本來就有。

執行：python tests/test_listing_fallback.py
"""
import ast, datetime, json, re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
INCIDENT = ("00420A", "009833", "009835")


def load(isin, markets_ok, prev_base, saved):
    ns = {"datetime": datetime, "re": re, "ISIN_LISTING_DATE": isin,
          "POOL_STATUS": {"markets_ok": markets_ok},
          "_prev_base_entry": prev_base.get, "_general_saved": lambda: saved}
    body = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in ("_listing_date", "_saved_listing")]
    assert len(body) == 2
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns["_listing_date"]


def published_saved():
    doc = json.loads((ROOT / "data" / "_official_history.json").read_text(encoding="utf-8"))
    return {c: e for c, e in (doc.get("etfs") or {}).items() if isinstance(e, dict) and "window" in e}


def published_prev_base():
    doc = json.loads((ROOT / "data" / "_base.json").read_text(encoding="utf-8"))
    return {e["code"]: e for e in doc.get("etfs") or [] if isinstance(e, dict)}


class ListingFallback(unittest.TestCase):
    def test_incident_replay(self):
        """事故當下：ISIN 0 市場成功、前一版 _base 沒有 listing_date → 改用保存檔上市日。"""
        saved, prev = published_saved(), published_prev_base()
        f = load({}, 0, prev, saved)
        for c in INCIDENT:
            if c not in saved or saved[c]["window"].get("kind") != "listing":
                self.skipTest("%s 已不在保存檔的上市日視窗（資料已更新）" % c)
            self.assertIsNone(prev.get(c, {}).get("listing_date"))
            self.assertEqual(f(c), saved[c]["window"]["listing"])

    def test_isin_complete_never_falls_back(self):
        saved = {"00420A": {"window": {"kind": "listing", "listing": "2026-11-19"}}}
        self.assertIsNone(load({}, 2, {}, saved)("00420A"))
        self.assertEqual(load({"00420A": "2026-11-20"}, 2, {}, saved)("00420A"), "2026-11-20")

    def test_isin_value_wins(self):
        saved = {"00420A": {"window": {"kind": "listing", "listing": "2026-11-19"}}}
        self.assertEqual(load({"00420A": "2026-11-20"}, 1, {}, saved)("00420A"), "2026-11-20")

    def test_prev_base_before_saved(self):
        saved = {"X": {"window": {"kind": "listing", "listing": "2026-11-19"}}}
        prev = {"X": {"listing_date": "2026-11-18"}}
        self.assertEqual(load({}, 1, prev, saved)("X"), "2026-11-18")

    def test_year_window_or_missing_gives_none(self):
        saved = {"Y": {"window": {"kind": "year"}}, "Z": {"window": "bad"}, "W": {}}
        f = load({}, 0, {}, saved)
        for c in ("Y", "Z", "W", "NONE"):
            self.assertIsNone(f(c))

    def test_invalid_saved_date_rejected(self):
        for bad in ("2026-13-01", "2026/11/19", "", None, 20261119):
            f = load({}, 0, {}, {"X": {"window": {"kind": "listing", "listing": bad}}})
            self.assertIsNone(f("X"), bad)

    def test_saved_load_error_is_none(self):
        def boom():
            raise RuntimeError("broken")
        ns = {"datetime": datetime, "re": re, "ISIN_LISTING_DATE": {}, "POOL_STATUS": {"markets_ok": 0},
              "_prev_base_entry": {}.get, "_general_saved": boom}
        body = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in ("_listing_date", "_saved_listing")]
        exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
        self.assertIsNone(ns["_listing_date"]("00420A"))


if __name__ == "__main__":
    unittest.main()
