# -*- coding: utf-8 -*-
"""
fetch_active_etf.py
抓主動式 ETF 每日持股（PCF 申購買回清單），算出個股的買賣超金額。

資料源：各投信官網公告的 PCF，一手官方資料。
       法規要求主動式 ETF 每日開盤前揭露全部持股，所以持股是每日更新的。

買賣超 =（本次股數 − 前一份快照股數）× 當日 TWSE 官方收盤價

⚠ 這是「兩份公開快照相減」的推估值，不等於基金實際成交。
  除權息、股票分割、成分股調整都可能造成假訊號，前端必須標註清楚。

輸出：
  data/_active_snapshot.json   內部用：最近一份持股快照（下次執行拿來相減）
  data/active_flow.json        前端讀：個股買賣超金額 + 主買/主賣的 ETF

用法: python scripts/fetch_active_etf.py
"""

import datetime
import hashlib
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import active_holdings_coverage  # RETIRED：PO 核准從持股異動下架的代號
import cathay_xlsx  # 00400A：國泰 API 403 時讀 PO 下載的官網 Excel（data/manual_pcf）
import tpex_run_cache  # 櫃買收盤連線失敗時，改用同輪 fetch_etf.py 已取得的同日官方收盤
import mega_feed   # 00996A 交接檔 contract／驗證／交易日（只讀，不寫正式資料）
from json_safe import DataInvalid, NON_EQUITY_FORMAT, NON_EQUITY_FUNDS, NON_EQUITY_SECTIONS, check_non_equity_status
from json_safe import NE_POSITIONS_FORMAT, NE_CHANGES_FORMAT, NE_QTY, check_non_equity_positions, check_non_equity_changes

# Windows cp950 主控台印 emoji 會 UnicodeEncodeError，比照其他腳本加防呆
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT     = Path(__file__).resolve().parent.parent
SNAPSHOT = ROOT / "data" / "_active_snapshot.json"
OUT      = ROOT / "data" / "active_flow.json"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_SSL = ssl.create_default_context()
_SSL.check_hostname = False
_SSL.verify_mode    = ssl.CERT_NONE


def _opener():
    """帶 cookie 的 opener——統一投信要先拿到 session cookie 才肯回 PCF。"""
    import http.cookiejar
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(cj),
        urllib.request.HTTPSHandler(context=_SSL),
    )
    op.addheaders = [("User-Agent", UA)]
    return op


def _roc(d):
    """date -> 民國日期字串 115/09/23"""
    return f"{d.year - 1911}/{d.month:02d}/{d.day:02d}"


def _plain(html):
    """HTML -> 可讀純文字，給診斷訊息用（擋人頁、錯誤頁長怎樣）。

    Action log 裡貼一整頁 HTML 沒人看得下去，但只印例外字串又什麼都看不出來。
    """
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html or "")
    t = re.sub(r"<[^>]+>", " ", t).replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", t).strip()


def _page_hint(tag, html, marks):
    """抓到頁面卻解不出持股時，印出頁面特徵，分辨「暫時回空／被擋／改版」。

    只寫 log，不影響採用與否；marks 是正常頁面才會有的字樣。
    """
    html = html or ""
    found = "、".join(f"{k}×{html.count(k)}" for k in marks)
    print(f"[{tag}] 頁面特徵：{len(html)} 字元；{found}")
    print(f"[{tag}] 頁面文字前 200 字：{_plain(html)[:200]}")


def _ms_date(v):
    """PCF 回傳的日期 -> "2026-09-22"；解析不出來回 None。

    同一支 API 會混用兩種格式（實測 00403A 回 /Date(...)/、00981A 回 ISO），
    兩種都要認，只認一種會讓另一半的資料日變成 None。
    """
    s = str(v or "")
    m = re.search(r"/Date\((-?\d+)\)/", s)
    if m:
        return datetime.datetime.fromtimestamp(
            int(m.group(1)) / 1000, datetime.timezone.utc).strftime("%Y-%m-%d")
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None


# ══════════════════════════════════════════════════════════════
# TWSE 官方收盤價（全市場，含個股）
# 與 fetch_etf.py 的 fetch_twse_official_closes() 同一支 API；
# 那邊是 module import 時就執行，直接 import 會多打一次網路，故另寫一份。
# ══════════════════════════════════════════════════════════════
_CLOSES_CACHE = {}
_TPEX_CACHE = {}   # {交易日 YYYYMMDD: {代碼: 收盤價}}，只存成功（非空）的結果


def closes_on(day, max_lookback=6):
    """取 day（datetime.date）當日或之前最近交易日的全市場收盤價。

    PCF 的資料日比行情落後 1~2 天且各投信不同，所以金額要用「該 ETF 資料日」
    的收盤價換算，不能一律用最新收盤——用錯日期會讓金額系統性偏掉。
    回傳 (實際使用的日期字串, {代碼: 收盤價})。
    """
    if day in _CLOSES_CACHE:
        return _CLOSES_CACHE[day]
    date_str, closes = fetch_twse_closes(max_lookback=max_lookback, end=day)
    # TWSE MI_INDEX 只有上市股票。ETF 常持有上櫃股（00410A 30 檔裡就有 6 檔
    # ——力旺/昇達科/聯亞/旺矽/金居/新應材），少了櫃買這半，那些持股的異動
    # 會因為查不到價而被靜靜跳過。
    # 櫃買收盤以「實際交易日 date_str」快取，不以查詢日 day：週一 09:00 時
    # closes_on(今天) 與 closes_on(上週五) 都解析到同一個交易日，2026-12-21
    # 那輪第一次抓到 994 檔、第二次同一天逾時，6 檔 ETF 的上櫃持股因此進了
    # no_price。只快取非空結果，失敗的日期之後仍會再試。
    if date_str:
        closes = dict(closes)
        tpex = _TPEX_CACHE.get(date_str)
        if not tpex:
            tpex = fetch_tpex_closes(date_str)
            if tpex:
                _TPEX_CACHE[date_str] = tpex
        closes.update(tpex)
    _CLOSES_CACHE[day] = (date_str, closes)
    return _CLOSES_CACHE[day]


def _is_trading_day(d):
    """d 是否為交易日（重用 closes_on：當日有 TWSE 行情才算）。無法確認回 None。"""
    try:
        ds, closes = closes_on(d)
    except Exception:
        return None
    if not ds or not closes:
        return None
    return ds == d.strftime("%Y%m%d")


mega_feed.set_calendar(_is_trading_day)



def fetch_tpex_closes(date_str, attempts=2, wait=5):
    """櫃買中心當日收盤行情。date_str 為 YYYYMMDD，回傳 {代碼: 收盤價}。

    連線例外（逾時、reset）最多再試一次。2026-12-02～12-04 的 fetch 有 3 輪
    在這裡單次逾時，整份上櫃收盤變成空的：00406A 12-03 的 7 檔上櫃持股
    （穩懋、欣銓、富喬…）因此查不到價，被列進 no_price（畫面上和海外持股
    同一張清單），金額也少算。只在例外時重試，正常情況請求數不變。
    """
    try:
        d = datetime.datetime.strptime(date_str, "%Y%m%d").date()
    except ValueError as e:
        print(f"[TPEx] {date_str} 抓取失敗: {e}")
        return {}
    url = ("https://www.tpex.org.tw/www/zh-tw/afterTrading/otc"
           f"?date={d.strftime('%Y/%m/%d')}&type=EW&response=json")
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20, context=_SSL) as r:
                resp = json.loads(r.read().decode("utf-8"))
            rows = (resp.get("tables") or [{}])[0].get("data") or []
            out = {}
            for row in rows:                       # [代號, 名稱, 收盤, ...]
                try:
                    out[row[0].strip()] = float(str(row[2]).replace(",", ""))
                except (ValueError, IndexError):
                    pass
            print(f"[TPEx] 上櫃收盤 {date_str}（{len(out)} 檔）")
            return out
        except Exception as e:
            print(f"[TPEx] {date_str} 抓取失敗: {e}")
            if i + 1 < attempts:
                print(f"[TPEx] {date_str} {wait} 秒後重試（第 {i + 2}/{attempts} 次）")
                time.sleep(wait)
    # 兩次都失敗才用：同一輪 fetch_etf.py 已驗證的同一天官方收盤（日期不同一律不用）
    saved = tpex_run_cache.load(date_str)
    if saved:
        print(f"[TPEx] {date_str} 改用同輪 fetch_etf 已取得的官方上櫃收盤（{len(saved)} 檔）")
        return saved
    print(f"[WARN] [TPEx] {date_str} 上櫃收盤取得失敗，本次上櫃持股異動會進 no_price、不計金額")
    return {}


def fetch_twse_closes(max_lookback=6, end=None, attempts=2, wait=5):
    """回傳 (date_str, {股票代碼: 收盤價})。找不到回 (None, {})。

    連線例外時同一天最多再試一次，才往前一天找。2026-12-22 09:00 那輪 20261221
    單次 DNS 失敗就直接退到 20261218：資料日 12-21 的異動會被拿 12-18 的收盤價
    換算（那輪剛好只有海外持股，沒算錯金額），而且這種錯不會進 no_price、
    事後不會被 reprice_no_price 修正。休市（stat 不是 OK）不重試，請求數不變。
    """
    now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    base = end or now_tw.date()
    for delta in range(max_lookback):
        d = base - datetime.timedelta(days=delta)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y%m%d")
        url = ("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
               f"?date={ds}&type=ALLBUT0999&response=json")
        resp = None
        for i in range(attempts):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20, context=_SSL) as r:
                    resp = json.loads(r.read().decode("utf-8"))
                break
            except Exception as e:
                print(f"[TWSE] {ds} 失敗: {e}")
                if i + 1 < attempts:
                    print(f"[TWSE] {ds} {wait} 秒後重試（第 {i + 2}/{attempts} 次）")
                    time.sleep(wait)
        if resp is None:
            print(f"[WARN] [TWSE] {ds} 收盤價取得失敗，改往前一個交易日找，"
                  f"資料日 {ds} 的異動金額可能用到前一日價格")
            continue
        try:
            if resp.get("stat") != "OK":
                continue
            tables = resp.get("tables", [])
            if len(tables) < 9 or not tables[8].get("data"):
                continue
            out = {}
            for row in tables[8]["data"]:
                try:
                    out[row[0].strip()] = float(str(row[8]).replace(",", ""))
                except (ValueError, IndexError):
                    pass
            print(f"[TWSE] 收盤價來源 {ds}（{len(out)} 檔）")
            return ds, out
        except Exception as e:
            print(f"[TWSE] {ds} 失敗: {e}")
    print("[TWSE] 收盤價抓取失敗，本次無法換算金額")
    return None, {}


# ══════════════════════════════════════════════════════════════
# 持股容器
#   代碼在「同一檔 ETF 之內」理應唯一，但各市場的號碼空間是重疊的：
#   00986A 同時持有台積電 2330 與東京 6981 村田製作所、8306 三菱UFJ，
#   全是裸四碼。真撞到同一碼時，dict 預設行為是後者無聲蓋掉前者
#   ——持股少一檔、名稱直接消失，畫面上完全看不出來。
#   這個子類別只負責「出聲」，不改任何行為（撞號當下仍然是後者勝）。
#   註：不要改用「比對名稱來判斷是不是台股」那條路。2026-10-01 量過：
#   投信寫全名、交易所寫簡稱，1158 筆台股持股有 58 筆對不上
#   （台積電 vs 台灣積體電路製造、聯電 vs 聯華電子…），假警報比真問題多。
# ══════════════════════════════════════════════════════════════
class _Holdings(dict):
    def __setitem__(self, k, v):
        if k in self:
            old = (self.get(k) or {}).get("name", "")
            new = (v or {}).get("name", "")
            if not hasattr(self, "dups"):
                self.dups = []
            self.dups.append(f"{k}「{old}」被「{new}」覆蓋")
            print(f"[DUP] 代碼 {k} 重複：「{old}」→「{new}」，前者會消失")
        super().__setitem__(k, v)


# ══════════════════════════════════════════════════════════════
# Adapter：統一投信（www.ezmoney.com.tw）
#   GET  /                        取 session cookie（少了會 302 迴圈）
#   POST /ETF/Transaction/GetPCF  {"fundCode","date","specificDate"}
#   持股在 asset[AssetCode=="ST"].Details
#   fundCode 是投信內部代碼（63YTW…），不是股票代號
# ══════════════════════════════════════════════════════════════
TSIT_FUNDS = {
    "00981A": ("49YTW", "主動統一台股增長"),
    "00403A": ("63YTW", "主動統一升級50"),
    "00988A": ("61YTW", "主動統一全球創新"),
    "00411A": ("64YTW", "主動統一前沿科技"),
}

_TSIT_DATE_BASIS = "details-taipei-v1"


def _tsit_holding_date(values, as_of):
    """統一股票明細的同一個台北日期；PCF生效日不拿來代替持股基準日。"""
    tz = datetime.timezone(datetime.timedelta(hours=8))
    dates = set()
    for value in values:
        if not isinstance(value, str):
            return None
        try:
            m = re.fullmatch(r"/Date\((-?\d+)\)/", value)
            if m:
                day = datetime.datetime.fromtimestamp(int(m[1]) / 1000, tz).date()
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                day = datetime.date.fromisoformat(value)
            else:
                stamp = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=tz)
                day = stamp.astimezone(tz).date()
            if day > as_of:
                return None
            dates.add(day)
        except (ValueError, TypeError, OverflowError, OSError):
            return None
    return next(iter(dates)).isoformat() if len(dates) == 1 else None


def _tsit_date_guard(etfs, prev):
    """舊日期基準只初始化一次、不造Flow；可信基準之後拒絕來源倒退。"""
    old = (prev or {}).get("etfs") or {}
    initialized = set()
    result = prev
    for code in TSIT_FUNDS:
        incoming = etfs.get(code)
        if not incoming:
            continue
        before = old.get(code)
        if not before:
            continue
        if before.get("date_basis") != _TSIT_DATE_BASIS:
            if result is prev:
                result = dict(prev, etfs=dict(old))
            result["etfs"][code] = dict(incoming)
            initialized.add(code)
            print(f"[統一] {code} 初始化明細台北日基準，本輪不計新 Flow")
        elif incoming.get("data_date", "") < before.get("data_date", ""):
            del etfs[code]
            print(f"[統一] {code} 資料日倒退，保留既有可信快照與 Flow")
    return result, initialized


def fetch_tsit(date_obj, specific=False):
    """specific=True 時抓指定日期的歷史 PCF（統一的 API 支援，用來回補前一交易日）。"""
    op = _opener()
    try:
        op.open("https://www.ezmoney.com.tw/", timeout=20).read()
    except Exception as e:
        print(f"[統一] 取 cookie 失敗: {e}")
        return {}

    out = {}
    for ticker, (fund_code, name) in TSIT_FUNDS.items():
        payload = json.dumps({
            "fundCode": fund_code,
            "date": _roc(date_obj),
            "specificDate": specific,
        }).encode("utf-8")
        req = urllib.request.Request(
            "https://www.ezmoney.com.tw/ETF/Transaction/GetPCF",
            data=payload,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://www.ezmoney.com.tw/ETF/Transaction/PCF",
            },
        )
        try:
            raw = op.open(req, timeout=25).read().decode("utf-8")
            if raw.lstrip().startswith("<"):
                print(f"[統一] {ticker} 回傳 HTML（非 JSON），略過")
                continue
            d = json.loads(raw)
        except Exception as e:
            print(f"[統一] {ticker} 失敗: {e}")
            continue

        st = [a for a in (d.get("asset") or []) if a.get("AssetCode") == "ST"]
        details = (st[0].get("Details") or []) if st else []
        holdings = _Holdings()
        used_dates = []
        for x in details:
            code = str(x.get("DetailCode", "")).strip()
            try:
                share = int(x.get("Share") or 0)
            except (TypeError, ValueError):
                continue
            if code and share:
                used_dates.append(x.get("TranDate"))
                holdings[code] = {
                    "name": str(x.get("DetailName", "")).strip(),
                    "shares": share,
                }
        if holdings:
            data_date = _tsit_holding_date(used_dates, date_obj)
            if data_date is None:
                print(f"[統一] {ticker} 股票明細日期缺漏、混日或晚於查詢日，本次不採用")
                continue
            out[ticker] = {"name": name, "issuer": "統一",
                           "data_date": data_date, "holdings": holdings,
                           "date_basis": _TSIT_DATE_BASIS}
            print(f"[統一] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：永豐投信（sitc.sinopac.com）
#   PCF 頁面是靜態 HTML，預設就帶出 00410A 的完整持股表
# ══════════════════════════════════════════════════════════════
SINOPAC_FUNDS = {"00410A": "主動永豐科技趨勢"}


def fetch_sinopac(date_obj, specific=False):
    """POST 表單查詢：fundId + hDate。查詢日 D 取回的是「資料日期 D-1」的 PCF。"""
    url = "https://sitc.sinopac.com/SinopacEtfs/Etfs/Pcf"
    body = urllib.parse.urlencode({
        "fundId": "00410A",
        "hDate": date_obj.strftime("%Y-%m-%d"),
        "op": "",
    }).encode()
    try:
        req = urllib.request.Request(url, data=body, headers={
            "User-Agent": UA,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": url,
        })
        html = urllib.request.urlopen(req, timeout=25, context=_SSL).read().decode("utf-8", "replace")
    except Exception as e:
        print(f"[永豐] 失敗: {e}")
        return {}

    # 表格列：<td>代碼</td><td>名稱</td>…<td>股數</td>
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.S | re.I)
    tag = re.compile(r"<[^>]+>")
    holdings = _Holdings()
    for tr in rows:
        cells = [tag.sub("", c).replace("&nbsp;", " ").strip()
                 for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(cells) < 3:
            continue
        code = cells[0]
        if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
            continue
        for c in cells[2:]:
            n = c.replace(",", "")
            if n.isdigit() and int(n) > 0:
                holdings[code] = {"name": cells[1], "shares": int(n)}
                break

    if not holdings:
        print("[永豐] 解析不到持股，頁面結構可能改了")
        return {}
    # 頁面上有「資料日期：2026/09/23」，永豐落後 1 天（統一落後 2 天），各家不同
    m = re.search(r"資料日期[：:]\s*(\d{4})[/-](\d{2})[/-](\d{2})", html)
    data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None
    name = SINOPAC_FUNDS["00410A"]
    print(f"[永豐] 00410A {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
    return {"00410A": {"name": name, "issuer": "永豐",
                       "data_date": data_date, "holdings": holdings}}


# ══════════════════════════════════════════════════════════════
# Adapter：凱基投信（www.kgifund.com.tw）
#   POST /Fund/RedemptionVC  fundID=<內部代碼>&queryDate=<YYYY/MM/DD 或空>
#   回傳 HTML 片段，表格欄位 [代碼, 名稱, 股數, 權重]，名稱是 HTML 實體編碼
#   ⚠ <input id="DataDate"> 是**公告日**（交割生效日），不是資料日：queryDate=D 回的是 D 公告、
#     內容為「D 的前一交易日」持股；不帶 queryDate 時 DataDate 甚至是未來日（2026-10-08 晚上查得 10/12）。
#     真正的資料日是淨值／現金差額那幾行括號裡的日期「(YYYY/MM/DD)」（00407A incident，2026-10-08）
#   fundID 同樣是投信內部代碼（00407A → J024），不是股票代號
# ══════════════════════════════════════════════════════════════
KGI_FUNDS = {"00407A": ("J024", "主動凱基台灣")}


def fetch_kgi(date_obj, specific=False):
    import html as _html
    url = "https://www.kgifund.com.tw/Fund/RedemptionVC"
    out = {}
    for ticker, (fund_id, name) in KGI_FUNDS.items():
        body = urllib.parse.urlencode({
            "fundID": fund_id,
            "queryDate": date_obj.strftime("%Y/%m/%d") if specific else "",
        }).encode()
        try:
            req = urllib.request.Request(url, data=body, headers={
                "User-Agent": UA,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": "https://www.kgifund.com.tw/Fund/RedemptionList",
            })
            page = urllib.request.urlopen(req, timeout=25, context=_SSL).read().decode("utf-8", "replace")
        except Exception as e:
            print(f"[凱基] {ticker} 失敗: {e}")
            continue

        # 資料日＝淨值／現金差額那幾行括號裡的日期。
        # ⚠ 以前取「頁面上所有不超過今天的日期中最新的那個」：早上那輪公告日剛好＝今天會被誤取，
        #   內容卻是前一交易日持股；收盤後同一個日期又對到新持股 → 同資料日不同內容，
        #   build_flow 判 not_updated，換股整個被吃掉（00407A 9/30、10/1、10/5、10/7 四次）。
        #   括號日期全部一致才採用，不一致或沒有就不給資料日（寧可沒有，也不要錯日期）。
        paren = {f"{a}-{b}-{c}" for a, b, c in
                 re.findall(r"\((\d{4})/(\d{2})/(\d{2})\)", page)}
        data_date = paren.pop() if len(paren) == 1 else None
        if data_date is None:
            # fail closed：沒有唯一可信的資料日就整檔不交出去 → main() 走既有 KEEP，
            # 快照與 Flow 都不會被碰到，也不會寫入 null 日期
            print(f"[凱基] {ticker} 讀不到唯一的資料日（括號日期 {sorted(paren) or '無'}），本次不採用")
            _page_hint("凱基", page, ("<tr", "DataDate", "淨值", "查無"))
            time.sleep(1)
            continue

        tag = re.compile(r"<[^>]+>")
        holdings = _Holdings()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
            cells = [_html.unescape(tag.sub("", c)).replace("\xa0", " ").strip()
                     for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
            if len(cells) < 3 or not re.fullmatch(r"\d{4,6}[A-Z]?", cells[0]):
                continue
            try:
                share = int(cells[2].replace(",", ""))
            except ValueError:
                continue
            if share:
                holdings[cells[0]] = {"name": cells[1], "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "凱基",
                           "data_date": data_date, "holdings": holdings}
            print(f"[凱基] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：台新投信（www.tsit.com.tw）
#   POST /ETF/Home/Pcf  ETF_ID=<股票代號>&DATA_DATE=<YYYY-MM-DD>
#   這家直接用股票代號，不用內部代碼；DATA_DATE 可查歷史，且當天就有資料
#   表格欄位 [代號, 名稱, 股數, 持股權重]，代號帶彭博後綴（"2330 TT"）
# ══════════════════════════════════════════════════════════════
TSIT_TAISHIN_FUNDS = {
    "00986A": "主動台新龍頭成長",
    "00987A": "主動台新優勢成長",
    "00416A": "主動台新臺灣中小",
}


def fetch_taishin(date_obj, specific=False):
    import html as _html
    url = "https://www.tsit.com.tw/ETF/Home/Pcf"
    out = {}
    for ticker, name in TSIT_TAISHIN_FUNDS.items():
        body = urllib.parse.urlencode({
            "ETF_ID": ticker,
            "DATA_DATE": date_obj.strftime("%Y-%m-%d"),
            "FUND_TYPE": "ALL",
        }).encode()
        try:
            req = urllib.request.Request(url, data=body, headers={
                "User-Agent": UA,
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": url,
            })
            page = urllib.request.urlopen(req, timeout=25, context=_SSL).read().decode("utf-8", "replace")
        except Exception as e:
            print(f"[台新] {ticker} 失敗: {e}")
            continue

        if ticker == "00416A":
            # A newly listed fund must not inherit the site's default PCF if
            # the selector was ignored. Bind both the hidden ID and fund title.
            ids = re.findall(r'<input\b[^>]*\bname="ETF_ID"[^>]*\bvalue="([^"]+)"', page, re.I)
            titles = [re.sub(r"\s+", "", _html.unescape(re.sub(r"<[^>]+>", "", title)))
                      for title in re.findall(r"<h4\b[^>]*>(.*?)</h4>", page, re.S | re.I)]
            if ids != [ticker] or titles.count("台新臺灣中小主動式ETF基金(00416A)") != 1:
                print(f"[台新] {ticker} 回應基金身分未核實，保留前值")
                continue

        # DATA_DATE 只是把我們送進去的值原樣回傳，不是真的資料日；
        # 真正的最新資料日在 MAX_DATE。取兩者較早的那個才正確。
        def _pick(name):
            m = re.search(name + r'[^>]*value="(\d{4})-(\d{2})-(\d{2})"', page)
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None
        echoed, newest = _pick("DATA_DATE"), _pick("MAX_DATE")
        data_date = min(x for x in (echoed, newest) if x) if (echoed or newest) else None

        tag = re.compile(r"<[^>]+>")
        holdings = _Holdings()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
            cells = [_html.unescape(tag.sub("", c)).replace("\xa0", " ").strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            if len(cells) < 3:
                continue
            # 代號帶彭博後綴，"2330 TT" / "MSFT US"，取空白前那段
            code = cells[0].split()[0] if cells[0] else ""
            if not re.fullmatch(r"[0-9A-Z]{3,6}", code):
                continue
            try:
                share = int(cells[2].replace(",", ""))
            except ValueError:
                continue
            if share:
                holdings[code] = {"name": cells[1], "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "台新",
                           "data_date": data_date, "holdings": holdings}
            print(f"[台新] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：中國信託投信（www.ctbcinvestments.com）
#   Vue SPA，資料走 JSON API，但要先換 token：
#     1. POST /API/home/AuthToken  token=www.ctbcinvestments.com（寫死的初始值）
#        → 回 Data.token（真 token，約 115 字元）
#     2. POST /API/etf/Buyback?token=<真token>  body {FID, StartDate, token}
#        token 要同時放 query 與 body，缺一不可
#   持股在 Data.Detail[Code=="STOCK"].Data，欄位 code_/name_/qty_
#   資料日用「淨值日期」，不是「公告日」（公告日是次一營業日）
#   FID 是投信內部代碼，可由 /API/etf/ETFCNOList 取得
# ══════════════════════════════════════════════════════════════
CTBC_API   = "https://www.ctbcinvestments.com/API/"
CTBC_FUNDS = {
    "00406A": ("E0038", "主動中信台灣收益"),
    "00983A": ("E0034", "主動中信ARK創新"),
    "00995A": ("E0036", "主動中信台灣卓越"),
}


def _ctbc_read(req, timeout):
    """Same public official API only; never forward its token across a redirect."""
    parsed = urllib.parse.urlsplit(req.full_url)
    if (parsed.scheme != "https" or parsed.netloc != "www.ctbcinvestments.com" or
            parsed.fragment or req.get_method() != "POST" or
            parsed.path not in ("/API/home/AuthToken", "/API/etf/Buyback")):
        raise ValueError("unexpected CTBC public route")

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    op = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(
        context=ssl.create_default_context()))
    with op.open(req, timeout=timeout) as response:
        if response.status != 200 or response.geturl() != req.full_url:
            raise ValueError("unexpected CTBC response destination")
        raw = response.read(2_500_001)
    if len(raw) > 2_500_000:
        raise ValueError("CTBC response too large")
    return json.loads(raw.decode("utf-8"))


def _ctbc_token():
    body = json.dumps({"token": "www.ctbcinvestments.com"}).encode()
    req = urllib.request.Request(
        CTBC_API + "home/AuthToken?token=www.ctbcinvestments.com", data=body,
        headers={"User-Agent": UA, "Content-Type": "application/json; charset=utf-8"})
    return _ctbc_read(req, 20)["Data"]["token"]


def fetch_ctbc(date_obj, specific=False):
    try:
        token = _ctbc_token()
    except Exception as e:
        print(f"[中信] 取 token 失敗: {e}")
        return {}

    out = {}
    for ticker, (fid, name) in CTBC_FUNDS.items():
        body = json.dumps({"FID": fid, "token": token,
                           "StartDate": date_obj.strftime("%Y/%m/%d")}).encode()
        url = CTBC_API + "etf/Buyback?token=" + urllib.parse.quote(token, safe="")
        try:
            req = urllib.request.Request(url, data=body, headers={
                "User-Agent": UA, "Content-Type": "application/json; charset=utf-8"})
            d = _ctbc_read(req, 25)
        except Exception as e:
            print(f"[中信] {ticker} 失敗: {e}")
            continue
        if not isinstance(d, dict) or d.get("ResultCode") != 0 or not isinstance(d.get("Data"), dict):
            print(f"[中信] {ticker} 回應異常，保留前值")
            continue

        data = d["Data"]
        heads = data.get("Data")
        if not isinstance(heads, list) or len(heads) != 1 or not isinstance(heads[0], dict):
            print(f"[中信] {ticker} 回應缺同基金表頭，保留前值")
            continue
        head = heads[0]
        if (head.get("ETF_ID") != ticker or head.get("FID") != fid or
                re.sub(r"\s+", "", str(head.get("FundName", ""))) != re.sub(r"\s+", "", name)):
            print(f"[中信] {ticker} 回應基金身分不符，保留前值")
            continue
        # 用淨值日期，不是公告日——公告日是次一營業日
        raw = str(head.get("淨值日期") or head.get("每受益權單位淨資產價值DATE") or "")
        m = re.search(r"(\d{4})[/-](\d{2})[/-](\d{2})", raw)
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

        holdings = _Holdings()
        for grp in data.get("Detail") or []:
            if grp.get("Code") != "STOCK":
                continue                       # 期貨/選擇權/現金不算持股
            for x in grp.get("Data") or []:
                code = str(x.get("code_", "")).strip()
                try:
                    share = int(float(str(x.get("qty_", "0")).replace(",", "")))
                except ValueError:
                    continue
                if code and share:
                    holdings[code] = {"name": str(x.get("name_", "")).strip(),
                                      "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "中信",
                           "data_date": data_date, "holdings": holdings}
            print(f"[中信] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：群益投信（www.capitalfund.com.tw，Angular）
#   POST /CFWeb/api/etf/buyback   {"fundId":"<內部碼>","date":null|"YYYY-MM-DD"}
#   **要 /CFWeb 前綴**，裸 /api/... 是 404
#   fundId 由 POST /CFWeb/api/etf/items 取得（fundNo ↔ stockNo 對照）
#   持股在 data.stocks，欄位 stocNo/stocName/share
#   資料日用 pcf.date2（date1 是未來的公告生效日，同凱基/中信的陷阱）
# ══════════════════════════════════════════════════════════════
CAPITAL_API = "https://www.capitalfund.com.tw/CFWeb/api/etf/"


def _capital_post(path, payload):
    req = urllib.request.Request(
        CAPITAL_API + path,
        data=json.dumps(payload).encode() if payload is not None else b"null",
        headers={"User-Agent": UA, "Content-Type": "application/json",
                 "Referer": "https://www.capitalfund.com.tw/etf/transaction/buyback"})
    with urllib.request.urlopen(req, timeout=25, context=_SSL) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_capital(date_obj, specific=False):
    try:
        items = _capital_post("items", None).get("data") or []
    except Exception as e:
        print(f"[群益] 取基金清單失敗: {e}")
        return {}
    funds = {x["stockNo"]: (x["fundNo"], x.get("shortName", ""))
             for x in items if str(x.get("stockNo", "")).endswith("A")}

    out = {}
    for ticker, (fund_no, name) in funds.items():
        try:
            d = _capital_post("buyback", {
                "fundId": fund_no,
                "date": date_obj.strftime("%Y-%m-%d") if specific else None,
            }).get("data") or {}
        except Exception as e:
            print(f"[群益] {ticker} 失敗: {e}")
            continue

        pcf = d.get("pcf") or {}
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(pcf.get("date2") or ""))
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

        holdings = _Holdings()
        for x in d.get("stocks") or []:
            code = str(x.get("stocNo", "")).strip()
            try:
                share = int(float(x.get("share") or 0))
            except (TypeError, ValueError):
                continue
            if code and share:
                holdings[code] = {"name": str(x.get("stocName", "")).strip(),
                                  "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "群益",
                           "data_date": data_date, "holdings": holdings}
            print(f"[群益] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：富邦投信（websys.fsit.com.tw）
#   GET /FubonETF/Fund/Assets.aspx?stkId=<代號>&lan=TW
#   ⚠ 持股**不在** PCF 頁（Pcf.aspx 只有基金淨值等層級數字，一度讓我誤判
#     「富邦沒公開成分股」）。完整持股在「基金資產」頁 Assets.aspx。
#   表格欄位 [代號, 名稱, 股數, 市值, 權重]，只吃 stkId，沒有日期參數
# ══════════════════════════════════════════════════════════════
FUBON_FUNDS = {"00405A": "主動富邦台灣龍耀"}


def fetch_fubon(date_obj, specific=False):
    if specific:
        return {}          # Assets.aspx 沒有日期參數，查不了歷史
    out = {}
    for ticker, name in FUBON_FUNDS.items():
        url = ("https://websys.fsit.com.tw/FubonETF/Fund/Assets.aspx"
               f"?stkId={ticker}&lan=TW")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            page = urllib.request.urlopen(req, timeout=25, context=_SSL).read().decode("utf-8", "replace")
        except Exception as e:
            print(f"[富邦] {ticker} 失敗: {e}")
            continue

        tag = re.compile(r"<[^>]+>")
        holdings = _Holdings()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
            cells = [tag.sub("", c).replace("&nbsp;", " ").strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            if len(cells) < 3:
                continue
            code = cells[0].split()[0] if cells[0].split() else ""
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
                continue
            try:
                share = int(cells[2].replace(",", ""))
            except ValueError:
                continue
            if share:
                holdings[code] = {"name": cells[1], "shares": share}

        m = re.search(r"(\d{4})/(\d{2})/(\d{2})", page)
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None
        if holdings:
            out[ticker] = {"name": name, "issuer": "富邦",
                           "data_date": data_date, "holdings": holdings}
            print(f"[富邦] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：野村投信（www.nomurafunds.com.tw，Angular）
#   POST /API/ETFAPI/api/Fund/GetFundAssets  {"FundID":"00999A","SearchDate":null}
#   ⚠ SearchDate 是 nullable DateTime，傳空字串會 400，要傳 null 或日期
#   持股同樣不在 PCF 頁，而在「基金資產」：Entries.Data.Table 裡
#   TableTitle=="股票" 那一張，Rows = [代號, 名稱, 股數, 權重]，
#   資料日在該表的 NavDate
# ══════════════════════════════════════════════════════════════
NOMURA_FUNDS = {        # 00999A 改走下方 fetch_nomura_strict（驗證 TLS、禁轉址、嚴格解析）
    "00980A": "主動野村臺灣優選",
    "00985A": "主動野村台灣50",
}


def fetch_nomura(date_obj, specific=False):
    url = "https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets"
    out = {}
    for ticker, name in NOMURA_FUNDS.items():
        payload = {"FundID": ticker,
                   "SearchDate": date_obj.strftime("%Y-%m-%d") if specific else None}
        try:
            req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                headers={"User-Agent": UA, "Content-Type": "application/json",
                         "Referer": "https://www.nomurafunds.com.tw/ETFWEB/pcf"})
            d = json.loads(urllib.request.urlopen(req, timeout=25, context=_SSL)
                           .read().decode("utf-8"))
        except Exception as e:
            print(f"[野村] {ticker} 失敗: {e}")
            continue

        tables = (((d.get("Entries") or {}).get("Data") or {}).get("Table")) or []
        stock_tbl = next((t for t in tables if "股票" in str(t.get("TableTitle", ""))), None)
        if not stock_tbl:
            print(f"[野村] {ticker} 找不到股票表")
            continue
        m = re.search(r"(\d{4})/(\d{2})/(\d{2})", str(stock_tbl.get("NavDate") or ""))
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

        holdings = _Holdings()
        for row in stock_tbl.get("Rows") or []:
            if len(row) < 3:
                continue
            code = str(row[0]).strip()
            try:
                share = int(float(str(row[2]).replace(",", "")))
            except ValueError:
                continue
            if code and share:
                holdings[code] = {"name": str(row[1]).strip(), "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "野村",
                           "data_date": data_date, "holdings": holdings}
            print(f"[野村] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ── 野村 00420A（NOV23 C）＋00999A（NOV23 00999A 傳輸）：同一個 GetFundAssets 官方端點，走獨立的嚴格路徑 ──
#   00420A 新接；00999A 原走 fetch_nomura（urllib＋_SSL 不驗證），11/23 15:00 真 run TLS 握手逾時 → fetched:false。
#   00980A／00985A 仍走 fetch_nomura、行為不變。每檔各發一次請求。
#   這兩檔：驗證 TLS（系統信任庫＋主機名）、禁轉址、回應網址須精確等於端點；
#   Entries.FundID、股票表唯一且表頭精確、表 NavDate＝FundAsset.NavDate、整數股數、代碼唯一，任一列不符 → 整檔本輪不採用（KEEP）。
#   資料日一律用官方 NavDate（不改成查詢日）。只取最新一份、不支援歷史回補：00420A 首輪只建基準；00999A 快照已有前值（萬一遺失也只建新基準），不從空快照算買賣。
#   海外代碼（000660 KS、6857 JP、688072 C1…）原樣保留尾碼，不與台股裸碼混；查無台股收盤 → 既有 no_price 股數條列，不填金額。
#   每檔每輪只發一次請求（逾時 25 秒、不重試）；逾時／拒用 → 既有 KEEP（fetched:false），前值與舊異動原樣保留。期貨表不讀（與既有行為同）。
NOMURA_API = "https://www.nomurafunds.com.tw/API/ETFAPI/api/Fund/GetFundAssets"
NOMURA_STRICT_FUNDS = {"00420A": ("主動野村亞洲科技", "2026-11-19"),
                       "00999A": ("主動野村臺灣高息", "2026-05-05")}
_NOMURA_COLS = ["股票代號", "股票名稱", "股數", "權重(%)"]
_NOMURA_CODE = re.compile(r"\d{4,6}[A-Z]?|[A-Z0-9]{1,8} [A-Z][A-Z0-9]")
_NOMURA_SSL = ssl.create_default_context()


class _NomuraNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "野村來源轉址拒用（→ %s）" % newurl, headers, fp)


def _nomura_strict_post(payload):
    req = urllib.request.Request(NOMURA_API, data=json.dumps(payload).encode(), headers={
        "User-Agent": UA, "Content-Type": "application/json", "Referer": "https://www.nomurafunds.com.tw/ETFWEB/pcf"})
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_NOMURA_SSL), _NomuraNoRedirect())
    with opener.open(req, timeout=25) as r:
        if r.status != 200 or r.geturl() != NOMURA_API:
            raise ValueError("野村回應狀態或來源不符：%s %s" % (r.status, r.geturl()))
        body = r.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("回應過大")
    return body


def _nomura_date(v):
    m = re.fullmatch(r"(\d{4})/(\d{2})/(\d{2})", v) if isinstance(v, str) else None
    if not m:
        raise ValueError("NavDate 格式不符：%r" % (v,))
    return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()


def parse_nomura_strict(ticker, body, today=None):
    """野村 GetFundAssets 回應 → {name, issuer, data_date, holdings}；不符 → ValueError（不猜、不略過壞列）。"""
    name, listed = NOMURA_STRICT_FUNDS[ticker]
    d = json.loads(body.decode("utf-8"))
    e = d.get("Entries") if isinstance(d, dict) else None
    if not isinstance(e, dict) or d.get("StatusCode") != 0 or type(d.get("StatusCode")) is not int:
        raise ValueError("查無資料或狀態碼非 0")
    if e.get("FundID") != ticker:
        raise ValueError("基金代號不符：%r" % (e.get("FundID"),))
    data = e.get("Data")
    if not isinstance(data, dict) or not isinstance(data.get("FundAsset"), dict) or not isinstance(data.get("Table"), list):
        raise ValueError("回應缺少 FundAsset／Table")
    tables = [t for t in data["Table"] if isinstance(t, dict) and t.get("TableTitle") == "股票"]
    if len(tables) != 1 or [c.get("Name") if isinstance(c, dict) else None for c in tables[0].get("Columns") or []] != _NOMURA_COLS:
        raise ValueError("股票表缺少、重複或欄位不符")
    dd = _nomura_date(tables[0].get("NavDate"))
    if _nomura_date(data["FundAsset"].get("NavDate")) != dd:
        raise ValueError("股票表與基金資產 NavDate 不一致")
    today = today or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
    if not listed <= dd <= today:
        raise ValueError("資料日 %s 不在上市日 %s 與今天 %s 之間" % (dd, listed, today))
    holdings = _Holdings()
    for r in tables[0].get("Rows") or []:
        if not (isinstance(r, list) and len(r) == 4 and all(isinstance(x, str) for x in r)) \
                or not _NOMURA_CODE.fullmatch(r[0]) or not r[1].strip() \
                or not re.fullmatch(r"\d{1,3}(?:,\d{3})*|\d+", r[2]) \
                or not re.fullmatch(r"\d{1,3}(?:\.\d+)?", r[3]) or r[0] in holdings:
            raise ValueError("持股列格式不符：%r" % (r,))
        share = int(r[2].replace(",", ""))
        if share <= 0 or not 0 < float(r[3]) <= 100:
            raise ValueError("持股股數／權重不合理：%r" % (r,))
        holdings[r[0]] = {"name": r[1].strip(), "shares": share}
    if not holdings:
        raise ValueError("股票表沒有持股列")
    return {"name": name, "issuer": "野村", "data_date": dd, "holdings": holdings}


def fetch_nomura_strict(date_obj, specific=False):
    out = {}
    if specific:
        return out          # 不做歷史回補：首輪只建基準
    for ticker, (name, _listed) in NOMURA_STRICT_FUNDS.items():
        try:
            body = _nomura_strict_post({"FundID": ticker, "SearchDate": None})
        except Exception as e:
            print(f"[野村] {ticker} 失敗: {e}")
            continue
        try:
            out[ticker] = parse_nomura_strict(ticker, body)
        except (ValueError, UnicodeError, KeyError, TypeError, AttributeError) as e:
            print(f"[野村] {ticker} {name}：官方回應非預期（{e}），本輪不採用")
            continue
        print(f"[野村] {ticker} {name}：{len(out[ticker]['holdings'])} 檔，資料日 {out[ticker]['data_date']}")
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：復華投信（www.fhtrust.com.tw）
#   GET /api/assetsExcel/<內部碼>/<YYYYMMDD>  → 直接下載 xlsx（完整持股）
#   ⚠ 基金頁 /ETF/etf_detail/<內部碼>#stockhold 只顯示**前十大**，
#     /api/ETFPcf 的持股陣列是空的，/api/stockhold 是月報——都不能用。
#     完整持股只在那個 Excel 下載連結裡（頁面上的「檔案下載」按鈕）。
#   xlsx 用標準庫 zipfile + ElementTree 解，不加相依套件
#   內部碼 ETF23/24/25/26，可由 /ETF/trade_list 的 <option> 取得
# ══════════════════════════════════════════════════════════════
FUHWA_FUNDS = {
    "00991A": ("ETF23", "主動復華未來50"),
    "00998A": ("ETF24", "主動復華金融股息"),
    "00986D": ("ETF25", "主動復華金融債息"),
    "00409A": ("ETF26", "主動復華全球50"),
    "00418A": ("ETF27", "主動復華台灣新星"),      # 2026-11-13 NEW_ACTIVE_HOLDINGS：嚴格驗證（見 FUHWA_STRICT）
}

# NEW_ACTIVE_HOLDINGS（2026-11-13）：新接的復華股票型只走嚴格解析，任何一項不符 → 本輪不採用（交既有 KEEP、fetched:false）。
# 標題列＝完整基金名＋（證劵代碼：代號）、唯一「日期:」列且＝下載網址日期、唯一精確表頭、每一列都必須是有效股票列。
# 既有四檔維持原解析（不在本單範圍）。
FUHWA_STRICT = {"00418A": "復華台灣新星主動式ETF基金"}
_FUHWA_HEAD = ["證券代號", "證券名稱", "股數", "金額", "權重(%)"]
_FUHWA_FUT_HEAD = ["期貨代號", "期貨名稱", "口數", "金額", "權重(%)"]
_FUHWA_FUT_CODE = re.compile(r"[A-Z]{2,4}\d{6}")   # 台灣期交所商品＋到期年月，例 WTX202612


def _fuhwa_stock_strict(ticker, rows, url):
    """→ (data_date, holdings)；不符 → ValueError。"""
    if not rows or rows[0] != ["%s（證劵代碼：%s）" % (FUHWA_STRICT[ticker], ticker)]:
        raise ValueError("基金身分列不符")
    dates = [re.fullmatch(r"日期:\s*(\d{4})/(\d{2})/(\d{2})", r[0]) for r in rows if len(r) == 1 and r[0].startswith("日期")]
    if len(dates) != 1 or not dates[0]:
        raise ValueError("資料日缺少或重複")
    dd = "%s-%s-%s" % dates[0].groups()
    try:
        datetime.date.fromisoformat(dd)            # R1 F1：2026-02-30 等不存在的日期在此拒用
    except ValueError:
        raise ValueError("資料日 %s 不是有效日期" % dd)
    if url.rsplit("/", 1)[-1] != dd.replace("-", ""):
        raise ValueError("資料日 %s 與下載網址日期不符" % dd)
    if dd > datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat():
        raise ValueError("資料日在未來")
    heads = [i for i, r in enumerate(rows) if r == _FUHWA_HEAD]
    if len(heads) != 1 or any(r and r[0] in ("證券代號", "股票代號") for i, r in enumerate(rows) if i != heads[0]):
        raise ValueError("持股表頭缺少、重複或欄位不符")
    # NOV27：股票表之後可接一段「期貨」表（2026-11-26 起，例 WTX202612／30 口）。只認精確表頭＋逐列嚴格驗證；
    # 期貨口數不進股票 holdings（不是股數、不做 Flow）。表頭變形、重複、出現在股票表前、空段或壞列 → 整檔拒用。
    fut = [i for i, r in enumerate(rows) if r and r[0] in ("期貨代號", "期貨名稱")]
    end = len(rows)
    if fut:
        if len(fut) != 1 or rows[fut[0]] != _FUHWA_FUT_HEAD or fut[0] <= heads[0] + 1:
            raise ValueError("期貨表頭重複、位置或欄位不符：%r" % (rows[fut[0]],))
        end = fut[0]
        seen = set()
        for r in rows[end + 1:]:
            if (len(r) != 5 or not _FUHWA_FUT_CODE.fullmatch(r[0]) or not r[1].strip() or r[0] in seen
                    or not re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})*", r[2])
                    or not re.fullmatch(r"\d{1,3}(?:,\d{3})*", r[3]) or not re.fullmatch(r"\d{1,3}\.\d{1,4}%", r[4])):
                raise ValueError("期貨列格式不符：%r" % (r,))
            seen.add(r[0])
        if not seen:
            raise ValueError("期貨表頭後沒有期貨列")
    holdings = _Holdings()
    for r in rows[heads[0] + 1:end]:
        if len(r) != 5 or not (re.fullmatch(r"\d{4,6}[A-Z]?", r[0]) or _BBG.fullmatch(r[0])) or not r[1].strip() \
                or not re.fullmatch(r"\d{1,3}(?:,\d{3})*", r[2]) or r[0] in holdings:
            raise ValueError("持股列格式不符：%r" % (r,))
        share = int(r[2].replace(",", ""))
        if share <= 0:
            raise ValueError("持股股數非正：%r" % (r,))
        holdings[r[0]] = {"name": r[1].strip(), "shares": share}
    if not holdings:
        raise ValueError("沒有持股列")
    return dd, holdings

# 海外股票的彭博代碼：「TICKER 市場別」，市場別固定兩個大寫字母
#   NVDA US / 6981 JP / 000660 KS / AV/ LN（英傑華，ticker 裡有斜線）
# 要排除的是債券 ISIN（US89117F8Z56，12 碼、沒有空格）和表頭（證券代號）。
# 2026-10-02 實測 4 檔復華基金共 123 種非台股代碼：這條收下 93 種全是股票
# （00409A 40、00998A 53），排除 30 種全是 00986D 金融債的 ISIN 與表頭，零誤判。
_BBG = re.compile(r"[A-Z0-9][A-Z0-9/.-]{0,7} [A-Z]{2}")


def _xlsx_rows(blob):
    """把 xlsx 位元組解成 list[list[str]]。只支援單一工作表，夠用了。"""
    import zipfile, io as _io
    import xml.etree.ElementTree as ET
    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    z = zipfile.ZipFile(_io.BytesIO(blob))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        shared = ["".join(t.text or "" for t in si.iter(NS + "t"))
                  for si in root.findall(NS + "si")]
    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    out = []
    for row in sheet.iter(NS + "row"):
        vals = []
        for c in row.iter(NS + "c"):
            v = c.find(NS + "v")
            s = v.text if v is not None else ""
            if c.get("t") == "s" and s:
                s = shared[int(s)]
            vals.append(s or "")
        out.append(vals)
    return out


# 00986D 主動復華金融債息（PO 2026-11-07 核准最小相容）：官方 XLSX 只有期貨「口數」、債券「面額」、
#   基金「單位數」三段。沒有可採正數股票／基金單位時回「非股票」狀態，不把面額或口數當股數，
#   也不讓空 holdings 走到 build_flow 被算成賣光。格式任何一處對不上 → 拒用（＝本輪沒取得）。
_NE_FULL_NAME = {"00986D": "復華全球金融債券入息主動式ETF基金"}
_NE_HEADERS = {
    "futures": ["期貨代號", "期貨名稱", "口數", "金額", "權重(%)"],
    "bonds":   ["證券代碼", "證券名稱", "面額", "債券結算價格", "債券應收利息(NTD)", "債券市值 (NTD)", "權重(%)"],
    "funds":   ["基金代號", "基金名稱", "單位數", "金額", "權重(%)"],
}
_NE_NAV_LABELS = ("基金資產淨值", "基金在外流通單位數", "基金每單位淨值")
_INT = re.compile(r"\d{1,3}(?:,\d{3})*|\d+")


def fuhwa_non_equity(ticker, rows, url, blob, checked_on):
    """回傳有效非股票狀態；有正數基金單位 → None；格式不符 → ValueError。（前案契約，給既有呼叫端）"""
    return fuhwa_positions(ticker, rows, url, blob, checked_on)[1]


def fuhwa_positions(ticker, rows, url, blob, checked_on):
    """官方 XLSX 三區部位 → (positions, status 或 None)。基金單位全為 0 才另附前案 non_equity_status。
    格式、身分、日期、表頭、單位、數值、重複代碼任一處不符 → ValueError（壞檔或缺段不能當 0）。"""
    rows = [[c.strip() for c in r] for r in rows if any(c.strip() for c in r)]
    full = _NE_FULL_NAME[ticker]
    if not rows or not rows[0][0].startswith(full) or len(rows[0]) != 1 \
            or re.findall(r"[（(]證[劵券]代碼[：:]\s*([0-9A-Z]+)[）)]", rows[0][0]) != [ticker]:
        raise ValueError("表頭不是同一檔基金（完整名稱＋代號）")
    dates = [m for r in rows for m in re.findall(r"日期[：:]\s*(\d{4})/(\d{2})/(\d{2})", " ".join(r))]
    if len(dates) != 1 or rows[1] != ["日期: %s/%s/%s" % dates[0]]:
        raise ValueError("資料日不是唯一一個")
    as_of = "%s-%s-%s" % dates[0]
    try:
        datetime.date.fromisoformat(as_of)
    except ValueError:
        raise ValueError("資料日無效")
    nav = rows[2:8]
    if [r for i, r in enumerate(nav) if i % 2 == 0] != [[x] for x in _NE_NAV_LABELS] \
            or not all(len(r) == 1 and re.fullmatch(r"[\d,]+(?:\.\d+)?", r[0]) for i, r in enumerate(nav) if i % 2):
        raise ValueError("淨值區塊格式不符")
    pos = {k: [i for i, r in enumerate(rows) if r == h] for k, h in _NE_HEADERS.items()}
    if any(len(pos[s]) != 1 for s in ("futures", "bonds")) or len(pos["funds"]) > 1:
        raise ValueError("三段表頭缺少或重複")
    funds_provided = bool(pos["funds"])
    f, b, u = pos["futures"][0], pos["bonds"][0], pos["funds"][0] if funds_provided else len(rows)
    if not (f == 8 < b < u):
        raise ValueError("三段順序不符")
    num = lambda v: int(v.replace(",", ""))
    futures, bonds, funds = [], [], []
    for r in rows[f + 1:b]:
        if len(r) != 5 or not r[0] or not _INT.fullmatch(r[2]):
            raise ValueError("期貨列格式不符")
        futures.append({"code": r[0], "name": r[1], "contracts": num(r[2])})
    for r in rows[b + 1:u]:
        m = re.fullmatch(r"\(([A-Z]{3})\)(" + _INT.pattern + ")", r[2]) if len(r) == 7 else None
        if not m or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", r[0]):
            raise ValueError("債券列格式不符")
        bonds.append({"code": r[0], "name": r[1], "currency": m.group(1), "face": num(m.group(2))})
    if not any(x["face"] > 0 for x in bonds):
        raise ValueError("沒有正額債券部位")
    for r in rows[u + 1:] if funds_provided else []:
        if len(r) != 5 or not r[0] or not _INT.fullmatch(r[2]):
            raise ValueError("基金列格式不符")
        funds.append({"code": r[0], "name": r[1], "units": num(r[2])})
    if not funds_provided:
        funds = None                            # 未提供不等於零，禁止產生基金清空差額
    source = {"url": url, "sha256": hashlib.sha256(blob).hexdigest()}
    positions = {"format": NE_POSITIONS_FORMAT if funds_provided else "non-equity-positions/v2", "code": ticker, "as_of": as_of, "source": source,
                 "futures": futures, "bonds": bonds, "funds": funds}
    try:
        check_non_equity_positions(ticker, ticker, positions, checked_on)   # 重複代碼、數值、網址、未來日期
    except DataInvalid as e:
        raise ValueError(str(e))
    if funds is None or any(x["units"] for x in funds):
        return positions, None          # 有正數基金單位：仍取三區部位，但不是前案「全無持股」狀態
    st = {"format": NON_EQUITY_FORMAT, "code": ticker, "status": "not_applicable", "as_of": as_of,
          "sections": list(NON_EQUITY_SECTIONS),
          "source": {"url": url, "sha256": hashlib.sha256(blob).hexdigest()}}
    try:
        check_non_equity_status(ticker, ticker, st, checked_on)
    except DataInvalid as e:
        raise ValueError(str(e))
    return positions, st


def fetch_fuhwa(date_obj, specific=False):
    out = {}
    for ticker, (fund_id, name) in FUHWA_FUNDS.items():
        page_url = f"https://www.fhtrust.com.tw/ETF/etf_detail/{fund_id}"
        if specific:
            url = ("https://www.fhtrust.com.tw/api/assetsExcel/"
                   f"{fund_id}/{date_obj.strftime('%Y%m%d')}")
        else:
            # 各檔的最新資料日不同，自己亂猜會拿到 12 bytes 的「查無資料」，
            # 所以先從基金頁的「檔案下載」連結讀出一個已知存在的日期當下界。
            try:
                req = urllib.request.Request(page_url, headers={"User-Agent": UA})
                page = urllib.request.urlopen(req, timeout=25, context=_SSL).read().decode("utf-8", "replace")
                m = re.search(r"/api/assetsExcel/%s/(\d{8})" % fund_id, page)
            except Exception as e:
                print(f"[復華] {ticker} 讀基金頁失敗: {e}")
                continue
            if not m:
                print(f"[復華] {ticker} 基金頁找不到下載連結")
                continue
            # ⚠ 頁面連結會落後於實際檔案。2026-09-30 實測 00991A 頁面停在
            #   09/24，但 API 上 09/29 的 xlsx 早就有了——只讀連結會讓這檔
            #   PCF 永遠卡住、前端一直空白。所以拿連結日期當**下界**，
            #   從查詢日往回找第一個抓得到的（查無資料只回 12 bytes，很快）。
            link_day = datetime.datetime.strptime(m.group(1), "%Y%m%d").date()
            cands = []
            d = date_obj
            while d >= link_day and len(cands) < 10:
                cands.append(d)
                d -= datetime.timedelta(days=1)
            if link_day not in cands:
                cands.append(link_day)
            url = None
            for d in cands:
                probe = ("https://www.fhtrust.com.tw/api/assetsExcel/"
                         f"{fund_id}/{d.strftime('%Y%m%d')}")
                try:
                    head = urllib.request.Request(probe, headers={
                        "User-Agent": UA, "Referer": page_url})
                    if urllib.request.urlopen(head, timeout=20, context=_SSL).read(2) == b"PK":
                        url = probe
                        if d != link_day:
                            print(f"[復華] {ticker} 頁面連結停在 {link_day}，"
                                  f"實際最新是 {d}")
                        break
                except Exception:
                    continue
            if not url:
                print(f"[復華] {ticker} {link_day}~{date_obj} 都抓不到檔案")
                continue

        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": page_url})
            blob = urllib.request.urlopen(req, timeout=30, context=_SSL).read()
            if not blob.startswith(b"PK"):    # 查無資料時回的是一小段文字
                print(f"[復華] {ticker} 該日無資料（{url[-8:]}）")
                continue
            rows = _xlsx_rows(blob)
        except Exception as e:
            print(f"[復華] {ticker} 失敗: {e}")
            continue

        if ticker in FUHWA_STRICT:
            try:
                data_date, holdings = _fuhwa_stock_strict(ticker, rows, url)
            except ValueError as e:
                print(f"[復華] {ticker} {name}：官方檔非預期格式（{e}），本輪不採用")
                continue
            out[ticker] = {"name": name, "issuer": "復華", "data_date": data_date, "holdings": holdings}
            print(f"[復華] {ticker} {name}：{len(holdings)} 檔（嚴格驗證），資料日 {data_date}")
            time.sleep(1)
            continue

        data_date = None
        holdings = _Holdings()
        other = 0
        for r in rows:
            joined = " ".join(r)
            m = re.search(r"日期[：:]\s*(\d{4})[/-](\d{2})[/-](\d{2})", joined)
            if m and not data_date:
                data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            if len(r) < 3 or not r[0].strip():
                continue
            code = r[0].strip()
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
                # 海外股票一定要留著。算不出台幣金額沒關係，下游會把它們歸進
                # no_price，前端的藍色海外清單就靠這個列出「換了哪一支」。
                # ⚠ 2026-10-02 以前這裡無條件 continue，00409A 主動復華全球50
                #   的 41 檔海外持股被整批丟掉，畫面上只剩 10 檔台股——一檔
                #   「全球50」只顯示 20% 的持股，而且看起來一切正常。
                #   不是 adapter 掛掉，是解析時自己把資料扔了，最難發現的那種。
                if not _BBG.fullmatch(code):
                    other += 1          # 債券 ISIN、表頭等真的不是股票的
                    continue
            try:
                share = int(str(r[2]).replace(",", ""))
            except ValueError:
                continue
            if share:
                holdings[code] = {"name": r[1].strip(), "shares": share}

        if ticker in NON_EQUITY_FUNDS:
            # 三區格式完整有效 → 一律走部位模式（含基金正數單位），不進股票 holdings／Flow
            try:
                pos, st = fuhwa_positions(ticker, rows, url, blob, datetime.datetime.now(
                    datetime.timezone(datetime.timedelta(hours=8))).date().isoformat())
            except ValueError as e:
                # 三區驗證失敗＝本輪未取得。不可因舊股票 parser 仍讀得到列就改走股票路徑：
                # 那會清掉既有部位基準、以 fetched:true 冒充成功（X R1 F1）。沿用既有紀錄，fetched:false。
                print(f"[復華] {ticker} {name}：官方檔非預期格式（{e}），本輪不採用（不退回股票路徑）")
                continue
            else:
                out[ticker] = dict({"name": name, "issuer": "復華", "non_equity_positions": pos},
                                   **({"non_equity_status": st} if st else {}))
                print(f"[復華] {ticker} {name}：官方三區部位（期貨 {len(pos['futures'])}／債券 {len(pos['bonds'])}／"
                      f"基金 {len(pos['funds']) if pos['funds'] is not None else '未提供'}），資料日 {pos['as_of']}，不適用股票 Flow")
                continue
        if not holdings:
            # 別靜默跳過——講清楚是「沒有可用持股」還是「解析失敗」
            print(f"[復華] {ticker} {name}：無可用持股"
                  f"（無法辨識標的 {other} 筆，多半是債券 ISIN），略過")
            continue
        if holdings:
            out[ticker] = {"name": name, "issuer": "復華",
                           "data_date": data_date, "holdings": holdings}
            sea = sum(1 for c in holdings if " " in c)
            print(f"[復華] {ticker} {name}：{len(holdings)} 檔"
                  f"（台股 {len(holdings) - sea}、海外 {sea}），"
                  f"資料日 {data_date or '?'}")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：安聯投信（etf.allianzgi.com.tw，Angular，寫法與野村幾乎相同）
#   1. GET  /webapi/api/AntiForgery/GetAntiForgeryToken  → 設 X-XSRF-TOKEN cookie
#   2. POST /webapi/api/Fund/GetFundAssets  {"FundID":"E0003"}
#      **必須帶 X-XSRF-TOKEN header**，少了就所有端點一律 400
#      （回應有 ASP.NET Core 的 traceId，代表請求有進到應用程式、不是 WAF 擋）
#   持股在 Entries.Data.Table 裡 TableTitle 含「股票」那張，
#   Rows = [序號, 代號, 名稱, 股數, 權重]（**第一欄是序號，代號在 index 1**）
#   資料日用 FundAsset.NavDate（PCFDate 是未來的公告日）
#   E000x 對股票代號的對照由淨值比對確認
# ══════════════════════════════════════════════════════════════
ALLIANZ_API   = "https://etf.allianzgi.com.tw/webapi/api/"
ALLIANZ_FUNDS = {
    "00984A": ("E0001", "主動安聯台灣高息"),
    "00993A": ("E0002", "主動安聯台灣"),
    "00402A": ("E0003", "主動安聯美國科技"),
    "00412A": ("E0004", "主動安聯亞半導體"),
}


def _allianz_new_holdings(ticker, payload, today, expected_fund="E0004"):
    """Strict first registration; existing Allianz readers keep their contract."""
    if not re.fullmatch(r"\d{4,6}[A-Z]?", ticker) or not re.fullmatch(r"E\d{4}",expected_fund) or not isinstance(payload, dict) or type(payload.get("StatusCode")) is not int or payload["StatusCode"] != 0:
        raise ValueError("安聯新基金回應狀態不符")
    e = payload.get("Entries")
    if not isinstance(e, dict) or e.get("FundID") != expected_fund:
        raise ValueError("安聯基金身分不符")
    data = e.get("Data")
    asset = data.get("FundAsset") if isinstance(data, dict) else None
    if not isinstance(asset, dict):
        raise ValueError("安聯基金日期缺少")
    nav, pcf = asset.get("NavDate"), asset.get("PCFDate")
    if not all(isinstance(x, str) and re.fullmatch(r"\d{4}/\d{2}/\d{2}", x) for x in (nav, pcf)):
        raise ValueError("安聯日期格式不符")
    day = datetime.date.fromisoformat(nav.replace("/", "-"))
    publication = datetime.date.fromisoformat(pcf.replace("/", "-"))
    if day > today or day > publication:
        raise ValueError("安聯資料日不合理")
    tables = data.get("Table")
    if not isinstance(tables, list):
        raise ValueError("安聯持股表缺少")
    stocks = [t for t in tables if isinstance(t, dict) and str(t.get("TableTitle", "")).startswith("股票 (")]
    columns = ["序號", "股票代號", "股票名稱", "股數", "權重(%)"]
    if len(stocks) != 1 or not isinstance(stocks[0].get("Columns"), list) or [c.get("Name") if isinstance(c, dict) else None for c in stocks[0]["Columns"]] != columns:
        raise ValueError("安聯持股欄位不符")
    rows = stocks[0].get("Rows")
    if not isinstance(rows, list) or not rows:
        raise ValueError("安聯持股列缺少")
    holdings = _Holdings()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, list) or len(row) != 5 or not all(isinstance(x, str) for x in row):
            raise ValueError("安聯持股列格式不符")
        ordinal, code, name, amount, _weight = row
        if ordinal != str(i) or not (re.fullmatch(r"\d{4,6}[A-Z]?", code) or _BBG.fullmatch(code) or re.fullmatch(r"\d{6} C2", code)) or not name.strip() or code in holdings or not re.fullmatch(r"(?:0|[1-9]\d{0,2}(?:,\d{3})*|[1-9]\d*)", amount):
            raise ValueError("安聯持股代號或整數股數不符")
        shares = int(amount.replace(",", ""))
        if shares <= 0:
            raise ValueError("安聯股數非正")
        holdings[code] = {"name": name.strip(), "shares": shares}
    return day.isoformat(), holdings


class _AllianzNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url,code,"安聯來源轉址拒用",headers,fp)


def _allianz_verified_session():
    import http.cookiejar
    jar=http.cookiejar.CookieJar()
    op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),_AllianzNoRedirect())
    op.addheaders=[('User-Agent',UA)]
    url=ALLIANZ_API+'AntiForgery/GetAntiForgeryToken'
    with op.open(url,timeout=20) as resp:
        if resp.status!=200 or resp.geturl()!=url:raise ValueError('安聯來源回應不符')
        resp.read(2000001)
    token=next((cookie.value for cookie in jar if cookie.name.upper().endswith('XSRF-TOKEN')),None)
    if not token:raise ValueError('安聯防偽憑證未取得')
    return op,token


def _allianz_verified_post(op,token,path,payload):
    if path not in ('Category/GetFundDropdownOptions','Fund/GetFundAssets'):raise ValueError('安聯查詢路徑不符')
    url=ALLIANZ_API+path
    req=urllib.request.Request(url,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','X-XSRF-TOKEN':token,'Referer':'https://etf.allianzgi.com.tw/'})
    with op.open(req,timeout=25) as resp:
        if resp.status!=200 or resp.geturl()!=url:raise ValueError('安聯回應來源不符')
        body=resp.read(2000001)
    if len(body)>2000000:raise ValueError('安聯回應過大')
    return json.loads(body)


AUTO_DISCOVERED_CODES = set()


ALLIANZ_NEW_QUOTA = 2      # 每輪「未知新商品」探索上限（與已採用動態成員的例行更新分開計）


def fetch_allianz_discovered(date_obj,specific=False):
    """Bounded auto-onboarding + R1 F2 continued updates for new Allianz ETFs of the verified same schema.
    Official ISIN identity + LIVE official fund directory must match every run; never guess or reuse stored IDs.
    Requests per run (no retries): 0 if nothing to do; otherwise 1 token GET + 1 directory POST
    + 1 asset POST per persisted dynamic member present in this run's official list (M)
    + at most ALLIANZ_NEW_QUOTA asset POSTs for unknown new codes.  Total max = 2 + M + 2.
    """
    if specific:return {}
    import active_holdings_coverage as coverage
    listed=coverage.current_rows(ROOT,'主動安聯') or {}
    members=[listed[c] for c in sorted(coverage.dynamic_members(ROOT)) if c in listed and c not in ALLIANZ_FUNDS]
    candidates=coverage.discovery_candidates(ROOT,'主動安聯',set(ALLIANZ_FUNDS)|{r['code'] for r in members})
    if not candidates and not members:return {}
    out={};report={'run':coverage.run_key(),'checked_at':time.time(),'attempted':[],'candidates':[r['code'] for r in candidates],
                   'members':[r['code'] for r in members],'updated':[],'adopted':[],'unresolved':{}}
    today=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    try:
        op,token=_allianz_verified_session()
        directory=_allianz_verified_post(op,token,'Category/GetFundDropdownOptions',{'TypeID':-1})
        if type(directory.get('StatusCode')) is not int or directory['StatusCode']!=0 or not isinstance(directory.get('Entries'),list):raise ValueError('安聯官方基金清單不符')

        def one(row,kind):
            code,name=row['code'],row['name']
            matches=[e for e in directory['Entries'] if isinstance(e,dict) and e.get('SecuritiesCode')==code]
            if len(matches)!=1 or matches[0].get('FundShortName')!=name or not isinstance(matches[0].get('FundFullName'),str) or not matches[0]['FundFullName'].startswith('安聯') or not re.fullmatch(r'E\d{4}',str(matches[0].get('FundNo',''))):
                report['unresolved'][code]='官方基金清單身分未對上';return
            fid=matches[0]['FundNo']                    # 每輪取自即時官方目錄，不用任何記憶 ID
            try:
                payload=_allianz_verified_post(op,token,'Fund/GetFundAssets',{'FundID':fid})
                dd,holdings=_allianz_new_holdings(code,payload,today,expected_fund=fid)
                out[code]={'name':name,'issuer':'安聯','data_date':dd,'holdings':holdings};report[kind].append(code);AUTO_DISCOVERED_CODES.add(code)
            except Exception as exc:report['unresolved'][code]=str(exc)[:200]

        for row in members:one(row,'updated')            # 已採用成員：每檔 1 次持股查詢，不佔新探索額度
        for row in candidates[:ALLIANZ_NEW_QUOTA]:
            report['attempted'].append(row['code']);one(row,'adopted')
        for row in candidates[ALLIANZ_NEW_QUOTA:]:report['unresolved'][row['code']]='本輪自動接線額度已滿，下輪續查'
    except Exception as exc:report['error']=str(exc)[:200]
    coverage.atomic(ROOT/'logs/active_discovery_allianz.json',report)
    print('[ACTIVE-DISCOVERY] '+json.dumps(report,ensure_ascii=False))
    return out


def fetch_allianz(date_obj, specific=False):
    if specific:
        return {}          # 沒有日期參數，查不了歷史
    op = _opener()
    try:
        op.open(ALLIANZ_API + "AntiForgery/GetAntiForgeryToken", timeout=20).read()
    except Exception as e:
        print(f"[安聯] 取防偽 token 失敗: {e}")
        return {}
    # CookieJar 掛在 HTTPCookieProcessor handler 上
    xsrf = ""
    for h in op.handlers:
        for c in getattr(h, "cookiejar", None) or []:
            if c.name.upper().endswith("XSRF-TOKEN"):
                xsrf = c.value
    if not xsrf:
        print("[安聯] 拿不到 X-XSRF-TOKEN cookie")
        return {}

    out = {}
    verified = None
    for ticker, (fid, name) in ALLIANZ_FUNDS.items():
        if ticker == "00412A":
            try:
                if verified is None:verified=_allianz_verified_session()
                d=_allianz_verified_post(*verified,'Fund/GetFundAssets',{'FundID':fid})
                dd,hs=_allianz_new_holdings(ticker,d,datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date())
                out[ticker]={'name':name,'issuer':'安聯','data_date':dd,'holdings':hs}
                print(f"[安聯] {ticker} {name}：{len(hs)} 檔（嚴格驗證），資料日 {dd}")
            except Exception as exc:print(f"[安聯] {ticker} 官方來源未採用: {exc}")
            continue
        req = urllib.request.Request(
            ALLIANZ_API + "Fund/GetFundAssets",
            data=json.dumps({"FundID": fid}).encode(),
            headers={"Content-Type": "application/json",
                     "X-XSRF-TOKEN": xsrf,
                     "Referer": f"https://etf.allianzgi.com.tw/etf-info/{fid}?tab=4"})
        try:
            d = json.loads(op.open(req, timeout=25).read().decode("utf-8"))
        except Exception as e:
            print(f"[安聯] {ticker} 失敗: {e}")
            continue

        data = (d.get("Entries") or {}).get("Data") or {}
        m = re.search(r"(\d{4})/(\d{2})/(\d{2})",
                      str((data.get("FundAsset") or {}).get("NavDate") or ""))
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

        tbl = next((t for t in (data.get("Table") or [])
                    if "股票" in str(t.get("TableTitle", ""))), None)
        holdings = _Holdings()
        for row in (tbl or {}).get("Rows") or []:
            if len(row) < 4:
                continue
            code = str(row[1]).strip()          # row[0] 是序號
            try:
                share = int(float(str(row[3]).replace(",", "")))
            except ValueError:
                continue
            if code and share:
                holdings[code] = {"name": str(row[2]).strip(), "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "安聯",
                           "data_date": data_date, "holdings": holdings}
            print(f"[安聯] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        else:
            print(f"[安聯] {ticker} {name}：解析不到持股")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：第一金投信（www.fsitc.com.tw）
#   POST /WebAPI.aspx/Get_hd  {"pStrFundID","pStrDate"}  → ASP.NET page method
#   回傳 {"d": "<JSON 字串>"}，要再 json.loads 一次（雙層）。
#   欄位：A=股票代號 B=股票名稱 C=權重% D=股數  group=1 才是股票
#         （group=4 現金、group=5 彙總列，都要濾掉）
#   ⚠ 兩個坑：
#     1. pStrDate 是「查詢上界、不含當日」——傳 2026/09/24 會拿到 09-23 的持股。
#        所以要抓 D 日資料得傳 D+1；傳空字串則回最新一份。一律以回傳的
#        sdate 為準，不要用送出去的日期。
#     2. 回應有時是 Big5（cp950）不是 UTF-8，硬解 utf-8 會炸。
#   基金頁上看得到的那張「資產明細」表只有比重沒有股數，不能用；股數只在這支 API。
#   fundid 對照：頁面 FundDetail.aspx?ID=<fundid>
# ══════════════════════════════════════════════════════════════
FSITC_FUNDS = {
    "00994A": ("182", "主動第一金台股優"),
    "00408A": ("183", "主動第一金優股息"),
}


def _fsitc_json(raw):
    """第一金的回應在 UTF-8 / Big5 之間飄，先試 UTF-8 再退 cp950。"""
    for enc in ("utf-8", "cp950"):
        try:
            return json.loads(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    return json.loads(raw.decode("cp950", "replace"))


def fetch_fsitc(date_obj, specific=False):
    url = "https://www.fsitc.com.tw/WebAPI.aspx/Get_hd"
    # pStrDate 不含當日，所以要 D 日的資料得往後推一天
    q = ((date_obj + datetime.timedelta(days=1)).strftime("%Y/%m/%d")
         if specific else "")
    out = {}
    for ticker, (fund_id, name) in FSITC_FUNDS.items():
        try:
            req = urllib.request.Request(url,
                data=json.dumps({"pStrFundID": fund_id, "pStrDate": q}).encode(),
                headers={"User-Agent": UA,
                         "Content-Type": "application/json; charset=utf-8",
                         "Referer": "https://www.fsitc.com.tw/FundDetail.aspx"
                                    f"?ID={fund_id}"})
            d = _fsitc_json(urllib.request.urlopen(req, timeout=25, context=_SSL).read())
            rows = json.loads(d.get("d") or "[]")
        except Exception as e:
            print(f"[第一金] {ticker} 失敗: {e}")
            continue

        stock = [r for r in rows if str(r.get("group")) == "1"]
        if not stock:
            print(f"[第一金] {ticker} {name}：{q or '最新'} 無資料")
            continue

        dates = sorted({str(r.get("sdate") or "")[:10] for r in stock} - {""})
        data_date = dates[-1] if dates else None

        holdings = _Holdings()
        for r in stock:
            code = str(r.get("A") or "").strip()
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
                continue          # 現金、期貨之類的非個股列
            try:
                share = int(float(str(r.get("D") or "").replace(",", "")))
            except ValueError:
                continue
            if share:
                holdings[code] = {"name": str(r.get("B") or "").strip(),
                                  "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "第一金",
                           "data_date": data_date, "holdings": holdings}
            print(f"[第一金] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date or '?'}")
        else:
            print(f"[第一金] {ticker} {name}：解析不到持股（{len(stock)} 列股票但無股數）")
        time.sleep(1)
    return out

# ══════════════════════════════════════════════════════════════
# Adapter：兆豐投信（www.megafunds.com.tw）
#   trade_pcf.aspx 是傳統 ASP.NET WebForms，持股直接 server-render 在 <tr> 裡。
#   POST 回去時 __EVENTTARGET=fund_id、fund_id=23（兆豐台灣豐收＝00996A）。
#   ⚠ 不要先送 category_id 篩「主動式ETF」——那會觸發一次 postback 把 fund_id
#     的 <option> 清空；初始頁本來就列齊全部基金，直接送 fund_id 就好。
#   ⚠ 又是公告日陷阱：輸入框 qdt 和標題上那個日期都是**公告日**（未來的交割日，
#     實測 09/24 的持股掛在 09/29 公告）。真正的資料日在 #div_prev_unit_total
#     的「YYYY/MM/DD 預估發行受益權單位數」那行。
#     qdt 給 D 會拿到「D 的前一營業日」的持股，所以要 D 的資料得送 D+1。
# ══════════════════════════════════════════════════════════════
MEGA_URL   = "https://www.megafunds.com.tw/MEGA/etf/trade_pcf.aspx"
MEGA_FUNDS = {"00996A": ("23", "主動兆豐台灣豐收")}

# 備援來源：基金商品頁 etf_product.aspx?id=<同一組 fund_id>
#   2026-09-28~10-02，trade_pcf 在 GitHub Actions 上連續 18 次排程回空（本機正常），
#   整整 5 個交易日沒有新資料。商品頁拿的是同一份持股，但：
#     * 單純 GET，不用 ASP.NET postback、viewstate、__EVENTTARGET
#     * 持股與股數跟 PCF **完全吻合**（2026-10-02 實測 52 檔、總股數 5,488,386 一致）
#     * 頁面自己標「持股比重 資料來源：兆豐投信，YYYY/MM/DD」
#   ⚠ 那個日期是真的資料日，不是「今天」——同日實測 id=21/22 標 10/01、
#     id=18/19/20/23 標 10/02，會隨基金不同，所以可以信。
#   ⚠ 只有最新一份，沒有歷史查詢，所以只在 specific=False 時當備援；
#     bootstrap 回補前一份仍然只能靠 trade_pcf 的 qdt。
MEGA_PRODUCT = "https://www.megafunds.com.tw/MEGA/etf/etf_product.aspx?id={}"
# D-046：fetch_mega 每次呼叫後，各代號實際採用的來源（只供兆豐 collector 判斷，不寫進 out／Active Flow）：
#   "mega_trade_pcf"（PCF 成功）｜"mega_product"（商品頁備援）｜"mega_feed"（feed 交接檔）｜None（都沒有）
MEGA_LAST_SOURCE = {}


def _mega_opener():
    from mega_transport import MegaOpener
    return MegaOpener(_opener(), {value[0] for value in MEGA_FUNDS.values()})


def _mega_product(fund_id):
    """回傳 (資料日, holdings)；抓不到或缺資料日回 (None, None)。"""
    try:
        op = _mega_opener()
        h = op.open(MEGA_PRODUCT.format(fund_id), timeout=30
                    ).read().decode("utf-8", "replace")
    except Exception as e:
        print(f"[兆豐] 商品頁失敗: {type(e).__name__}: {e}")
        return None, None
    m = re.search(r"持股比重\s*資料來源：兆豐投信，(\d{4})/(\d{2})/(\d{2})", _plain(h))
    data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None
    holdings = _Holdings()
    # 列是 div 排版不是 <table>：<div class="fund-info …"> 裡四個 fund-content
    for blk in re.split(r'<div class="fund-info', h)[1:]:
        cells = [re.sub(r"<[^>]+>", "", x).replace("&nbsp;", " ").strip()
                 for x in re.findall(r'<div class="fund-content[^"]*">(.*?)</div>',
                                     blk[:1200], re.S)][:4]
        if len(cells) < 3 or not re.fullmatch(r"\d{4,6}[A-Z]?", cells[0]):
            continue
        try:
            share = int(cells[2].replace(",", ""))
        except ValueError:
            continue
        if share:
            holdings[cells[0]] = {"name": cells[1], "shares": share}
    if not (holdings and data_date):
        print(f"[兆豐] 商品頁解析不出東西（持股 {len(holdings)} 檔、"
              f"資料日 {data_date or '沒讀到'}）")
        return None, None
    return data_date, holdings


def fetch_mega(date_obj, specific=False):
    # qdt 是公告日、給 D 會回 D 前一營業日，所以要送「D 的下一個交易日」。
    # ⚠ 不能單純 +1 天：D+1 是週末或休市（2026-09-25 中秋、09-28 教師節）時官方回空，
    #   例如要 09/24 得送 09/29、要 10/02 得送 10/05（00996A incident Phase 2C 實測）。
    qdt = (mega_feed.next_trading_day(date_obj).strftime("%Y/%m/%d")
           if specific else "")
    out = {}
    MEGA_LAST_SOURCE.clear()
    for ticker, (fund_id, name) in MEGA_FUNDS.items():
        MEGA_LAST_SOURCE[ticker] = None
        try:
            op = _mega_opener()
            op.addheaders += [("Referer", MEGA_URL)]
            h0 = op.open(MEGA_URL, timeout=30).read().decode("utf-8", "replace")
            form = {}
            for m in re.finditer(r'<input[^>]*type="hidden"[^>]*>', h0):
                n = re.search(r'name="([^"]+)"', m.group(0))
                v = re.search(r'value="([^"]*)"', m.group(0))
                if n:
                    form[n.group(1)] = v.group(1) if v else ""
            pfx = "ctl00$ContentPlaceHolder1$"
            form.update({"__EVENTTARGET": pfx + "fund_id", "__EVENTARGUMENT": "",
                         pfx + "category_id": "", pfx + "fund_id": fund_id,
                         pfx + "qdt": qdt})
            req = urllib.request.Request(MEGA_URL,
                data=urllib.parse.urlencode(form, encoding="utf-8").encode(),
                headers={"Content-Type": "application/x-www-form-urlencoded"})
            h = op.open(req, timeout=30).read().decode("utf-8", "replace")
            pcf_ok = True
        except Exception as e:
            # 2026-09-28~10-02：本機抓得到（52 檔、資料日當天），GitHub Actions
            # 上卻連續 18 次排程回空。原因無從判斷，因為這裡只印了例外字串。
            # 要分辨「被擋 IP」「改版」「逾時」就得把現場留下來。
            print(f"[兆豐] {ticker} 失敗: {type(e).__name__}: {e}")
            body = getattr(e, "read", None)
            if body:                       # HTTPError 才有，看得到擋人的頁面長怎樣
                try:
                    print(f"[兆豐] HTTP {getattr(e, 'code', '?')} 回應前 200 字："
                          f"{_plain(body().decode('utf-8', 'replace'))[:200]}")
                except Exception:
                    pass
            # 2026-10-08 incident：這裡原本直接 continue，商品頁備援永遠跑不到——
            # Actions 上 trade_pcf 是 HTTP 403（CDN Access Denied），正好就是需要備援的情況。
            # 改成標記 PCF 失敗、往下走到同一段備援。
            pcf_ok = False
            h0 = h = ""
        if pcf_ok:
            _mega_parse_pcf(ticker, name, qdt, h0, h, form, out)
            if ticker in out:
                MEGA_LAST_SOURCE[ticker] = "mega_trade_pcf"

        # trade_pcf 沒拿到（例外或解析不到）就改走商品頁。只有最新一份，所以歷史查詢不適用
        # （bootstrap 回補前一份仍然得靠 qdt）。
        if ticker not in out and not specific:
            pd_date, pd_hold = _mega_product(fund_id)
            if pd_date and pd_hold:
                out[ticker] = {"name": name, "issuer": "兆豐",
                               "data_date": pd_date, "holdings": pd_hold}
                MEGA_LAST_SOURCE[ticker] = "mega_product"
                print(f"[兆豐] {ticker} {name}：改用商品頁 {len(pd_hold)} 檔，"
                      f"資料日 {pd_date}")
        # PCF 與商品頁都拿不到（Actions 上兩者皆 403）→ 讀本機 collector 交接的 feed。
        # 只採用驗證通過、且比目前快照新的資料；沒有就回空，交給既有 KEEP＋監控。
        if ticker not in out and not specific:
            cur = ((load_json(SNAPSHOT) or {}).get("etfs", {}).get(ticker) or {}).get("data_date")
            rec, basis = mega_feed.latest_valid(os.environ.get("MEGA_FEED_DIR", ""), ticker, cur,
                                                log=lambda m: print(f"[兆豐] {m}"))
            if rec:
                v = mega_feed.record_to_adapter(rec)
                hold = _Holdings()
                hold.update(v["holdings"])
                out[ticker] = dict(v, holdings=hold)
                MEGA_LAST_SOURCE[ticker] = "mega_feed"
                print(f"[兆豐] {ticker} {name}：改用 feed 交接檔 {len(hold)} 檔，"
                      f"資料日 {v['data_date']}（{rec['source']['id']}，抓取 {rec['fetched_at']}）")
        time.sleep(1)
    return out


_MEGA_DATE_OLD = re.compile(r'id="div_prev_unit_total".*?(\d{4})/(\d{2})/(\d{2})\s*預估發行受益權單位數', re.S)
# 2026-10 改版：#div_prev_unit_total 與「預估發行受益權單位數」消失，資料日改標在
#   <div class="ann-title">YYYY/MM/DD 每基數申購總價金差異額(元)</div>
#   <div class="ann-title">YYYY/MM/DD 每基數實際申購總價金(元)</div>
# （D-045 實測：查詢日期 10/14 → 這兩行都是 10/13；查詢日期 10/15 → 都是 10/14）
_MEGA_DATE_NEW = re.compile(r'class="ann-title">\s*(\d{4})/(\d{2})/(\d{2})\s*每基數(?:申購總價金差異額|實際申購總價金)')


def _mega_pcf_date(h):
    """trade_pcf 頁面的官方資料日。只認上面兩種明確標記，不取頁面第一個日期、查詢日期 qdt、抓取日或本機時鐘。
    回傳 (YYYY-MM-DD, "ok")；缺標記、日期不合法、多個標記日期不一致 → (None, 原因)。"""
    found = []
    for rx, tag in ((_MEGA_DATE_OLD, "舊版標記"), (_MEGA_DATE_NEW, "新版標記")):
        for m in rx.finditer(h):
            try:
                d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            except ValueError:
                return None, f"{tag}日期不合法 {m.group(0)[-40:]!r}"
            found.append((tag, d))
    if not found:
        return None, "找不到明確資料日標記（舊版 預估發行受益權單位數／新版 每基數申購總價金差異額）"
    dates = sorted({d for _, d in found})
    if len(dates) != 1:
        return None, f"資料日標記互相矛盾：{found}"
    return dates[0], "ok"


def _mega_parse_pcf(ticker, name, qdt, h0, h, form, out):
        """trade_pcf 的回應解析（原 fetch_mega 內聯程式，邏輯未改）。"""
        # 第一次 GET 就被擋的話，h0 會是一張不含表單的頁面，往下一定解析不出東西
        print(f"[兆豐] {ticker} 取得頁面 {len(h0)}/{len(h)} 字元，"
              f"hidden 欄位 {len(form)} 個")

        # D-046：資料日只認明確標記（舊版／2026-10 改版後新版），見 _mega_pcf_date
        data_date, why = _mega_pcf_date(h)
        if data_date is None:
            print(f"[兆豐] {ticker} 資料日判定：{why}")
        # D-046：新版頁面標「股票代號：XXXX」。postback 沒切到這檔時頁面停在預設基金（實測初始頁是 00690），
        # 若照樣解析會把別檔持股當成這檔——代號標記存在且不符就整筆不採用（舊版頁面沒有此標記則照舊）。
        mcode = re.search(r"股票代號：\s*([0-9A-Z]{4,6})", _plain(h))
        if mcode and mcode.group(1) != ticker:
            print(f"[兆豐] {ticker} 頁面是 {mcode.group(1)} 的申購買回清單，不採用")
            data_date = None

        holdings = _Holdings()
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S):
            cells = [re.sub(r"<[^>]+>", "", c).replace("&nbsp;", " ").strip()
                     for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
            if len(cells) < 3 or not re.fullmatch(r"\d{4,6}[A-Z]?", cells[0]):
                continue
            try:
                share = int(float(cells[2].replace(",", "")))
            except ValueError:
                continue
            if share:
                holdings[cells[0]] = {"name": cells[1], "shares": share}
        if holdings and data_date:
            out[ticker] = {"name": name, "issuer": "兆豐",
                           "data_date": data_date, "holdings": holdings}
            print(f"[兆豐] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date}")
        elif holdings:
            # 有持股卻讀不到資料日就整筆丟掉——寧可沒有，也不要拿錯日期去相減
            print(f"[兆豐] {ticker} {name}：抓到 {len(holdings)} 檔但讀不到資料日，略過")
        else:
            # 這條是 Actions 上最可能走到的路徑，但原本只印一句「無持股資料」，
            # 分不出是「這天真的沒公告」還是「頁面根本不是我們要的那張」。
            rows_n = len(re.findall(r"<tr[^>]*>", h))
            print(f"[兆豐] {ticker} {name}：{qdt or '最新'} 無持股資料"
                  f"（<tr> {rows_n} 列、資料日{'有' if data_date else '沒讀到'}、"
                  f"頁面{'有' if name in h else '沒有'}基金名稱）")
            print(f"[兆豐] 頁面文字前 300 字：{_plain(h)[:300]}")

# ══════════════════════════════════════════════════════════════
# Adapter：元大投信（www.yuantaetfs.com）
#   Nuxt SPA，但持股是 SSR 進 window.__NUXT__ 的 StockWeights 陣列，
#   直接從 HTML 解得出來，不用打 API（/api/bridge 那層試不出簽章）。
#   ⚠ __NUXT__ 是 minified IIFE：欄位值常常是 a/aB/dK 這種變數名，
#     要先把函式參數表和尾端實參對起來才讀得到值（_nuxt_vars）。
#   ⚠ 日期三選一，又是公告日陷阱：
#       anndate  20260929  公告日（未來）
#       predate  20260924  預估發行單位日
#       trandate 20260923  ← 交易日＝持股的資料日
#     頁面 DOM 上「交易日期: 2026/09/23」印的就是 trandate，用 DOM 那個最穩。
#   00990A 是全球型，持股多半是美股（code 形如 "NVDA US"），照樣收進來，
#   讓 build_flow 的 no_price 去標；濾掉會變成靜默漏資料。
# ══════════════════════════════════════════════════════════════
YUANTA_FUNDS = {"00990A": "主動元大AI新經濟"}


def _nuxt_vars(html):
    """把 window.__NUXT__=(function(a,b,...){...}(值1,值2,...)) 的變數表還原成 dict。"""
    m = re.search(r"window\.__NUXT__=\(function\(([^)]*)\)", html)
    if not m:
        return {}
    names = [n.strip() for n in m.group(1).split(",")]
    tail = html[html.find("window.__NUXT__"):]
    k = tail.rfind("}(")
    end = tail.rfind("))")
    if k < 0 or end < k:
        return {}
    vals, buf, depth, quote = [], "", 0, None
    for ch in tail[k + 2:end + 1]:
        if quote:
            buf += ch
            if ch == quote and not buf.endswith("\\" + quote):
                quote = None
            continue
        if ch in "\"'":
            quote = ch; buf += ch; continue
        if ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
        if ch == "," and depth == 0:
            vals.append(buf.strip()); buf = ""; continue
        buf += ch
    vals.append(buf.strip())
    return dict(zip(names, vals))


def _nuxt_val(raw, tbl):
    """欄位值可能是字面值，也可能是變數名，統一解成字串。"""
    raw = (raw or "").strip()
    if raw.startswith('"') or raw.startswith("'"):
        return raw[1:-1]
    if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,3}", raw):
        v = (tbl.get(raw) or "").strip()
        return v[1:-1] if v.startswith('"') or v.startswith("'") else v
    return raw


def fetch_yuanta(date_obj, specific=False):
    if specific:
        return {}          # 頁面沒有日期參數，查不了歷史
    out = {}
    for ticker, name in YUANTA_FUNDS.items():
        url = f"https://www.yuantaetfs.com/product/detail/{ticker}/ratio"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            h = urllib.request.urlopen(req, timeout=30, context=_SSL) \
                              .read().decode("utf-8", "replace")
        except Exception as e:
            print(f"[元大] {ticker} 失敗: {e}")
            continue

        # 資料日取 DOM 上印的「交易日期」，不要拿 anndate（那是未來的公告日）
        # 「交易日期:」和日期之間夾了一個 <br class="d-lg-none">，要允許標籤
        m = re.search(r"交易日期[:：]\s*(?:<[^>]+>\s*)*(\d{4})/(\d{2})/(\d{2})", h)
        data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else None

        tbl = _nuxt_vars(h)
        holdings = _Holdings()
        for mm in re.finditer(
                r"\{code:([^,{}]+),[^{}]*?name:([^,{}]+),[^{}]*?qty:([^,{}]+)\}", h):
            code = _nuxt_val(mm.group(1), tbl).strip()
            try:
                share = int(float(_nuxt_val(mm.group(3), tbl).replace(",", "")))
            except ValueError:
                continue
            if code and share:
                holdings[code] = {"name": _nuxt_val(mm.group(2), tbl).strip(),
                                  "shares": share}
        if holdings and data_date:
            out[ticker] = {"name": name, "issuer": "元大",
                           "data_date": data_date, "holdings": holdings}
            tw = sum(1 for c in holdings if re.fullmatch(r"\d{4,6}[A-Z]?", c))
            print(f"[元大] {ticker} {name}：{len(holdings)} 檔"
                  f"（台股 {tw}），資料日 {data_date}")
        elif holdings:
            print(f"[元大] {ticker} {name}：抓到 {len(holdings)} 檔但讀不到交易日期，略過")
        else:
            print(f"[元大] {ticker} {name}：__NUXT__ 裡解不到 StockWeights")
            _page_hint("元大", h, ("window.__NUXT__", "StockWeights", "qty:", "交易日期", ticker))
        time.sleep(1)
    return out

# ══════════════════════════════════════════════════════════════
# Adapter：摩根投信（am.jpmorgan.com）
#   AEM + React，PDP 頁靠 /FundsMarketingHandler/product-data 取全部資料。
#   關鍵是 role：country=tw 只有 role=twetf 會過，其他（per/ins/adv/retail…）
#   一律回 "Country/Role combination is not supported by FMA"。
#   cusip 就是 ISIN（TW00000401A1），頁面網址尾巴那串小寫就是它。
#   持股在 fundData.holdings.pcfEquityHoldings：
#     effectiveDate + data[].{securityTicker, securityDescription, shares}
#   這家難得沒有公告日陷阱——effectiveDate 直接就是資料日。
#   沒有日期參數（試過 effectiveDate/date/asOfDate/m12Date/holdingDate 都被忽略），
#   所以查不了歷史。
# ══════════════════════════════════════════════════════════════
JPM_API   = "https://am.jpmorgan.com/FundsMarketingHandler/product-data"
JPM_FUNDS = {
    "00401A": ("TW00000401A1", "主動摩根台灣鑫收"),
    "00989A": ("TW00000989A5", "主動摩根美國科技"),
}


def fetch_jpm(date_obj, specific=False):
    if specific:
        return {}          # API 吃不了日期參數，查不了歷史
    out = {}
    for ticker, (cusip, name) in JPM_FUNDS.items():
        url = (f"{JPM_API}?cusip={cusip}&country=tw&role=twetf&language=zh")
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": "https://am.jpmorgan.com/"})
            d = json.loads(urllib.request.urlopen(req, timeout=30, context=_SSL)
                           .read().decode("utf-8"))
        except Exception as e:
            print(f"[摩根] {ticker} 失敗: {e}")
            continue

        fund = d.get("fundData")
        if not fund:
            err = ((d.get("error") or {}).get("errorMessage") or "fundData 為空")
            print(f"[摩根] {ticker} {name}：{err}")
            continue

        pe = ((fund.get("holdings") or {}).get("pcfEquityHoldings")) or {}
        data_date = str(pe.get("effectiveDate") or "")[:10] or None

        holdings = _Holdings()
        for row in pe.get("data") or []:
            code = str(row.get("securityTicker") or "").strip()
            try:
                share = int(float(str(row.get("shares") or 0)))
            except (TypeError, ValueError):
                continue
            if code and share:
                holdings[code] = {"name": str(row.get("securityDescription") or "").strip(),
                                  "shares": share}
        if holdings and data_date:
            out[ticker] = {"name": name, "issuer": "摩根",
                           "data_date": data_date, "holdings": holdings}
            tw = sum(1 for c in holdings if re.fullmatch(r"\d{4,6}[A-Z]?", c))
            print(f"[摩根] {ticker} {name}：{len(holdings)} 檔"
                  f"（台股 {tw}），資料日 {data_date}")
        elif holdings:
            print(f"[摩根] {ticker} {name}：抓到 {len(holdings)} 檔但沒有 effectiveDate，略過")
        else:
            print(f"[摩根] {ticker} {name}：pcfEquityHoldings 是空的")
        time.sleep(1)
    for ticker, (cusip, name) in JPM_STRICT_FUNDS.items():
        url = (f"{JPM_API}?cusip={cusip}&country=tw&role=twetf&language=zh")
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Referer": "https://am.jpmorgan.com/"})
            raw = urllib.request.urlopen(req, timeout=30, context=_SSL).read()
            out[ticker] = parse_jpm_strict(ticker, raw, today=datetime.date.today().isoformat())
            print(f"[摩根] {ticker} {name}：{len(out[ticker]['holdings'])} 檔，"
                  f"資料日 {out[ticker]['data_date']}")
        except Exception as e:          # 不重試；抓不到走既有 KEEP
            print(f"[摩根] {ticker} {name} 拒用／失敗: {e}")
        time.sleep(1)
    return out


# ── 新接兩檔（2026-12-11，原件 tests/fixtures/jpm_0042{1,2}A_20261211.json）──
#   同一支 product-data，但全海外，代碼不能照舊用 securityTicker：
#   · 00421A 日股是裸四碼（8306 三菱UFJ、7203 豐田），在台股代碼空間合法 → 撞號就會
#     拿台股收盤價算出張冠李戴的金額。JPY 一律寫成彭博式「8306 JP」（前端認得 JP＝日）。
#   · 00422A 歐股同代碼不同公司：SAN＝西班牙桑坦德（ES0113900J37）＝法國賽諾菲（FR0000120578）、
#     UNI＝義大利 Unipol＝西班牙 Unicaja。只用代碼會互相覆蓋。
#     ISIN 國碼不是交易所（CH 在 ISIN 是瑞士、在彭博是中國），不拿來猜市場別，
#     非 TWD／JPY 一律寫成「代碼 ISIN」，穩定且唯一。
#   既有 00401A／00989A 不走這裡，代碼格式不變（避免新舊快照不可比）。
#   一致性：基金 ISIN、每列 navDate＝effectiveDate、股數正整數、代碼唯一，任一不符整筆拒用。
JPM_STRICT_FUNDS = {
    "00421A": ("TW00000421A9", "主動摩根日本鑫收"),
    "00422A": ("TW00000422A7", "主動摩根歐洲鑫收"),
}
_ISIN_RE = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


def parse_jpm_strict(ticker, raw, today=None):
    cusip, name = JPM_STRICT_FUNDS[ticker]
    d = json.loads(raw.decode("utf-8-sig"))
    fund = d.get("fundData") or {}
    if not fund:
        raise ValueError((d.get("error") or {}).get("errorMessage") or "fundData 為空")
    got = ((fund.get("shareClass") or {}).get("cusip") or "").strip()
    if got != cusip:
        raise ValueError(f"基金 ISIN 不符：{got!r} ≠ {cusip}")
    pe = (fund.get("holdings") or {}).get("pcfEquityHoldings") or {}
    data_date = str(pe.get("effectiveDate") or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_date):
        raise ValueError(f"effectiveDate 無法解析：{pe.get('effectiveDate')!r}")
    if today and data_date > today:
        raise ValueError(f"資料日 {data_date} 晚於今天 {today}")
    rows = pe.get("data") or []
    if not rows:
        raise ValueError("pcfEquityHoldings 是空的")
    holdings = {}
    for r in rows:
        code = str(r.get("securityTicker") or "").strip()
        ccy = str(r.get("tradingCcy") or "").strip()
        isin = str(r.get("securityIsin") or "").strip()
        if not code or not ccy:
            raise ValueError(f"缺代碼或交易幣別：{r.get('securityDescription')!r}")
        if str(r.get("navDate") or "")[:10] != data_date:
            raise ValueError(f"{code} navDate {r.get('navDate')!r} ≠ 資料日 {data_date}")
        sh = r.get("shares")
        if isinstance(sh, bool) or not isinstance(sh, (int, float)) or sh <= 0 or sh != int(sh):
            raise ValueError(f"{code} 股數異常：{sh!r}")
        if ccy == "TWD":
            key = code
        elif ccy == "JPY":
            key = f"{code} JP"
        else:
            if not _ISIN_RE.fullmatch(isin):
                raise ValueError(f"{code} 缺 ISIN 無法區分：{isin!r}")
            key = f"{code} {isin}"
        if key in holdings:
            raise ValueError(f"代碼重複：{key}")
        holdings[key] = {"name": str(r.get("securityDescription") or "").strip(),
                         "shares": int(sh)}
    return {"name": name, "issuer": "摩根", "data_date": data_date, "holdings": holdings}

# ══════════════════════════════════════════════════════════════
# Adapter：國泰投信（cwapi.cathaysite.com.tw）
#   GET api/ETF/GetETFDetailStockList?FundCode=EA&SearchDate=YYYY-MM-DD
#   完全開放、不用 token。欄位 stockCode / stockName / volumn / weights。
#   ⚠ 我第一次找錯端點，白白把國泰列成「只有權重不做」——記帳一下免得重蹈：
#     · `GetIndexStockWeights` 只回 {stockCode,stockName,weights}，**沒有股數**，
#       但它是「指數成分權重」，不是基金持股，本來就不該拿來用。
#     · `BuySale/GetStocksList` 回空陣列，因為 00400A 是現金申購買回型，
#       PCF 沒有股票籃——這也不代表官網沒揭露持股。
#     · 真正那支要傳 **`SearchDate`**（我一開始傳 `date`，所以回「查無資料」，
#       被我誤讀成沒資料）。**參數名錯 ≠ 資料不存在。**
#   ⚠ 欄位名是 `volumn`（他們自己拼錯的，不是 volume）。
#   資料日：預設取 `GetETFAssets` 的 `preDate`；查歷史直接把日期塞 SearchDate，
#   非交易日會回空陣列，不會默默給前一天，所以送什麼日期就是什麼日期。
# ══════════════════════════════════════════════════════════════
CATHAY_API   = "https://cwapi.cathaysite.com.tw/api/"
CATHAY_FUNDS = {"00400A": ("EA", "主動國泰動能高息")}
# 2026-12-11 起 cwapi 對 Actions／雲端一律 Akamai 403（真實瀏覽器從雲端開官網也被擋，不繞過）。
# 備援：PO 從官網下載的「基金持股權重」Excel 放 data/manual_pcf/<代號>_<YYYY-MM-DD>.xlsx。
# 只在 API 失敗時讀，且只採資料日晚於目前快照的檔——沒有新檔就照舊 fetched=false，告警不被蓋掉。
CATHAY_MANUAL_DIR = ROOT / "data" / "manual_pcf"


def _cathay_manual(ticker, name):
    try:
        cur = (((load_json(SNAPSHOT) or {}).get("etfs") or {}).get(ticker) or {}).get("data_date")
        rec = cathay_xlsx.latest_newer(str(CATHAY_MANUAL_DIR), ticker, cur)
    except Exception as e:                       # 備援本身壞掉不能拖垮其他投信
        print(f"[國泰-Excel] {ticker} 備援讀取失敗：{type(e).__name__}: {e}")
        return None
    if rec is None:
        print(f"[國泰-Excel] {ticker} 沒有資料日晚於 {cur} 的官網 Excel，不採用")
        return None
    holdings = _Holdings()
    for c, h in rec["holdings"].items():
        holdings[c] = h
    print(f"[國泰-Excel] {ticker} {name}：{len(holdings)} 檔，資料日 {rec['data_date']}"
          f"（官網 Excel，sha256 {rec['sha256'][:12]}…）")
    return {"name": name, "issuer": "國泰", "data_date": rec["data_date"], "holdings": holdings}


def _cathay_get(path, **params):
    url = CATHAY_API + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Referer": "https://www.cathaysite.com.tw/"})
    return json.loads(urllib.request.urlopen(req, timeout=25, context=_SSL)
                      .read().decode("utf-8"))


def fetch_cathay(date_obj, specific=False):
    out = {}
    for ticker, (fund_code, name) in CATHAY_FUNDS.items():
        try:
            if specific:
                data_date = date_obj.strftime("%Y-%m-%d")
            else:
                pre = str(((_cathay_get("ETF/GetETFAssets", FundCode=fund_code)
                            .get("result")) or {}).get("preDate") or "")
                m = re.search(r"(\d{4})[/-](\d{2})[/-](\d{2})", pre)
                if not m:
                    print(f"[國泰] {ticker} {name}：GetETFAssets 讀不到 preDate")
                    continue
                data_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            rows = _cathay_get("ETF/GetETFDetailStockList",
                               FundCode=fund_code,
                               SearchDate=data_date).get("result") or []
        except Exception as e:
            print(f"[國泰] {ticker} 失敗: {e}")
            if not specific:
                got = _cathay_manual(ticker, name)
                if got:
                    out[ticker] = got
            continue

        holdings = _Holdings()
        for r in rows:
            code = str(r.get("stockCode") or "").strip()
            if not re.fullmatch(r"\d{4,6}[A-Z]?", code):
                continue
            try:
                share = int(float(str(r.get("volumn") or "").replace(",", "")))
            except ValueError:
                continue
            if share:
                holdings[code] = {"name": str(r.get("stockName") or "").strip(),
                                  "shares": share}
        if holdings:
            out[ticker] = {"name": name, "issuer": "國泰",
                           "data_date": data_date, "holdings": holdings}
            print(f"[國泰] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date}")
        else:
            print(f"[國泰] {ticker} {name}：{data_date} 無持股資料")
        time.sleep(1)
    return out

# ══════════════════════════════════════════════════════════════
# Adapter：聯博投信（webapi.alliancebernstein.com）
#   GET /v2/funds/tw/zh-tw/investor/<ISIN>/holdings?date=YYYY-MM-DD
#   官網是 AEM + React，網址組法寫在頁面的 `dataSpec`：
#     fundApiUrl=https://webapi.alliancebernstein.com
#     baseUrl = "funds/" + countryCode + "/" + lang + "/" + currentSegmentName
#   回傳 domesticHoldings[] 依 holdingCategory 分段
#   （equity / options / futures），只取 holdings-section-equity。
#   欄位 holdingCode / holding / holdingShares，asOfDate 是 MM/DD/YYYY。
#   非交易日回空陣列，有 date 參數所以查得了歷史。
#   ⚠ 同一支基金還有個 /basket 端點，那邊的 `date` 是**公告日**
#     （傳 09-24 回 asOfDate 09-23），別拿它的日期當資料日。
#   ⚠ 2026-09-27 第一次測時官網 /zh-tw/* 全站 302→404，過幾小時就好了；
#     那是他們站台短暫中斷，不要因此判定「這家沒公開」。
# ══════════════════════════════════════════════════════════════
AB_API   = "https://webapi.alliancebernstein.com/v2/funds/tw/zh-tw/investor"
# ISIN 來源：TWSE ISIN C_public.jsp strMode=2（2026-12-21 讀取；00423A／00425A 上市日 2026/12/10）。
# 00423A／00425A 加入時雲端連不到 webapi.alliancebernstein.com，回應格式未實測；
# 若回應沒有 equity 段，下面既有邏輯只會印「沒有股票持股」並略過，不會產生假資料。
AB_FUNDS = {
    "00404A": ("TW00000404A5", "主動聯博動能50"),
    "00423A": ("TW00000423A5", "主動聯博全球高息"),
    "00425A": ("TW00000425A0", "主動聯博未來龍頭"),
}


def fetch_ab(date_obj, specific=False):
    out = {}
    for ticker, (isin, name) in AB_FUNDS.items():
        url = f"{AB_API}/{isin}/holdings"
        if specific:
            url += "?date=" + date_obj.strftime("%Y-%m-%d")
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": UA, "Accept": "application/json",
                "Referer": "https://www.abfunds.com.tw/"})
            d = json.loads(urllib.request.urlopen(req, timeout=25, context=_SSL)
                           .read().decode("utf-8"))
        except Exception as e:
            print(f"[聯博] {ticker} 失敗: {e}")
            continue

        sec = next((x for x in (d.get("domesticHoldings") or [])
                    if str(x.get("holdingCategory") or "").endswith("equity")), None)
        if not sec:
            print(f"[聯博] {ticker} {name}："
                  f"{date_obj if specific else '最新'} 沒有股票持股（非交易日或無資料）")
            continue

        m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(sec.get("asOfDate") or ""))
        data_date = f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else None

        holdings = _Holdings()
        for r in sec.get("holdings") or []:
            code = str(r.get("holdingCode") or "").strip()
            try:
                share = int(float(r.get("holdingShares") or 0))
            except (TypeError, ValueError):
                continue
            if code and share:
                holdings[code] = {"name": str(r.get("holding") or "").strip(),
                                  "shares": share}
        if holdings and data_date:
            out[ticker] = {"name": name, "issuer": "聯博",
                           "data_date": data_date, "holdings": holdings}
            print(f"[聯博] {ticker} {name}：{len(holdings)} 檔，資料日 {data_date}")
        elif holdings:
            print(f"[聯博] {ticker} {name}：抓到 {len(holdings)} 檔但 asOfDate 解不出來，略過")
        else:
            print(f"[聯博] {ticker} {name}：股票段是空的")
        time.sleep(1)
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：玉山投信（www.esunam.com，Angular SPA；NEW_ACTIVE_HOLDINGS 2026-11-13）
#   POST /ETFAPI/GetFundTradeInfo  {"FundNo":"54"}（最新）或 {"FundNo":"54","Date":"YYYY-MM-DDT00:00:00"}（指定 PCF 日）
#   來源：/ETF/trad-info 頁 main.js 的 fundService（GetETFFundTypes → GetETFFundSelectList{TypeID:5542} → GetFundTradeInfo）。
#   ⚠ 公告日≠資料日：CPcfdate 是 PCF 公告日（收盤後就會出現「下一交易日」，可能晚於今天），持股的資料日是 CNavDt。一律以回傳 CNavDt 為準。
#   持股在 DynamicTableData 中 TableTitle＝「股票」那張，Columns 精確為 股票代號／股票名稱／股數／權重(%)；股數是整檔基金股數。
#   身分：CFundId、CFullName、CFundShortName 都必須等於下表；指定日期查詢時回傳 CPcfdate 也必須等於所問日期。
# ══════════════════════════════════════════════════════════════
ESUN_API = "https://www.esunam.com/ETFAPI/GetFundTradeInfo"
ESUN_FUNDS = {"00413A": ("54", "主動玉山關鍵科技", "玉山臺灣關鍵科技主動式ETF")}
_ESUN_COLS = ["股票代號", "股票名稱", "股數", "權重(%)"]
# R1 F2：玉山專用傳輸。預設驗證 TLS（CERT_REQUIRED＋hostname 檢查、系統信任庫），不共用 _SSL（那是其他來源的既有設定，不在本單範圍）；
# 任何轉址一律拒用（不跟隨、不送往別站），回應網址必須精確等於 ESUN_API。失敗 → 本輪不採用（既有 KEEP），不降級、不重試。
_ESUN_SSL = ssl.create_default_context()


class _EsunNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "玉山來源轉址拒用（→ %s）" % newurl, headers, fp)


def _esun_post(payload):
    req = urllib.request.Request(ESUN_API, data=json.dumps(payload).encode(), headers={
        "User-Agent": UA, "Content-Type": "application/json", "Referer": "https://www.esunam.com/ETF/trad-info"})
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ESUN_SSL), _EsunNoRedirect())
    with opener.open(req, timeout=25) as r:
        if r.status != 200 or r.geturl() != ESUN_API:
            raise ValueError("玉山回應狀態或來源不符：%s %s" % (r.status, r.geturl()))
        body = r.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("回應過大")
    return body


# 公告日（下一交易日）最多比資料日晚幾個日曆天。意圖：不超過「相鄰兩個交易日」的最大間隔。
#   ⚠ 依據未經官方核實（2026-12-02）：證交所休市表（www／openapi.twse.com.tw）在雲端環境被擋，
#   儲存庫內也沒有既有規格。目前只有媒體轉述的證交所公告：春節封關→開紅盤 2023 1/17→1/30＝13 天
#   （報導稱史上最長）、2025 1/22→2/3＝12、2026 2/11→2/23＝12、2024 2/5→2/15＝10 天。
#   14＝13＋1 天緩衝，是暫定值，不是規格。舊程式沒有這條上限，所以它只會多拒、不會多收；
#   若哪天真的超過，症狀是 log 出現「不合理」且 00413A 走既有 KEEP，再依官方休市表調整。
#   與 mega_feed.next_trading_day(max_days=15) 不同：那是「往後找交易日」的搜尋迴圈上限，不是驗證規格，
#   故不共用常數。
_ESUN_MAX_GAP = 14


def parse_esun(ticker, body, asked=None, today=None):
    """玉山 GetFundTradeInfo 回應 → {name, issuer, data_date, holdings}；不符 → ValueError（不猜）。

    日期語意（2026-11-26～12-01 實測 Actions log）：玉山收盤後即公告「下一交易日」的 PCF，
    CPcfdate＝下一交易日（可能晚於今天）、CNavDt＝今天的淨值日。所以要擋的是「資料日在未來」，
    不是「公告日在未來」（同安聯 NavDate／PCFDate 的處理）。
    """
    fund_no, short, full = ESUN_FUNDS[ticker]
    d = json.loads(body.decode("utf-8"))
    e = d.get("Entries") if isinstance(d, dict) else None
    if not isinstance(e, dict) or d.get("StatusCode") != 0:
        raise ValueError("查無資料或狀態碼非 0")
    if e.get("CFundId") != fund_no or e.get("CFullName") != full or e.get("CFundShortName") != short:
        raise ValueError("基金身分不符：%r／%r／%r" % (e.get("CFundId"), e.get("CFullName"), e.get("CFundShortName")))
    m_nav = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T00:00:00", str(e.get("CNavDt")))
    m_pcf = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T00:00:00", str(e.get("CPcfdate")))
    if not (m_nav and m_pcf):
        raise ValueError("資料日／公告日格式不符")
    dd, pcf = m_nav.group(1), m_pcf.group(1)
    datetime.date.fromisoformat(dd); datetime.date.fromisoformat(pcf)
    if today is None:
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
    gap = (datetime.date.fromisoformat(pcf) - datetime.date.fromisoformat(dd)).days
    if dd > today or not 0 < gap <= _ESUN_MAX_GAP:
        raise ValueError("資料日 %s／公告日 %s 不合理" % (dd, pcf))
    if asked and pcf != asked:
        raise ValueError("回傳公告日 %s 不是所查 %s" % (pcf, asked))
    tables = [t for t in (e.get("DynamicTableData") or []) if isinstance(t, dict) and t.get("TableTitle") == "股票"]
    if len(tables) != 1 or [c.get("Name") for c in tables[0].get("Columns") or []] != _ESUN_COLS:
        raise ValueError("股票表缺少、重複或欄位不符")
    holdings = _Holdings()
    for r in tables[0].get("Rows") or []:
        if not (isinstance(r, list) and len(r) == 4 and all(isinstance(x, str) for x in r)) \
                or not (re.fullmatch(r"\d{4,6}[A-Z]?", r[0]) or _BBG.fullmatch(r[0])) or not r[1].strip() \
                or not re.fullmatch(r"\d{1,3}(?:,\d{3})*", r[2]) or r[0] in holdings:
            raise ValueError("持股列格式不符：%r" % (r,))
        share = int(r[2].replace(",", ""))
        if share <= 0:
            raise ValueError("持股股數非正：%r" % (r,))
        holdings[r[0]] = {"name": r[1].strip(), "shares": share}
    if not holdings:
        raise ValueError("股票表沒有持股列")
    return {"name": short, "issuer": "玉山", "data_date": dd, "holdings": holdings}


def fetch_esun(date_obj, specific=False):
    out = {}
    for ticker, (fund_no, short, _full) in ESUN_FUNDS.items():
        payload = {"FundNo": fund_no}
        asked = date_obj.isoformat() if specific else None
        if asked:
            payload["Date"] = asked + "T00:00:00"
        try:
            body = _esun_post(payload)
        except Exception as e:
            print(f"[玉山] {ticker} 失敗: {e}")
            continue
        try:
            out[ticker] = parse_esun(ticker, body, asked)
        except (ValueError, UnicodeError, KeyError, TypeError, AttributeError) as e:
            print(f"[玉山] {ticker} {short}：官方回應非預期（{e}），本輪不採用")
            continue
        print(f"[玉山] {ticker} {short}：{len(out[ticker]['holdings'])} 檔，資料日 {out[ticker]['data_date']}")
    return out


# ══════════════════════════════════════════════════════════════
# Adapter：施羅德投信（00419A 主動施羅德AI台股）
#   GET getEtfPcfAndFundHoldings?isin=…&externalId=…（官網前端 FxPcfSubscriptionRedemptionSection 的呼叫端）
#   不需認證；值是 HTML 片段＋HTML entity，要 unescape 再剝標籤。
#   口徑（PO 2026-12-02 決議，Issue #2）：
#     · 資料日＝淨資產／單位淨值／已發行單位的 asOfDate（DD.MM.YYYY，明確解析）
#       依據：持股金額÷股數＝前一交易日官方收盤價（6 檔核實）、股票＋現金＝同日淨資產
#     · 公告日（subscriptionRedemption.heading「申購買回清單公告日: DD.MM.YYYY」）另外存，不混用
#     · 股數單位＝股
#     · 沒有歷史查詢（date 類參數被忽略、回應逐位元相同）→ specific=True 回空，
#       第一次只建立基準，不回補、不產生首日異動；日期倒退／同日矛盾由 STRICT_DATE_GUARD 擋
#   實測兩個時點：台北 12-02 02:2x 公告日 12-02／資料日 12-01；台北 12-03 01:37 公告日 12-03／資料日 12-02。
#   不推論固定切換時間。
#   ⚠ 回應裡沒有 ISIN 或基金名稱，基金身分只能靠請求參數；一致性檢查任一不過就整筆拒用（KEEP）。
# ══════════════════════════════════════════════════════════════
SCHDR_API = "https://fev2-vite.schdr.eu-central-1.isgdigital.com/api/v1/getEtfPcfAndFundHoldings"
SCHDR_FUNDS = {"00419A": ("TW00000419A3", "SCHDR_F00002KHVY", "主動施羅德AI台股")}
_SCHDR_COLS = ["股票代號", "股票名稱", "股數", "總金額", "權重 (%)"]
_SCHDR_CASH_TITLES = ("現金及其他", "現金及保證金")
_SCHDR_MAX_GAP = 14      # 公告日最多晚資料日幾個日曆天；同 _ESUN_MAX_GAP 的理由（最長休市 13 天＋1），暫定值
_SCHDR_SSL = ssl.create_default_context()


class _SchdrNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "施羅德來源轉址拒用（→ %s）" % newurl, headers, fp)


def _schdr_url(isin, ext):
    return SCHDR_API + "?" + urllib.parse.urlencode(
        {"isin": isin, "externalId": ext, "location": "tw", "channel": "etf", "language": "zh-tw"})


def _schdr_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_SCHDR_SSL), _SchdrNoRedirect())
    with opener.open(req, timeout=25) as r:
        if r.status != 200 or r.geturl() != url:
            raise ValueError("施羅德回應狀態或來源不符：%s %s" % (r.status, r.geturl()))
        body = r.read(2_000_001)
    if len(body) > 2_000_000:
        raise ValueError("回應過大")
    return body


def _schdr_text(v):
    import html as _html
    return _html.unescape(re.sub(r"<[^>]*>", "", str(v))).strip()


def _schdr_int(v):
    """'新台幣 242,019,000.00' → 242019000；小數部分必須是 0，其他格式 → ValueError。"""
    s = _schdr_text(v).replace("新台幣", "").strip()
    m = re.fullmatch(r"(-?\d{1,3}(?:,\d{3})*)(?:\.(\d+))?", s)
    if not m or (m.group(2) and int(m.group(2)) != 0):
        raise ValueError("數字格式不符：%r" % s)
    return int(m.group(1).replace(",", ""))


def _schdr_date(s):
    m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", str(s).strip())
    if not m:
        raise ValueError("日期格式不符（應為 DD.MM.YYYY）：%r" % s)
    return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()


def parse_schdr(ticker, body, today=None):
    """施羅德回應 → {name, issuer, data_date, announce_date, holdings}；任何不符 → ValueError（不猜、不補）。"""
    _isin, _ext, short = SCHDR_FUNDS[ticker]
    sec = json.loads(body.decode("utf-8")).get("fxPcfSubscriptionRedemptionSection")
    if not isinstance(sec, dict):
        raise ValueError("缺 fxPcfSubscriptionRedemptionSection")
    sr = sec.get("subscriptionRedemption") or {}
    m = re.fullmatch(r"申購買回清單公告日:\s*(\S+)", _schdr_text(sr.get("heading", "")))
    if not m:
        raise ValueError("找不到公告日")
    announce = _schdr_date(m.group(1))
    items = {it.get("attribute"): it for it in sr.get("items") or [] if isinstance(it, dict)}
    need = ("netAssets", "navPerUnitTMinus1", "totalOutstandingUnits")
    if any(k not in items for k in need):
        raise ValueError("缺淨資產／單位淨值／已發行單位")
    as_of = {_schdr_date(items[k].get("asOfDate")) for k in need}
    if len(as_of) != 1:
        raise ValueError("asOfDate 不一致：%s" % sorted(as_of))
    dd = as_of.pop()
    if today is None:
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
    gap = (datetime.date.fromisoformat(announce) - datetime.date.fromisoformat(dd)).days
    if dd > today or not 0 < gap <= _SCHDR_MAX_GAP:
        raise ValueError("資料日 %s／公告日 %s 不合理" % (dd, announce))
    net = _schdr_int(items["netAssets"].get("value"))

    at = {it.get("attribute"): it for it in (sec.get("assetType") or {}).get("items") or [] if isinstance(it, dict)}
    if "totalEquity" not in at:
        raise ValueError("缺 totalEquity")
    equity = _schdr_int(at["totalEquity"].get("value"))

    groups = {_schdr_text(g.get("title", "")): g for g in (sec.get("holdings") or {}).get("groups") or []
              if isinstance(g, dict)}
    # 2026-12-08 施羅德把「現金及其他」改名為「現金及保證金」（結構、欄位與加總關係不變）。
    # 兩個名稱擇一，同時出現或都沒有 → 下面的筆數檢查拒用；加總核對不放寬。
    cash_titles = [t for t in _SCHDR_CASH_TITLES if t in groups]
    stk = groups.get("股票")
    cash = groups[cash_titles[0]] if len(cash_titles) == 1 else None
    if not stk or [_schdr_text(c) for c in stk.get("columns") or []] != _SCHDR_COLS:
        raise ValueError("股票表缺少或欄位不符")
    holdings, amt = _Holdings(), 0
    for r in stk.get("rows") or []:
        if not (isinstance(r, list) and len(r) == 5):
            raise ValueError("持股列格式不符：%r" % (r,))
        raw, name = _schdr_text(r[0]), _schdr_text(r[1])
        mm = re.fullmatch(r"(\d{4,6}[A-Z]?)\.(TW|TWO)", raw)
        code = mm.group(1) if mm else raw          # 非台股後綴原樣保留 → 查無台股收盤價 → 進 no_price
        share, money = _schdr_int(r[2]), _schdr_int(r[3])
        if not code or not name or share <= 0 or code in holdings:
            raise ValueError("持股列不合理或代號重複：%r" % (r,))
        holdings[code] = {"name": name, "shares": share}
        amt += money
    if not holdings:
        raise ValueError("股票表沒有持股列")
    if amt != equity:
        raise ValueError("持股金額加總 %d ≠ 股票資產 %d" % (amt, equity))
    cash_rows = (cash or {}).get("rows") or []
    if len(cash_rows) != 1 or not isinstance(cash_rows[0], list) or len(cash_rows[0]) != 4:
        raise ValueError("現金及其他表不符")
    if equity + _schdr_int(cash_rows[0][2]) != net:
        raise ValueError("股票＋現金 ≠ 淨資產 %d" % net)
    return {"name": short, "issuer": "施羅德", "data_date": dd, "announce_date": announce, "holdings": holdings}


def fetch_schdr(date_obj, specific=False):
    if specific:
        return {}          # 沒有歷史查詢：首次只建立基準
    out = {}
    for ticker, (isin, ext, short) in SCHDR_FUNDS.items():
        try:
            out[ticker] = parse_schdr(ticker, _schdr_get(_schdr_url(isin, ext)))
        except Exception as e:
            print(f"[施羅德] {ticker} {short}：本輪不採用（{e}）")
            continue
        print(f"[施羅德] {ticker} {short}：{len(out[ticker]['holdings'])} 檔，"
              f"資料日 {out[ticker]['data_date']}（公告日 {out[ticker]['announce_date']}）")
    return out


ADAPTERS = [fetch_tsit, fetch_sinopac, fetch_kgi, fetch_taishin, fetch_ctbc,
            fetch_capital, fetch_fubon, fetch_nomura, fetch_fuhwa, fetch_allianz,
            fetch_fsitc, fetch_mega, fetch_yuanta, fetch_jpm,
            fetch_ab, fetch_esun, fetch_allianz_discovered, fetch_nomura_strict, fetch_schdr]

# fetch_cathay 刻意不在 ADAPTERS：國泰 2026-12-22 書面回覆不提供外部網站串接，PO 決定 00400A 從持股異動
# 下架（active_holdings_coverage.RETIRED），因此不再連線國泰、也不讀手動 Excel。函式保留備查。

# NEW_ACTIVE_HOLDINGS：新接兩檔的日期保護（既有其他檔維持原行為）
STRICT_DATE_GUARD = ("00418A", "00413A", "00412A", "00420A", "00999A", "00419A", "00421A", "00422A")   # 00420A／00999A：較舊／同日矛盾不覆蓋


def _new_holdings_guard(etfs, prev):
    """inc < 快照日 → 日期倒退，本輪不採用；inc ＝ 快照日但股數不同 → 同日矛盾，不覆蓋快照、保留並告警。
    回傳 {代號: anomaly 文字或 None}（被拿掉的代號）。"""
    dropped = {}
    prev_etfs = (prev or {}).get("etfs") or {}
    for code in tuple(STRICT_DATE_GUARD)+tuple(sorted(AUTO_DISCOVERED_CODES)):
        if code not in etfs:
            continue
        inc, before = etfs[code].get("data_date"), prev_etfs.get(code) or {}
        cur = before.get("data_date")
        if not (inc and cur):
            continue
        if inc < cur:
            print(f"[NEW] {code} 資料日 {inc} 早於快照 {cur}，日期倒退 → 本輪不採用")
            etfs.pop(code)
            dropped[code] = None
        elif inc == cur and _shares(before.get("holdings")) != _shares(etfs[code].get("holdings")):
            print(f"[NEW] {code} 同一資料日 {inc} 官方持股內容不同 → 保留原快照，不覆蓋")
            etfs.pop(code)
            dropped[code] = f"{code} 同一資料日 {inc} 官方持股內容前後不一致，保留先前快照待查（未計 Flow）"
    return dropped


# ══════════════════════════════════════════════════════════════
def load_json(p, default=None):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _shares(h):
    return {k: v.get("shares") for k, v in (h or {}).items()}


def _np_fill(npz, holdings):
    """把舊格式的 no_price（純字串代碼）補成 {code, name, delta_shares}。

    股數救不回來——那是兩份快照相減的結果，舊快照早被覆蓋了。但名稱查得到：
    只要那檔還在現在的持股裡就有。只有代碼的清單等於沒講（「ASML 有異動」
    對使用者毫無意義），補上名稱才看得懂是哪家公司。
    查不到代表那檔已經被整筆賣光，那本身就是資訊，直接寫出來。
    """
    out = []
    for x in npz or []:
        if isinstance(x, dict):
            out.append(x)
            continue
        nm = (holdings.get(x) or {}).get("name", "")
        out.append({"code": x,
                    "name": nm or "（已不在持股清單中）",
                    "delta_shares": None})
    return out


def build_flow(prev, cur):
    """逐檔 ETF 比對前後兩份 PCF，算出它自己的加減碼明細。

    不做跨 ETF 彙總——涵蓋率不足時彙總數字會誤導（看起來像全市場結論，其實漏一大半）。

    advanced=False 代表**這檔的 PCF 還沒出新的**（資料日沒變，或持股一模一樣），
    必須和「經理人今天沒動作」分開顯示。2026-09-24 就踩過這個坑：PCF 落後行情
    兩天沒更新，畫面卻顯示 5 檔全部「異動 0」，看起來像市場靜止，其實是沒新資料。
    """
    prev_etfs = prev.get("etfs", {})
    out = {}

    for etf, info in cur.get("etfs", {}).items():
        before_e = prev_etfs.get(etf) or {}
        before   = before_e.get("holdings") or {}
        after    = info.get("holdings") or {}
        d_new    = info.get("data_date")
        d_old    = before_e.get("data_date")

        if not before:
            out[etf] = {"advanced": False, "reason": "no_basis",
                        "data_date": d_new, "basis_date": None,
                        "buy": 0, "sell": 0, "changed": 0, "flow": []}
            continue

        # 只有「資料日沒前進」才算沒更新。資料日有前進但持股一模一樣，
        # 那是經理人真的沒調整，兩者意義完全不同，不能混為一談。
        same_date = bool(d_new and d_old and d_new == d_old)
        if same_date or (not d_new and _shares(before) == _shares(after)):
            out[etf] = {"advanced": False, "reason": "not_updated",
                        "data_date": d_new, "basis_date": d_old,
                        "buy": 0, "sell": 0, "changed": 0, "flow": []}
            # 同資料日、內容卻不同：不是「PCF 尚未更新」，是資料日標錯或投信同日改版。
            # 不算 Flow（不知道真正的前後日期），但一定要留下 anomaly 讓 daily_check 發 TG——
            # 00407A 就是在這裡被靜默吃掉四次換股（2026-09-30～10-07）。
            if same_date and _shares(before) != _shares(after):
                diff = sum(1 for c in set(before) | set(after)
                           if (before.get(c) or {}).get("shares") != (after.get(c) or {}).get("shares"))
                out[etf]["anomaly"] = (f"{etf} 同一資料日 {d_new} 持股內容不同（{diff} 檔），"
                                       f"未計入 Flow；可能是資料日判斷錯誤或投信同日更新")
                print(f"[ANOMALY] {out[etf]['anomaly']}")
            continue

        # 金額用「該 ETF 資料日」的收盤價換算，不是最新收盤——PCF 落後 1~2 天且各家不同
        price_date, closes = (None, {})
        if d_new:
            try:
                price_date, closes = closes_on(datetime.date.fromisoformat(d_new))
            except ValueError:
                pass
        if not closes:
            price_date, closes = fetch_twse_closes()

        rows, no_price = [], []
        for code in set(before) | set(after):
            b = (before.get(code) or {}).get("shares", 0)
            a = (after.get(code) or {}).get("shares", 0)
            d = a - b
            if not d:
                continue
            price = closes.get(code)
            if not price:
                # 查不到價就不硬算金額，但一定要記錄——這種「有異動卻算不出金額」
                # 的缺口若靜靜跳過，畫面會顯示成「沒有異動」。
                # 連同名稱與增減股數一起存：算不出的只有「金額」，至於
                # 「買了什麼、賣了什麼、幾股」PCF 本來就寫得清清楚楚，
                # 沒有理由因為缺一個收盤價就把整筆丟掉。
                no_price.append({
                    "code": code,
                    "name": (after.get(code) or before.get(code) or {}).get("name", ""),
                    "delta_shares": d,
                })
                continue
            rows.append({
                "code": code,
                "name": (after.get(code) or before.get(code) or {}).get("name", ""),
                "delta_shares": d,
                "amount": round(d * price, 0),
            })
        rows.sort(key=lambda x: -abs(x["amount"]))
        no_price.sort(key=lambda x: -abs(x["delta_shares"]))

        # 整檔基金申購/贖回時，所有持股會同步等比例增減——那不是經理人換股。
        # 實測 00407A 2026-09-24：50 檔裡 49 檔同步 -3.65%，顯示成「減碼 8.3 億」
        # 會讓人以為經理人在賣股，其實只是規模縮水。同向且比例接近就標示出來。
        scale_pct = None
        ratios = []
        for code in set(before) & set(after):
            b = before[code].get("shares", 0)
            a = after[code].get("shares", 0)
            if b:
                ratios.append((a - b) / b)
        moved = [r for r in ratios if abs(r) > 0.0005]
        if len(moved) >= 5 and len(moved) >= 0.6 * len(after) and \
           (all(r > 0 for r in moved) or all(r < 0 for r in moved)):
            med = sorted(moved)[len(moved) // 2]
            # 六成以上持股同向，且變動幅度集中在中位數附近 → 判定為規模變動
            close = [r for r in moved if abs(r - med) <= abs(med) * 0.35]
            if len(close) >= 0.8 * len(moved):
                scale_pct = round(med * 100, 2)

        if no_price:
            print(f"[WARN] {etf} 有 {len(no_price)} 檔異動查不到收盤價，未計入金額："
                  f"{[x['code'] for x in no_price]}")

        # ── 不變量自檢 ──────────────────────────────────────────────
        # 資料日前進了、而且前後股數字典**確實不同**，那 rows 與 no_price 就不該
        # 同時是空的——空的代表異動在算出來之後、寫進輸出之前被吃掉了。
        # 2026-09-30 的 bug 正是這個形狀：00989A 換了 37 檔，全是美股沒台股報價，
        # rows 空、no_price 又被輸出端的條件濾掉，整筆靜默消失。
        # 這條是「形狀比對」不是猜測，不會誤報：股數真的有差才會觸發。
        anomaly = None
        if info.get("dup"):
            anomaly = (f"{etf} PCF 出現重複代碼："
                       f"{'；'.join(info['dup'])}（後者覆蓋前者，持股少算）")
            print(f"[BUG] {anomaly}")
        elif _shares(before) != _shares(after) and not rows and not no_price:
            anomaly = (f"{etf} 資料日 {d_old}→{d_new} 股數確實有差，"
                       f"但 changed 與 no_price 都是空的（異動被吃掉了）")
            print(f"[BUG] {anomaly}")

        out[etf] = {
            "advanced":   True,
            "reason":     "ok",
            "anomaly":    anomaly,
            "no_price":   no_price,
            "scale_pct":  scale_pct,   # 非 None = 全池同步等比例增減（申贖造成的規模變動）
            "data_date":  d_new,
            "basis_date": d_old,
            "price_date": price_date,
            "buy":        round(sum(r["amount"] for r in rows if r["amount"] > 0), 0),
            "sell":       round(sum(r["amount"] for r in rows if r["amount"] < 0), 0),
            "changed":    len(rows),
            "flow":       rows,
        }
    return out


def _mega_baseline(code, day):
    """day（上一有效交易日）的兆豐官方持股：先找 feed 的已驗證交接檔，再試官方歷史查詢。
    資料日必須剛好等於 day；拿不到回 None。"""
    rec = mega_feed.load_valid_for_date(os.environ.get("MEGA_FEED_DIR", ""), code, day.isoformat())
    if rec:
        return mega_feed.record_to_adapter(rec), "feed"
    try:
        got = fetch_mega(day, specific=True).get(code)
    except Exception as e:
        print(f"[兆豐] {code} 歷史查詢 {day} 失敗：{type(e).__name__}")
        got = None
    if got and got.get("data_date") == day.isoformat():
        return got, "trade_pcf"
    return None, None


def _mega_date_guard(etfs, prev):
    """兆豐 ETF 寫入快照／算 Flow 前的日期保護（PCF、商品頁、feed 一律走這裡）。

    以快照裡的資料日 cur 對照這次的 inc：
      inc < cur：日期倒退 → 本次捨棄（不更新快照、不算 Flow，交既有 KEEP）
      inc == cur：同一份 → 照常（build_flow 判為 not_updated，冪等）
      inc 是 cur 的下一交易日：照常比較
      inc 跨越一個以上交易日：找 inc 上一交易日的官方快照當基準；找不到就不給基準（只更新持股、不算 Flow）
    回傳 (調整後的 prev, 不得算 Flow 的代碼集合)。"""
    no_basis = set()
    prev_etfs = dict((prev or {}).get("etfs") or {})
    changed = False
    for code in MEGA_FUNDS:
        if code not in etfs:
            continue
        inc = etfs[code].get("data_date")
        cur = (prev_etfs.get(code) or {}).get("data_date")
        if not (inc and cur):
            continue                          # 沒有可比的快照：交既有 bootstrap
        if inc < cur:
            print(f"[兆豐] {code} 資料日 {inc} 早於快照 {cur}，日期倒退 → 本次不採用")
            etfs.pop(code)
            continue
        if inc == cur:
            continue
        pd = mega_feed.prev_trading_day(datetime.date.fromisoformat(inc))
        if pd and pd.isoformat() == cur:
            continue                          # 相鄰交易日，正常比較
        base, src = _mega_baseline(code, pd) if pd else (None, None)
        changed = True
        if base:
            prev_etfs[code] = base
            print(f"[兆豐] {code} 快照 {cur} 與 {inc} 跨多個交易日 → 基準改用 {pd}（{src}）")
        else:
            prev_etfs.pop(code, None)
            no_basis.add(code)
            print(f"[兆豐] {code} 快照 {cur} 與 {inc} 跨多個交易日且無 {pd or '上一交易日'} 基準 → 只更新持股、不算 Flow")
    if changed:
        prev = {"fetched": (prev or {}).get("fetched", "(mega)"), "etfs": prev_etfs}
    return prev, no_basis


def _ne_stored(code, prev_raw, old_out):
    """已存的非股票紀錄（狀態、部位、增減）各自的 (資料日, 原件 hash)。"""
    o, p = old_out.get(code) or {}, prev_raw.get(code) or {}
    out = []
    for x, day in ((o.get("non_equity_status"), "as_of"), (p.get("non_equity_status"), "as_of"),
                   (p.get("non_equity_positions"), "as_of"), (o.get("non_equity_changes"), "to")):
        if isinstance(x, dict) and isinstance(x.get(day), str):
            out.append((x[day], (x.get("source") or {}).get("sha256")))
    return out


def _ne_compare(before, after):
    """兩份完整三區部位相減。沒有前一份、或同代碼幣別不同（不能相減）→ 只建基準。
    新列前值 0、消失列後值 0；期貨不同合約就是不同列。只列有變動的列。"""
    partial = after["funds"] is None or (before is not None and before.get("funds") is None)
    head = {"format": "non-equity-changes/v2" if partial else NE_CHANGES_FORMAT, "code": after["code"], "to": after["as_of"], "source": after["source"]}
    base = dict(head, status="baseline", **{"from": None, "futures": [], "bonds": [], "funds": None if partial else []})
    if not before or before.get("format") not in (NE_POSITIONS_FORMAT, "non-equity-positions/v2"):
        return base
    out = dict(head, status="compared", **{"from": before["as_of"]})
    for sec, qty in NE_QTY.items():
        if partial and sec == "funds":
            out[sec] = None
            continue
        b = {r["code"]: r for r in before[sec]}
        a = {r["code"]: r for r in after[sec]}
        rows = []
        for c in sorted(set(b) | set(a)):
            x, y = b.get(c), a.get(c)
            if sec == "bonds" and x and y and x["currency"] != y["currency"]:
                print(f"[NE] {after['code']} 債券 {c} 幣別 {x['currency']}→{y['currency']}，不相減，改建基準")
                return base
            r = {"code": c, "name": (y or x)["name"], "before": x[qty] if x else 0, "after": y[qty] if y else 0}
            r["delta"] = r["after"] - r["before"]
            if sec == "bonds":
                r["currency"] = (y or x)["currency"]
            if r["delta"]:
                rows.append(r)
        out[sec] = rows
    return out


def _ne_same_positions(before, after):
    """Same validated positions, independent of XLSX packaging or row order.

    Retain the first original and computed comparison; never treat missing funds
    as zero, or quantities/currencies as interchangeable.
    """
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    try:
        code = after["code"]
        for p in (before, after):
            check_non_equity_positions(code, code, p, after["as_of"])
        def canonical(p):
            out = {k: v for k, v in p.items() if k != "source"}
            for sec in NE_QTY:
                if out[sec] is not None:
                    out[sec] = sorted(out[sec], key=lambda r: r["code"])
            return out
        return canonical(before) == canonical(after)
    except (DataInvalid, KeyError, TypeError, ValueError):
        return False


def _non_equity_decide(non_equity, prev_raw, old_out):
    """本輪非股票結果能不能覆蓋已存紀錄。回傳 ({code: (狀態或 None, 部位或 None, 增減或 None)}, {code: 不採用時的告警或 None})。
    日期倒退不覆蓋較新紀錄；同日同原件 → 冪等（沿用已算好的增減）；同日內容（hash）不同 → 保留原紀錄並告警，不偽造新日期。"""
    accept, reject = {}, {}
    for code, info in non_equity.items():
        st, pos = info.get("non_equity_status"), info.get("non_equity_positions")
        cur = pos or st
        known = _ne_stored(code, prev_raw, old_out)
        last = max(known) if known else None
        if last and cur["as_of"] < last[0]:
            print(f"[NE] {code} 官方檔資料日 {cur['as_of']} 早於已存 {last[0]}，日期倒退不採用")
            reject[code] = None
        elif any(d == cur["as_of"] and h != cur["source"]["sha256"] for d, h in known):
            saved = (prev_raw.get(code) or {}).get("non_equity_positions")
            # All stored same-day records must still refer to that first original.
            # A raw file hash change alone is not a position revision.
            if _ne_same_positions(saved, pos) and all(
                    h == saved["source"]["sha256"] for d, h in known if d == cur["as_of"]):
                old_st = (prev_raw.get(code) or {}).get("non_equity_status") or (old_out.get(code) or {}).get("non_equity_status")
                old_chg = (old_out.get(code) or {}).get("non_equity_changes")
                accept[code] = (old_st, saved, old_chg)
                print(f"[NE] {code} 同日原件 hash 不同但已核三區部位相同，保留原基準及增減")
                continue
            print(f"[NE] {code} 同一資料日 {cur['as_of']} 官方檔內容不同，保留已存紀錄")
            reject[code] = f"同一資料日 {cur['as_of']} 官方非股票檔內容前後不一致，保留先前狀態待查"
        else:
            changes = None
            if pos:
                prev_pos = (prev_raw.get(code) or {}).get("non_equity_positions")
                old_chg = (old_out.get(code) or {}).get("non_equity_changes")
                if prev_pos and prev_pos.get("as_of") == pos["as_of"] and old_chg and old_chg.get("to") == pos["as_of"]:
                    changes = old_chg                      # 同日同原件重跑：不重算
                else:
                    changes = _ne_compare(prev_pos if prev_pos and prev_pos.get("as_of", "") < pos["as_of"] else None, pos)
            accept[code] = (st, pos, changes)
    return accept, reject


_BARE_TW = re.compile(r"^\d{4,6}[A-Z]?$")


def reprice_no_price(row, closes_for=None, today=None):
    """已輸出的紀錄裡，no_price 中「裸數字代碼」再用同一資料日的收盤價補算一次。

    2026-12-03 TPEx 單次逾時，00406A 的 7 檔上櫃股（富喬、欣銓、穩懋…）
    因此進了 no_price、金額少算。PCF 之後若沒有新異動，這筆紀錄會被原樣沿用，
    錯誤就一直留在畫面上。這裡在每次執行時用 row["price_date"] 那天的
    TWSE＋TPEx 收盤重試：查到的移回 flow 並重算 buy／sell／changed，
    查不到的照舊留在 no_price。只用同一天的價格，不拿別天的價格頂替。
    回傳補回的代碼清單。
    """
    np_rows = row.get("no_price") or []
    pd = row.get("price_date")
    cand = [x for x in np_rows if isinstance(x, dict)
            and _BARE_TW.match(str(x.get("code", "")).strip())
            and x.get("delta_shares")]
    if not cand or not pd:
        return []
    try:
        day = datetime.datetime.strptime(str(pd), "%Y%m%d").date()
    except ValueError:
        return []
    # 只重試近 14 天內的紀錄：東京裸四碼（6981 村田）這種真海外持股永遠查不到，
    # 不設上限的話每次執行都會為它多打一輪收盤請求。
    if (today or datetime.date.today()) - day > datetime.timedelta(days=14):
        return []
    ds, closes = (closes_for or closes_on)(day)
    if ds != str(pd) or not closes:
        return []
    fixed, keep = [], []
    flow = list(row.get("flow") or [])
    for x in np_rows:
        price = closes.get(str(x.get("code", "")).strip()) if x in cand else None
        if not price:
            keep.append(x)
            continue
        flow.append({"code": x["code"], "name": x.get("name", ""),
                     "delta_shares": x["delta_shares"],
                     "amount": round(x["delta_shares"] * price, 0)})
        fixed.append(x["code"])
    if not fixed:
        return []
    flow.sort(key=lambda r: -abs(r["amount"]))
    row.update({
        "flow": flow, "no_price": keep, "changed": len(flow),
        "buy":  round(sum(r["amount"] for r in flow if r["amount"] > 0), 0),
        "sell": round(sum(r["amount"] for r in flow if r["amount"] < 0), 0),
    })
    return fixed


def main():
    now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    today  = now_tw.date()

    # 用「最後一個交易日」當查詢日，不要用今天。週末與國定假日（例如 2026-09-25
    # 中秋）傳今天進去，永豐與中信會直接回空、台新會把假日日期原樣 echo 回來，
    # 看起來就像 adapter 壞了。closes_on() 本來就會往回找到有行情的那天。
    trade_day_str, _ = closes_on(today)
    try:
        query_day = datetime.datetime.strptime(trade_day_str, "%Y%m%d").date()
    except (TypeError, ValueError):
        query_day = today
    if query_day != today:
        print(f"[DATE] 今天 {today} 非交易日，改以最後交易日 {query_day} 查詢")

    etfs = {}
    for fn in ADAPTERS:
        try:
            etfs.update(fn(query_day))
        except Exception as e:
            print(f"[WARN] {fn.__name__} 整支失敗: {e}")

    # 撞號是會無聲掉資料的那種錯，一定要讓它走到 daily_check 的警報，
    # 不能只留在 Action log 裡——沒人會每天去翻 log。
    for _v in etfs.values():
        _d = getattr(_v.get("holdings"), "dups", None)
        if _d:
            _v["dup"] = list(_d)

    # 非股票狀態先分流：它沒有股票 holdings，進 build_flow 會被算成全數賣出
    non_equity = {c: etfs.pop(c) for c in list(etfs) if "non_equity_status" in etfs[c] or "non_equity_positions" in etfs[c]}

    if not etfs and not non_equity:
        print("[ABORT] 所有 adapter 都沒抓到資料，保留既有檔案不覆蓋")
        return 1

    snapshot = {"fetched": now_tw.strftime("%Y-%m-%d %H:%M"), "etfs": etfs}

    prev = load_json(SNAPSHOT)
    prev_raw = dict((prev or {}).get("etfs") or {})
    old_out = (load_json(OUT) or {}).get("etfs") or {}
    # 已核准下架的 ETF 不沿用舊輸出（下面的 [KEEP] 會讓它永遠留在畫面上）；快照保留備查
    for c in [c for c in old_out if c in active_holdings_coverage.RETIRED]:
        print(f"[RETIRED] {c} 已從持股異動下架，不再輸出：{active_holdings_coverage.RETIRED[c]}")
        old_out.pop(c)
    ne_accept, ne_reject = _non_equity_decide(non_equity, prev_raw, old_out)

    # 快照裡沒有前一份的 ETF，向支援歷史查詢的投信回補前一交易日，
    # 這樣不用空等一天就算得出買賣超。
    # 只看「這次抓到、但快照裡沒有」的——新接一家投信時它們同樣要回補，
    # 之前寫成 `if not prev` 只涵蓋全空的情況，每加一家就會空白一天。
    prev_etfs = (prev or {}).get("etfs") or {}

    prev, tsit_initialized = _tsit_date_guard(etfs, prev)
    # 兆豐（00996A incident）：PCF／商品頁／feed 三種來源共用同一道日期保護，見 _mega_date_guard
    prev, no_basis = _mega_date_guard(etfs, prev)
    new_dropped = _new_holdings_guard(etfs, prev)
    # 非股票期間之後又出現股票持股：前一份不可比，只建新基準，不跨期拿舊股票快照算買賣
    # 但新股票資料日必須嚴格晚於最後有效非股票 as_of：較早或同日的股票檔不能當成狀態恢復，保留已存狀態與歷史
    for c in [c for c in etfs if {"non_equity_status", "non_equity_positions"} & set(((prev or {}).get("etfs") or {}).get(c, {}))]:
        last = max(d for d, _ in _ne_stored(c, prev["etfs"], {}) or [("", None)])
        dd = etfs[c].get("data_date") or ""
        if not dd or dd <= last:
            non_equity[c] = etfs.pop(c)
            ne_reject[c] = (f"同一資料日 {dd} 官方檔由非股票變為股票持股，內容前後不一致，保留先前狀態待查"
                            if dd == last else None)
            print(f"[NE] {c} 股票檔資料日 {dd or '?'} 未晚於非股票狀態 {last}，不採用")
            continue
        prev = {"fetched": prev.get("fetched"), "etfs": {k: v for k, v in prev["etfs"].items() if k != c}}
        no_basis.add(c)
        print(f"[NE] {c} 前一份是非股票狀態，本輪只建立新的股票基準")
    prev_etfs = (prev or {}).get("etfs") or {}
    need = [c for c in etfs if c not in prev_etfs and c not in no_basis]
    if need:
        # 回補「前一份」PCF。各投信、甚至同投信不同基金的公告延遲都不一樣
        # （實測 00403A 落後 2 天、00981A 落後 1 天），所以不能用固定天數，
        # 要逐日往前找到「資料日與當期不同」的那一份才停，否則回補區間會
        # 拉成一整週，算出來的不是單日調整。
        cur_dates = {c: v.get("data_date") for c, v in etfs.items()}
        back = {}
        print(f"[BOOTSTRAP] {len(need)} 檔缺前一份（{'、'.join(sorted(need))}），"
              "逐日往前找")
        # 第一天先全問，之後只留「還欠著的那幾檔真的回得出來」的 adapter——
        # 不然一支 ETF 缺前一份，就要對所有投信連打 7 天，白跑又擾民。
        # 不支援歷史查詢的投信（元大、安聯、富邦）回空，第一天就會被剔掉；
        # 已經補齊的投信也要剔掉，否則它們會陪著跑完剩下 6 天。
        probe = list(ADAPTERS)
        for back_days in range(1, 8):
            if not probe:
                break
            d = query_day - datetime.timedelta(days=back_days)
            if d.weekday() >= 5:
                continue
            got, ret = {}, {}
            for fn in probe:
                try:
                    r = fn(d, specific=True)
                except Exception as e:
                    print(f"[WARN] {fn.__name__} 回補失敗: {e}")
                    r = {}
                ret[fn] = set(r)
                got.update(r)
            for c, v in got.items():
                if "non_equity_status" in v:
                    continue                  # 非股票檔不能當股票基準
                dd = v.get("data_date")
                if c in need and c not in back and dd and dd != cur_dates.get(c):
                    back[c] = v
                    print(f"[BOOTSTRAP] {c} 前一份 = {dd}（當期 {cur_dates.get(c)}）")
            probe = [fn for fn in probe
                     if any(c in need and c not in back for c in ret.get(fn, ()))]
        if back:
            prev = {"fetched": (prev or {}).get("fetched", "(bootstrap)"),
                    "etfs": dict(prev_etfs, **back)}
        else:
            print("[BOOTSTRAP] 這些投信不支援歷史查詢，只能等下一個交易日")

    flows = build_flow(prev, snapshot) if prev else {}
    for code in tsit_initialized:
        flows[code] = {"advanced": False, "reason": "no_basis",
                       "data_date": etfs[code]["data_date"], "basis_date": None,
                       "buy": 0, "sell": 0, "changed": 0, "flow": []}

    # 這次沒抓到的 ETF 一律保留上次的結果，不讓它從畫面上消失。
    # 2026-09-25 中秋連假那天，永豐/台新/中信因為被傳了假日日期而回空，
    # 輸出直接從 11 檔掉到 5 檔——使用者看到的是「我買的那檔不見了」。
    out_etfs = {}
    for code, old in old_out.items():
        if code not in etfs and code not in non_equity:
            # 這條是「今天沒抓到這檔」，名稱只能靠前一份快照補
            out_etfs[code] = dict(
                old, fetched=False,
                no_price=_np_fill(old.get("no_price"),
                                  (prev_etfs.get(code) or {}).get("holdings") or {}))
            print(f"[KEEP] {code} {old.get('name','')}：本次未抓到，沿用上次資料"
                  f"（資料日 {old.get('data_date')}）")
    for code, why in new_dropped.items():          # 新接兩檔：同日矛盾留下 anomaly（daily_check 會發 TG）；倒退只沿用
        if code in out_etfs and why:
            out_etfs[code]["anomaly"] = why

    for code, info in etfs.items():
        f = flows.get(code) or {"advanced": False, "reason": "no_basis"}
        prev_out = old_out.get(code) or {}
        row = {
            "name":      info["name"],
            "issuer":    info["issuer"],
            "holdings":  len(info["holdings"]),
            "data_date": info.get("data_date"),      # 這檔 PCF 自己的資料日
            "advanced":  bool(f.get("advanced")),    # 這次 PCF 有沒有出新的
            "reason":    f.get("reason", "no_basis"),
            "fetched":   True,
            # 第一次看到這檔的日期。daily_check 用它算「追蹤多久沒換股」，
            # 沒有它就分不出「從沒換股」是真的沒動還是才剛開始追蹤。
            "first_seen": prev_out.get("first_seen") or str(info.get("data_date") or ""),
            # build_flow 的不變量自檢結果，None = 正常
            "anomaly":   f.get("anomaly"),
        }
        # 有異動就算數，不能只看 changed —— changed 只計「查得到台股收盤價」的，
        # 全海外持股的 ETF（00983A 中信ARK、00989A 摩根美國科技、00402A 安聯
        # 美國科技，台股持股都是 0 檔）換股時 changed 永遠是 0，連 no_price 都
        # 因為寫在這個 if 裡而跟著落空，等於整筆換股完全不留痕跡。
        # 2026-09-30 用 git 歷史比對原始快照才發現：00983A 09/22→09/23、
        # 00989A 09/23→09/24 都真的換過股，畫面上卻什麼都沒有。
        if f.get("advanced") and (f.get("changed") or f.get("no_price")):
            row.update({
                "flow_from":  f.get("basis_date"),
                "flow_to":    f.get("data_date"),
                "price_date": f.get("price_date"),
                "no_price": f.get("no_price") or [],   # 有異動但查無報價（海外持股）
                "scale_pct": f.get("scale_pct"),
                "buy": f["buy"], "sell": f["sell"],
                "changed": f["changed"], "flow": f["flow"],
                # 最近一次「真的有換檔」的日期，排行頁用它決定標籤要不要顯示
                "last_change_date": f.get("data_date"),
            })
        else:
            # 這次沒有新調整（PCF 未更新，或有更新但持股沒動）：
            # 沿用上一次「真的有換檔」的結果，不要顯示成空白或異動 0。
            o = prev_out
            row.update({
                "last_change_date": o.get("last_change_date"),
                "flow_from":  o.get("flow_from"),
                "flow_to":    o.get("flow_to"),
                "price_date": o.get("price_date"),
                # 沿用的舊紀錄可能是只有代碼的舊格式，名稱補回來
            "no_price": _np_fill(o.get("no_price"), info.get("holdings") or {}),
                "scale_pct": o.get("scale_pct"),
                "buy": o.get("buy", 0), "sell": o.get("sell", 0),
                "changed": o.get("changed", 0), "flow": o.get("flow", []),
            })
        out_etfs[code] = row

    stamp = now_tw.strftime("%Y-%m-%d %H:%M")
    for code, info in non_equity.items():
        old = old_out.get(code) or {"name": info["name"], "issuer": info["issuer"], "holdings": None, "data_date": None,
                                    "first_seen": None, "buy": 0, "sell": 0, "changed": 0, "flow": []}
        if code in ne_accept:
            # 舊股票欄位（data_date、holdings、flow…）原樣保留作歷史，不改成新部位日期
            st, pos, chg = ne_accept[code]
            row = dict(old, name=info["name"], issuer=info["issuer"], fetched=True, advanced=False,
                       reason="not_applicable", anomaly=None, first_seen=old.get("first_seen") or (pos or st)["as_of"])
            for k, v in (("non_equity_status", st), ("non_equity_changes", chg)):
                if v:
                    row[k] = v
                else:
                    row.pop(k, None)
            out_etfs[code] = row
        else:
            out_etfs[code] = dict(old, fetched=False, anomaly=ne_reject[code] or old.get("anomaly"))

    for code, r in out_etfs.items():
        got = reprice_no_price(r)
        if got:
            print(f"[REPRICE] {code} 資料日 {r.get('price_date')} 原本查無收盤價的 {got} 已補算金額")

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({
            "updated": stamp,
            "note":    "加減碼以兩份公開 PCF 快照相減推估，不等同基金實際成交；"
                       "各投信 PCF 公告日不同（實測落後行情 1~2 天），資料日以每檔的 data_date 為準",
            "etfs":    out_etfs,
        }, f, ensure_ascii=False, indent=2)

    # 這次沒抓到的投信要保留舊快照，否則下次會沒有可比對的基準
    merged = dict((prev or {}).get("etfs") or {})
    merged.update(etfs)
    for code, (st, pos, _) in ne_accept.items():
        base = dict(merged.get(code) or prev_raw.get(code) or {"name": non_equity[code]["name"], "issuer": "復華",
                                                               "data_date": None, "holdings": {}})
        for k, v in (("non_equity_status", st), ("non_equity_positions", pos)):
            if v:
                base[k] = v
            else:
                base.pop(k, None)
        merged[code] = base
    with open(SNAPSHOT, "w", encoding="utf-8") as f:
        json.dump({"fetched": snapshot["fetched"], "etfs": merged},
                  f, ensure_ascii=False, indent=2)

    print("")
    # 摘要只是 log：沿用的舊列可能缺欄位（KEEP 的舊格式），一律用 .get，不能讓 log 本身讓排程 crash
    for code, r in sorted(out_etfs.items()):
        nm = r.get("name", "")
        if r.get("advanced") and r.get("changed"):
            print(f"[OK] {code} {nm}：{r.get('flow_from')} → {r.get('flow_to')}，"
                  f"異動 {r.get('changed')} 檔、加碼 {(r.get('buy') or 0)/1e8:.1f} 億／減碼 {(r.get('sell') or 0)/1e8:.1f} 億")
        elif r.get("advanced"):
            # PCF 有出新的、但持股一模一樣＝經理人今天真的沒動。這時 flow_from/to
            # 是 null（那兩欄只在有異動時才填），照舊格式印會變成「None → None」，
            # 看起來像壞掉，所以獨立一行講清楚。
            print(f"[==] {code} {nm}：{r.get('data_date')} 有新 PCF，但持股與前一份相同")
        else:
            why = {"not_updated": "PCF 尚未更新", "no_basis": "尚無前一份可比對", "not_applicable": "官方非股票部位，不適用股票 Flow"}.get(r.get("reason"), r.get("reason"))
            print(f"[--] {code} {nm}：{why}（資料日 {r.get('data_date') or '?'}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
