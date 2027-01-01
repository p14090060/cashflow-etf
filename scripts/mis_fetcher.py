"""
scripts/mis_fetcher.py
每 10 分鐘由 GitHub Actions 執行。
讀 data/_base.json（每日基線）＋ data/dividend_info.json（配息靜態）
→ 視盤況決定是否疊上 MIS 即時資料
→ 輸出 data/market.json（前端讀這個）
"""

import json, math, os, re, sys, time, ssl, datetime
import urllib.request as _ur
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from daily_check import no_distribution_note   # D-053：與 D-052 TG 告警同一套官方「本期不分配」判定
import official_frequency as _official_policy     # D-068：官方政策證據的單一驗證規則
import mops_distribution as _mops_distribution     # 第 2 批：上櫃 MOPS 分配收益公告（官方實際配發金額）

sys.path.append(str(Path(__file__).resolve().parent))
from yield_comparison import refresh_market_entry as _refresh_yield_basis
import rank_visibility as _rank_vis   # 2026-12-18：有成交量卻會被前端排行排除 → 自動 TG
import us_market as _us_market     # 首頁開盤前標語：美股前一晚收盤
import price_unit as _price_unit   # 00662 incident：最終價格與歷史單位不一致 → 指標／訊號如實 null（待確認）
from json_safe import atomic_write_json, validate_market, validate_market_policy, INSUFFICIENT_HISTORY, confirmed_market_close, yield_verification_problem   # noqa: E402
from json_safe import EST_SOURCE_LABEL, check_estimate as _check_estimate, DataInvalid as _DataInvalid   # noqa: E402

# Windows 本機主控台常是 cp950，print() 遇到 emoji/特殊符號會 UnicodeEncodeError 整支腳本崩潰
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ── 路徑 ────────────────────────────────────────────────
ROOT        = Path(__file__).parent.parent
BASE        = ROOT / "data" / "_base.json"
DIV         = ROOT / "data" / "dividend_info.json"
DIV_CAL     = ROOT / "data" / "dividend_calendar.json"    # TWSE 官方公告
MANUAL_CAL  = ROOT / "data" / "manual_calendar.json"      # 人工核實（不被 Action 覆蓋）
OUT         = ROOT / "data" / "market.json"

# 新上市 ret1y 原以面額 10 元重算；發行價非 10 元且基準未核實的代號保留 null。須與 fetch_etf.RET1Y_UNKNOWN_BASE 相同。
RET1Y_UNKNOWN_BASE = {"00986D"}
FREQ_MAP = {"月配": 12, "雙月配": 6, "季配": 4, "半年配": 2, "年配": 1, "不配息": 0}

# ── MIS API ──────────────────────────────────────────────
MIS_URL = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ETF-fetcher/1.0)"}
SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode    = ssl.CERT_NONE

# ── 時間判斷 ──────────────────────────────────────────────
def tw_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))

def is_weekday(now=None):
    return (now or tw_now()).weekday() < 5   # 0=Mon … 4=Fri

def is_trading_hour(now=None):
    n = now or tw_now()
    if n.weekday() >= 5:
        return False
    t = n.hour * 60 + n.minute
    return 540 <= t <= 830          # 09:00 ~ 13:50（含收盤後緩衝）

# ── 休市日（TWSE 官方休市表）─────────────────────────────
# 表內除了休市日，也列「開始交易日」「最後交易日」這類有交易的日子，要依名稱排除。
HOLIDAY_URL      = "https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule"
_TRADING_DAY_KW  = ("開始交易", "最後交易")

_STATIC_CAL       = ROOT / "js" / "trading-calendar.js"   # 前端同一份已核官方休市表（逐年保存）

def static_holiday_schedule():
    """讀 js/trading-calendar.js 的 {date: 名稱}。任何一處不完整（缺 years／days、日期不合法、
    年度與 years 不符、名稱空白）→ 整份不用，回 {}。"""
    try:
        text  = _STATIC_CAL.read_text(encoding="utf-8")
        years = json.loads(re.search(r"^\s*years:\s*(\[[^\]]*\])", text, re.M).group(1))
        days  = json.loads(re.search(r"^\s*days:\s*(\{[^}]*\})", text, re.M).group(1))
        out = {}
        for k, name in days.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"bad name {k!r}")
            out[datetime.date.fromisoformat(k)] = name.strip()
        if not out or {d.year for d in out} != set(years):
            raise ValueError("years 與 days 不符")
        return out
    except Exception as e:
        print(f"[HOLIDAY] 靜態休市表不可用: {type(e).__name__}: {e}", file=sys.stderr)
        return {}

def fetch_holiday_schedule():
    """回傳 {date: 名稱}；官方 OpenAPI 有的年度以官方為準，沒有的年度用靜態表補。
    OpenAPI 只給一個年度，且年底前就換成隔年（2026-12-25 實測只剩 116 年）→ 當年最後的
    行憲紀念日會查不到，整天被當成交易日並誤發「行情缺漏」。
    OpenAPI 抓不到、不是 list、或任何一列缺 Date／Name、日期不合法 → 官方那份整份不用。
    兩份都不可用 → None（寧可當作「不知道」交給 MIS 日期檢查，也不能把交易日判成休市）。"""
    official = {}
    try:
        rows = _fetch_url(HOLIDAY_URL)
        if not isinstance(rows, list) or not rows:
            raise ValueError("not a non-empty list")
        out = {}
        for r in rows:
            roc  = str(r.get("Date") or "").strip()       # 民國年 YYYMMDD，例 1151009
            name = str(r.get("Name") or "").strip()
            if len(roc) != 7 or not roc.isdigit() or not name:
                raise ValueError(f"bad row {r!r}")
            out[datetime.date(int(roc[:3]) + 1911, int(roc[3:5]), int(roc[5:]))] = name
        official = out
    except Exception as e:
        print(f"[HOLIDAY] 官方休市表不可用: {e}", file=sys.stderr)
    covered = {d.year for d in official}
    merged  = {d: n for d, n in static_holiday_schedule().items() if d.year not in covered}
    merged.update(official)
    return merged or None

def classify_day(day, schedule):
    """weekend／holiday／trading／unknown。
    unknown＝休市表抓不到或沒有今年的資料：不宣稱休市，交給 MIS 報價日期檢查把關。"""
    if day.weekday() >= 5:
        return "weekend"
    if not schedule or not any(d.year == day.year for d in schedule):
        return "unknown"
    name = schedule.get(day)
    if name is None or any(k in name for k in _TRADING_DAY_KW):
        return "trading"
    return "holiday"

def _ymd_iso(s):
    """'20261008' → '2026-10-08'；不合法回 ''。"""
    s = str(s or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:]}" if len(s) == 8 and s.isdigit() else ""

# ── MIS 資料抓取 ──────────────────────────────────────────
def _fetch_url(url):
    req = _ur.Request(url, headers=HEADERS)
    with _ur.urlopen(req, timeout=12, context=SSL_CTX) as r:
        return json.loads(r.read().decode("utf-8"))

# ETF 報價分批：每批檔數與批次間等待秒數（工作單08／D-020）。預設 20 檔／3 秒＝原行為；
# 環境變數 MIS_BATCH（正整數）、MIS_PAUSE（有限非負秒數）可覆寫，無效值回到該欄預設並在 stderr 告警。
MIS_BATCH_DEFAULT, MIS_PAUSE_DEFAULT = 20, 3.0


def mis_batch_params():
    """回傳 (每批檔數, 批次間等待秒數)。每次呼叫重新讀環境變數。"""
    batch, pause = MIS_BATCH_DEFAULT, MIS_PAUSE_DEFAULT
    raw = os.environ.get("MIS_BATCH")
    if raw is not None:
        s = raw.strip()
        try:
            # 超長數字會超過 Python 整數字串轉換上限（ValueError）：視同無效，不放寬該安全限制
            v = int(s) if s.isdigit() and s.isascii() else 0
        except ValueError:
            v = 0
        if v > 0:
            batch = v
        else:
            print(f"::warning::[MIS] MIS_BATCH={raw[:40]!r}{'…' if len(raw) > 40 else ''} 無效（須為正整數），"
                  f"改用預設 {MIS_BATCH_DEFAULT}", file=sys.stderr)
    raw = os.environ.get("MIS_PAUSE")
    if raw is not None:
        try:
            v = float(raw.strip())
            if not math.isfinite(v) or v < 0:
                raise ValueError
            pause = v
        except ValueError:
            print(f"::warning::[MIS] MIS_PAUSE={raw!r} 無效（須為有限非負秒數），改用預設 {MIS_PAUSE_DEFAULT:g}", file=sys.stderr)
    return batch, pause


def _mis_positive_price(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    except (ValueError, TypeError):
        return None


def fetch_mis_etfs(codes, otc_codes=(), today=None):
    """
    codes: list of str（ETF 代碼）
    otc_codes: 其中屬於**上櫃**的代碼集合，MIS 前綴要用 otc_ 不是 tse_
               （用 tse_ 查上櫃會回一筆空殼 c=""，等於查不到）
    回傳 {code: {price, vol, change_pt, change_pct, mis_time}}
    每批 MIS_BATCH 支（預設 20）、批次間等 MIS_PAUSE 秒（預設 3；見 mis_batch_params）
    today: "YYYYMMDD"；給了就只收 MIS 報價日期 d 等於今天的（休市日、開盤前 MIS 回的是前一交易日報價）
    """
    otc = set(otc_codes)
    batch_size, pause = mis_batch_params()
    results = {}
    batches = [codes[i:i+batch_size] for i in range(0, len(codes), batch_size)]
    failed = []

    def _one(idx, batch, retry=False):
        ex_ch = "|".join(("otc_" if c in otc else "tse_") + c + ".tw" for c in batch)
        try:
            d = _fetch_url(f"{MIS_URL}?json=1&delay=0&ex_ch={ex_ch}")
            for item in d.get("msgArray", []):
                code = str(item.get("c", "")).strip()
                z    = _mis_positive_price(item.get("z"))
                y    = _mis_positive_price(item.get("y"))
                v    = item.get("v", "-")
                t    = item.get("t", "")
                if not code:
                    continue
                if today and item.get("d") != today:
                    continue
                # 當 z="-" 時，依序 fallback：買賣報價中點 → MIS 昨收(y)
                if z is None:
                    a_str = item.get("a", "")  # ask: "29.40_29.41_..."
                    b_str = item.get("b", "")  # bid: "29.39_29.38_..."
                    # Parse each side independently: '-' on ask must not discard
                    # an available bid (and vice versa).
                    best_ask = _mis_positive_price(str(a_str or "").split("_")[0])
                    best_bid = _mis_positive_price(str(b_str or "").split("_")[0])
                    if best_ask is not None and best_bid is not None:
                        z = round(best_ask / 2 + best_bid / 2, 4)
                    elif best_ask is not None or best_bid is not None:
                        # D-060: no valid trade and only one side quoted — a lone
                        # resting order is not a price. Skip this record so the
                        # ETF keeps its baseline (existing missing-MIS path).
                        continue
                    elif y is not None:
                        z = y  # Existing final fallback remains explicit MIS previous close.
                    else:
                        continue
                try:
                    price = float(z)
                    prev  = float(y) if y and y != "-" else price
                    vol   = float(str(v).replace(",", "")) if v and v != "-" else None
                    if not all(math.isfinite(x) for x in (price, prev) + (() if vol is None else (vol,))) or price <= 0:
                        continue                       # MIS 回 NaN／Infinity 等非有限值：當作沒有報價
                    # 成交量未取得（v="-"／缺）或報價時間在 09:00 前（開盤前試撮）／缺時間：不是當日已確認成交量，
                    # 記成未知（None），不寫成 0 冒充「今天真的沒成交」；價格判定不變
                    if vol is not None and (not t or t[:5] < "09:00"):
                        vol = None
                    results[code] = {
                        "price":      price,
                        "vol":        vol,
                        "change_pt":  round(price - prev, 2),
                        "change_pct": round((price - prev) / prev * 100, 2) if prev > 0 else 0,
                        "mis_time":   t[:5] if t else "",
                    }
                except (ValueError, TypeError):
                    pass
            if retry:
                print(f"[MIS] batch {idx} 重試成功", file=sys.stderr)
        except Exception as e:
            if retry:
                print(f"[MIS] batch {idx} 重試仍失敗: {e}", file=sys.stderr)
            else:
                print(f"[MIS] batch {idx} 失敗: {e}", file=sys.stderr)
                failed.append(idx)

    for idx, batch in enumerate(batches):
        if idx > 0:
            time.sleep(pause)
        _one(idx, batch)
    # 2026-12-08：MIS 對 Actions 偶發 Connection reset／TLS 逾時，最常落在第一批（0050、0056、00406A 等量最大的 20 檔），
    # 沒有重試時整批停在昨收、被排行就緒判定排除，整個早上 TOP 榜看不到這幾檔。
    # 失敗批次在主迴圈結束後各重試一次（同樣間隔、不再重試第二次）；沒有失敗時請求數與原本完全相同。
    for idx in failed:
        time.sleep(pause)
        _one(idx, batches[idx], retry=True)
    return results

def fetch_twii_prev_close():
    """yfinance 抓 ^TWII 前一交易日收盤，作為漲跌基準（MIS API 的 y 欄位對指數不準確）"""
    try:
        import yfinance as yf
        tw_today = tw_now().date()
        hist = yf.Ticker("^TWII").history(period="5d")
        if hist.empty:
            return None
        dates = [idx.date() if hasattr(idx, "date") else idx for idx in hist.index]
        past = [float(hist["Close"].iloc[i]) for i, d in enumerate(dates) if d < tw_today]
        return past[-1] if past else None
    except Exception as e:
        print(f"[yf] ^TWII prev_close 失敗: {e}", file=sys.stderr)
    return None

def _fetch_mis_index():
    """加權指數原始回應；連線例外隔 MIS_PAUSE 秒再試一次（比照 ETF 失敗批次），第二次仍失敗就往外拋。
    2026-12-23 09:23／09:34 兩輪：ETF 批次逾時後重試成功，指數只試一次就停在 09:18。"""
    url = f"{MIS_URL}?json=1&delay=0&ex_ch=tse_t00.tw"
    try:
        return _fetch_url(url)
    except Exception as e:
        print(f"[MIS] 大盤第 1 次失敗，重試一次: {e}", file=sys.stderr)
    time.sleep(mis_batch_params()[1])
    d = _fetch_url(url)
    print("[MIS] 大盤重試成功", file=sys.stderr)
    return d


def fetch_mis_market(today=None):
    """抓加權指數（tse_t00.tw），昨收優先用 MIS y 欄位（fallback: yfinance）"""
    try:
        d    = _fetch_mis_index()
        item = d.get("msgArray", [{}])[0]
        if today and item.get("d") != today:
            return None
        z, y, t = item.get("z", "-"), item.get("y", "-"), item.get("t", "")
        if z and z != "-":
            cur  = float(z)
            if not math.isfinite(cur) or cur <= 0:
                return None
            prev = None
            if y and y != "-":
                try:
                    prev = float(y)
                    if not math.isfinite(prev):
                        prev = None
                except (ValueError, TypeError):
                    pass
            if not prev:
                prev = fetch_twii_prev_close()
            if not prev:
                prev = cur
            return {
                "price":      round(cur, 2),
                "change_pt":  round(cur - prev, 2),
                "change_pct": round((cur - prev) / prev * 100, 2) if prev > 0 else 0,
                "mis_time":   t[:5] if t else "",
            }
    except Exception as e:
        print(f"[MIS] 大盤失敗: {e}", file=sys.stderr)
    return None

# ── 訊號計算（與 fetch_etf.py 統一：ma60 + RSI，不靠 NAV）──
_HIGH_DIV_KW = ["高股息", "高息", "精選高息", "永續高息", "價值高息"]

def is_bond_etf(code):
    """代號 B/D 結尾＝債券型 ETF。

    實測 ISIN 全部 1294 檔裡 111 檔 B/D 結尾，名稱**全部**都是債券型，零例外；
    反向查「名稱含債但代號非 B/D」只抓到槓反類（00680L/00681R/00688L/00689R
    /00687C），那些本來就被 EXCLUDE_KW 擋掉。
    名稱關鍵字擋不住簡稱省略「債」字的（主動富邦動態入息＝投資級債、
    主動貝萊德優投等＝投資等級債、凱基IG精選15+＝IG 債），所以用代號判。
    """
    return bool(code) and code[-1] in ("B", "D")


def calc_signal(price, ma20, ma60, low52, high52, ret5d, vol_ratio, rsi, yld, name,
                code=""):
    # 債券 ETF 跟著利率走，不是動能標的。套股票的 MA/RSI 規則會機械性地一直
    # 判成「便宜」——實測 3 檔債券型 3/3 都是 cheap，但全池只有 8% 是 cheap。
    # 那不是划算，是模型量錯東西。寧可不給訊號，也不要給看起來像買點的假訊號。
    if is_bond_etf(code):
        return "bond"
    if price <= 0 or ma60 <= 0:
        return "dear"
    pos52 = (price - low52) / (high52 - low52) if high52 > low52 else 0.5
    maD60 = round((price - ma60) / ma60 * 100, 1) if ma60 > 0 else 0

    if ret5d >= 5 or rsi >= 75:
        return "hot"
    if pos52 > 0.78 or price > ma60 * 1.06:
        return "dear"

    if pos52 < 0.40 and maD60 < -2:
        return "cheap"

    is_high_div = any(k in name for k in _HIGH_DIV_KW) or yld > 5
    conds = [price <= ma60 * 1.03, ret5d < 5, vol_ratio <= 3.0, rsi < 75]
    if is_high_div:
        conds.append(yld > 5)
    if all(conds):
        return "fair"

    return "dear"

# ── 殖利率反算（Plan C）─────────────────────────────────
# 2026-12-22（PO 核准）：官方公告「本期不分配」有效時，不能再用「最新一次 × 頻率」年化。
# 00997A 一年只配過 0.37（06 月評價），09／12 月兩期官方不分配，年化出 15.53%、還推估 2027-01-06 會配息。
# → 殖利率改用近一年實際已除息金額 ÷ 最新價格（分子優先取已核的 TWSE／TPEx 除息事件 yield_basis，
#   沒有才用 fetch_etf 的 yld_trailing）；都沒有 → 0，前端走原本「本期無」。
#   推估的下次除息日／金額（div_next／est）一併清掉；年化估算的 yield_basis 契約只能表達年化，與本期不分配矛盾 → 不附（不進殖利率排行）。
NO_DIST_YLD_SOURCE = "no_dist_trailing"
NO_DIST_YLD_LABEL = "近一年實際配息（官方公告本期不分配）"


def _paid_events(e, today):
    """yield_basis 裡已核驗且已除息的事件；沒有或驗證不過 → []（沿用只看日曆的判定）。"""
    from yield_comparison import refresh_basis
    b = e.get("yield_basis")
    b = refresh_basis(e.get("code"), b, e.get("price"), today) if isinstance(b, dict) else None
    return [x for x in b["events"] if not x["future"]] if b else []


def _no_dist_trailing(e, today):
    """近一年已除息實際金額 ÷ 最新價格（%）→ (rate, 是否取自已核除息事件)；無可信分子 → (None, False)。"""
    price = e.get("price")
    if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
        return None, False
    from yield_comparison import refresh_basis   # 完整驗證＋過期檢查；壞掉回 None
    b = refresh_basis(e.get("code"), e.get("yield_basis"), price, today) if isinstance(e.get("yield_basis"), dict) else None
    if b is not None:
        try:
            from decimal import Decimal
            paid = sum(Decimal(x["amount"]) for x in b["events"] if not x["future"])
            if paid > 0:
                return round(float(paid / Decimal(str(price)) * 100), 2), True
        except Exception:
            pass
    t = e.get("yld_trailing")
    if not isinstance(t, bool) and isinstance(t, (int, float)) and math.isfinite(t) and t > 0:
        return round(float(t), 2), False
    return None, False


def apply_no_distribution_yield(e, today):
    """只在 D-053 判定本期不分配有效、且殖利率為正時呼叫。改 yld／yld_source／yld_label，清 div_next／est／yield_basis。"""
    rate, from_events = _no_dist_trailing(e, today)
    if rate is not None and rate <= 20:
        e["yld"] = rate
        if not from_events:
            e["yld_verified"] = False             # yld_trailing 用基準價算、未經官方事件核對 → 前端加「~」
        e["yld_source"] = NO_DIST_YLD_SOURCE
        e["yld_label"] = NO_DIST_YLD_LABEL
    else:
        e["yld"] = 0
        e["yld_verified"] = False
        e["yld_source"] = "none"
        e["yld_label"] = None
    e["div_next"] = None
    e["est"] = None
    e.pop("yield_basis", None)
    e.pop("yield_verification", None)          # >20% 年化證明綁的是舊 yld，留著會讓 json_safe 擋下整份 market.json


def calc_yield_with_source(code: str, price: float,
                           div_etfs: dict, div_cal_etfs: dict) -> tuple:
    """
    回傳 (yld_pct, yld_source, yld_label)
    優先順序：TWSE 官方公告 → 歷史平均 → 無資料
    """
    if price <= 0:
        return 0.0, "none", "無配息紀錄"

    info       = div_etfs.get(code, {})
    frequency  = info.get("frequency", "季配")
    if info.get("frequency") not in _official_policy.UNKNOWN and _official_policy.known_policy(code, info) is None:
        frequency = "不明"                   # D-071：失效證據的頻率不參與殖利率推算（與未知政策同處理）
    multiplier = FREQ_MAP.get(frequency, 4)

    if multiplier == 0:
        return 0.0, "none", "無配息紀錄"

    # 優先 1：TWSE 官方公告
    # 官方金額 None／缺鍵＝本次未取得官方金額（例 fetch_dividend_calendar「所有來源查無金額」），不代表官方尚未公告；
    # 也不是 0：不做官方推算，往下走歷史平均／無資料；不拿 manual 預估代替。
    cal = div_cal_etfs.get(code)
    if cal and (cal.get("amount_source") == "TPEx" or 'tpex_evidence' in cal):
        if _official_policy.tpex_calendar_problem(code, cal) is not None:
            cal = None
        elif _official_policy.known_policy(code, info) not in FREQ_MAP:
            return 0.0, "none", "TPEx 金額已公告，配息政策未核實，不年化"
        else:
            ex = datetime.date.fromisoformat(cal["ex_dividend_date"])
            today = tw_now().date()
            if not today - datetime.timedelta(days=365) <= ex <= today:
                cal = None                     # 未來／過舊公告不冒充已發生的配息
    if cal and cal.get("amount") is not None and not _cal_amount_official(cal.get("amount_source")):
        cal = None                             # 參考金額（FinMind／MoneyDJ／人工）不能當官方殖利率依據
    if cal and cal.get("amount") is not None:
        annual = cal["amount"] * multiplier
        yld    = round(annual / price * 100, 2)
        return yld, "official", ("TPEx 官方公告推算（未宣稱已發放）" if cal.get("amount_source") == "TPEx" else "TWSE 官方公告推算")

    # 2026-12-15（PO 核准）移除「優先 2：歷史平均」（avg_dividend_per_share × 頻率）：
    # 該欄位是 dividend_info 的下次除息預估（常為舊值或峰值），不是歷史平均，CLAUDE.md 早已記載不可拿來推殖利率。
    # 實測 9 檔走這條，00892 顯示 ~1.7%、依實際除息事件（yield_basis）為 23.3%。
    # 沒有官方金額時回 none；前端改顯示同檔 yield_basis（實際除息事件）的配息率，沒有就「待確認」。
    return 0.0, "none", "無可靠配息資料"


import re as _re_cal
_OFFICIAL_AMOUNT_RE = _re_cal.compile(r"^(TWSE|TWSE × FinMind 核實|TWSE（FinMind 差異 [0-9]+%）)(（保留前值）)?$")


def _cal_amount_official(src) -> bool:
    """日曆金額是否為官方金額（TWSE bulk／逐檔、TPEx、MOPS 實際配發、R3 官方實際配發公告；其他＝參考金額）。
    TPEx／MOPS／R3 的同事件核對在各自既有流程（tpex_calendar_problem／mops_calendar_problem／calendar_amount_verified）。"""
    return isinstance(src, str) and (_OFFICIAL_AMOUNT_RE.match(src) is not None or src == "TPEx"
                                     or src in _mops_distribution.OFFICIAL_SOURCES
                                     or src == _official_policy.RESULT_CAL_SOURCE)


def official_estimate_for(code, meta, ex_date, market_name):
    """同代號、同除息日、唯一、已核（result_market_view＋result_view_problem 原文重算＋可信身分）的投信預估期別 → 日曆欄位；否則 None。
    同除息日落在 unknown（更正／衝突／對撞）撤銷範圍 → None。"""
    try:
        if not isinstance(meta, dict) or "distribution_result" not in meta or not isinstance(ex_date, str):
            return None
        view = _official_policy.result_market_view(code, meta)
        if view is None or _official_policy.result_view_problem(code, view, market_name) is not None:
            return None
        if any(p["status"] == "unknown" and ex_date in p["revoked_ex_dates"] for p in view["periods"]):
            return None
        hits = [p for p in view["periods"] if p["status"] == "estimate" and p["ex_date"] == ex_date]
        if len(hits) != 1 or any(p["status"] == "actual" and p["ex_date"] == ex_date for p in view["periods"]):
            return None
        p = hits[0]
        f = _official_policy.notice_fields("estimate", p["evidence"]["estimate"]["subject"], p["evidence"]["estimate"]["description"],
                                           view["fund_name"])
        return {"amount": p["amount"],
                "official_estimate": {"valuation_date": p["valuation_date"], "announced_date": p["announced_date"],
                                      "cash_publish_date": f["cash_publish_date"], "source_url": p["source_url"]}}
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def notice_event_for(code, meta, market_name, today):
    """DEC01（CONTRACT_A.md）：bulk（dividend_calendar）沒有該代號任何事件時，同版本 dividend_info 已核公告的
    「唯一一個未來期」投信預估 → (除息日, official_estimate_for 結果)；否則 None。
    規則：除息日取自公告第 6 項（notice_fields 原文重算），≥ 今天；未來 estimate 期別必須恰好 1 個；
    同代號任何 unknown（更正／衝突／撤銷）或同日 actual → None；身分／原文重算交給 result_market_view＋result_view_problem
    （official_estimate_for 內）。不產生金額以外的推算，也不碰 bulk 已有的列。"""
    try:
        if not isinstance(meta, dict) or "distribution_result" not in meta:
            return None
        view = _official_policy.result_market_view(code, meta)
        if view is None or _official_policy.result_view_problem(code, view, market_name) is not None:
            return None
        if any(p["status"] == "unknown" for p in view["periods"]):
            return None                                 # 更正／衝突／撤銷：整檔不建列（不猜哪一期還有效）
        # A R1：未來期可為 estimate 或 actual（同一期 actual 已由 effective_periods 取代 estimate，金額不同也一樣）
        fut = [p for p in view["periods"] if p["status"] in ("estimate", "actual") and p["ex_date"] >= today.isoformat()]
        if len(fut) != 1:
            return None                                 # 多期不明或沒有未來期
        p, ex = fut[0], fut[0]["ex_date"]
        if p["status"] == "actual":
            amt = p["amount"]
            row = {"ex_dividend_date": ex, "amount": amt, "amount_source": _official_policy.RESULT_CAL_SOURCE}
            if isinstance(amt, bool) or not isinstance(amt, (int, float)) or not amt > 0 \
                    or not _official_policy.calendar_amount_verified(code, meta, row):
                return None                             # 同版本已核 actual（同除息日同金額）對不上 → 不建
            return ex, {"amount": amt, "actual": True}
        hit = official_estimate_for(code, meta, ex, market_name)
        return (ex, hit) if hit is not None else None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


# ── 行事曆合併（官方 > 人工核實 > yfinance 估算）────────────────────────────
def build_calendar(div_info_cal: list, div_cal_etfs: dict,
                   manual_etfs: dict, div_info_etfs: dict) -> list:
    """
    優先順序：TWSE 官方公告 > manual_calendar.json（人工核實）> yfinance 估算
    yfinance 估算多一道月份合法性過濾：預測月份不在 dividend_info.json 的 months 清單時剔除。
    """
    today = datetime.date.today()
    result = []
    covered = set()   # 已有正確日期的代號（官方 or 人工）

    # 金額備用：優先 manual > yfinance，官方金額為 0 時使用
    amt_fallback = {item["code"]: item["amt"]
                    for item in div_info_cal if item.get("amt")}
    for code, d in manual_etfs.items():
        if d.get("amount"):
            amt_fallback[code] = d["amount"]

    def _append(code, name, ex_date, amt, source, amount_source=None, extra=None):
        days_left = (ex_date - today).days
        if days_left < 0:
            return
        # amt=None 代表查無（待公告），不使用歷史 fallback
        # amt=0 代表舊格式空值，才走 fallback
        if amt is None:
            pass
        elif not amt:
            amt = amt_fallback.get(code, 0)
        result.append({
            "code":          code,
            "name":          name,
            "iso_date":      ex_date.isoformat(),
            "day":           str(ex_date.day),
            "mon":           f"{ex_date.month}月",
            "amt":           amt,
            "soon":          days_left <= 14,
            "days_until":    days_left,
            "source":        source,
            "amount_source": amount_source or source,
            **(extra or {}),
        })
        covered.add(code)

    # 1. TWSE 官方公告
    for code, d in div_cal_etfs.items():
        if (d.get("amount_source") == "TPEx" or 'tpex_evidence' in d) and _official_policy.tpex_calendar_problem(code, d) is not None:
            continue
        try:
            ex_date = datetime.date.fromisoformat(d["ex_dividend_date"])
        except (ValueError, KeyError):
            continue
        est = ({"amount_state": "estimate", "estimate": d["estimate"]}
               if d.get("amount_state") == "estimate" and d.get("amount") is not None else None)   # 第三方預估：證據原樣傳遞
        if d.get("amount_state") == "official_estimate" and d.get("amount") is not None:
            est = {"amount_state": "official_estimate", "official_estimate": d["official_estimate"]}   # 投信預估：公告來源欄位
        # 第 2 批：發放日一起帶到 market 日曆列（frontend 用既有欄位；沒有就不寫）。
        # 只多一個獨立欄位，不動 amount_state／estimate 的既有契約。
        extra = dict(est or {})
        if isinstance(d.get("pay_date"), str) and d["pay_date"]:
            extra["pay_date"] = d["pay_date"]
        _append(code, d["name"], ex_date, d.get("amount"), "official",
                d.get("amount_source"), extra or None)

    # 2. 人工核實（覆蓋 yfinance，但不蓋掉官方）
    for code, d in manual_etfs.items():
        if code in covered:
            continue
        try:
            ex_date = datetime.date.fromisoformat(d["ex_dividend_date"])
        except (ValueError, KeyError):
            continue
        _append(code, d["name"], ex_date, d["amount"], "manual")

    # 3. yfinance 估算（官方/人工已涵蓋的略過；月份不符的剔除）
    for item in div_info_cal:
        code = item.get("code", "")
        if code in covered:
            continue
        iso = item.get("iso_date", "")
        if not iso:
            continue
        try:
            ex_date = datetime.date.fromisoformat(iso)
        except ValueError:
            continue
        # 月份合法性過濾：dividend_info.json 有設 months 時，月份必須吻合
        known_months = div_info_etfs.get(code, {}).get("months", [])
        if known_months and ex_date.month not in known_months:
            continue
        days_left = (ex_date - today).days
        if days_left < 0:
            continue
        result.append({
            "code":       code,
            "name":       item.get("name", ""),
            "day":        str(ex_date.day),
            "mon":        f"{ex_date.month}月",
            "amt":        item.get("amt", 0),
            "soon":       days_left <= 14,
            "days_until": days_left,
            "source":     "estimate",
        })

    return sorted(result, key=lambda x: x["days_until"])


# ── 工具 ─────────────────────────────────────────────────
def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"[LOAD] {path} 失敗: {e}", file=sys.stderr)
        return None

# ── 監測：_base.json 過期警報（獨立於 fetch.yml，確保 fetch 掛掉時也能通知）──
def check_base_staleness():
    import os
    TG_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    if not BASE.exists():
        return
    age_hours = (time.time() - BASE.stat().st_mtime) / 3600
    if age_hours > 25:
        msg = (f"🚨 _base.json 已 {age_hours:.0f} 小時未更新\n"
               f"fetch.yml 可能持續失敗，ETF 基線資料（均線/RSI/殖利率）已過期\n"
               f"請至 GitHub Actions 確認 Fetch ETF Data 最近執行狀況")
        try:
            data = json.dumps({"chat_id": TG_CHAT_ID, "text": msg}).encode()
            req  = _ur.Request(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                data=data, headers={"Content-Type": "application/json"},
            )
            _ur.urlopen(req, timeout=10)
            print(f"[STALE ALERT] _base.json 已 {age_hours:.0f} 小時未更新，TG 已通知")
        except Exception as e:
            print(f"[STALE ALERT ERROR] {e}", file=sys.stderr)


def _signal_yld(e):
    """自驗 signal 用的殖利率。
    yld 為正 → 原值。yld 被清成 0 且 yld_source=="none"（年化逾 20% 又無官方金額可核）代表「年化值不採用」，
    不是「殖利率 0%」→ 改用同檔 yield_basis.rate（畫面實際顯示的配息率，本輪已重新核驗）；沒有就維持 0。
    2027-01-01：00930 近一年實際 11.1%，被當成 0% 而從 fair 蓋成 dear。訊號公式與門檻不變。"""
    yld = e.get("yld") or 0
    if yld > 0 or e.get("yld_source") != "none":
        return yld
    basis = e.get("yield_basis")
    rate = basis.get("rate") if isinstance(basis, dict) else None
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0:
        return yld
    return rate


# ── 自驗：寫完 market.json 後立刻核對並自動修正 signal ──────────────────
def verify_output(data=None):
    """自驗 signal。data 給了（main 寫檔前）：就地修正、不寫檔，main 只做一次原子寫入；
    data=None（單獨呼叫）：讀 market.json、修正後原子重寫。"""
    import os
    TG_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
    in_memory = data is not None

    if not in_memory:
        if not OUT.exists():
            return
        try:
            data = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            return

    fixed      = []   # 已自動修正，只記 log
    unfixable  = []   # 無法自動修正，需 TG 通知

    for e in data.get("etfs", []):
        code       = e.get("code", "")
        price      = e.get("price", 0)
        stored_sig = e.get("signal", "")

        # 價格為 0 → 無法自動修正，通知
        if price <= 0:
            unfixable.append(f"❌ {code} 價格={price}（異常，請確認資料來源）")
            continue

        # D-044：歷史不足的 ETF 沒有訊號可驗（signal 必須是 null，由 validate_market 把關）
        if e.get("indicator_status") == INSUFFICIENT_HISTORY:
            continue
        # 價格／歷史單位待確認：指標與訊號已如實 null，不重算（重算會把混合單位的假便宜算回來）
        if e.get("price_unit_status") == _price_unit.UNVERIFIED:
            continue

        # signal 不符 → 直接用正確值覆蓋（資料本身足夠重算，不需人工）
        expected = calc_signal(
            price,
            e.get("ma20", 0), e.get("ma60", 0),
            e.get("low52", 0), e.get("high52", 0),
            e.get("ret5d", 0), e.get("vol_ratio", 1),
            e.get("rsi", 50), _signal_yld(e), e.get("name", ""), code,
        )
        if expected != stored_sig:
            e["signal"] = expected
            if e.get("ma60", 0) > 0:
                e["maD"] = round((price - e["ma60"]) / e["ma60"] * 100, 1)
            fixed.append(
                f"{code}({e.get('name','')}) {stored_sig}→{expected} "
                f"(price={price}, ma60={e.get('ma60',0)})"
            )

    # 2026-12-18：有當日成交量卻會被前端 rankVolState 排出排行（使用者看到 ETF 消失）。
    # 資料本身沒壞、無法就地修，屬產出端與前端規則不一致 → 發 TG，不等人發現。
    try:
        hidden = _rank_vis.hidden_with_volume(data)
    except Exception as ex:                        # 監控本身出錯不可擋住行情發布，但要留痕
        hidden = []
        unfixable.append(f"❌ 排行可見性檢查本身失敗：{type(ex).__name__}: {ex}")
    if hidden:
        top = "、".join(f"{h['code']}（{int(h['cur_vol']):,}張）" for h in hidden[:8])
        unfixable.append(f"❌ 成交量排行會漏掉 {len(hidden)} 檔有量 ETF：{top}"
                         f"{' 等' if len(hidden) > 8 else ''}；原因例：{hidden[0]['reason']}")
        print(f"::warning::[RANK-HIDDEN] {len(hidden)} 檔有成交量但前端不給名次：{[h['code'] for h in hidden]}")

    # 有修正 → 重寫 market.json（in-memory 模式由 main 寫）
    if fixed and in_memory:
        print(f"[VERIFY] 自動修正 {len(fixed)} 支 signal：" + "、".join(fixed))
    elif fixed:
        try:
            atomic_write_json(OUT, data, validate=validate_market_policy)
        except Exception as ex:
            print(f"::error::market.json 自驗修正未寫入（原檔保留）：{ex}", file=sys.stderr)
            sys.exit(1)
        print(f"[VERIFY] 自動修正 {len(fixed)} 支 signal：" + "、".join(fixed))
    else:
        print(f"[VERIFY] market.json 自驗通過（{len(data.get('etfs', []))} 支）")

    # 無法自動修正的才發 TG（log 不論有無 TG 設定都印，Actions 上看得到）
    if not unfixable:
        return
    report = "🚨 market.json 有無法自動修正的異常：\n" + "\n".join(unfixable)
    print(f"[VERIFY ERROR]\n{report}", file=sys.stderr)
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    try:
        body = json.dumps({"chat_id": TG_CHAT_ID, "text": report}).encode()
        req  = _ur.Request(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data=body, headers={"Content-Type": "application/json"},
        )
        _ur.urlopen(req, timeout=10)
        print(f"[VERIFY] TG 通知已發（{len(unfixable)} 項無法自動修正）")
    except Exception as ex:
        print(f"[VERIFY TG ERROR] {ex}", file=sys.stderr)


# ── 主流程 ────────────────────────────────────────────────
def main():
    now      = tw_now()
    today    = now.date()
    weekday  = is_weekday(now)
    schedule = fetch_holiday_schedule() if weekday else None
    day_kind = classify_day(today, schedule)
    holiday  = day_kind in ("weekend", "holiday")
    trading  = is_trading_hour(now) and not holiday
    print(f"[DAY] {today} {day_kind}")

    # 每次執行都檢查 _base.json 是否過期
    check_base_staleness()

    # 讀基線
    base = load_json(BASE)
    if base is None:
        print("[ERROR] data/_base.json 不存在，請先執行 fetch_etf.py", file=sys.stderr)
        sys.exit(1)
    # 商品收錄政策（PO 2026-10-10）：K 尾碼與 ETN 一律不收。舊 _base.json（政策前產生）可能還帶著它們，
    # 在這裡先拿掉；稽核清單讀不到 → 結束（fail-closed），不在無法確認時照舊輸出
    # E-1 Phase 2：每一檔還必須有合格 ETF 類型證據（ISIN ETF 區段＋CFI CE…）；未登錄 ETN、CFI 非 ETF、類型未知都不輸出。
    # 證據缺失／舊格式／損壞／過期 → 結束（不輸出 market.json，既有正式資料保留），不改用舊快取或舊 _base.json 放行。
    try:
        import product_policy
        listed = product_policy.listed_codes()
        evidence = product_policy.load_etf_evidence(as_of=tw_now().date(), listed=listed)
        base["etfs"], dropped = product_policy.split_etfs(base.get("etfs", []), listed, evidence)
    except Exception as e:
        print(f"::error::[POLICY] 無法確認商品類型，本次不更新：{type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(1)
    # E-1 Phase 3：只有已核實的不收錄商品（K 尾碼、excluded_products.json）可以拿掉；
    # 其他代號缺證據、證據過期或日期錯亂，一檔都不放行也不默默拿掉 → 整次不更新，正式資料保留
    unverified = [(c, r) for c, r in dropped if r not in ("suffix-K", "excluded-list")]
    if unverified or not base["etfs"]:
        print(f"::error::[POLICY] {len(unverified)} 檔沒有有效的 ETF 類型證據，本次不更新：{unverified[:10]}",
              file=sys.stderr)
        sys.exit(1)
    if dropped:
        print(f"::warning::[POLICY] _base.json 排除 {len(dropped)} 檔（不收錄或無合格 ETF 類型證據）：{dropped}")

    # 讀配息靜態資料
    div_info = load_json(DIV) or {}
    div_etfs = div_info.get("etfs", {})

    # 讀官方公告（若尚未建立則 fallback 空 dict）
    div_cal      = load_json(DIV_CAL) or {}
    div_cal_etfs = div_cal.get("etfs", {})
    div_cal_etfs = {code: row for code, row in div_cal_etfs.items()
                    if not (row.get('amount_source') == 'TPEx' or 'tpex_evidence' in row)
                    or _official_policy.tpex_calendar_problem(code, row) is None}
    # 第 2 批：MOPS 上櫃列自己帶原文證據；證據不自洽（代號／除息日／發放日／金額／參數）→ 本輪不採用該列
    div_cal_etfs = {code: row for code, row in div_cal_etfs.items()
                    if not (row.get('amount_source') in _mops_distribution.OFFICIAL_SOURCES
                            or row.get('amount_source') == _mops_distribution.ESTIMATE_SOURCE
                            or 'mops_evidence' in row)
                    or _mops_distribution.mops_calendar_problem(code, row) is None}
    # R1-F4：本機制寫入的日曆金額（官方實際配發公告）只在有效 actual 同除息日同金額時才信任；否則以金額未知進入殖利率與日曆
    for code, row in list(div_cal_etfs.items()):
        if isinstance(row, dict) and row.get("amount_source") == _official_policy.RESULT_CAL_SOURCE and                 not _official_policy.calendar_amount_verified(code, div_etfs.get(code), row):
            row = {k: v for k, v in row.items() if k != "amount_source"}
            row["amount"] = None
            div_cal_etfs[code] = row
            print(f"[DIST-RESULT] {code} 日曆金額無法對到有效官方實際配發結果，以未知處理")
    # 全池第三方預估（2026-11-30）：每輪 MIS 自己再核一次預估契約與 72 小時期限（writer 一天只跑一次，不能等它）；
    # 壞掉或逾期 → 金額未知（待公告），不顯示、不進任何殖利率；有效預估原樣帶到 market 日曆，標示來源與查核時間。
    _now_est = tw_now()
    for code, row in list(div_cal_etfs.items()):
        if not isinstance(row, dict) or not (row.get("amount_state") == "estimate" or row.get("amount_source") == EST_SOURCE_LABEL
                                             or "estimate" in row):
            continue
        why = None
        try:
            if row.get("amount_state") != "estimate" or row.get("amount_source") != EST_SOURCE_LABEL:
                raise _DataInvalid("預估欄位不一致")
            _check_estimate(f"dividend_calendar.{code}", code, row.get("ex_dividend_date"), row.get("amount"), row.get("estimate"))
            if datetime.datetime.fromisoformat(row["estimate"]["expires_at"]) <= _now_est:
                why = "預估逾 72 小時未再確認"
            elif any(datetime.datetime.fromisoformat(ev["checked_at"]) > _now_est for ev in row["estimate"]["evidence"]):
                why = "預估查核時間晚於現在（未來時間不可信）"   # R1 F2：不能只看 expires_at 未到
        except (_DataInvalid, KeyError, TypeError, ValueError) as e:
            why = f"預估證據無效：{e}"
        if why:
            div_cal_etfs[code] = {k: v for k, v in row.items() if k not in ("amount_source", "amount_period", "amount_state", "estimate")}
            div_cal_etfs[code]["amount"] = None
            print(f"[DIV_CAL] {code} {why} → 金額未知")
    # 日曆同一期（2026-11-30）：參考金額（FinMind／MoneyDJ／人工／未標示）只有 amount_period＝除息日才保留，否則以未知處理；
    # 不必等日曆 writer 更新，已發布的無期別備援金額本輪就不再顯示、也不進殖利率。官方金額（TWSE／TPEx／R3）照原核對。
    for code, row in list(div_cal_etfs.items()):
        if not isinstance(row, dict) or row.get("amount") is None:
            continue
        src = row.get("amount_source")
        if _cal_amount_official(src):
            continue
        if row.get("amount_period") == row.get("ex_dividend_date") and isinstance(src, str) and src:
            continue
        div_cal_etfs[code] = {k: v for k, v in row.items() if k not in ("amount_source", "amount_period")}
        div_cal_etfs[code]["amount"] = None
        print(f"[DIV_CAL] {code} 金額 {row.get('amount')}（{src or '未標示來源'}）沒有同一期證據，以未知處理")
    # 投信預估（2026-11-30，c-official-estimate-implementation/CONTRACT.md）：日曆已有官方除息事件、但沒有官方正額時，
    # 用同版本 dividend_info 已核 distribution_result 的 estimate 期別（同代號、同除息日、可信身分、原文重算）補「投信預估」。
    # 官方正額（TWSE／TPEx／R3 actual）一律優先、不覆蓋；第三方預估／FinMind 等參考金額讓位給官方預估。不產生新事件。
    _names = {e.get("code"): e.get("name") for e in (base or {}).get("etfs", []) if isinstance(e, dict)}
    for code, row in list(div_cal_etfs.items()):
        if not isinstance(row, dict) or (row.get("amount") is not None and _cal_amount_official(row.get("amount_source"))):
            continue
        hit = official_estimate_for(code, div_etfs.get(code), row.get("ex_dividend_date"), _names.get(code))
        if hit is None:
            continue
        keep = {k: v for k, v in row.items() if k not in ("amount", "amount_source", "amount_period", "amount_state", "estimate")}
        keep.update(amount=hit["amount"], amount_source=_official_policy.ESTIMATE_CAL_SOURCE, amount_state="official_estimate",
                    official_estimate=hit["official_estimate"])
        div_cal_etfs[code] = keep
        print(f"[DIV_CAL] {code} {row.get('ex_dividend_date')} 投信預估 {hit['amount']}（TWSE 收益分配公告 {hit['official_estimate']['announced_date']}）")
    # DEC01：bulk 完全沒有該代號事件時，已核公告（唯一未來期投信預估）建立日曆列；金額仍標投信預估、不進官方正額／殖利率。
    # bulk 只要有該代號任何一列（不論日期）就不建、不覆蓋（不同來源相異日期不混期、不自稱更正；見 CONTRACT_A.md）。
    for code in sorted(div_etfs):
        if code in div_cal_etfs or code not in _names:
            continue
        ev = notice_event_for(code, div_etfs.get(code), _names.get(code), datetime.date.today())   # 與 build_calendar 的未來事件篩選同一個「今天」
        if ev is None:
            continue
        ex, hit = ev
        if hit.get("actual"):                           # A R1：實際配發金額公告已核 → 同一事件改用實際金額，不留任何預估欄位
            div_cal_etfs[code] = {"code": code, "name": _names[code], "ex_dividend_date": ex, "amount": hit["amount"],
                                  "amount_source": _official_policy.RESULT_CAL_SOURCE}
            print(f"[DIV_CAL] {code} {ex} 由已核 TWSE 收益分配公告建立事件（bulk 無此代號）：實際配發 {hit['amount']}")
            continue
        div_cal_etfs[code] = {"code": code, "name": _names[code], "ex_dividend_date": ex, "amount": hit["amount"],
                              "amount_source": _official_policy.ESTIMATE_CAL_SOURCE, "amount_state": "official_estimate",
                              "official_estimate": hit["official_estimate"]}
        print(f"[DIV_CAL] {code} {ex} 由已核 TWSE 收益分配公告建立事件（bulk 無此代號）：投信預估 {hit['amount']}")
    if div_cal_etfs:
        print(f"[DIV_CAL] 載入官方公告 {len(div_cal_etfs)} 支")

    # 讀人工核實日期
    manual_cal  = load_json(MANUAL_CAL) or {}
    manual_etfs = manual_cal.get("etfs", {})
    if manual_etfs:
        print(f"[MANUAL_CAL] 載入人工核實 {len(manual_etfs)} 支")

    # 合併行事曆：官方 > 人工核實 > yfinance 估算
    calendar = build_calendar(
        div_info.get("calendar", []), div_cal_etfs,
        manual_etfs, div_etfs,
    )

    base_etfs = {e["code"]: e for e in base.get("etfs", [])}

    # ── 情況 a) 盤中：抓 MIS ──
    mis_data   = {}
    mis_market = None
    mis_ok     = False

    if trading:
        codes      = [e["code"] for e in base.get("etfs", [])]
        otc_codes  = {e["code"] for e in base.get("etfs", []) if e.get("otc")}
        ymd        = today.strftime("%Y%m%d")
        mis_data   = fetch_mis_etfs(codes, otc_codes, today=ymd)
        mis_market = fetch_mis_market(today=ymd)
        mis_ok     = len(mis_data) > 0
        print(f"[MIS] 抓到 {len(mis_data)} 支即時資料，大盤={'OK' if mis_market else 'FAIL'}")

    # ── 逐檔資料來源契約（quote_src／quote_date／close_status）──
    # 優先序：① 今天的逐檔官方收盤（上市 TWSE MI_INDEX、上櫃 TPEx，fetch_etf 已驗證報表日期）
    #         ①' 今天官方確認無成交：價格沿用參考價（標明其日期／來源），成交量＝官方 0
    #         ② 本次 MIS 當日報價  ③ 上一份 market.json 較新的有效資料  ④ _base.json
    # 新舊比較只用逐檔日期：official_close.date／price_date（yfinance 最後一筆）／上一份的 quote_date，
    # 不用全市場 twse_price_check_date，也不用 updated（檔案產生時間）。
    # 選用官方證據時（任何日期）價格、漲跌、成交股數、日期一併取用，量比／熱度依同一成交量重算。
    # close_status：traded＝今天官方有成交收盤價；no_trade＝今天官方確認無成交；None＝無資料／驗證失敗／未確認
    OFFICIAL_SRCS = ("TWSE_MI_INDEX", "TPEX_OTC")
    today_iso = today.isoformat()
    prev      = load_json(OUT) if OUT.exists() else None
    prev_map  = {e["code"]: e for e in (prev or {}).get("etfs", [])}

    def _fin(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

    def _official(b):
        """逐檔官方證據（fetch_etf 已驗證報表日期與數值）；這裡再檢查一次型別與數值，格式不符回 None。
        traded：price 有限且 > 0、vol_shares 為非負整數或缺值、change_pt／prev_close 有限或缺值；
        no_trade：price 缺值且 vol_shares＝0。其他（含 NaN／Infinity、負數或小數股數）一律不當證據。"""
        off = b.get("official_close")
        if not isinstance(off, dict) or not off.get("date") or off.get("src") not in OFFICIAL_SRCS:
            return None
        vs = off.get("vol_shares")
        vs_ok = vs is None or (isinstance(vs, int) and not isinstance(vs, bool) and vs >= 0)
        status = off.get("status")
        if status == "traded" and _fin(off.get("price")) and off["price"] > 0 and vs_ok:
            out = dict(off)
            if not (_fin(out.get("change_pt")) and _fin(out.get("prev_close")) and out["prev_close"] > 0):
                out["change_pt"], out["prev_close"] = None, None
            return out
        if status == "no_trade" and off.get("price") is None and vs == 0 and not isinstance(vs, bool):
            return dict(off)
        return None

    def _base_evidence(b, off):
        """基線這一檔可用價格的 (有效日期, 來源)：有成交的官方證據 → 官方；否則 yfinance 日期；都沒有 → 不明。"""
        if off and off["status"] == "traded":
            return off["date"], off["src"]
        if b.get("price_date"):
            return b["price_date"], "yfinance"
        return None, None

    def _prev_src(p):
        if not p:
            return None
        if p.get("quote_src"):
            return p["quote_src"]
        return "MIS" if p.get("mis_time") else None          # 舊版檔：有 mis_time 才是 MIS 價格

    def _keep_prev(p, b_qd, b_src):
        """上一份資料是否比基線新。舊版檔沒有 quote_date：基線日期也不明時才沿用（不從 updated 推）。
        同一天：官方證據優先；都不是官方時沿用上一份 MIS（基線盤後快照可能是盤中價）。"""
        src = _prev_src(p)
        if src != "MIS" and src not in OFFICIAL_SRCS:
            return False
        qd = p.get("quote_date")
        if not qd:
            return not b_qd
        if not b_qd or qd > b_qd:
            return True
        if qd < b_qd:
            return False
        return src in OFFICIAL_SRCS or b_src not in OFFICIAL_SRCS

    def _vol_heat(e, b, vol_lots, chg_pct):
        """量比、熱度：與 MIS 路徑同一套公式（vol_lots 單位「張」）。"""
        if e.get("indicator_status") == INSUFFICIENT_HISTORY:
            e["vol_ratio"], e["heat"] = None, None     # D-044：沒有平均量就沒有量比／熱度，不用 1.0 冒充
            return
        avg = e.get("avg_vol", 0)
        vr  = round(vol_lots * 1000 / avg, 2) if avg > 0 else 1.0
        e["vol_ratio"] = vr
        e["heat"] = round(min(vr * 20, 40) + min(abs(chg_pct or 0) * 10, 30) + (b.get("score_cont", 0) or 0), 2)

    def _apply_official(e, b, off):
        """官方有成交證據：價格、漲跌、成交量、日期同一來源；無可信前收盤 → 漲跌缺值；無成交量 → 量相關欄位缺值。"""
        e["price"] = off["price"]
        if off.get("change_pt") is not None and (off.get("prev_close") or 0) > 0:
            e["change_pt"]  = off["change_pt"]
            e["change_pct"] = round(off["change_pt"] / off["prev_close"] * 100, 2)
        else:
            e.pop("change_pt", None); e.pop("change_pct", None)
        if off.get("vol_shares") is not None:
            e["cur_vol"] = round(off["vol_shares"] / 1000, 1)          # 股 → 張
            _vol_heat(e, b, e["cur_vol"], e.get("change_pct"))
        else:
            for k in ("cur_vol", "vol_ratio", "heat"):
                e.pop(k, None)
        e.pop("mis_time", None)
        e["quote_date"], e["quote_src"] = off["date"], off["src"]

    def _reference(e, b, off):
        """沒有當日官方／MIS 時的參考價：上一份較新的有效資料，或基線（官方證據或 yfinance）。"""
        b_qd, b_src = _base_evidence(b, off)
        p = prev_map.get(e["code"])
        if _keep_prev(p, b_qd, b_src):
            # ③ 沿用上一份較新的有效資料（cur_vol 已是「張」）
            for k in ("price", "change_pt", "change_pct", "cur_vol", "vol_ratio", "heat"):
                if k in p:
                    e[k] = p[k]
                else:
                    e.pop(k, None)
            # 00662 已核拆分（price_unit.EVENTS）轉換輪：上一份是「單位待確認」時期寫的，量比／熱度是當時強制的 null，
            # 基線已恢復正常 → 用上一份的實際成交量（張）配新基線重算衍生量值；實際量不可信 → 量相關欄位缺值（未知），
            # 不補 0／1、不沿用 null 進訊號計算。其他代號與一般沿用路徑不變。
            if (_price_unit.event_active(e["code"], today_iso) and p.get("price_unit_status") == _price_unit.UNVERIFIED
                    and b.get("price_unit_status") != _price_unit.UNVERIFIED):
                cv = e.get("cur_vol")
                if _fin(cv) and cv >= 0:
                    _vol_heat(e, b, cv, e.get("change_pct") if _fin(e.get("change_pct")) else 0)
                    print(f"[UNIT] {e['code']}：單位已恢復，沿用上一份實際量 {cv} 張、以新基線重算量比 {e.get('vol_ratio')}")
                else:
                    for k in ("cur_vol", "vol_ratio", "heat"):
                        e.pop(k, None)
                    print(f"[UNIT] {e['code']}：單位已恢復，但上一份成交量不可信 → 量相關欄位缺值")
            if p.get("mis_time"):
                e["mis_time"] = p["mis_time"]
            else:
                e.pop("mis_time", None)
            e["quote_date"], e["quote_src"] = p.get("quote_date"), _prev_src(p)
        elif b_src in OFFICIAL_SRCS:
            _apply_official(e, b, off)                               # ④ 基線的官方證據（較早日期）
        else:
            # ④ 基線 yfinance：cur_vol 是「股」換成「張」，不換算會以 1000 倍虛胖霸佔成交量排行（2026-09-05）。
            cv = e.get("cur_vol") or 0
            if cv > 0:
                e["cur_vol"] = round(cv / 1000, 1)
            e.pop("mis_time", None)
            # 漲跌只用同一序列的前一筆（公式同 MIS）；沒有就缺值
            e.pop("change_pt", None); e.pop("change_pct", None)
            if b_src == "yfinance" and (b.get("price_prev") or 0) > 0 and (e.get("price") or 0) > 0:
                pv = b["price_prev"]
                e["change_pt"]  = round(e["price"] - pv, 2)
                e["change_pct"] = round((e["price"] - pv) / pv * 100, 2)
            e["quote_date"], e["quote_src"] = b_qd, b_src

    def _prev_confirmed_today(p, e):
        """本輪抓不到今天的官方收盤，但上一份 market.json 已確認過「今天有成交」、且 _reference 沿用的正是那一筆
        → 確認狀態一起沿用，不因重跑時來源逾時就退回未確認（2026-12-31 15:49：櫃買逾時，21 檔上櫃 212/212 → 191/212）。
        只認同一天、同來源、同價格的 traded；no_trade 列的 quote_date 是參考價日期，無法證明是哪天的確認，不沿用。"""
        return bool(p and p.get("close_status") == "traded" and p.get("close_confirmed") is True
                    and p.get("quote_src") in OFFICIAL_SRCS and p.get("quote_date") == today_iso
                    and _fin(p.get("price")) and p["price"] > 0
                    and all(e.get(k) == p.get(k) for k in ("price", "quote_date", "quote_src")))

    # ── 合併 ETF ──
    # 先決定最終價格與來源，再算所有依賴價格的衍生欄位
    # （signal、maD、新上市 ret1y、Plan C 殖利率），避免價格與衍生欄位來自不同來源
    etfs_out = []
    for code, b in base_etfs.items():
        e = dict(b)
        e.pop("official_close", None)
        e.pop("price_date", None)
        e.pop("hist_date", None)
        e.pop("price_prev", None)
        off = _official(b)
        off_today = off if off and off["date"] == today_iso else None
        e["close_status"] = None

        if off_today and off_today["status"] == "traded":
            _apply_official(e, b, off_today)                        # ① 今天官方有成交收盤
            e["close_status"] = "traded"
        elif off_today:
            # ①' 今天官方確認無成交：不編造今日成交價；價格是參考價（quote_date／quote_src 標明出處），
            # 今日漲跌不存在，成交量為官方 0 股
            _reference(e, b, None)
            e.pop("change_pt", None); e.pop("change_pct", None)
            # 參考價沿用上一份 MIS 整筆時，保留它原本的成交時間（quote_date／quote_src／mis_time 同一筆）；
            # 只剩日期的 MIS 列無法與已發布的同日 MIS 排序，會讓 Guard 擋下整批（2026-11-23 009806）。
            # 其他參考來源（官方／yfinance）本來就沒有 mis_time。
            if e.get("quote_src") != "MIS":
                e.pop("mis_time", None)
            e["cur_vol"] = 0.0
            _vol_heat(e, b, 0.0, 0)
            e["close_status"] = "no_trade"
        elif mis_ok and code in mis_data:
            # ② 本次 MIS 當日報價
            m = mis_data[code]
            e["price"]      = m["price"]
            e["change_pt"]  = m["change_pt"]
            e["change_pct"] = m["change_pct"]
            e["cur_vol"]    = m["vol"]
            e["mis_time"]   = m["mis_time"]
            e["quote_date"], e["quote_src"] = today_iso, "MIS"
            if m["vol"] is None:
                # 成交量未知（開盤前／未取得）：量相關欄位缺值，同官方無成交量的處理，不用 0 或平均量代替
                for k in ("cur_vol", "vol_ratio", "heat"):
                    e.pop(k, None)
            else:
                # MIS v 單位是「張」，yfinance avg_vol 單位是「股」，1張=1000股
                _vol_heat(e, b, m["vol"], m.get("change_pct", 0))
        else:
            _reference(e, b, off)
            if _prev_confirmed_today(prev_map.get(code), e):
                e["close_status"] = "traded"
        e["close_confirmed"] = e["close_status"] is not None

        # D-044: unknown volume must not delete required explicit-null indicators.
        # All quote paths (MIS, official close, previous quote) share this contract.
        if e.get("indicator_status") == INSUFFICIENT_HISTORY:
            e["vol_ratio"], e["heat"] = None, None

        # 疊上配息靜態資料
        d = div_etfs.get(code, {})
        if d:
            if d.get("frequency") not in _official_policy.UNKNOWN and _official_policy.known_policy(code, d) is None:
                e["div_frequency"] = "不明"          # D-068／D-071：附了證據（frequency_evidence／policy_source）卻無效 → 不採用，不帶回 _base 舊值
            else:
                e["div_frequency"] = d.get("frequency", e.get("div_freq", "不明"))
            e["div_months"]        = d.get("months", [])
            e["div_avg_per_share"] = d.get("avg_dividend_per_share")
            e["div_category"]      = d.get("category", "")
            e["div_todo"]          = d.get("_todo", True)
            e.pop("div_freq", None)
        else:
            # 不在 dividend_info.json，沿用 _base.json 的 div_freq
            if "div_freq" in e:
                e["div_frequency"] = e.pop("div_freq")

        # 官方公告金額/日期 → 覆蓋 yfinance 的 est 和 days
        if code in div_cal_etfs:
            official = div_cal_etfs[code]
            if (official.get("amount") or 0) > 0 and official.get("amount_state") not in ("estimate", "official_estimate"):
                e["est"] = official["amount"]
            try:
                ex_date = datetime.date.fromisoformat(official["ex_dividend_date"])
                days_left = (ex_date - today).days
                if 0 <= days_left <= 730:
                    e["days"] = days_left
            except (ValueError, KeyError):
                pass

        # 重算訊號（不靠 NAV，與 fetch_etf.py 同一套邏輯）
        _ma60 = e.get("ma60") or 0
        _price = e.get("price") or 0
        _insufficient = e.get("indicator_status") == INSUFFICIENT_HISTORY
        # 00662（2026-11-17）：最終價格與基線歷史單位不一致（基線已標待確認，或已核官方事件代號的現價對基線 60MA／價格差 ≥1.8 倍）
        _unit_bad = not _insufficient and _price_unit.market_problem(e, b, today_iso)
        if _unit_bad:
            print(f"[UNIT] {code}：價格與歷史單位不一致（現價 {_price}、基線 60MA {b.get('ma60')}、基線價 {b.get('price')}）→ 指標／訊號待確認")
        # D-044：歷史不足 → 不判便宜／合理／偏貴，maD／報酬維持 null（不拿面額或少量資料推）
        e["signal"] = None if (_insufficient or _unit_bad) else calc_signal(
            _price,
            e.get("ma20",      0),
            _ma60,
            e.get("low52",     0),
            e.get("high52",    0),
            e.get("ret5d",     0),
            e.get("vol_ratio", 1),
            e.get("rsi",      50),
            e.get("yld",       0),
            e.get("name",     ""),
            e.get("code",     ""),
        )
        # maD 依最終價格重算（原本只在缺欄位時補寫，MIS 價格下會留著基線價格算的值）
        if _ma60 > 0 and not _insufficient and not _unit_bad:
            e["maD"] = round((_price - _ma60) / _ma60 * 100, 1)
        e.pop("premium", None)   # 移除 NAV 相關欄位

        # 新上市 ETF：用最終價格和 NT$10 面額重算 ret1y，確保與顯示價格一致
        if e.get("new_listing") and e.get("code") in RET1Y_UNKNOWN_BASE:
            e["ret1y"] = None        # 基準未核實：價格換成官方／MIS 價後也不回填 10 元報酬
        elif e.get("new_listing") and "ret1y" in b and b["ret1y"] is None:
            e["ret1y"] = None        # DEC01 R1：基線已明確判定未知（官方短歷史等）→ 保留 null，不以面額 10 回填
        elif e.get("new_listing") and _price > 0 and not _insufficient:
            e["ret1y"] = round((_price - 10.0) / 10.0 * 100, 1)
        if _unit_bad:
            _price_unit.apply_market(e)
        # 已核官方事件的停牌期間（0053 1拆8：12-02～12-07）：標記給前端，成交量排行不因它整榜標「暫」
        _halt = _price_unit.halt_on(code, today_iso)
        if _halt:
            e["trading_halt"] = _halt
        else:
            e.pop("trading_halt", None)

        # 殖利率：_base.json 有合理值（fetch_etf.py 用 TWSE 多筆平均算的）→ 直接沿用
        # 不靠 mis_fetcher 的 "單筆×頻率" 反算，那樣對變動配息 ETF 會嚴重失真
        base_yld = b.get("yld") or 0
        verified_high = base_yld > 20 and yield_verification_problem(b, base_price=True) is None
        if 0 < base_yld <= 20 or verified_high:
            # dividend_info.json 的 _todo:False 代表已人工核實，升格為 verified
            div_confirmed = not div_etfs.get(code, {}).get("_todo", True)
            is_verified   = b.get("yld_verified", False) or div_confirmed
            e["yld"]          = base_yld
            e["yld_verified"] = is_verified
            e["yld_source"]   = "verified" if is_verified else "base"
            e["yld_label"]    = ("雙源核對（FinMind × TWSE ETFortune）"
                                 if b.get("yld_verified") else
                                 "dividend_info 人工核實" if div_confirmed else
                                 "fetch_etf 計算")
            if verified_high:
                proof = b["yield_verification"]
                e["yld_label"] = f"TWSE 官方金額年化推算（{len(proof['payments'])}筆，查證 {proof['query_date']}）"
        else:
            # Fallback：_base.json 沒有 yld 才用 Plan C（官方公告 → 歷史平均）
            yld, yld_src, yld_lbl = calc_yield_with_source(
                code, e.get("price", 0), div_etfs, div_cal_etfs
            )
            if 0 < yld <= 20:
                e["yld"] = yld
            elif yld > 20:
                yld_src = "error"
                yld_lbl = "資料異常（殖利率>20%）"
            else:
                # 2026-12-15（PO 核准）：沒有可靠來源（原本會走 div_avg_per_share 推算）。e 是 dict(b)，
                # 不清掉會留著 _base 未查證的 yld（例 00892 28.81）→ 清成 0，前端改用 yield_basis 或顯示「待確認」。
                # （>20 的 error 列維持原行為，屬 PO 12-08 年化公式的既有範圍，不在本次修改內。）
                e["yld"] = 0
            e["yld_verified"] = False
            e["yld_source"]   = yld_src
            e["yld_label"]    = yld_lbl

        # D-053：官方確認「本期不分配」的可選證據欄位（給排行／個股頁顯示「本期無」）。
        # 只在 D-052 判定有效（來源／日期／有效期／後續配息）且沒有正殖利率時附上；不改任何數值欄位。
        # 判定失敗或資料壞掉 → 不附欄位（前端回「待確認」），不中止產出。
        e.pop("distribution_status", None)
        try:
            _dcal = div_cal_etfs.get(code)
            if isinstance(_dcal, dict) and _dcal.get("amount_state") in ("estimate", "official_estimate"):
                _dcal = dict(_dcal, amount=None)        # 預估不是「已有實際配息」，不能拿來讓既有不分配紀錄失效
            _dn, _ = no_distribution_note(code, div_etfs.get(code), _dcal, today, _paid_events(e, today))
        except Exception as _ex:
            _dn = None
            print(f"[DIST] {code} 本期不分配判定失敗，不附狀態：{type(_ex).__name__}")
        try:                                   # R1-F4：同評價日官方配息結果與舊「本期不分配」對撞 → 兩者都不採用
            if _dn and _official_policy.legacy_status_contradicted(code, div_etfs.get(code)):
                _dn = None
                print(f"[DIST-RESULT] {code} 本期不分配與官方配息結果對撞，不附狀態")
        except Exception as _ex:
            _dn = None
        if _dn and (e.get("yld") or 0) > 0:
            apply_no_distribution_yield(e, today)
            print(f"[DIST] {code} 官方本期不分配：殖利率改近一年實際 {e['yld']}%，不顯示推估下次配息")
        if _dn and (not ((e.get("yld") or 0) > 0) or e.get("yld_source") == NO_DIST_YLD_SOURCE):
            _st = div_etfs[code]["distribution_status"]
            e["distribution_status"] = {
                "status":         _st["status"],
                "valuation_date": _st["valuation_date"],
                "announced_date": _st["announced_date"],
                "valid_until":    _st["valid_until"],
                "source_name":    _st["source"]["name"],
                "source_url":     _st["source"]["url"],
            }

        # 官方配息結果綁定評價期：不信任 dividend_info 任意欄位，重新跑完整契約核驗後只搬精簡欄位；失敗不附、不中止。
        e.pop("distribution_result", None)
        try:
            _meta = div_etfs.get(code) or {}
            _view = _official_policy.result_market_view(code, _meta) if "distribution_result" in _meta else None
            if _view is not None and _official_policy.result_view_problem(code, _view, e.get("name")) is None:
                e["distribution_result"] = _view
        except Exception as _ex:
            print(f"[DIST-RESULT] {code} 配息結果核驗失敗，不附欄位：{type(_ex).__name__}")

        _refresh_yield_basis(e, today)   # 同一分子配本輪最新價格；不查來源
        etfs_out.append(e)

    # ── 大盤（獨立判斷：個股有當日報價不代表大盤也是）──
    if mis_ok and mis_market:
        market_out = dict(base.get("market", {}))
        market_out.pop("index_close", None)
        market_out.pop("quote_src", None)
        market_out.update(mis_market)
        market_out.update(quote_date=today.isoformat(), is_live=True, close_confirmed=False)
    else:
        bm = base.get("market") or {}
        pm = (prev or {}).get("market") or {}
        if confirmed_market_close(bm) and (not pm.get("quote_date") or bm["quote_date"] >= pm["quote_date"]):
            market_out = dict(bm)
            market_out.pop("mis_time", None)
        elif _keep_prev(pm, None, None):
            market_out = dict(pm)
            market_out["quote_date"] = pm.get("quote_date")
        else:
            market_out = dict(base.get("market", {}))
            market_out.pop("mis_time", None)
            market_out["quote_date"] = None
        market_out["is_live"] = False
    market_out["close_confirmed"] = confirmed_market_close(market_out)

    # ── 狀態 ──
    # holiday：已確認休市（週末或官方休市表）
    # closed ：ETF 池每一檔都有今天的官方收盤狀態（有成交 traded 或官方確認無成交 no_trade）；缺一檔就不是
    # live   ：盤中（09:00～13:30）且本次取得當日 MIS 報價
    # stale  ：其他（開盤前、開盤初期、盤中 MIS 失敗、只有部分 ETF 確認收盤、行情日期不明）
    #          部分確認時以 close_confirmed {etfs, total} 揭露數量，不把整頁當成已收盤
    def _stamp(x):
        if not x.get("quote_date"):
            return None
        return x["quote_date"] + (" " + x["mis_time"] if x.get("mis_time") else "")
    stamps     = [st for st in (_stamp(e) for e in etfs_out) if st]
    quote_time = max(stamps) if stamps else None          # 最新有效行情時間（顯示用）
    # 分母＝本次正式 ETF 池全部（_base.json 的 ETF），不因缺價縮小
    n_traded  = sum(1 for e in etfs_out if e["close_status"] == "traded")
    n_notrade = sum(1 for e in etfs_out if e["close_status"] == "no_trade")
    confirmed = n_traded + n_notrade
    if holiday:
        state = "holiday"
    elif etfs_out and confirmed == len(etfs_out):
        state = "closed"
    elif mis_ok and now.hour * 60 + now.minute < 810:
        state = "live"
    else:
        state = "stale"
    is_closed = state != "live"

    # updated＝實際產生檔案的時間，不是 main() 開頭的 now：MIS 抓取常跨 1～3 分鐘，
    # 逐檔 mis_time 會晚於開頭時間，前端 rankVolState 要求 mis_time ≤ updated，
    # 否則該檔被當成「成交量未確認」排出排行（2026-12-18 09:20 版 00406A／0050 等 33 檔消失）。
    gen_now = tw_now()
    output = {
        "updated":           gen_now.strftime("%Y-%m-%d %H:%M"),   # 檔案產生時間
        "quote_date":        quote_time[:10] if quote_time else None,   # 有效行情日期（不明＝None）
        "quote_time":        quote_time,                       # 有效行情時間 "YYYY-MM-DD[ HH:MM]"
        "market_state":      state,
        # 逐檔官方收盤確認數：etfs＝traded＋no_trade，total＝ETF 池全部
        "close_confirmed":   {"etfs": confirmed, "traded": n_traded, "no_trade": n_notrade, "total": len(etfs_out)},
        "is_closed":         is_closed,
        "is_holiday":        holiday,
        "last_trading_time": "13:30" if state == "closed" else None,
        "market":            market_out,
        "etfs":              etfs_out,
        "calendar":          calendar,
        "twse_price_check_date": base.get("twse_price_check_date"),
    }

    try:                                 # 標語只是點綴：任何錯誤都不影響行情發布
        us = _us_market.fetch(now, day_kind, (prev or {}).get("us_market"))
    except Exception as ex:
        us = None
        print(f"[US] 略過：{type(ex).__name__}: {ex}")
    if us:
        output["us_market"] = us

    # 休市日內容不會變：只差 updated 就不重寫，免得每 10 分鐘推一個重複 commit
    # （第一次執行仍會寫入，把先前誤標的盤中狀態改正）
    # 寫檔前先自驗（就地修正 signal）：整個 main 只有這一次原子寫入，沒有「寫完又重寫」的中間狀態
    verify_output(output)

    def _body(d):
        return {k: v for k, v in d.items() if k != "updated"}
    if holiday and prev and _body(prev) == _body(output):
        print("[OK] 休市日資料未變，market.json 不重寫")
        return

    OUT.parent.mkdir(parents=True, exist_ok=True)
    # 先驗證、嚴格序列化，再原子替換；任何一步失敗原檔不變、exit 1（wrapper／Actions 不會發布）
    try:
        atomic_write_json(OUT, output, validate=validate_market_policy)   # 含商品收錄政策
    except Exception as ex:
        print(f"::error::market.json 未更新（驗證或寫入失敗，原檔保留）：{ex}", file=sys.stderr)
        sys.exit(1)

    status = {"live": "盤中 MIS", "closed": "收盤", "holiday": "休市", "stale": "資料未確認"}[state]
    print(f"[OK] data/market.json 完成（{status}，ETF {len(etfs_out)} 支）")


if __name__ == "__main__":
    main()
