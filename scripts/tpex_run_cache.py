# -*- coding: utf-8 -*-
"""櫃買官方收盤的同機暫存：fetch_etf.py 寫、fetch_active_etf.py 在自己連線失敗時讀。

櫃買收盤端點間歇逾時／reset。2026-12-22 19:03 那輪 fetch_etf.py 已拿到
20261222 全部上櫃收盤（1024 檔），兩分鐘後 fetch_active_etf.py 對同一網址兩次
都失敗，7 檔主動式 ETF 的上櫃持股因此只有股數、沒有金額。

只存「已驗證日期與欄位」的官方收盤，讀取時日期必須完全相同，不拿別天的價格頂替。
檔案放在 logs/（.gitignore 已排除），不進版控、不發布。讀寫失敗都不影響主流程。
"""
import json
import math
import os
import re
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "logs" / "tpex_official_closes.json"


def save(date_str, rows, path=None):
    """rows＝fetch_etf.fetch_tpex_official_rows 的 {代碼: 證據 or None}。回傳寫入檔數。"""
    path = Path(path or PATH)
    try:
        closes = {c: r["price"] for c, r in (rows or {}).items()
                  if isinstance(r, dict) and r.get("status") == "traded" and r.get("price")}
        if not date_str or not closes:
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"date": date_str, "closes": closes}), encoding="utf-8")
        os.replace(tmp, path)
        return len(closes)
    except Exception as e:
        print(f"[TPEx] 同輪暫存寫入失敗（不影響主流程）: {e}")
        return 0


def load(date_str, path=None):
    """日期完全相同才回傳 {代碼: 收盤價}，否則（含檔案不存在、內容損壞）回 {}。"""
    try:
        d = json.loads(Path(path or PATH).read_text(encoding="utf-8"))
        if not re.fullmatch(r"\d{8}", str(date_str)) or d.get("date") != date_str:
            return {}
        return {str(c): float(v) for c, v in d["closes"].items()
                if not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 0}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[TPEx] 同輪暫存讀取失敗: {e}")
        return {}
