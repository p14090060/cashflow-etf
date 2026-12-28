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
        """加入 0053 事件後，現有保存檔照樣通過契約（0053 日後若有保存，只能是拆分條目、事件須逐欄一致）。"""
        doc = json.loads((ROOT / "data" / "_official_history.json").read_text(encoding="utf-8"))
        if "0053" in doc["etfs"]:
            self.assertNotIn("window", doc["etfs"]["0053"])
        T.validate_history_doc(doc, today=dt.date.today())
        J.validate_official_history(doc)

    def test_div_freq_no_dividend(self):
        src = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
        self.assertRegex(src, r'"0053"\s*:\s*"不配息"')
        self.assertNotRegex(src, r'"0053"\s*:\s*"年配"')


SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")


def published(**kw):
    """2026-12-28 09:02 已發布的 0053（官方重建成功）；hist_date 欄位由 #105 起寫出。"""
    e = {"code": "0053", "name": "元大科技市值", "price": 24.42, "ma60": 27.81, "ma20": 24.67, "low52": 17.49,
         "high52": 32.89, "rsi": 45.4, "ret5d": -1.09, "ret1m": 1.0, "ret1y": 39.2,
         "ret_months": [-0.4, -0.7, 2.7, 1.1, -16.3, 1.0], "new_listing": False, "avg_vol": 7894036.05,
         "cur_vol": 3022207.0, "vol_ratio": 0.38, "heat": 39.26, "score_cont": 6, "signal": "fair", "maD": -12.2,
         "hist_date": "2026-12-24", "price_prev": 23.81}
    e.update(kw)
    return e


def mixed(**kw):
    """2026-12-28 15:04 那輪：重建逾時，本輪列是混尺度歷史算出來的。"""
    e = published(price=24.4, ma60=185.57, ma20=86.62, low52=23.04, high52=263.1, price_date="2026-12-28")
    e.update(kw)
    return e


class CarryOnTemporaryFailure(unittest.TestCase):
    def carry(self, prev, row=None, end="2026-12-28"):
        return P.carry_indicators(prev, row or mixed(), end)

    def test_temporary_failure_classification(self):
        F = T.FetchFailed
        self.assertTrue(P.temporary_failure(F("商品頁", "network", reason="TimeoutError")))
        self.assertTrue(P.temporary_failure(F("商品頁", "http_status", status=503)))
        for ex in (F("商品頁", "rejected"), F("驗證", "rejected"), F("商品頁", "http_status", status=307),
                   F("商品頁", "http_status", status=404), F("月報2026-12", "budget"), F("商品頁", "response"),
                   T.Unusable("x"), ValueError("x")):
            self.assertFalse(P.temporary_failure(ex), ex)

    def test_carries_last_rebuilt_indicators(self):
        got, _ = self.carry(published())
        self.assertEqual((got["ma60"], got["ma20"], got["ret1y"], got["hist_date"]), (27.81, 24.67, 39.2, "2026-12-24"))
        self.assertNotIn("price", got)
        self.assertNotIn("price_date", got)

    def test_range_includes_current_price(self):
        got, _ = self.carry(published(), mixed(price=17.0))
        self.assertEqual((got["low52"], got["high52"]), (17.0, 32.89))

    def test_refuses(self):
        bad = {"缺上一份": None, "名稱不同": published(name="別檔"), "代號不同": published(code="00662"),
               "上一份待確認": published(price_unit_status="unverified"),
               "歷史不足": published(indicator_status="insufficient_history"),
               "沒有歷史末日": published(hist_date=None), "末日在未來": published(hist_date="2026-12-29"),
               "超過期限": published(hist_date="2026-12-23"), "指標缺值": published(ma60=None),
               "RSI 缺值": published(rsi=None), "單位不同": published(price=195.0, ma60=222.0, ma20=197.0)}
        for why, prev in bad.items():
            self.assertIsNone(self.carry(prev)[0], why)
        self.assertIsNone(self.carry(published(hist_date="2026-12-07"), end="2026-12-09")[0], "復牌前")
        self.assertIsNone(self.carry(published(code="0050"), mixed(code="0050"))[0], "非已核事件")

    def test_repeated_carry_does_not_extend_deadline(self):
        first, _ = self.carry(published())
        self.assertIsNone(self.carry(dict(published(), **first), end="2026-12-29")[0])

    def run_unit_block(self, temp_fail, prev):
        """抽出 fetch_etf 迴圈內「單位待確認／沿用」那段實際程式執行。"""
        import ast
        tree = ast.parse(SRC)
        loop = next(n for n in tree.body if isinstance(n, ast.For) and "_HIST_SPLITS[code]" in ast.unparse(n))
        body = next(n for n in loop.body if isinstance(n, ast.Try)).body
        i = next(k for k, n in enumerate(body) if ast.unparse(n).startswith("_carry = None"))
        fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("calc_signal", "is_bond_etf", "is_high_div")]
        ns = {"_price_unit": P, "code": "0053", "name": "元大科技市值", "price": 24.4, "yld": 0.0, "signal": "cheap",
              "results": [mixed()], "_unit_bad": True, "_unit_brk": RESUME, "_hist_end_iso": "2026-12-28",
              "_SPLIT_TEMP_FAIL": temp_fail, "_SPLIT_PREV": {"0053": prev}, "safe": lambda x: x, "HIGH_DIV_KEYWORDS": []}
        exec(compile(ast.Module(body=fns + body[i:i + 3], type_ignores=[]), "fetch_etf.py", "exec"), ns)
        return ns["results"][0]

    def test_fetch_etf_carries_and_recomputes_signal(self):
        e = self.run_unit_block({"0053"}, published())
        self.assertNotIn("price_unit_status", e)
        self.assertEqual((e["price"], e["price_date"], e["ma60"], e["maD"], e["signal"]),
                         (24.4, "2026-12-28", 27.81, -12.3, "fair"))
        self.assertFalse(P.market_problem(dict(e), e, "2026-12-28"))

    def test_fetch_etf_still_unverified_otherwise(self):
        for fail, prev in ((set(), published()), ({"0053"}, published(hist_date="2026-12-01"))):
            e = self.run_unit_block(fail, prev)
            self.assertEqual((e["price_unit_status"], e["signal"], e["rsi"]), ("unverified", None, None))
            J._check_price_unit("0053", e, market=False)


if __name__ == "__main__":
    unittest.main(verbosity=2)
