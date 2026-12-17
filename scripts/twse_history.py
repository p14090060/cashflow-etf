"""Bounded official daily-history fallback for listed, mature ETFs without split records.

Price/volume come from STOCK_DAY. Cash adjustments use the ETF's official dividend
history; never label unadjusted Close as Adj Close. Any unsupported action or incomplete
source rejects the fallback. This module does not publish data or send notifications.
"""
import base64
import binascii
import datetime as dt
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import hashlib
import json
import math
import re
import ssl
import time
import http.client
import urllib.error
import urllib.parse
import urllib.request

HOST = "https://www.twse.com.tw"
MONTH_FIELDS = ["日期", "成交股數", "成交金額", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差", "成交筆數", "註記"]
SPLIT_FIELDS = ["停止買賣日期", "分割(反分割)", "恢復買賣日期", "分割(反分割)比率(註1)"]


class Unusable(ValueError):
    pass


class FetchFailed(Unusable):
    """官方歷史請求／驗證在某一階段失敗（仍是 Unusable：呼叫端照舊拒用）。diag 只含可安全寫進 log 的欄位：
    stage（商品頁／配息清單／月報YYYY-MM／驗證）、kind（network／http_status／response／budget／rejected）、
    url（本程式自己組的官方請求網址）、status（HTTP 狀態或 None）、location（僅 scheme://host/path）、
    location_host_official、reason。不跟轉址、不重試。"""
    def __init__(self, stage, kind, url=None, status=None, location=None, official=None, reason=""):
        self.diag = {"stage": stage, "kind": kind, "url": url, "status": status,
                     "location": location, "location_host_official": official, "reason": reason}
        bits = ["階段=%s" % stage, "類別=%s" % kind]
        if status is not None:
            bits.append("HTTP %s" % status)
        if kind == "http_status" and 300 <= (status or 0) < 400:
            bits.append("Location=%s" % (location or "（無）"))
            if location and not official:
                bits.append("非官方主機")
        if reason:
            bits.append(reason)
        if url:
            bits.append("URL=%s" % url)
        super().__init__("；".join(bits))


_SAFE_PATH = re.compile(r"[^A-Za-z0-9/._~%\-]")


def safe_location(value, base):
    """Location 只留 scheme://host[:port]/path：去帳密、query、fragment，非 http(s) 只標 scheme；
    path 只保留 URL 安全字元並截 120 字。回 (摘要, 是否為官方主機)；沒有 Location → (None, None)。"""
    if value is None:
        return None, None
    try:
        u = urllib.parse.urlsplit(urllib.parse.urljoin(base, str(value).strip()))
        host, port = (u.hostname or ""), u.port
    except ValueError:
        return "（無法解析）", False
    scheme = u.scheme.lower()
    if scheme not in ("http", "https"):
        return "（非 http(s)：%s）" % _SAFE_PATH.sub("?", scheme)[:12], False
    host = re.sub(r"[^a-z0-9.\-]", "?", host.lower())[:80]
    path = _SAFE_PATH.sub("?", u.path or "/")[:120]
    official = scheme == "https" and host == "www.twse.com.tw" and port in (None, 443)
    return "%s://%s%s%s" % (scheme, host, ":%d" % port if port else "", path), official


def _number(value, integer=False):
    if not isinstance(value, str) or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?", value.strip()):
        raise Unusable("官方數值格式錯誤")
    n = Decimal(value.replace(",", "").strip())
    if not n.is_finite() or not math.isfinite(float(n)) or n < 0 or (integer and n != n.to_integral_value()):
        raise Unusable("官方數值無效")
    return int(n) if integer else float(n)


def parse_month(raw, code, name, month, pad_title=False):
    try:
        d = json.loads(raw)
    except (ValueError, UnicodeError, TypeError) as ex:
        raise Unusable("月報不是JSON") from ex
    title = f"{month.year - 1911}年{month.month:02d}月 {code} {name} 各日成交資訊"
    got = d.get("title") if isinstance(d, dict) else None
    if isinstance(got, str):
        # 官方名稱欄以半形空白補寬（「富邦NASDAQ       各日」「野村韓國科技30   各日」）。只把連續半形空白
        # 收成一格後逐字比對，代號／名稱／年月仍須完全相同；不做模糊包含。
        # 2026-12-02：原本只套在拆分重建路徑（pad_title），一般／新上市路徑因此把 009833 真月報判成身分不符；改為所有路徑一致。
        # pad_title 參數保留相容（已不影響行為）。
        got = re.sub(r" +", " ", got)
        title = re.sub(r" +", " ", title)                 # 兩邊同規則（名稱本身含連續空白時也對稱）
    if not isinstance(d, dict) or d.get("stat") != "OK" or d.get("date") != month.strftime("%Y%m01") or got != title or d.get("fields") != MONTH_FIELDS:
        raise Unusable("月報身分／日期／表頭不符")
    if not isinstance(d.get("data"), list) or not d["data"]:
        raise Unusable("月報沒有資料列")
    rows, seen, skipped = [], set(), []
    previous = None
    for r in d["data"]:
        if not isinstance(r, list) or len(r) != len(MONTH_FIELDS):
            raise Unusable("月報資料列長度錯誤")
        try:
            year, mm, day = map(int, r[0].split("/"))
            date = dt.date(year + 1911, mm, day)
        except (ValueError, TypeError, AttributeError) as ex:
            raise Unusable("月報交易日錯誤") from ex
        if (date.year, date.month) != (month.year, month.month) or date in seen or (previous and date <= previous):
            raise Unusable("月報交易日重複／倒序／跨月")
        seen.add(date); previous = date
        volume = _number(r[1], True)
        if r[6] == "--":
            skipped.append({"date": date.isoformat(), "volume": volume})
            continue
        close = _number(r[6])
        if close <= 0:
            raise Unusable("官方收盤必須正值")
        rows.append((date, close, volume))
    return rows, skipped


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables, self.table, self.row, self.cell = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise Unusable("巢狀表格不支援")
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in ("th", "td") and self.row is not None:
            self.cell = []

    def handle_data(self, value):
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag in ("th", "td") and self.cell is not None:
            self.row.append(re.sub(r"\s+", "", "".join(self.cell))); self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row); self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table); self.table = None


def _profile_tables(raw, code, name):
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    except UnicodeError as ex:
        raise Unusable("官方商品頁編碼錯誤") from ex
    identity = re.findall(r'<b\s+id=["\']stkNo["\']\s*>\s*([0-9A-Z]+)\s*</b>', text)
    info = re.search(r'<div class="etf-info">(.*?)<div class="etf-result">', text, re.S)
    if identity != [code] or not info or name not in re.sub(r"<[^>]*>", "", info[1]):
        raise Unusable("官方商品頁身分不符")
    p = _Tables(); p.feed(text)
    tables = [t for t in p.tables if t and t[0] == SPLIT_FIELDS]
    if len(tables) != 1:
        raise Unusable("分割紀錄存在或分割表未確認；不冒算調整後歷史")
    payments = [t for t in p.tables if t and t[0] == ["收益分配發放日", "配息（每1受益權益單位）"]]
    if len(payments) != 1:
        raise Unusable("商品頁配息摘要不能確認")
    return tables[0][1:], payments[0][1:]


def verify_no_splits(raw, code, name):
    splits, payments = _profile_tables(raw, code, name)
    if splits != [["查無資料"]]:
        raise Unusable("分割紀錄存在或分割表未確認；不冒算調整後歷史")
    return payments


def split_event(code):
    """只接受 price_unit.EVENTS 內已核官方拆分（目前僅 00662 1拆5）；其他代號／種類 → None。"""
    import price_unit
    ev = price_unit.EVENTS.get(code)
    if not isinstance(ev, dict) or ev.get("kind") != "split":
        return None
    ratio = ev.get("ratio")
    if isinstance(ratio, bool) or not isinstance(ratio, int) or ratio < 2:
        raise Unusable("已核事件比率無效")
    halt, resume = dt.date.fromisoformat(ev["halt_from"]), dt.date.fromisoformat(ev["resume"])
    if not halt < resume:
        raise Unusable("已核事件停牌／復牌日期衝突")
    return {"code": code, "ratio": ratio, "halt_from": halt, "resume": resume}


def pinned_event(event, code):
    """R1：呼叫者傳入的拆分事件必須與 price_unit.EVENTS 內嵌已核事件逐欄完全一致（代號／比率／停牌／復牌、型別）。
    不靠 1.8 倍斷點閾值認比率（1:4、1:3 會落在閾值內）；不一致一律拒用。"""
    try:
        pinned = split_event(code)
    except (KeyError, TypeError, ValueError) as ex:
        raise Unusable("已核事件內容無效") from ex
    if pinned is None:
        raise Unusable("代號沒有已核拆分事件")
    if (not isinstance(event, dict) or set(event) != set(pinned)
            or type(event.get("ratio")) is not int or type(event.get("code")) is not str
            or type(event.get("halt_from")) is not dt.date or type(event.get("resume")) is not dt.date
            or event != pinned):
        raise Unusable("拆分事件與內嵌已核事件不一致（代號／比率／日期）")
    return pinned


def verify_split_profile(raw, code, name, event):
    """商品頁身分／配息摘要照原檢查。分割表「查無資料」不能當「沒有分割」的證明，也不否定已核公告；
    表內若有任何列，本程式不認得其格式 → 拒用（不猜是不是同一事件）。"""
    if not isinstance(event, dict) or event.get("code") != code:
        raise Unusable("已核事件與代號不符")
    pinned_event(event, code)
    splits, payments = _profile_tables(raw, code, name)
    if splits != [["查無資料"]] and not _split_rows_match(splits, event):
        raise Unusable("商品頁分割表有內容，無法與已核事件比對；不重建")
    return payments


def _split_rows_match(rows, event):
    """分割表恰好一列，且逐欄等於已核事件：停止買賣日＝halt_from、種類「分割」、恢復買賣日＝resume、比率＝ratio。
    （2026-12-17 0053：復牌後官方商品頁列出 [2026/12/02, 分割, 2026/12/08, 8.00000000]，原本一律拒用 → 指標全空）
    多列、反分割、日期或比率任一不符、格式不認得 → False（照舊拒用）。"""
    from decimal import Decimal, InvalidOperation
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], list) or len(rows[0]) != 4:
        return False
    halt_s, kind, resume_s, ratio_s = rows[0]
    if kind != "分割":
        return False
    try:
        halt = dt.datetime.strptime(halt_s, "%Y/%m/%d").date()
        resume = dt.datetime.strptime(resume_s, "%Y/%m/%d").date()
        ratio = Decimal(ratio_s)
    except (TypeError, ValueError, InvalidOperation):
        return False
    return halt == event["halt_from"] and resume == event["resume"] and ratio == Decimal(event["ratio"])


def split_normalize(win, skipped, event, official_day):
    """win：(日期, 官方原始收盤, 原始成交股數)，已排序。拆分前收盤 ÷ 已核比率；成交量保持官方原始股數。
    必須：停牌期間沒有任何列、復牌日有有效收盤、原始序列唯一一個 1.8 倍斷點恰在復牌日、調整後無斷點。"""
    import price_unit
    event = pinned_event(event, event.get("code") if isinstance(event, dict) else None)
    halt, resume, ratio = event["halt_from"], event["resume"], event["ratio"]
    dates = [d for d, _, _ in win]
    if not dates or not dates[0] < halt or official_day < resume:
        raise Unusable("已核拆分不在一年視窗內")
    if any(halt <= d < resume for d in dates) or any(halt <= dt.date.fromisoformat(x["date"]) < resume for x in skipped):
        raise Unusable("停牌期間出現交易列，與已核停牌不符")
    if resume not in dates:
        raise Unusable("復牌日沒有有效官方收盤")
    jumps = [b[0] for a, b in zip(win, win[1:]) if price_unit.jump(a[1], b[1])]
    if jumps != [resume]:
        raise Unusable("原始官方序列單位斷點%s與已核復牌日%s不符（混尺度／重複調整／日期錯）"
                       % ([d.isoformat() for d in jumps], resume.isoformat()))
    out = [(d, float(Decimal(str(c)) / ratio) if d < resume else c, v) for d, c, v in win]
    if any(price_unit.jump(a[1], b[1]) for a, b in zip(out, out[1:])):
        raise Unusable("依已核比率調整後仍有單位斷點；比率不符")
    return out


def cash_adjust(rows, events):
    """Construct separate Adj Close using backward cash factors; Close stays untouched.

    The caller must first verify the official no-split table. Unsupported splits
    are rejected rather than guessed. Cash factors match normal Yahoo semantics.
    """
    dates = [r[0] for r in rows]
    adj = [Decimal(str(c)) for _, c, _ in rows]
    used = []
    if len({x["ex_dividend_date"] for x in events}) != len(events):
        raise Unusable("配息事件重複／衝突")
    for event in sorted(events, key=lambda x: x["ex_dividend_date"]):
        ex = event["ex_dividend_date"]
        if ex not in dates:
            raise Unusable("除息日沒有有效官方收盤")
        before = [i for i, d in enumerate(dates) if d < ex]
        if not before:
            raise Unusable("沒有除息前價")
        i = before[-1]
        if (ex - dates[i]).days > 15:
            raise Unusable("除息前價日期缺口過長")
        value = event.get("amount")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise Unusable("現金分配金額無效")
        cash = Decimal(str(value)); previous = Decimal(str(rows[i][1]))
        if cash <= 0 or cash >= previous:
            raise Unusable("現金分配金額與除息前價不符")
        factor = (previous - cash) / previous
        for j in before:
            adj[j] *= factor
        used.append({"date": ex.isoformat(), "cash": float(cash), "prior_date": dates[i].isoformat(), "prior_close": float(previous), "factor": str(factor)})
    return [float(x) for x in adj], used


def _pending_future_row(row, today):
    """dividendList 已公告除息日、金額尚未公布（官方合法空值 '-'／''，同 fetch_dividend_calendar._EMPTY_AMT）、
    除息日晚於今天（today ≥ 官方末日，必在本輪視窗外、不參與調整）、發放日空白或合法的列：不算壞列。
    已到／已過除息日仍無金額、亂碼金額、除息日或發放日無效 → 照舊拒用。"""
    import official_frequency as policy
    try:
        if not (isinstance(row, list) and len(row) >= 6 and row[5].strip() in ("-", "")):
            return False
        if row[4].strip():
            policy._roc(row[4])
        return policy._roc(row[2]) > today
    except (ValueError, AttributeError, TypeError):
        return False


def build_history(months, profile, dividends, code, name, today, official_day, official_price, split=None, listing=None):
    """listing（DEC01 新上市短歷史）：可信上市日 date。視窗改為上市日起；須從上市日當天起每一列都有有效官方收盤、
    至少 5 筆、末日＝官方價格日。一年路徑（listing=None）完全不變；新上市不與已核拆分路徑合用。"""
    import pandas as pd
    import official_frequency as policy
    if not re.fullmatch(r"\d{4,6}[A-Z]?", code) or not isinstance(name, str) or not name:
        raise Unusable("ETF身分無效")
    if split is not None:
        split = pinned_event(split, code)
    if not isinstance(today, dt.date) or not isinstance(official_day, dt.date) or not 0 <= (today - official_day).days <= 15:
        raise Unusable("官方末日錯誤／過期")
    if listing is not None:
        if split is not None or type(listing) is not dt.date or not listing <= official_day or (official_day - listing).days >= 365:
            raise Unusable("新上市日無效／已滿一年／與拆分路徑合用")
    payments = verify_split_profile(profile, code, name, split) if split else verify_no_splits(profile, code, name)
    start = listing if listing is not None else today - dt.timedelta(days=365)
    expected = month_starts(start, official_day)
    if set(months) != set(expected):
        raise Unusable("上市以來月報不完整" if listing is not None else "一年月報不完整")
    rows, skipped = [], []
    for month in expected:
        try:
            rr, ss = parse_month(months[month], code, name, month, pad_title=bool(split))
        except Unusable as ex:
            raise Unusable("月報%s：%s" % (month.strftime("%Y-%m"), ex)) from ex
        rows.extend(rr); skipped.extend(ss)
    if any(d > today for d, _, _ in rows) or any(dt.date.fromisoformat(x["date"]) > today for x in skipped):
        raise Unusable("官方月報含未來交易日")
    win = [(d, c, v) for d, c, v in rows if start <= d <= official_day]
    dates = [r[0] for r in win]
    if listing is not None:
        reported = sorted([d for d, _, _ in rows] + [dt.date.fromisoformat(x["date"]) for x in skipped])
        if not reported or reported[0] != listing:
            raise Unusable("官方月報第一筆交易日不是上市日")
        if any(d < listing for d in reported):
            raise Unusable("官方月報含上市日前交易列")
        if any(start <= dt.date.fromisoformat(x["date"]) <= official_day for x in skipped):
            raise Unusable("上市以來有無收盤交易日，不足以證明完整日線")
        if len(win) < 5 or dates != sorted(set(dates)) or dates[0] != listing or dates[-1] != official_day:
            raise Unusable("上市以來有效日線不足5筆／未到官方末日")
        for month in expected:                       # 回應本身宣告的筆數必須與資料列相符（截斷／缺列的回應不採用）
            d = json.loads(months[month])
            if type(d.get("total")) is not int or d["total"] != len(d["data"]):
                raise Unusable("月報%s 宣告筆數與資料列不符" % month.strftime("%Y-%m"))
        if any((b - a).days > 15 for a, b in zip(dates, dates[1:])):
            raise Unusable("上市以來日線中間缺口超過15天")
        import price_unit
        if any(price_unit.jump(x[1], y[1]) for x, y in zip(win, win[1:])):
            raise Unusable("上市以來官方收盤有單位斷點，不交回原公式")
    elif len(win) < 5 or dates != sorted(set(dates)) or dates[0] > start + dt.timedelta(days=15) or dates[-1] != official_day:
        raise Unusable("一年日線涵蓋不足／未到官方末日")
    if any((b - a).days > 15 for a, b in zip(dates, dates[1:])):
        raise Unusable("一年日線中間缺口超過15天")
    raw_win = win
    if split:
        win = split_normalize(win, skipped, split, official_day)
    if isinstance(official_price, bool) or not isinstance(official_price, (int, float)) or not math.isfinite(official_price) or official_price <= 0 or win[-1][1] != official_price:
        raise Unusable("歷史末價不等於本輪已驗官方收盤")
    try:
        events, bad = policy.parse_dividend_list(dividends, code)
    except (ValueError, UnicodeError) as ex:
        raise Unusable("官方配息歷史不能確認") from ex
    bad = [x for x in bad if not _pending_future_row(x.get("row"), today)]
    if bad:
        raise Unusable("官方配息歷史含無效列")
    # STOCK_DAY marks an ex-adjustment with X. It also uses X when the preceding
    # trading report has no close (e.g. 2026-08-31, 7 odd-lot shares); that is not
    # a dividend. Require all other X dates to be accounted for by cash events.
    reported, marked = {}, set()
    for month in expected:
        for row in json.loads(months[month])["data"]:
            y, mm, dd = map(int, row[0].split("/")); date = dt.date(y + 1911, mm, dd)
            reported[date] = row[6]
            if str(row[7]).strip().startswith("X"):
                marked.add(date)
    event_dates = {x["ex_dividend_date"] for x in events if dates[0] < x["ex_dividend_date"] <= official_day}
    for date in marked:
        if not dates[0] < date <= official_day:
            continue
        prior = max((d for d in reported if d < date), default=None)
        if prior is not None and reported[prior] != "--" and date not in event_dates:
            raise Unusable("月報調整日沒有對應的官方分配事件")
    if not event_dates <= marked:
        raise Unusable("官方分配事件與月報調整日不一致")
    for row in payments:
        if row == ["查無資料"]:
            continue
        if (split or listing is not None) and row == ["尚無配息資料"] and len(payments) == 1 and not events:
            continue                    # 拆分重建／新上市路徑：商品頁「尚無配息資料」且官方配息清單也是空的才放行（一致）
        try:
            if len(row) != 2:
                raise ValueError("payment columns")
            pay = dt.datetime.strptime(row[0], "%Y/%m/%d").date()
            cash = _number(row[1])
        except (ValueError, TypeError) as ex:
            raise Unusable("商品頁配息摘要格式無效") from ex
        if start <= pay <= today and not any(x["pay_date"] == pay and x["amount"] == cash for x in events):
            raise Unusable("官方配息歷史與商品頁摘要不一致")
    in_window_events = [x for x in events if dates[0] <= x["ex_dividend_date"] <= official_day]
    events = sorted((x for x in in_window_events if dates[0] < x["ex_dividend_date"]), key=lambda x: x["ex_dividend_date"])
    if split and any(x["ex_dividend_date"] < split["resume"] for x in in_window_events):
        raise Unusable("拆分前現金分配的單位換算未支援；不重建")
    adj, used_events = cash_adjust(win, events)
    dividends_by_day = {x["ex_dividend_date"]: x["amount"] for x in in_window_events}
    index = pd.DatetimeIndex(dates).tz_localize("Asia/Taipei")
    hist = pd.DataFrame({"Close": [r[1] for r in win], "Volume": [r[2] for r in win], "Adj Close": adj,
                         "Dividends": [dividends_by_day.get(day, 0.) for day in dates]}, index=index)
    if split:
        # R2（PO 核准）：歷史量「比較基準」換成拆後等值股數（拆前原始股數×已核比率）；Volume 仍是官方原始股數。
        raw_vol = {d: v for d, _, v in raw_win}
        hist["Volume Equiv"] = [raw_vol[d] * split["ratio"] if d < split["resume"] else raw_vol[d] for d in dates]
    hist.attrs["twse_history"] = {"source": "TWSE_STOCK_DAY+ETFortune", "code": code, "first": dates[0].isoformat(), "last": dates[-1].isoformat(), "rows": len(win), "cash_events": used_events, "missing_close_rows": skipped}
    if listing is not None:
        hist.attrs["twse_history"]["listing"] = listing.isoformat()
    if split:
        pre = [(d, c) for d, c, _ in raw_win if d < split["resume"]]
        hist.attrs["twse_history"]["split"] = {
            "ratio": split["ratio"], "halt_from": split["halt_from"].isoformat(), "resume": split["resume"].isoformat(),
            "price": "拆分前官方收盤÷已核比率（同單位）", "volume": "官方原始成交股數，未依拆分調整",
            "volume_equiv": "比較基準：拆前原始股數×已核比率＝拆後等值股數；只用於均量／量比／熱度",
            "adjusted_rows": len(pre), "last_pre_raw": [pre[-1][0].isoformat(), pre[-1][1]] if pre else None}
    return hist


def observed_split_dates(hist):
    """官方重建歷史的拆分觀測，語意同 Yahoo「Stock Splits」欄（供殖利率單位變更核對）。

    官方 DataFrame 沒有 Stock Splits 欄；build_history 在無拆分路徑已以 verify_no_splits
    核過商品頁分割表「查無資料」（HIST_CHECK 記為「無分割證據已核對」），此時回 []。
    含已核拆分（attrs 有 split）或不是官方重建 → None（無法確認，維持原本保守行為）。
    """
    proof = getattr(hist, "attrs", {}).get("twse_history")
    if not isinstance(proof, dict) or "split" in proof:
        return None
    return []


def month_starts(start, end):
    out = []; d = start.replace(day=1)
    while d <= end:
        out.append(d)
        d = dt.date(d.year + (d.month == 12), 1 if d.month == 12 else d.month + 1, 1)
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


# ── 00662 官方歷史保留（data/_official_history.json；契約見 c-00662-history-retention/CONTRACT.md）──
HIST_SCHEMA = 1
HIST_FULL_DAYS = 7                 # 距上次全量成功滿 7 個台北日曆日 → 當輪強制全量
HIST_DEFER_MAX_DAYS = 30           # 全量到期但整輪額度不足時，最多延後到距上次全量 30 日；期間沿用保存原文（逐月 SHA256＋原文驗證照做）
HIST_MAX_BYTES = 200_000
_ENTRY_KEYS = {"name", "event", "full_verified", "months"}
_GEN_KEYS = {"name", "window", "full_verified", "months"}      # DEC01 R2：一般已核歷史（新上市／一年），契約見 c-new-listing-history-r2/CONTRACT_R2.md


def window_for(listing):
    """一般條目的 window：新上市（上市日）或一年。"""
    return {"kind": "listing", "listing": listing.isoformat()} if listing is not None else {"kind": "year"}


def _valid_window(code, w, today):
    if not isinstance(w, dict):
        raise Unusable("%s 保存範圍不是物件" % code)
    if w == {"kind": "year"}:
        return None
    if set(w) != {"kind", "listing"} or w.get("kind") != "listing":
        raise Unusable("%s 保存範圍欄位不符" % code)
    ld = _iso_date(w["listing"], "%s 保存上市日" % code)
    if ld > today:
        raise Unusable("%s 保存上市日在未來" % code)
    return ld
_MONTH_KEYS = {"url", "fetched", "sha256", "raw_b64"}


def month_url(code, month):
    """與 fetch_history 實際送出的月報網址逐字相同（參數順序 response／date／stockNo）。"""
    return HOST + "/exchangeReport/STOCK_DAY?" + urllib.parse.urlencode(
        {"response": "json", "date": month.strftime("%Y%m01"), "stockNo": code})


def _iso_date(value, what):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise Unusable("%s 日期格式錯誤" % what)
    try:
        return dt.date.fromisoformat(value)
    except ValueError as ex:
        raise Unusable("%s 日期無效" % what) from ex


def _taipei_today():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


def saved_month_bytes(code, name, month, rec, today):
    """保存月原件 → 原始位元組。每次重算 SHA256，核對網址／抓取日／完成月份，並以 parse_month 驗原文。不合格丟 Unusable。"""
    if not isinstance(rec, dict) or set(rec) != _MONTH_KEYS:
        raise Unusable("保存月份欄位不符")
    if rec["url"] != month_url(code, month):
        raise Unusable("保存月份網址與代號／月份不符")
    fetched = _iso_date(rec["fetched"], "保存抓取")
    nxt = dt.date(month.year + (month.month == 12), 1 if month.month == 12 else month.month + 1, 1)
    if not nxt <= fetched <= today:
        raise Unusable("保存月份不是抓取時已完成的月份，或抓取日在未來")
    h = rec["sha256"]
    if not isinstance(h, str) or not re.fullmatch(r"[0-9a-f]{64}", h):
        raise Unusable("保存 SHA256 格式錯誤")
    try:
        raw = base64.b64decode(rec["raw_b64"], validate=True) if isinstance(rec["raw_b64"], str) else None
    except (binascii.Error, ValueError) as ex:
        raise Unusable("保存原文 base64 無效") from ex
    if not raw or len(raw) > 2_000_000 or hashlib.sha256(raw).hexdigest() != h:
        raise Unusable("保存原文 SHA256 重算不符")
    parse_month(raw, code, name, month, pad_title=True)
    return raw


def validate_history_doc(obj, today=None):
    """整檔契約（json_safe.validate_official_history 與讀取端共用）。不合格丟 Unusable。"""
    import price_unit
    today = today or _taipei_today()
    if not isinstance(obj, dict) or set(obj) != {"schema", "etfs"} or type(obj["schema"]) is not int or obj["schema"] != HIST_SCHEMA:
        raise Unusable("官方歷史保存檔頂層／版本不符")
    if not isinstance(obj["etfs"], dict):
        raise Unusable("官方歷史保存檔 etfs 不是物件")
    for code, e in obj["etfs"].items():
        ev = price_unit.EVENTS.get(code) if isinstance(code, str) else None
        if isinstance(e, dict) and "window" in e:      # R2 一般條目：不得是已核拆分代號（一般寫入不能覆蓋拆分保存）
            if not isinstance(code, str) or not re.fullmatch(r"\d{4,6}[A-Z]?", code) or ev is not None:
                raise Unusable("%r 一般保存代號無效或屬已核事件代號" % (code,))
            if set(e) != _GEN_KEYS:
                raise Unusable("%s 一般保存欄位不符" % code)
            if not isinstance(e["name"], str) or not e["name"].strip():
                raise Unusable("%s 保存名稱無效" % code)
            ld = _valid_window(code, e["window"], today)
            if _iso_date(e["full_verified"], "%s 全量核對" % code) > today:
                raise Unusable("%s 全量核對日期在未來" % code)
            if not isinstance(e["months"], dict):
                raise Unusable("%s 保存月份不是物件" % code)
            for key, rec in e["months"].items():
                if not isinstance(key, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", key):
                    raise Unusable("%s 保存月份鍵錯誤：%r" % (code, key))
                m = dt.date(int(key[:4]), int(key[5:]), 1)
                if ld is not None and m < ld.replace(day=1):
                    raise Unusable("%s 保存月份早於上市月" % code)
                saved_month_bytes(code, e["name"], m, rec, today)
            continue
        if not isinstance(ev, dict) or ev.get("kind") != "split":
            raise Unusable("%r 沒有已核拆分事件，不得保存" % (code,))
        if not isinstance(e, dict) or set(e) != _ENTRY_KEYS:
            raise Unusable("%s 保存欄位不符" % code)
        if not isinstance(e["name"], str) or not e["name"].strip():
            raise Unusable("%s 保存名稱無效" % code)
        want = {"kind": "split", "ratio": ev["ratio"], "halt_from": ev["halt_from"], "resume": ev["resume"]}
        got = e["event"]
        if (not isinstance(got, dict) or got != want or type(got.get("ratio")) is not int
                or not all(type(got.get(k)) is str for k in ("kind", "halt_from", "resume"))):
            raise Unusable("%s 保存事件與已核事件不一致" % code)
        if _iso_date(e["full_verified"], "%s 全量核對" % code) > today:
            raise Unusable("%s 全量核對日期在未來" % code)
        if not isinstance(e["months"], dict):
            raise Unusable("%s 保存月份不是物件" % code)
        for key, rec in e["months"].items():
            if not isinstance(key, str) or not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", key):
                raise Unusable("%s 保存月份鍵錯誤：%r" % (code, key))
            saved_month_bytes(code, e["name"], dt.date(int(key[:4]), int(key[5:]), 1), rec, today)
    return obj


def full_deferrable(saved, today):
    """全量到期（≥HIST_FULL_DAYS）但距上次全量 < HIST_DEFER_MAX_DAYS、日期不在未來 → 可延後全量、本輪沿用保存原文。"""
    try:
        fv = _iso_date(saved.get("full_verified"), "全量核對") if isinstance(saved, dict) else None
    except Unusable:
        return False
    return fv is not None and fv <= today and HIST_FULL_DAYS <= (today - fv).days < HIST_DEFER_MAX_DAYS


def estimate_requests(code, name, today, official_day, saved=None, listing=None, split=None, defer_full=False):
    """R2：啟動前估算必需 GET（不發請求）。＝商品頁＋配息清單＋需現抓月份（當月、未保存、保存壞掉或全量到期者）。
    與 fetch_history 的復用判斷相同；估算 >15 的情況 fetch_history 本來就會在額度內失敗，所以呼叫端不會啟動。
    defer_full（一般通道、額度不足時）：全量到期但仍在 full_deferrable 期限內 → 照未到期估（沿用保存月份）。"""
    start = listing if listing is not None else today - dt.timedelta(days=365)
    needed = month_starts(start, official_day)
    done_before = today.replace(day=1)
    usable = set()
    try:
        if isinstance(saved, dict) and saved.get("name") == name and (split or saved.get("window") == window_for(listing)):
            fv = _iso_date(saved.get("full_verified"), "全量核對")
            if not (fv > today or (today - fv).days >= HIST_FULL_DAYS) or (defer_full and not split and full_deferrable(saved, today)):
                ms = saved.get("months") if isinstance(saved.get("months"), dict) else {}
                for m in needed:
                    key = m.strftime("%Y-%m")
                    if m < done_before and key in ms:
                        try:
                            saved_month_bytes(code, name, m, ms[key], today); usable.add(m)
                        except Unusable:
                            pass
    except Unusable:
        usable = set()
    return 2 + sum(1 for m in needed if m not in usable)


def fetch_history(code, name, today, official_day, official_price, get=None, split=None, saved=None, listing=None, defer_full=False):
    """At most 15 existing official GETs, one pass; any failure stops this fallback.
    defer_full：同 estimate_requests；延後全量時保存條目的 full_verified 維持原日期（下輪仍到期、額度夠就全量）。
    saved：已核拆分路徑專用的保存條目（data/_official_history.json 的 etfs[code]）。無保存／全量到期 → 15 GET 全量；
    未到期 → 只沿用有效的已完成月份原文，當月／商品頁／配息清單現抓。成功時 attrs["twse_history"]["retain"] 帶新條目。"""
    if type(today) is not dt.date or type(official_day) is not dt.date or not 0 <= (today - official_day).days <= 15:
        raise Unusable("官方末日錯誤／過期")
    if isinstance(official_price, bool) or not isinstance(official_price, (int, float)) or not math.isfinite(official_price) or official_price <= 0:
        raise Unusable("本輪官方末價無效")
    calls, bodies = [], {}
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    def request(stage, path, params=None):
        url = HOST + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        if len(calls) >= 15:
            raise FetchFailed(stage, "budget", url, reason="官方歷史查證額度已滿")
        calls.append(url)
        try:
            if get is None:
                with opener.open(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=12) as r:
                    raw = r.read(2_000_001)
            else:
                raw = get(url)
        except urllib.error.HTTPError as ex:      # NoRedirect：3xx 在此以 HTTPError 結束，不跟轉址
            loc, official = safe_location(ex.headers.get("Location") if ex.headers is not None else None, url)
            raise FetchFailed(stage, "http_status", url, ex.code, loc, official) from ex
        except (urllib.error.URLError, http.client.HTTPException, OSError) as ex:   # 逾時／DNS／TLS／連線中斷
            inner = getattr(ex, "reason", None)
            why = type(inner).__name__ if isinstance(inner, BaseException) else type(ex).__name__
            raise FetchFailed(stage, "network", url, reason=why) from ex
        if not isinstance(raw, bytes) or not raw or len(raw) > 2_000_000:
            raise FetchFailed(stage, "response", url, reason="官方回應空白或過大")
        bodies[url] = hashlib.sha256(raw).hexdigest()
        if get is None:
            time.sleep(.4)
        return raw
    if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
        raise Unusable("代號無效")
    if split is not None:
        split = pinned_event(split, code)          # 錯事件在發出任何請求前就拒用
    if listing is not None and (split is not None or type(listing) is not dt.date or not listing <= official_day
                                or (official_day - listing).days >= 365):
        raise Unusable("新上市日無效／已滿一年／與拆分路徑合用")     # 發出任何請求前就拒用
    start = listing if listing is not None else today - dt.timedelta(days=365)
    needed = month_starts(start, official_day)
    done_before = today.replace(day=1)                 # 早於本月 1 日＝抓取當時已過完的月份
    reuse, retain_note = {}, None
    if split or saved is not None:                     # R2：一般路徑也可帶保存條目（window 須等於本輪可信範圍）
        full_due, why = True, "無保存"
        if isinstance(saved, dict) and saved:          # 一般冷查傳 {}＝沒有保存，全量並在成功時建立條目
            try:
                fv = _iso_date(saved.get("full_verified"), "全量核對")
                if saved.get("name") != name:
                    why = "保存名稱與本輪不符"
                elif not split and saved.get("window") != window_for(listing):
                    why = "保存範圍／上市日與本輪可信上市日不符"
                elif defer_full and not split and full_deferrable(saved, today):
                    full_due, why = False, "距上次全量成功 %d 日，全量到期但本輪額度不足 → 延後全量（上限 %d 日）、沿用保存原文" % (
                        (today - fv).days, HIST_DEFER_MAX_DAYS)
                elif fv > today or (today - fv).days >= HIST_FULL_DAYS:
                    why = "距上次全量成功 %d 日（≥%d 或日期在未來）" % ((today - fv).days, HIST_FULL_DAYS)
                else:
                    full_due, why = False, "距上次全量成功 %d 日" % (today - fv).days
            except Unusable as ex:
                why = "保存不可用：%s" % ex
        bad_saved = []
        if not full_due:
            months_saved = saved.get("months") if isinstance(saved.get("months"), dict) else {}
            for m in needed:
                key = m.strftime("%Y-%m")
                if m < done_before and key in months_saved:
                    try:
                        reuse[m] = (saved_month_bytes(code, name, m, months_saved[key], today), months_saved[key]["fetched"])
                    except Unusable as ex:
                        bad_saved.append("%s（%s）" % (key, ex))
        retain_note = {"full": full_due, "why": why, "bad_saved": bad_saved}
    try:
        profile_url = HOST + "/zh/ETFortune/etfInfo/" + code
        profile = request("商品頁", "/zh/ETFortune/etfInfo/" + code)
        try:
            if split:
                verify_split_profile(profile, code, name, split)
            else:
                verify_no_splits(profile, code, name)
        except FetchFailed:
            raise
        except Unusable as ex:
            raise FetchFailed("商品頁", "rejected", profile_url, reason=str(ex)) from ex
        dividends = request("配息清單", "/rwd/zh/ETFortune/dividendList", {"stkNo": code, "startDate": start.strftime("%Y%m%d")})
        months = {m: (reuse[m][0] if m in reuse else
                      request("月報" + m.strftime("%Y-%m"), "/exchangeReport/STOCK_DAY", {"response": "json", "date": m.strftime("%Y%m01"), "stockNo": code}))
                  for m in needed}
        try:
            hist = build_history(months, profile, dividends, code, name, today, official_day, official_price, split=split, listing=listing)
        except FetchFailed:
            raise
        except Unusable as ex:
            raise FetchFailed("驗證", "rejected", reason=str(ex)) from ex
    except Exception as ex:
        if retain_note is not None:            # 讓呼叫端 log 出本輪全量／暖檔判定（失敗輪也看得到到期原因）
            ex.retain_note = retain_note
        ex.requests = len(calls)               # R2：失敗輪實際已發 GET 數（整輪額度照實累計）
        raise
    hist.attrs["twse_history"].update(requests=len(calls), bodies=bodies)
    if retain_note is not None:                        # 整條驗證已通過：組新保存條目（只含已完成月份原文）
        old = saved.get("months") if isinstance(saved, dict) and isinstance(saved.get("months"), dict) else {}
        new, revised = {}, []
        for m in needed:
            if m >= done_before:
                continue
            key, raw = m.strftime("%Y-%m"), months[m]
            sha = hashlib.sha256(raw).hexdigest()
            if isinstance(old.get(key), dict) and old[key].get("sha256") not in (None, sha):
                revised.append(key)
            new[key] = {"url": month_url(code, m), "fetched": reuse[m][1] if m in reuse else today.isoformat(),
                        "sha256": sha, "raw_b64": base64.b64encode(raw).decode("ascii")}
        fv_new = today.isoformat() if retain_note["full"] else saved["full_verified"]
        if split:
            entry = {"name": name, "event": {"kind": "split", "ratio": split["ratio"], "halt_from": split["halt_from"].isoformat(),
                                             "resume": split["resume"].isoformat()}, "full_verified": fv_new, "months": new}
        else:
            entry = {"name": name, "window": window_for(listing), "full_verified": fv_new, "months": new}
        hist.attrs["twse_history"]["retain"] = dict(retain_note, entry=entry, revised=revised,
                                                    reused=sorted(k.strftime("%Y-%m") for k in reuse))
    return hist
