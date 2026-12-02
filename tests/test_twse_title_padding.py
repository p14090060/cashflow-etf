"""009833 真月報標題（名稱後補半形空白）：一般／新上市路徑不得判成身分不符。封網、標題取自 2026-12-02 官方回應。"""
import datetime as dt, json, socket, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(OSError("network blocked by test"))
import twse_history as th   # noqa: E402

F = ["日期", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差", "成交筆數", "註記"]
ROW = ["115/11/19", "1,000", "10,000", "10.00", "10.10", "9.90", "10.00", "+0.00", "10", ""]


def raw(title):
    return json.dumps({"stat": "OK", "date": "20261101", "title": title, "fields": F, "data": [ROW], "total": 1}, ensure_ascii=False).encode()


M = dt.date(2026, 11, 1)


class T(unittest.TestCase):
    def test_padded_title_general_path(self):
        rows, _ = th.parse_month(raw("115年11月 009833 野村韓國科技30   各日成交資訊"), "009833", "野村韓國科技30", M)
        self.assertEqual(len(rows), 1)

    def test_unpadded_still_ok(self):
        th.parse_month(raw("115年11月 009833 野村韓國科技30 各日成交資訊"), "009833", "野村韓國科技30", M)

    def test_identity_still_strict(self):
        for t in ("115年11月 009834 野村韓國科技30   各日成交資訊", "115年11月 009833 野村韓國科技   各日成交資訊",
                  "115年10月 009833 野村韓國科技30   各日成交資訊", "115年11月 009833 野村韓國科技30各日成交資訊"):
            with self.assertRaises(th.Unusable, msg=t):
                th.parse_month(raw(t), "009833", "野村韓國科技30", M)


if __name__ == "__main__":
    unittest.main()
