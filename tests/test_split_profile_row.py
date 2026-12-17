"""0053 復牌後官方商品頁分割表列出已核事件（全離線，原件 fixture）。

事故：0053 1拆8（停牌 2026-12-02、復牌 12-08）。復牌後 TWSE 商品頁分割表出現
[2026/12/02, 分割, 2026/12/08, 8.00000000]，verify_split_profile 只接受「查無資料」→
「商品頁分割表有內容，無法與已核事件比對；不重建」→ 0053 自 12-08 起均線／訊號／報酬率全空（排行顯示「待確認」）。

修正：分割表恰好一列且逐欄等於 price_unit.EVENTS 已核事件 → 放行；其餘照舊拒用。
原件：tests/fixtures/twse_etfinfo_0053_20261217.html（2026-12-17 GET https://www.twse.com.tw/zh/ETFortune/etfInfo/0053，
sha256 35d408bf18ca64749661634014131957766572c8031b37401efe774b5f9ed6a8）

執行：python tests/test_split_profile_row.py
"""
import datetime as dt, hashlib, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import twse_history as T   # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "twse_etfinfo_0053_20261217.html"
CODE, NAME = "0053", "元大科技市值"
ROW = ["2026/12/02", "分割", "2026/12/08", "8.00000000"]


class SplitProfileRow(unittest.TestCase):
    def setUp(self):
        self.raw = FIX.read_bytes()
        self.ev = T.split_event(CODE)

    def test_fixture_intact(self):
        self.assertEqual(hashlib.sha256(self.raw).hexdigest(),
                         "35d408bf18ca64749661634014131957766572c8031b37401efe774b5f9ed6a8")
        splits, _ = T._profile_tables(self.raw, CODE, NAME)
        self.assertEqual(splits, [ROW])

    def test_official_page_accepted_for_pinned_event(self):
        payments = T.verify_split_profile(self.raw, CODE, NAME, self.ev)
        self.assertEqual(payments[0], ["2025/12/12", "3.0"])

    def test_matching_row_accepted(self):
        self.assertTrue(T._split_rows_match([ROW], self.ev))

    def test_mismatches_rejected(self):
        bad = [
            [["2026/12/03", "分割", "2026/12/08", "8.00000000"]],   # 停牌日不符
            [["2026/12/02", "分割", "2026/12/09", "8.00000000"]],   # 復牌日不符
            [["2026/12/02", "分割", "2026/12/08", "4.00000000"]],   # 比率不符
            [["2026/12/02", "反分割", "2026/12/08", "8.00000000"]],  # 種類不符
            [ROW, ROW],                                                # 多列
            [["2026/12/02", "分割", "2026/12/08"]],                    # 欄數不符
            [["115/12/02", "分割", "115/12/08", "8"]],                 # 格式不認得
            [["2026/12/02", "分割", "2026/12/08", "八"]],
            [],
        ]
        for rows in bad:
            self.assertFalse(T._split_rows_match(rows, self.ev), rows)

    def test_tampered_page_rejected(self):
        raw = self.raw.replace("8.00000000".encode(), "4.00000000".encode())
        with self.assertRaisesRegex(T.Unusable, "分割表有內容"):
            T.verify_split_profile(raw, CODE, NAME, self.ev)

    def test_no_split_path_still_rejects_rows(self):
        # 沒有已核事件的路徑（verify_no_splits）不受影響：有任何分割列一律拒用
        with self.assertRaisesRegex(T.Unusable, "分割紀錄存在"):
            T.verify_no_splits(self.raw, CODE, NAME)


if __name__ == "__main__":
    unittest.main()
