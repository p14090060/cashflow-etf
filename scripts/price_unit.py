"""價格／歷史「單位一致性」保護（2026-11-17，00662 1拆5 復牌 incident；11-18 R1 收窄為已核官方事件）。

背景：Yahoo 對 00662 的一年日線同時混有拆分前（~118）與拆分後（~23）量級，生效日之前就已出現拆後量級、
停牌日是 0 量平盤列、沒有 splits 事件、Adj Close 也沒正規化。用這種序列算 ma60／52 週／報酬，
會得到「現價 23、60MA 121、跌 81%、便宜」這種假訊號。

範圍（R1 F3）：只處理 EVENTS 內「有官方事故證據」的代號與期間。不是全池數值政策——非事件代號即使同單位
連續大漲、價格／MA ≥ 1.8，也完全不介入（不清空指標）。通用分割偵測若要做須另案。

原則（不猜、不補）：
- 不依日期把舊價一律除以比例（會把已調整的列再除一次），也不逐列猜哪一筆是哪個單位。
- 事件代號在事件期間內，只「偵測」單位不一致：相鄰正收盤價比值 ≥ UNIT_JUMP（任一方向），或最終價格與
  歷史最後一筆／60MA／基線價格相差 ≥ UNIT_JUMP 倍。停牌 0 量列的沿用價也參與。
- 偵測到就把依歷史計算的指標與訊號如實設為 null，並標 price_unit_status＝"unverified"（待確認）。
  價格本身（官方收盤／MIS）與殖利率公式都不動。
- 沒有偵測到（來源已整段調整成同一單位）→ 完全不介入，照原公式計算（標記自然移除＝恢復）。
- 資料契約（狀態值、斷點日期、必要 null）由 json_safe 共用檢查，原 Gate 會拒絕壞狀態。
"""
import datetime
import math

from json_safe import PRICE_UNIT_UNVERIFIED as UNVERIFIED, PRICE_UNIT_BASE_NULL, PRICE_UNIT_MARKET_NULL

UNIT_JUMP = 1.8

# 已核官方事件（唯一適用範圍）。window：停牌起日～復牌後 400 天（一年日線視窗＋緩衝）；期間外不介入。
EVENTS = {
    "00662": {
        "kind": "split", "ratio": 5, "halt_from": "2026-11-11", "resume": "2026-11-17",
        "sources": [
            # 證據：etf/evidence/operational-followup/2026-11-16/00662-official/
            {"url": "https://www.twse.com.tw/zh/ETFortune/announcement?company=A00010&date=20261112&fund=00662&seq=1&type=value",
             "sha256": "73b34801dcc159131486856fe7c8a90c125ad684be0b3779e244c6125ffae219"},
            {"url": "https://www.fubon.com/financialholdings/news/news_1261106_958650.htm",
             "sha256": "3f8c2ae2760b34e1be8d6329cb7fa3954b1efca157cc63ed53678932800b5c34"},
        ],
    },
    # 2026-12-03 PO 核准登記：0053 元大科技市值（原元大電子）受益人會議通過分割＋不配息，1 拆 8；
    # 12-01 為分割前最後交易日、12-02～12-07 暫停交易、12-08 恢復交易。
    # ⚠ 雲端環境連不到 TWSE／元大投信，尚未取得官方公告原件（sha256 為 None＝未存證，不是空值占位）；
    #   以下為多家媒體一致報導（比例、停牌、復牌三項皆一致），官方原件待補存。
    #   比率若與官方不符：twse_history.split_normalize 只擋得住 ≥1.8 倍的錯（7 與 8 擋不住），務必以原件核對。
    "0053": {
        "kind": "split", "ratio": 8, "halt_from": "2026-12-02", "resume": "2026-12-08",
        "sources": [
            {"url": "https://news.cnyes.com/news/id/6624681", "sha256": None},
            {"url": "https://www.businessweekly.com.tw/business/blog/3023531", "sha256": None},
            {"url": "https://udn.com/news/story/123006/9809175", "sha256": None},
            {"url": "https://www.ftnn.com.tw/news/585700", "sha256": None},
        ],
    },
}
_WINDOW_DAYS = 400

# 相容舊名（測試／呼叫端）
BASE_NULL = tuple(k for k in PRICE_UNIT_BASE_NULL)
MARKET_NULL = tuple(k for k in PRICE_UNIT_MARKET_NULL)


def _iso(d):
    if d is None:
        return None
    if isinstance(d, datetime.datetime):
        d = d.date()
    return d.isoformat() if hasattr(d, "isoformat") else str(d)[:10]


def event_active(code, as_of=None):
    """代號是否有已核官方事件，且 as_of（日期或 ISO）在事件期間內；as_of=None 只看代號。"""
    ev = EVENTS.get(code)
    if ev is None:
        return False
    if as_of is None:
        return True
    a = _iso(as_of)
    end = (datetime.date.fromisoformat(ev["resume"]) + datetime.timedelta(days=_WINDOW_DAYS)).isoformat()
    return ev["halt_from"] <= a <= end


def halt_on(code, as_of):
    """已核官方事件的暫停交易期間內（halt_from ≤ as_of < resume）→ {"from","resume"}；否則 None。

    只給前端判斷「這檔今天沒有成交量是因為停牌，不是資料還沒到」，不改價格／指標。
    """
    ev = EVENTS.get(code)
    a = _iso(as_of)
    if ev is None or not a or not (ev["halt_from"] <= a < ev["resume"]):
        return None
    return {"from": ev["halt_from"], "resume": ev["resume"]}


def _pos(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0


def jump(a, b):
    """兩個正價格是否相差 ≥ UNIT_JUMP 倍（任一方向）。非正／非有限 → False（無從判斷，不當證據）。"""
    if not (_pos(a) and _pos(b)):
        return False
    r = a / b
    return r >= UNIT_JUMP or r <= 1 / UNIT_JUMP


def history_unit_break(rows):
    """rows：依日期排序的 (日期, 收盤, 成交量)。回傳最後一個單位斷點的日期，沒有則 None。"""
    last, brk = None, None
    for d, close, vol in rows:
        if not _pos(close):
            continue
        if last is not None and jump(close, last):
            brk = d
        last = close
    return brk


def base_problem(code, rows, price, ma60, as_of=None):
    """fetch_etf 用：回傳 (是否單位待確認, 斷點日期或 None)。非事件代號／事件期間外 → (False, None)。"""
    if not event_active(code, as_of):
        return False, None
    brk = history_unit_break(rows)
    if brk is not None:
        return True, brk
    traded = [c for _, c, _v in rows if _pos(c)]
    if traded and jump(price, traded[-1]):
        return True, None                 # 官方現價與歷史最後一筆成交價單位不同（來源尚未反映拆分）
    if jump(price, ma60):
        return True, None
    return False, None


def apply_base(row, problem, brk):
    """把 fetch_etf 的一列標成單位待確認（就地）。"""
    if not problem:
        return row
    for k in PRICE_UNIT_BASE_NULL:
        row[k] = None
    row["ret_months"] = [None] * 6
    row["price_unit_status"] = UNVERIFIED
    row["price_unit_break"] = _iso(brk)
    return row


CARRY_MAX_DAYS = 4      # 沿用上次重建指標的上限：歷史末日距官方收盤日最多 4 個日曆日（一般週末＋1 天）
_CARRY_KEYS = ("ma60", "ma20", "low52", "high52", "rsi", "ret5d", "ret1m", "ret1y", "ret_months", "new_listing",
               "avg_vol", "cur_vol", "vol_ratio", "heat", "score_cont", "hist_date", "price_prev")


def temporary_failure(ex):
    """官方重建失敗是否屬「來源暫時失敗」：連線層失敗或 HTTP 5xx。內容被拒用（rejected）、轉址、4xx、額度用完都不算。"""
    d = getattr(ex, "diag", None)
    if not isinstance(d, dict):
        return False
    return d.get("kind") == "network" or (d.get("kind") == "http_status" and (d.get("status") or 0) >= 500)


def carry_indicators(prev, row, end):
    """2026-12-28（0053：TWSE 商品頁逾時一次 → 指標／訊號整組變空白）：已核事件代號的官方重建「暫時失敗」時，
    取上一份已發布、當時已重建成同單位的指標。回傳要覆蓋到 row 的欄位；任何條件不符 → (None, 原因)，照舊標待確認。

    hist_date 一併沿用舊值，所以期限從真正的歷史末日起算，連續沿用不會展期。signal／maD 由呼叫端用本輪現價重算。
    """
    code = row.get("code")
    if not event_active(code, end):
        return None, "非已核事件期間"
    if not isinstance(prev, dict) or prev.get("code") != code or prev.get("name") != row.get("name"):
        return None, "上一份沒有同一檔"
    if "price_unit_status" in prev or prev.get("indicator_status") is not None:
        return None, "上一份本身就是待確認"
    try:
        age = (datetime.date.fromisoformat(_iso(end)) - datetime.date.fromisoformat(prev["hist_date"])).days
    except (KeyError, TypeError, ValueError):
        return None, "上一份沒有有效的歷史末日"
    if not 0 <= age <= CARRY_MAX_DAYS:
        return None, "上一份歷史末日 %s 距今 %d 天，超過期限" % (prev["hist_date"], age)
    if prev["hist_date"] < EVENTS[code]["resume"]:
        return None, "上一份歷史末日早於復牌日"
    price = row.get("price")
    if any(k not in prev for k in _CARRY_KEYS) or not all(
            _pos(prev[k]) for k in ("price", "ma60", "ma20", "low52", "high52", "avg_vol")) or not _pos(price) or not all(
            isinstance(prev[k], (int, float)) and not isinstance(prev[k], bool) and math.isfinite(prev[k])
            for k in ("rsi", "ret5d", "vol_ratio")):
        return None, "上一份指標不完整"
    if any(jump(price, prev[k]) for k in ("price", "ma60", "ma20")):
        return None, "現價與上一份指標單位不同"
    out = {k: prev[k] for k in _CARRY_KEYS}
    out["low52"], out["high52"] = min(prev["low52"], price), max(prev["high52"], price)
    return out, "沿用歷史末日 %s 的指標" % prev["hist_date"]


def market_problem(e, b, as_of=None):
    """mis_fetcher 用：基線已標待確認 → True；否則只有事件代號（期間內）才比較最終價格與基線 60MA／價格。"""
    if b.get("price_unit_status") == UNVERIFIED:
        return True
    if not event_active(e.get("code") or b.get("code"), as_of):
        return False
    p = e.get("price")
    return jump(p, b.get("ma60")) or jump(p, b.get("price"))


def apply_market(e):
    for k in PRICE_UNIT_MARKET_NULL:
        e[k] = None
    e["ret_months"] = [None] * 6
    e["price_unit_status"] = UNVERIFIED
    return e
