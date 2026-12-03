"""拆分通道每輪名額 1 → SPLIT_SLOTS（2）（2026-12-03 PO 核准；全離線）。

背景：DEC01 R1 拆分通道每輪只能重建一檔。00662（1拆5）每輪都在用；0053（1拆8，12-08 復牌）在池中排在
00662 前面，會先占走名額 → 00662 長期退回「待確認」（指標 null）。改成每輪最多 2 檔，每檔 ≤15 GET、整輪 ≤30 GET 不變。

fetch_etf.py 是頂層直接執行的腳本，這裡比照 tests/test_pool.py 用 ast 抽出實際函式，外部依賴全部假造。
執行：python tests/test_split_slots.py
"""
import ast, datetime, math, sys, types, unittest
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)
FUNCS = ("_split_est", "_split_reserve", "_twse_split_rebuild")


def const(name):
    for n in TREE.body:
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return ast.literal_eval(n.value)
                if isinstance(t, ast.Tuple) and name in [e.id for e in t.elts]:
                    return ast.literal_eval(n.value)[[e.id for e in t.elts].index(name)]
    raise KeyError(name)


class FakePU:
    EVENTS = {"0053": {}, "00662": {}}

    @staticmethod
    def event_active(code, as_of=None):
        return True

    @staticmethod
    def base_problem(code, rows, price, ma60, as_of=None):
        return True, None                        # 兩檔 Yahoo 都是混尺度


class FakeTH(types.ModuleType):
    def __init__(self, est):
        super().__init__("twse_history")
        self.est, self.calls = est, []

    def split_event(self, code):
        return {"code": code}

    def estimate_requests(self, code, name, today, end, saved=None, split=None, listing=None):
        return self.est[code]

    def fetch_history(self, code, name, today, end, price, split=None, saved=None):
        self.calls.append(code)
        h = pd.DataFrame({"Close": [1.0]})
        h.attrs["twse_history"] = {"requests": self.est[code], "first": "a", "last": "b",
                                   "split": {"ratio": 2, "resume": "x", "adjusted_rows": 0}}
        return h


def load(est, pool=("0053", "00662"), used=0, seen=()):
    th = FakeTH(est)
    ns = {"datetime": datetime, "math": math, "_price_unit": FakePU, "TWO_CODES": set(),
          "_TWSE_PRICE_DATE": "20261208", "_TWSE_OFFICIAL_CLOSES": {c: 10.0 for c in pool},
          "_official_history_doc": lambda: {"etfs": {}}, "_hist_today": lambda: datetime.date(2026, 12, 8),
          "_twse_fail_diag": lambda *a: None, "_OH_NEW": {}, "ALL_ETFS": [(c, c) for c in pool],
          "HIST_SEEN": set(seen), "HIST_TWSE_SPLIT_USED": used, "TWSE_GET_USED": 0,
          "SPLIT_SLOTS": const("SPLIT_SLOTS"), "SPLIT_RESERVE": const("SPLIT_RESERVE"), "TWSE_GET_CAP": const("TWSE_GET_CAP")}
    body = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in FUNCS]
    assert len(body) == len(FUNCS)
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns, th


def hist():
    idx = pd.to_datetime(["2026-12-05", "2026-12-08"])
    return pd.DataFrame({"Close": [200.0, 25.0], "Volume": [1.0, 1.0]}, index=idx)


class SplitSlots(unittest.TestCase):
    def setUp(self):
        self._mod = sys.modules.get("twse_history")

    def tearDown(self):
        if self._mod is None:
            sys.modules.pop("twse_history", None)
        else:
            sys.modules["twse_history"] = self._mod

    def run_pool(self, est, codes=("0053", "00662")):
        ns, th = load(est, pool=codes)
        sys.modules["twse_history"] = th
        out = {}
        for c in codes:
            ns["HIST_SEEN"].add(c)
            out[c] = ns["_twse_split_rebuild"](c, c, hist())
        return ns, th, out

    def test_constants(self):
        self.assertEqual((const("SPLIT_SLOTS"), const("TWSE_GET_CAP"), const("TWSE_FUND_CAP")), (2, 30, 15))

    def test_both_rebuilt_same_run(self):
        ns, th, out = self.run_pool({"0053": 15, "00662": 3})
        self.assertEqual(th.calls, ["0053", "00662"])
        self.assertTrue(all(v is not None for v in out.values()))
        self.assertEqual((ns["HIST_TWSE_SPLIT_USED"], ns["TWSE_GET_USED"]), (2, 18))

    def test_third_split_still_refused(self):
        FakePU.EVENTS = {"0053": {}, "00662": {}, "00999": {}}
        try:
            ns, th, out = self.run_pool({"0053": 3, "00662": 3, "00999": 3}, codes=("0053", "00662", "00999"))
        finally:
            FakePU.EVENTS = {"0053": {}, "00662": {}}
        self.assertEqual(th.calls, ["0053", "00662"])
        self.assertIsNone(out["00999"])

    def test_run_cap_still_enforced(self):
        ns, th = load({"0053": 15, "00662": 15})
        sys.modules["twse_history"] = th
        ns["TWSE_GET_USED"] = 20                   # 一般通道已用 20：0053 預估 15 → 35 > 30，不得啟動
        self.assertIsNone(ns["_twse_split_rebuild"]("0053", "0053", hist()))
        self.assertEqual((th.calls, ns["HIST_TWSE_SPLIT_USED"]), ([], 0))

    def test_reserve_counts_pending_up_to_slots(self):
        ns, th = load({"0053": 15, "00662": 3})
        sys.modules["twse_history"] = th
        self.assertEqual(ns["_split_reserve"](), 18)          # 兩檔都還沒處理：15＋3
        ns["HIST_SEEN"].add("0053")
        self.assertEqual(ns["_split_reserve"](), 3)           # 0053 已處理：只剩 00662
        ns["HIST_SEEN"].add("00662")
        self.assertEqual(ns["_split_reserve"](), 0)

    def test_reserve_limited_by_remaining_slots(self):
        ns, th = load({"0053": 15, "00662": 3}, used=1)
        sys.modules["twse_history"] = th
        self.assertEqual(ns["_split_reserve"](), 15)          # 只剩 1 名額：保留預估最大的一檔
        ns["HIST_TWSE_SPLIT_USED"] = 2
        self.assertEqual(ns["_split_reserve"](), 0)

    def test_reserve_capped_and_fallback(self):
        ns, th = load({"0053": 40, "00662": 3})
        sys.modules["twse_history"] = th
        self.assertEqual(ns["_split_est"]("0053", "0053"), 15)   # 單檔保留上限 15
        ns["_TWSE_PRICE_DATE"] = None                            # 官方末日不明 → 保守保留 15
        self.assertEqual(ns["_split_est"]("00662", "00662"), 15)

    def test_otc_and_out_of_pool_not_reserved(self):
        ns, th = load({"0053": 15, "00662": 3}, pool=("0053",))
        sys.modules["twse_history"] = th
        ns["TWO_CODES"].add("0053")
        self.assertEqual(ns["_split_reserve"](), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
