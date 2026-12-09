"""全量到期但整輪額度不足 → 延後全量、沿用保存原文（PO 2026-12-09 核准；全離線）。

事故：00972 野村日本動能高息 Yahoo 歷史 2025-09-16 缺值被拒，改走 TWSE 官方歷史。保存條目
full_verified 2026-12-02，12-09 起滿 7 日 → 全量 15 GET；排在後面的新上市 00420A／009833／009835
每輪先保留 13 → 「整輪已用 4＋保留 13＋本檔預估 15 > 30」，00972 每輪 queued、指標全 null。
保存的 12 個月原文都還通過 SHA256＋原文驗證，只差全量到期。

修正：維護條目只因全量到期而超額時，距上次全量 < 30 日內可延後全量：沿用保存原文，
只現抓商品頁／配息清單／當月（00972＝3 GET）；保存條目 full_verified 維持原日期，下輪額度夠就照常全量。
整輪 30／單基金 15 上限不變；拆分通道不適用。

執行：python tests/test_history_defer_full.py
"""
import ast, datetime as dt, json, math, sys, types, unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import twse_history as T     # noqa: E402

CODE, NAME = "00972", "野村日本動能高息"
SAVED = json.loads((ROOT / "tests/fixtures/official_history_00972_20261209.json").read_text(encoding="utf-8"))
END = dt.date(2026, 12, 8)
D = lambda day: dt.date(2026, 12, day)


class Deferrable(unittest.TestCase):
    def test_fixture_is_the_incident_entry(self):
        self.assertEqual((SAVED["name"], SAVED["full_verified"], len(SAVED["months"])), (NAME, "2026-12-02", 12))

    def test_window(self):
        self.assertFalse(T.full_deferrable(SAVED, D(8)))                 # 6 日：尚未到期，不需延後
        self.assertTrue(T.full_deferrable(SAVED, D(9)))                  # 7 日：到期 → 可延後
        self.assertTrue(T.full_deferrable(SAVED, dt.date(2026, 12, 31)))  # 29 日
        self.assertFalse(T.full_deferrable(SAVED, dt.date(2027, 1, 1)))   # 30 日：不再延後
        self.assertFalse(T.full_deferrable(dict(SAVED, full_verified="2026-12-20"), D(9)))   # 未來日期
        self.assertFalse(T.full_deferrable(dict(SAVED, full_verified="bad"), D(9)))
        self.assertFalse(T.full_deferrable(None, D(9)))

    def test_estimate(self):
        self.assertEqual(T.estimate_requests(CODE, NAME, D(9), END, saved=SAVED), 15)              # 原行為不變
        self.assertEqual(T.estimate_requests(CODE, NAME, D(9), END, saved=SAVED, defer_full=True), 3)
        late = dt.date(2027, 1, 1)                                           # 30 日：不延後，與原行為相同（全部現抓）
        self.assertEqual(T.estimate_requests(CODE, NAME, late, END, saved=SAVED, defer_full=True),
                         T.estimate_requests(CODE, NAME, late, END, saved=SAVED))
        self.assertEqual(T.estimate_requests(CODE, "別的名字", D(9), END, saved=SAVED, defer_full=True), 15)

    def test_estimate_split_not_deferred(self):
        self.assertEqual(T.estimate_requests(CODE, NAME, D(9), END, saved=SAVED, split={"x": 1}, defer_full=True), 15)


class FetchDeferred(unittest.TestCase):
    """build_history／verify_no_splits 換成直通，只核請求計畫與保存條目。"""

    def setUp(self):
        self._orig = T.build_history, T.verify_no_splits
        def fake_build(months, *a, **k):
            self.months = months
            h = pd.DataFrame({"Close": [1.0]})
            h.attrs["twse_history"] = {"first": "a", "last": "b", "cash_events": []}
            return h
        T.build_history, T.verify_no_splits = fake_build, (lambda *a, **k: None)

    def tearDown(self):
        T.build_history, T.verify_no_splits = self._orig

    def run_fetch(self, today, defer):
        calls = []
        def get(url):
            calls.append(url)
            return b"{}"
        h = T.fetch_history(CODE, NAME, today, END, 22.37, get=get, saved=SAVED, defer_full=defer)
        return calls, h.attrs["twse_history"]["retain"]

    def test_deferred_only_profile_dividends_current_month(self):
        calls, ret = self.run_fetch(D(9), True)
        self.assertEqual(len(calls), 3)
        self.assertIn("etfInfo/00972", calls[0])
        self.assertIn("dividendList", calls[1])
        self.assertIn("date=20261201", calls[2])
        self.assertFalse(ret["full"])
        self.assertIn("延後全量", ret["why"])
        self.assertEqual(len(ret["reused"]), 12)
        self.assertEqual(ret["entry"]["full_verified"], "2026-12-02")      # 不刷新 → 下輪仍到期
        self.assertEqual(ret["entry"]["months"], SAVED["months"])          # 保存原文原樣保留

    def test_without_defer_still_full(self):
        calls, ret = self.run_fetch(D(9), False)
        self.assertEqual(len(calls), 15)
        self.assertTrue(ret["full"])
        self.assertEqual(ret["entry"]["full_verified"], "2026-12-09")

    def test_defer_expired_falls_back_to_full(self):
        late = dict(SAVED, full_verified="2026-11-08")                      # 31 日
        calls = []
        def get(url):
            calls.append(url)
            return b"{}"
        h = T.fetch_history(CODE, NAME, D(9), END, 22.37, get=get, saved=late, defer_full=True)
        self.assertEqual(len(calls), 15)
        self.assertTrue(h.attrs["twse_history"]["retain"]["full"])


# ── fetch_etf._general_allow（ast 抽出實際函式，外部依賴假造；比照 tests/test_split_slots.py）──
SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)


def const(name):
    for n in TREE.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Tuple) and name in [e.id for e in t.elts]:
                    return ast.literal_eval(n.value)[[e.id for e in t.elts].index(name)]
    raise KeyError(name)


def load(saved_map, est_map, used, today=D(9)):
    ns = {"datetime": dt, "math": math, "json": json, "Path": Path, "TWO_CODES": set(), "HIST_SEEN": set(),
          "ALL_ETFS": [(c, c) for c in est_map], "TWSE_GET_USED": used, "TWSE_GET_CAP": const("TWSE_GET_CAP"),
          "TWSE_FUND_CAP": const("TWSE_FUND_CAP"), "_DEFER_FULL": set(), "_EST": {}, "_GENERAL_PLAN": [],
          "_split_reserve": lambda: 0, "_general_saved": lambda: saved_map, "_hist_today": lambda: today,
          "_gen_window": lambda c, end: None, "_gen_est": lambda c, name, end: est_map[c],
          "_general_waits_for": lambda c, end: False}
    body = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "_general_allow"]
    assert len(body) == 1
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns


class GeneralAllow(unittest.TestCase):
    """事故重現：已用 4、後面三檔維護條目各保留（合計 13），00972 全量 15 → 32 > 30。"""

    def setUp(self):
        self._mod = sys.modules.get("twse_history")
        sys.modules["twse_history"] = T

    def tearDown(self):
        if self._mod is None:
            sys.modules.pop("twse_history", None)
        else:
            sys.modules["twse_history"] = self._mod

    def incident(self, used=4, today=D(9), saved=SAVED):
        others = {"009833": 5, "009835": 4, "00420A": 4}                    # 合計保留 13
        sm = {"00972": saved, **{c: {"x": 1} for c in others}}
        return load(sm, {"00972": 15, **others}, used, today)

    def test_incident_now_allowed_with_3(self):
        ns = self.incident()
        self.assertEqual(ns["_general_allow"]("00972", NAME, END), (True, "", 3))
        self.assertEqual(ns["_DEFER_FULL"], {"00972"})

    def test_budget_still_enforced(self):
        ns = self.incident(used=15)                                         # 15＋13＋3 = 31 > 30
        ok, why, est = ns["_general_allow"]("00972", NAME, END)
        self.assertFalse(ok)
        self.assertEqual(est, 15)
        self.assertIn("整輪已用 15＋保留 13＋本檔預估 15 > 30", why)
        self.assertEqual(ns["_DEFER_FULL"], set())

    def test_full_preferred_when_budget_allows(self):
        ns = self.incident(used=0)                                          # 0＋13＋15 = 28 ≤ 30 → 照常全量
        self.assertEqual(ns["_general_allow"]("00972", NAME, END), (True, "", 15))
        self.assertEqual(ns["_DEFER_FULL"], set())

    def test_no_defer_after_30_days(self):
        ns = self.incident(today=dt.date(2027, 1, 1))
        self.assertFalse(ns["_general_allow"]("00972", NAME, END)[0])

    def test_cold_check_not_deferred(self):
        ns = load({"009833": {"x": 1}}, {"00972": 15, "009833": 13}, 4)    # 00972 沒有保存條目
        self.assertFalse(ns["_general_allow"]("00972", NAME, END)[0])
        self.assertEqual(ns["_DEFER_FULL"], set())

    def test_caller_passes_flag(self):
        self.assertIn("defer_full=code in _DEFER_FULL", SRC)


if __name__ == "__main__":
    unittest.main(verbosity=2)
