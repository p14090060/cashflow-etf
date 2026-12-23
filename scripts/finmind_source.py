"""scripts/finmind_source.py — FinMind 整表下載來源層（2026-12-08 第 1 批：FinMind 地基）。

PO 2026-12-08 拍板（拍板紀錄「ETF存股雷達抓取層逐欄位定案」）：
  歷史價／均線／收盤價／ETF 清單由 FinMind **整表下載**接手；yfinance 留作備援，
  用到時在逐來源紀錄標明。一律整表下載：api/v4/data **不帶 data_id**、按日期一次拉全市場，
  不逐檔打。均線由抓下來的歷史價自算。

分工：
  - get_token()：token 只從環境變數 FINMIND_TOKEN、repo 根 .env（FINMIND_TOKEN=…）、
    repo 根 .env_FinMind（純 token 一行）、FINMIND_TOKEN_FILE 指向的檔案讀成變數。
    **任何函式不印出、不寫檔、不進 log 內容值**；summary() 只出現 true/false。
  - fetch_dataset()：整表下載（dataset＋start_date，不帶 data_id）。4xx 丟 FinMindHTTPError
    立即停手不重試（LESSON-023：4xx 累積會導致封鎖）；5xx／連線例外最多重試一次。
  - PriceCache：.finmind/price_cache.json（不進 git、不發布；Actions 用 actions/cache 保存）。
    逐日全市場快照，只留資料池代號＋曾快取過的代號，欄位 [raw close, adjusted close, volume(股)]。
    欄位級合併：當日新資料覆蓋同日同欄位；某表抓取失敗不覆蓋既有值。
  - FinMindSource：夜間（20:00）模式更新快取（今日＋修訂回補窗＋缺口補抓／冷啟動回補）；
    日間模式只讀快取。history(code) 把快取橋接成與 yfinance 同欄位語意的 DataFrame
    （Close=raw、Adj Close=調整後、Volume=股），Gate 不過 → 回 None，呼叫端降 yfinance 備援。
  - 逐來源紀錄：SOURCE_LOG 每個來源留成功／失敗、筆數、時間（失敗含原因），
    summary() 給 fetch_etf.py 嵌進 _base.json 的 fetch_sources 欄位。

每日整表呼叫量（steady state；實測依據：2026-12-05 整表報告、2026-12-07 新鮮度報告）：
  09:00／15:00 兩輪：0 發（只讀快取；收盤核對走 TWSE/TPEx 官方，既有鏈路不變）。
  20:00 一輪：StockInfo 1 發＋最近 3 個工作日 ×（Price＋PriceAdj）6 發＝7 發。
  合計約 7 發／日，落在 6~8 發上限內；沒有逐檔（data_id）的整表替代呼叫。
  一次性冷啟動回補：最近 400 曆日的工作日 ×2 表，上限 600 發（約 8~10 分鐘），
  中斷下輪由缺口補抓繼續。
"""
import datetime as _dt
import json
import os
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
API_URL = "https://api.finmindtrade.com/api/v4/data"

# ── 參數（拍板依據見檔頭與 tests/test_finmind_source.py）──
BACKFILL_WINDOW_DAYS = 400      # 冷啟動回補：最近 400 曆日（≈286 工作日，涵蓋一年歷史＋緩衝）
BACKFILL_CALL_CAP = 600         # 單次回補上限（每日 2 發，故每日上限＝CAP//2）
GAP_FILL_MAX = 15               # 缺口 ≤15 工作日走日常補抓；超過視同冷啟動回補
REVISION_WINDOW = 3             # 夜間重抓最近 3 個工作日兩表（捕捉回溯修訂，例：分割還原）
MIN_COVERAGE_DATES = 240        # 快取覆蓋 ≥240 個交易日才准老上市檔走橋接（一年報酬／52 週高低才成立）
GLOBAL_FRESH_DAYS = 4           # 快取最後日落後台北今天 >4 天 → 整輪橋接停用（夜間失敗數日的緩衝）
CODE_FRESH_DAYS = 7             # 單檔最後日落後快取全局最後日 >7 天（停牌等）→ 該檔降 yfinance 備援
YOUNG_LISTING_DAYS = 430        # 上市 ≤430 曆日的新檔：快取尚在成長期也准走橋接
EMPTY_DATE_KEEP_DAYS = 400      # 「探測過但無資料」日期清單的保留天數
HOLE_LOOKBACK_DAYS = 30         # 夜間輪回頭檢查最近 30 曆日，中間沒抓到的工作日一併補抓
EMPTY_RULE = "past-only/v1"     # empty_dates 的記錄規則：只收「已過完」的日期（見 PriceCache.load）
HTTP_TIMEOUT = 90
SLEEP_BETWEEN_CALLS = 0.2       # 整表呼叫間的間隔秒數（回補時避免掃紅）

# FinMind StockInfo 的 ETF 類 industry_category（實測 2026-12-05／12-07：上市「ETF」、
# 上櫃「上櫃ETF」／「上櫃指數股票型基金(ETF)」；ETN 是「ETN」／「指數投資證券(ETN)」，不在清單內）
ETF_CATEGORIES = {"ETF", "上櫃ETF", "上櫃指數股票型基金(ETF)"}


def _now_tw():
    return _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))


def _today_tw():
    return _now_tw().date()


# ── 逐來源成功／失敗紀錄 ─────────────────────────────────────────────
SOURCE_LOG = {"started_at": _now_tw().strftime("%Y-%m-%d %H:%M:%S"), "sources": {}}
_FIN_CALLS = {"total": 0, "retry": 0}


def record_source(name, **fields):
    """每個來源一筆：status(ok／fail／degraded／skipped)、筆數、時間；失敗必須帶 reason。"""
    entry = dict(fields)
    entry.setdefault("fetched_at", _now_tw().strftime("%Y-%m-%d %H:%M:%S"))
    SOURCE_LOG["sources"][name] = entry
    return entry


def record_yld_call(code, ok, reason=None):
    """fetch_finmind_yld 的逐檔（data_id）呼叫計數：不改既有殖利率公式，只留可追溯紀錄。"""
    yld = SOURCE_LOG["sources"].setdefault(
        "finmind_yld_per_code", {"status": "ok", "calls": 0, "fail": 0, "failures": []})
    yld["calls"] += 1
    if not ok:
        yld["fail"] += 1
        if len(yld["failures"]) < 20:
            yld["failures"].append({"code": code, "reason": str(reason)[:120]})
        yld["status"] = "degraded" if yld["fail"] < yld["calls"] else "fail"


def reset_log(run_label=None):
    SOURCE_LOG.clear()
    SOURCE_LOG.update(started_at=_now_tw().strftime("%Y-%m-%d %H:%M:%S"), sources={})
    _FIN_CALLS.update(total=0, retry=0)
    if run_label:
        SOURCE_LOG["run"] = run_label


# ── token（只讀成變數；不印出、不寫檔、不进 log）─────────────────────
_TOKEN_CACHE = {"resolved": False, "token": None, "origin": None}


def _read_raw_token_file(path):
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def get_token():
    """解析順序：環境變數 FINMIND_TOKEN → repo .env（FINMIND_TOKEN=…）→ repo .env_FinMind（純 token）
    → FINMIND_TOKEN_FILE 指向檔（純 token）。回 None＝沒有 token（呼叫端記 skipped，不擲例外）。"""
    if _TOKEN_CACHE["resolved"]:
        return _TOKEN_CACHE["token"]
    tok = (os.environ.get("FINMIND_TOKEN") or "").strip()
    origin = "env"
    if not tok:
        env_file = ROOT / ".env"
        if env_file.exists():
            try:
                for line in env_file.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("FINMIND_TOKEN="):
                        tok = line.split("=", 1)[1].strip().strip('"').strip("'")
                        origin = ".env"
                        break
            except OSError:
                pass
    if not tok:
        tok = _read_raw_token_file(ROOT / ".env_FinMind")
        origin = ".env_FinMind"
    if not tok:
        custom = (os.environ.get("FINMIND_TOKEN_FILE") or "").strip()
        if custom:
            tok = _read_raw_token_file(custom)
            origin = "FINMIND_TOKEN_FILE"
    _TOKEN_CACHE.update(resolved=True, token=tok or None, origin=origin if tok else None)
    return _TOKEN_CACHE["token"]


def auth_headers():
    tok = get_token()
    return {"Authorization": "Bearer " + tok} if tok else {}


def token_origin():
    get_token()
    return _TOKEN_CACHE["origin"]


# ── 整表下載 ────────────────────────────────────────────────────────
class FinMindHTTPError(Exception):
    def __init__(self, status, msg):
        super().__init__("HTTP %s: %s" % (status, msg))
        self.status = status
        self.msg = msg


def fetch_dataset(dataset, start_date=None, timeout=HTTP_TIMEOUT):
    """整表下載：api/v4/data，不帶 data_id。回 (rows, err)。err 不為 None 時 rows=[]。
    4xx → 丟 FinMindHTTPError（呼叫端應立即停手，不重試）；5xx／連線例外 → 重試一次後記 err。"""
    params = {"dataset": dataset}
    if start_date:
        params["start_date"] = start_date
    # HTTP 標頭必須 latin-1 可編碼：User-Agent 不可含中文（2026-12-08 實測：中文 UA 讓每發
    # 在用戶端就 UnicodeEncodeError、整輪 0 成功）。
    headers = {"User-Agent": "Mozilla/5.0 (ETF-radar fetcher)"}
    headers.update(auth_headers())
    last_err = None
    for attempt in (1, 2):
        if attempt > 1:
            _FIN_CALLS["retry"] += 1
            time.sleep(2)
        try:
            r = requests.get(API_URL, params=params, headers=headers, timeout=timeout)
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, e)
            continue
        _FIN_CALLS["total"] += 1
        if 400 <= r.status_code < 500:
            raise FinMindHTTPError(r.status_code, _safe_msg(r))
        if r.status_code != 200:
            last_err = "HTTP %d" % r.status_code
            continue
        try:
            data = r.json().get("data")
        except Exception as e:
            last_err = "JSON 解析失敗：%s" % e
            continue
        if not isinstance(data, list):
            last_err = "回應 data 不是清單：%s" % _safe_msg(r)
            continue
        return data, None
    return [], last_err or "未知錯誤"


def _safe_msg(r):
    try:
        return str(r.json().get("msg"))[:120]
    except Exception:
        return (r.text[:120] if hasattr(r, "text") else "")


# ── 工作日工具 ──────────────────────────────────────────────────────
def weekdays_inclusive(start, end):
    """含起訖的工作日（一～五）清單，由舊到新。國定假日由 FinMind 回 0 列識別。"""
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += _dt.timedelta(days=1)
    return out


def _iso(d):
    return d.isoformat()


def _finite(x):
    try:
        if x is None:
            return False
        f = float(x)
        return f == f and abs(f) != float("inf")
    except (TypeError, ValueError):
        return False


# ── 價格快取 ────────────────────────────────────────────────────────
def default_cache_path():
    return Path(os.environ.get("FINMIND_CACHE_DIR") or (ROOT / ".finmind")) / "price_cache.json"


class PriceCache:
    """FORMAT v1：{"format":…, "updated_at":…, "empty_dates":[…], "days":{日期:{代號:[c,a,v]}}}
    c=raw close（TaiwanStockPrice）、a=adjusted close（TaiwanStockPriceAdj，None＝尚未取得）、
    v=volume（股；與 yfinance Volume 同單位，2026-12-08 實測 0050／0056／00878 一致）。"""
    FORMAT = "finmind-price-cache/v1"

    def __init__(self, path=None):
        self.path = Path(path) if path else default_cache_path()
        self.days = {}
        self.empty_dates = []
        self.updated_at = None
        self.load_note = None
        self._pool_codes = None
        self._targets_cached = None
        self.load()

    def load(self):
        self.days, self.empty_dates, self.updated_at, self.load_note = {}, [], None, None
        if not self.path.exists():
            self.load_note = "cold"
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as e:
            self.load_note = "corrupt:%s" % type(e).__name__
            return
        if not isinstance(obj, dict) or obj.get("format") != self.FORMAT or not isinstance(obj.get("days"), dict):
            self.load_note = "corrupt:format"
            return
        self.days = {d: v for d, v in obj["days"].items() if isinstance(v, dict)}
        self.empty_dates = [d for d in (obj.get("empty_dates") or []) if isinstance(d, str)]
        if obj.get("empty_rule") != EMPTY_RULE:
            # 舊規則會把「凌晨執行、當天還沒開盤」的 0 列誤記成非交易日，之後永不再抓
            # （2026-12-18／22／23 實際發生）。舊檔最近的紀錄不可信，丟掉重探一次；存檔後即為新規則。
            cutoff = _iso(_today_tw() - _dt.timedelta(days=HOLE_LOOKBACK_DAYS))
            self.empty_dates = [d for d in self.empty_dates if d < cutoff]
        self.updated_at = obj.get("updated_at")

    def save(self):
        cutoff = _iso(_today_tw() - _dt.timedelta(days=EMPTY_DATE_KEEP_DAYS))
        self.empty_dates = [d for d in sorted(set(self.empty_dates)) if d >= cutoff][-EMPTY_DATE_KEEP_DAYS:]
        self.updated_at = _now_tw().strftime("%Y-%m-%d %H:%M:%S")
        obj = {"format": self.FORMAT, "updated_at": self.updated_at,
               "empty_rule": EMPTY_RULE, "empty_dates": self.empty_dates, "days": self.days}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)

    # ── 查詢 ──
    @property
    def day_count(self):
        return len(self.days)

    @property
    def first_date(self):
        return min(self.days) if self.days else None

    @property
    def last_date(self):
        return max(self.days) if self.days else None

    def targets(self):
        """合併時保留的代號＝本輪資料池 ∪ 快取既有代號（新進池的檔由整表列自動涵蓋）。"""
        if self._targets_cached is None:
            codes = set(self._pool_codes or ())
            for rows in self.days.values():
                codes.update(rows.keys())
            self._targets_cached = codes or None
        return self._targets_cached

    def add_target_codes(self, codes):
        self._pool_codes = set(codes or ())
        self._targets_cached = None

    def series(self):
        """{代號: [(date_iso, c, a, v), …]} 由舊到新；只留含有效 raw close（>0）的列。
        close≤0 的垃圾列（既有快取可能殘留）在讀取端一併濾掉，該日等同缺日。"""
        out = {}
        for day, rows in sorted(self.days.items()):
            for code, val in rows.items():
                if not isinstance(val, (list, tuple)) or len(val) < 3:
                    continue
                c = val[0]
                if not _finite(c) or float(c) <= 0:
                    continue
                a = val[1] if _finite(val[1]) and float(val[1]) > 0 else None
                v = float(val[2]) if _finite(val[2]) else 0.0
                out.setdefault(code, []).append((day, float(c), a, v))
        return out


def merge_price_day(cache, day, rows):
    """Price 整表（全市場）→ 快取某日：只留 target 代號，更新 close／volume 欄位。回筆數。
    close≤0 是 FinMind 對低成交量檔的垃圾列（2026-12-08 實測：00840B／00886／00972／009806／009807
    共 13 列 raw close=0 但 PriceAdj 有實價）——不收，該日在橋接序列中等同缺日（yfinance 也無此日）。"""
    target = cache.targets()
    day_obj = cache.days.setdefault(day, {})
    n = 0
    for r in rows:
        code = r.get("stock_id")
        if not code or (target is not None and code not in target):
            continue
        close = r.get("close")
        if not _finite(close) or float(close) <= 0:
            continue
        entry = day_obj.get(code)
        if not isinstance(entry, list) or len(entry) != 3:
            entry = [None, None, None]
        entry[0] = float(close)
        vol = r.get("Trading_Volume")
        if _finite(vol):
            entry[2] = float(vol)
        day_obj[code] = entry
        n += 1
    return n


def merge_adj_day(cache, day, rows):
    """PriceAdj 整表 → 快取某日：只更新 adjusted close；當日該表失敗時既有 a 值保留。回筆數。
    adj≤0 同為垃圾列，不收（該日 adj 留 None → 橋接以 raw close 代）。"""
    target = cache.targets()
    day_obj = cache.days.setdefault(day, {})
    n = 0
    for r in rows:
        code = r.get("stock_id")
        if not code or (target is not None and code not in target):
            continue
        adj = r.get("close")
        if not _finite(adj) or float(adj) <= 0:
            continue
        entry = day_obj.get(code)
        if not isinstance(entry, list) or len(entry) != 3:
            entry = [None, None, None]
        entry[1] = float(adj)
        day_obj[code] = entry
        n += 1
    return n


# ── StockInfo ETF 清單（整表、免日期）────────────────────────────────
def etf_universe(rows):
    """{stock_id: {"name","type"}}：500 天內任一份列的 industry_category 屬 ETF 類即入清單；
    同代號多列取最新。type 原樣保留（twse／tpex；興櫃 emerging 不在此清單的類別裡）。
    ETN 類（「ETN」「指數投資證券(ETN)」）不在 ETF_CATEGORIES，自動排除。"""
    horizon = _iso(_today_tw() - _dt.timedelta(days=500))
    best = {}
    for r in rows:
        code, cat = r.get("stock_id"), r.get("industry_category")
        date = str(r.get("date") or "")
        if not code or cat not in ETF_CATEGORIES or date < horizon:
            continue
        cur = best.get(code)
        if cur is None or date >= cur["date"]:
            best[code] = {"date": date, "name": r.get("stock_name"), "type": r.get("type")}
    return {c: {"name": v["name"], "type": v["type"]} for c, v in best.items()}


# ── 主來源物件 ──────────────────────────────────────────────────────
class FinMindSource:
    """fetch_etf.py 的 FinMind 整表來源。evening=True（20:00 輪）才打 FinMind 更新快取；
    日間輪只讀快取。history() 的 Gate 不過 → None → 呼叫端降 yfinance 備援並記 hist_source。"""

    def __init__(self, evening=False, codes=None, listing_dates=None, cache=None, now_fn=None):
        self.evening = bool(evening)
        self.codes = set(codes or ())
        self.listing_dates = dict(listing_dates or {})
        self.cache = cache if cache is not None else PriceCache()
        self.cache.add_target_codes(self.codes)
        self._now = now_fn or _today_tw
        self._series = None
        self._gates = {"stale_global": 0, "ramping": 0, "code_stale": 0, "insufficient_rows": 0, "bridge_error": 0}
        self._adj_fallback_rows = 0
        self.refreshed = False

    # ── 更新（只有夜間輪打整表）──
    def refresh(self):
        reset_log()
        SOURCE_LOG["mode"] = "evening" if self.evening else "day"
        if not self.evening:
            for name in ("finmind_price", "finmind_price_adj", "finmind_stock_info"):
                record_source(name, status="skipped", reason="日間輪唯讀快取（整表更新在 20:00 輪）")
            self._summarize_cache()
            self.refreshed = True
            return self
        if not get_token():
            record_source("finmind", status="skipped",
                          reason="沒有 FINMIND_TOKEN（Actions secrets／本機 .env 未提供）；本輪沿用既有快取")
            self._summarize_cache()
            self.refreshed = True
            return self
        try:
            self._refresh_stock_info()
        except FinMindHTTPError as e:
            record_source("finmind_stock_info", status="fail", reason="4xx 停手：%s" % e, rows=0)
        except Exception as e:
            record_source("finmind_stock_info", status="fail", reason="%s: %s" % (type(e).__name__, e), rows=0)
        try:
            self._refresh_prices()
        except FinMindHTTPError as e:
            record_source("finmind_prices", status="fail", reason="4xx 停手：%s" % e)
            self._summarize_cache()
            self._save_cache()
            self.refreshed = True
            return self
        except Exception as e:
            record_source("finmind_prices", status="fail", reason="%s: %s" % (type(e).__name__, e))
        self._summarize_cache()
        self._save_cache()
        self.refreshed = True
        return self

    def _save_cache(self):
        try:
            self.cache.save()
            path = self.cache.path
            record_source("finmind_cache_save", status="ok", days=self.cache.day_count,
                          path=str(path) if not path.is_absolute() else "...")
        except Exception as e:
            record_source("finmind_cache_save", status="fail", reason="%s: %s" % (type(e).__name__, e))

    def _refresh_stock_info(self):
        rows, err = fetch_dataset("TaiwanStockInfo")
        if err:
            record_source("finmind_stock_info", status="fail", reason=err, rows=0)
            return
        uni = etf_universe(rows)
        pool_not_in_fm = sorted(self.codes - set(uni)) if self.codes else []
        fm_not_in_pool = sorted(set(uni) - self.codes)
        record_source("finmind_stock_info", status="ok", rows=len(rows), etf_universe=len(uni),
                      pool_not_in_finmind=pool_not_in_fm, finmind_not_in_pool_count=len(fm_not_in_pool))
        print("[FINMIND] StockInfo 整表：%d 列、ETF 清單 %d 檔；資料池不在 FinMind ETF 清單：%s"
              % (len(rows), len(uni), pool_not_in_fm or "無"))

    def _plan_evening(self):
        """回 (mode, dates)：dates＝本輪要打整表的日期（已排除探測過的空日）。"""
        today = self._now()
        empty = set(self.cache.empty_dates)
        have = set(self.cache.days) | empty
        last = self.cache.last_date
        last_d = _dt.date.fromisoformat(last) if last else None
        if last_d is None or self.cache.day_count < 60:
            start = today - _dt.timedelta(days=BACKFILL_WINDOW_DAYS)
            dates = [d for d in weekdays_inclusive(start, today) if _iso(d) not in have]
            return "backfill", dates[:BACKFILL_CALL_CAP // 2]
        missing = [d for d in weekdays_inclusive(last_d + _dt.timedelta(days=1), today) if _iso(d) not in have]
        if len(missing) > GAP_FILL_MAX:
            start = today - _dt.timedelta(days=BACKFILL_WINDOW_DAYS)
            dates = [d for d in weekdays_inclusive(start, today) if _iso(d) not in have]
            return "backfill", dates[:BACKFILL_CALL_CAP // 2]
        # 最後日之前的洞（曾失敗或被誤記成非交易日）也補抓；正常時沒有洞，不增加呼叫
        first = max(_dt.date.fromisoformat(self.cache.first_date), today - _dt.timedelta(days=HOLE_LOOKBACK_DAYS))
        holes = [d for d in weekdays_inclusive(first, last_d) if _iso(d) not in have][-GAP_FILL_MAX:]
        missing = holes + missing
        # 日常：修訂回補窗（最近 REVISION_WINDOW 個工作日兩表重抓，捕捉回溯修訂；今日 PriceAdj
        # 19:45 才補齊，所以排 20:00）∪ 缺口補抓日。steady state＝3 日 ×2 表。
        rev = weekdays_inclusive(today - _dt.timedelta(days=7), today)[-REVISION_WINDOW:]
        dates = sorted(set(missing) | set(rev))
        mode = "gap_fill" if any(d < rev[0] for d in missing) else "daily"
        return mode, [d for d in dates if _iso(d) not in empty]

    def _refresh_prices(self):
        mode, dates = self._plan_evening()
        today = self._now()
        stats = {ds: {"calls": 0, "rows": 0, "errors": []} for ds in ("Price", "PriceAdj")}
        merged_days = 0
        stopped_4xx = None
        for d in dates:
            day = _iso(d)
            day_err = False
            day_rows = 0
            for ds, table in (("Price", "TaiwanStockPrice"), ("PriceAdj", "TaiwanStockPriceAdj")):
                try:
                    rows, err = fetch_dataset(table, start_date=day)
                except FinMindHTTPError as e:
                    stopped_4xx = "%s %s: %s" % (day, ds, e)   # 4xx：整輪停手（LESSON-023），已合併的不動
                    break
                stats[ds]["calls"] += 1
                if err:
                    stats[ds]["errors"].append("%s %s" % (day, err))
                    day_err = True
                else:
                    stats[ds]["rows"] += len(rows)
                    day_rows += len(rows)
                    if rows:
                        if ds == "Price":
                            merge_price_day(self.cache, day, rows)
                        else:
                            merge_adj_day(self.cache, day, rows)
                time.sleep(SLEEP_BETWEEN_CALLS)
            if stopped_4xx:
                break
            if day_rows:
                merged_days += 1
            elif not day_err and d < today:
                # 已過完的日期兩表都 0 列＝非交易日，記下不再重複探測。當天的 0 列可能只是還沒開盤／
                # 還沒公布（GitHub 排程常延到台北凌晨才跑），不能下結論，留給下一輪重抓。
                self.cache.empty_dates.append(day)
        self.cache.empty_dates = sorted(set(self.cache.empty_dates))
        all_errs = stats["Price"]["errors"] + stats["PriceAdj"]["errors"] + ([stopped_4xx] if stopped_4xx else [])
        total_rows = stats["Price"]["rows"] + stats["PriceAdj"]["rows"]
        round_status = "fail" if all_errs and total_rows == 0 else ("degraded" if all_errs else "ok")
        for ds, key in (("Price", "finmind_price"), ("PriceAdj", "finmind_price_adj")):
            errs = stats[ds]["errors"]
            record_source(key, status="fail" if errs and stats[ds]["rows"] == 0
                          else ("degraded" if errs else "ok"),
                          mode=mode, planned_days=len(dates), calls=stats[ds]["calls"],
                          rows=stats[ds]["rows"], reason="；".join(errs[:5]) or None)
        record_source("finmind_prices", status=round_status, mode=mode,
                      planned_days=len(dates), merged_days=merged_days,
                      reason="；".join(all_errs[:5]) or None)
        print("[FINMIND] 整表更新（%s）：Planned %d 日、Price %d 列／%d 發、PriceAdj %d 列／%d 發、"
              "有資料日 %d、失敗 %d"
              % (mode, len(dates), stats["Price"]["rows"], stats["Price"]["calls"],
                 stats["PriceAdj"]["rows"], stats["PriceAdj"]["calls"], merged_days,
                 len(stats["Price"]["errors"]) + len(stats["PriceAdj"]["errors"])))
        if stats["Price"]["errors"] or stats["PriceAdj"]["errors"]:
            print("[FINMIND] 失敗摘要：%s" % "；".join((stats["Price"]["errors"] + stats["PriceAdj"]["errors"])[:5]))

    def _summarize_cache(self):
        record_source("finmind_cache", days=self.cache.day_count,
                      first_date=self.cache.first_date, last_date=self.cache.last_date,
                      load=self.cache.load_note or "loaded")

    # ── 橋接：快取 → 與 yfinance 同語意的 DataFrame ──
    def _series_map(self):
        if self._series is None:
            self._series = self.cache.series()
        return self._series

    def history(self, code):
        """Gate 全過 → pandas.DataFrame（Close／Adj Close／Volume，tz-naive DatetimeIndex，
        欄位語意對齊 yfinance history(period='1y', auto_adjust=False)）。
        任何 Gate 不過或例外 → None（呼叫端降 yfinance 備援）。Gate 計數進 summary。"""
        try:
            return self._history_inner(code)
        except Exception as e:
            self._gates["bridge_error"] += 1
            record_source("finmind_bridge", status="fail", code=code,
                          reason="%s: %s" % (type(e).__name__, e))
            return None

    def _history_inner(self, code):
        today = self._now()
        last = self.cache.last_date
        if not last:
            self._gates["insufficient_rows"] += 1
            return None
        last_d = _dt.date.fromisoformat(last)
        if (today - last_d).days > GLOBAL_FRESH_DAYS:
            self._gates["stale_global"] += 1
            return None
        rows = self._series_map().get(code)
        if not rows:
            self._gates["insufficient_rows"] += 1
            return None
        if len(rows) < 5:
            self._gates["insufficient_rows"] += 1
            return None
        code_last = _dt.date.fromisoformat(rows[-1][0])
        if (last_d - code_last).days > CODE_FRESH_DAYS:
            self._gates["code_stale"] += 1
            return None
        # 覆蓋成長期：老上市檔需要 ≥MIN_COVERAGE_DATES 個交易日才准走橋接（一年報酬／52 週高低才成立）
        if self.cache.day_count < MIN_COVERAGE_DATES:
            listing = self.listing_dates.get(code)
            young = False
            if listing:
                try:
                    young = (today - _dt.date.fromisoformat(listing)).days <= YOUNG_LISTING_DAYS
                except ValueError:
                    young = False
            if not young:
                self._gates["ramping"] += 1
                return None
        # 裁剪成最近 365 曆日：對齊 yfinance period="1y" 的視窗語意
        # （ret1y／low52／high52／均線都以一年為基準；快取多留的天數只是緩衝）
        cutoff = _iso(today - _dt.timedelta(days=365))
        rows = [r for r in rows if r[0] >= cutoff]
        if len(rows) < 5:
            self._gates["insufficient_rows"] += 1
            return None
        import pandas as pd
        dates = [r[0] for r in rows]
        closes = [r[1] for r in rows]
        vols = [r[3] for r in rows]
        adjs = []
        for r in rows:
            if r[2] is not None:
                adjs.append(r[2])
            else:
                adjs.append(r[1])          # 當日 PriceAdj 尚未取得（16:45 前）→ 以 raw close 代，計數進 log
                self._adj_fallback_rows += 1
        hist = pd.DataFrame({"Close": closes, "Adj Close": adjs, "Volume": vols},
                            index=pd.to_datetime(dates))
        hist.attrs["finmind"] = True
        return hist

    def observed_split_dates(self, code):
        """從快取序列偵測拆分日（raw close 跳變但 adjusted close 未同步跳）：回 list[datetime.date]（可能空）；
        code 不在快取 → None（＝沒有歷史可核對，與 yfinance 無 Stock Splits 欄位同語意）。
        用途與 yfinance Stock Splits 相同：yield_comparison 的單位變更核對（觀測到未核實變更 → 不比較）。"""
        rows = self._series_map().get(code)
        if not rows:
            return None
        out = []
        for i in range(1, len(rows)):
            d0, c0, a0, _ = rows[i - 1]
            d1, c1, a1, _ = rows[i]
            if not c0 or not c1 or not a0:
                continue                      # 無效價不參與偵測（垃圾 close=0 曾誤報拆分，2026-12-08 實測）
            raw_ratio = c1 / c0
            adj_ratio = (a1 / a0) if a1 else None
            if raw_ratio < 0.7 and (adj_ratio is None or adj_ratio > 0.85):
                out.append(_dt.date.fromisoformat(d1))
            elif raw_ratio > 1.4 and adj_ratio is not None and adj_ratio < 0.7:
                out.append(_dt.date.fromisoformat(d1))
        return out

    # ── 逐來源紀錄摘要（嵌進 _base.json 的 fetch_sources）──
    def summary(self):
        s = {k: v for k, v in SOURCE_LOG.items()}
        s["finmind_calls"] = dict(_FIN_CALLS)
        s["token_present"] = bool(get_token())
        s["history_bridge"] = {"gates": dict(self._gates), "adj_fallback_rows": self._adj_fallback_rows}
        return s