"""price_date 的值：官方收盤日優先（2026-12-27 PO item 7 選 C；全離線）。

背景：FinMind 整表要等晚上 20:00 才更新，白天輪的 price_date（歷史價來源最後一筆日期）
常比 TWSE 官方收盤日落後一天（例：twse_check=20261224、209 檔還寫 12-23）。PO 拍板：
本輪有該檔「有成交」的官方收盤證據（上市 TWSE MI_INDEX／上櫃 TPEx，報表日期已驗證）→
price_date 用官方收盤日，與 twse_price_check_date 一致；沒有官方收盤（no_trade＝官方確認
當日無成交、報表沒有該檔、官方來源整批失敗）→ 退回歷史價來源最後一筆日期，不可變空。

fetch_etf.py 是頂層直接執行的腳本，這裡比照 tests/test_split_slots.py 用 ast 抽出實際函式，
外部依賴全部假造。
執行：python tests/test_official_price_date.py
"""
import ast, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = (ROOT / "fetch_etf.py").read_text(encoding="utf-8")
TREE = ast.parse(SRC)


def load(twse_rows, tpex_rows):
    ns = {"_TWSE_OFFICIAL_ROWS": twse_rows, "_TPEX_OFFICIAL_ROWS": tpex_rows}
    body = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "_official_price_date"]
    assert len(body) == 1
    exec(compile(ast.Module(body=body, type_ignores=[]), "fetch_etf.py", "exec"), ns)
    return ns["_official_price_date"]


def traded(date, src="TWSE_MI_INDEX"):
    return {"date": date, "src": src, "status": "traded", "price": 10.0,
            "change_pt": 0.0, "prev_close": 10.0, "vol_shares": 100}


def no_trade(date, src="TWSE_MI_INDEX"):
    return {"date": date, "src": src, "status": "no_trade", "price": None,
            "change_pt": None, "prev_close": None, "vol_shares": 0}


class OfficialPriceDate(unittest.TestCase):
    def test_traded_uses_official_date(self):
        """有成交的官方收盤證據 → 官方收盤日（蓋過歷史價來源日）。"""
        f = load({"0050": traded("2026-12-24")}, {})
        self.assertEqual(f("0050", False, "2026-12-23"), "2026-12-24")

    def test_no_trade_falls_back(self):
        """官方確認當日無成交＝沒有官方收盤 → 退回歷史價來源日（price 也還是歷史價）。"""
        f = load({"0050": no_trade("2026-12-24")}, {})
        self.assertEqual(f("0050", False, "2026-12-23"), "2026-12-23")

    def test_missing_row_falls_back(self):
        """報表沒有該檔 → 退回歷史價來源日。"""
        f = load({}, {})
        self.assertEqual(f("0050", False, "2026-12-23"), "2026-12-23")

    def test_otc_uses_tpex_table(self):
        """上櫃檔看 TPEx 表；TPEx 表沒有該檔 → 退回（不拿 TWSE 表頂）。"""
        f = load({"0050": traded("2026-12-24")}, {"00990A": traded("2026-12-24", "TPEX_OTC")})
        self.assertEqual(f("00990A", True, "2026-12-23"), "2026-12-24")
        self.assertEqual(f("9999", True, "2026-12-23"), "2026-12-23")

    def test_listed_code_ignores_tpex_table(self):
        """上市檔（otc=False）只看 TWSE 表；TPEx 表有同代號也不看。"""
        f = load({}, {"0050": traded("2026-12-24", "TPEX_OTC")})
        self.assertEqual(f("0050", False, "2026-12-23"), "2026-12-23")

    def test_official_source_total_failure_never_empty(self):
        """官方來源整批失敗（TWSE／TPEx 表是空的）→ 全部退回歷史價來源日，price_date 不為空。"""
        f = load({}, {})
        got = f("0050", False, "2026-12-23")
        self.assertEqual(got, "2026-12-23")
        self.assertTrue(got)

    def test_row_without_date_falls_back(self):
        """證據列缺日期（防呆）→ 退回歷史價來源日，不丟例外、不回空。"""
        f = load({"0050": {"status": "traded", "price": 10.0}}, {})
        self.assertEqual(f("0050", False, "2026-12-23"), "2026-12-23")

    def test_loop_wires_helper(self):
        """主迴圈的 price_date 要真的接到這個函式。"""
        self.assertIn("price_date = _official_price_date(", SRC)


if __name__ == "__main__":
    unittest.main(verbosity=2)