"""scripts/json_safe.py
資料檔的安全寫入與資料契約驗證（fetch_etf.py、mis_fetcher.py、daily_check.py、validate_data.py、
publish_gate.py 共用）。

寫入（atomic_write_json）：先驗證 → 完整嚴格序列化（不允許 NaN／Infinity）→ 寫同目錄暫存檔、
flush、fsync → os.replace。保證範圍是「單一檔案」：任一步失敗都丟例外、清掉暫存檔，該檔位元組不變
（不會先清空或截斷）。多個檔案之間沒有交易一致性，由呼叫端與 publish_gate.py 處理。

契約（validate_*）：必要欄位缺值或型別不符就 DataInvalid；可選欄位可以缺省或 null，
但存在且非 null 時必須符合型別（數值須有限）。不把錯誤字串轉成數值、不把未知值補 0。
"""
import datetime, json, math, os, re, tempfile
from decimal import Decimal
from pathlib import Path


class DataInvalid(ValueError):
    """資料不符合契約。"""


def strict_dumps(obj):
    """標準 JSON（allow_nan=False）：遇到 NaN／Infinity 直接 ValueError。"""
    return json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)


def strict_loads(text):
    """解析 JSON；出現 NaN／Infinity／-Infinity 這類非標準常數就 DataInvalid。"""
    def _reject(c):
        raise DataInvalid(f"非標準 JSON 數值 {c}")
    return json.loads(text, parse_constant=_reject)


def load_strict(path):
    with open(path, encoding="utf-8") as f:
        return strict_loads(f.read())


def atomic_write_json(path, obj, validate=None):
    """驗證 → 序列化 → 暫存檔 → 原子替換。失敗時該檔不變、暫存檔清除，例外往上丟。"""
    path = Path(path)
    if validate:
        validate(obj)
    text = strict_dumps(obj)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    f = None
    try:
        f = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
    except BaseException:
        os.close(fd)                     # fdopen 失敗：描述符還沒交給檔案物件，自己關
        _unlink(tmp)
        raise
    try:
        with f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, str(path))
    except BaseException:
        _unlink(tmp)
        raise


def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass


# ── 型別小工具 ───────────────────────────────────────────
_DATE_RE  = re.compile(r"\d{4}-\d{2}-\d{2}")
_HM_RE    = re.compile(r"\d{2}:\d{2}")
_STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}( \d{2}:\d{2})?")


def _fin(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _is_date(s):
    if not isinstance(s, str) or not _DATE_RE.fullmatch(s):
        return False
    try:
        import datetime
        datetime.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _req_num(where, d, k, min_=None):
    v = d.get(k) if isinstance(d, dict) else None
    if not _fin(v) or (min_ is not None and v < min_):
        raise DataInvalid(f"{where} 必要欄位 {k} 無效：{v!r}")


def _opt_num(where, d, k, min_=None):
    v = d.get(k)
    if v is None:
        return
    if not _fin(v) or (min_ is not None and v < min_):
        raise DataInvalid(f"{where} 欄位 {k} 無效：{v!r}")


def _opt_str(where, d, k, pattern=None, choices=None, date=False):
    v = d.get(k)
    if v is None:
        return
    ok = isinstance(v, str) and (pattern is None or pattern.fullmatch(v)) and \
        (choices is None or v in choices) and (not date or _is_date(v))
    if not ok:
        raise DataInvalid(f"{where} 欄位 {k} 無效：{v!r}")


def _opt_bool(where, d, k):
    v = d.get(k)
    if v is not None and not isinstance(v, bool):
        raise DataInvalid(f"{where} 欄位 {k} 不是布林：{v!r}")


def _opt_num_list(where, d, k):
    v = d.get(k)
    if v is None:
        return
    if not isinstance(v, list) or not all(x is None or _fin(x) for x in v):
        raise DataInvalid(f"{where} 欄位 {k} 無效：{v!r}")


def nullify_nonfinite(etfs, keys=("ret1y", "ret_months")):
    """產生階段用：既有語意允許 null 的非關鍵欄位，NaN／Infinity → None，list 逐項處理。不補 0。"""
    for e in etfs:
        for k in keys:
            v = e.get(k)
            if isinstance(v, list):
                e[k] = [x if not isinstance(x, float) or math.isfinite(x) else None for x in v]
            elif isinstance(v, float) and not math.isfinite(v):
                e[k] = None


# ── ETF 欄位契約（前端 js/*.js 與 mis_fetcher 會直接拿來算術或 toFixed 的欄位）──
# 可選數值：缺省或 null 可（前端以 == null／|| 0 處理），存在就必須有限
_ETF_NUM_OPT = ("change_pt", "change_pct", "cur_vol", "vol_ratio", "heat", "ret1y", "ret5d", "ret1m",
                "yld", "ma60", "ma20", "maD", "low52", "high52", "est", "days", "aum", "avg_vol", "rsi",
                "score_cont", "div_avg_per_share", "price_prev")
_ETF_BOOL_OPT = ("curated", "otc", "new_listing", "yld_verified", "yld_pending", "close_confirmed")
_QUOTE_SRCS   = ("MIS", "TWSE_MI_INDEX", "TPEX_OTC", "yfinance")
_OFFICIAL_SRCS = ("TWSE_MI_INDEX", "TPEX_OTC")


# ── 殖利率排行比較資料（yield_basis，可選；存在就須完全自洽，分子與比率都重算核對）──
YIELD_SOURCE_TWSE, YIELD_SOURCE_TPEX = "TWSE ETFortune", "TPEx ETF InfoHub"
_YIELD_METHODS = ("trailing_12m", "annualized_estimate")
_YIELD_KEYS = {"method", "as_of", "window_start", "listing_date", "source_sha256", "frequency", "periods_per_year", "annual_cash", "events", "price", "rate"}
_YIELD_EVENT_KEYS = {"ex_date", "pay_date", "amount", "source", "source_name", "future"}
_YIELD_PER_YEAR = {"月配": 12, "雙月配": 6, "季配": 4, "半年配": 2, "年配": 1}
_DEC_TEXT_RE = re.compile(r"\d+(?:\.\d+)?")


def _yield_dec(code, v):
    if not isinstance(v, str) or not _DEC_TEXT_RE.fullmatch(v) or Decimal(v) <= 0:
        raise DataInvalid(f"{code} yield_basis 金額無效：{v!r}")
    return Decimal(v)


def yield_window_start(as_of):
    """近12月窗口起日（含）：as_of 的前一年隔天。2/29 退到 2/28。"""
    try:
        prior = as_of.replace(year=as_of.year - 1)
    except ValueError:
        prior = as_of.replace(year=as_of.year - 1, day=28)
    return prior + datetime.timedelta(days=1)


def yield_is_new(listing_date, as_of):
    """以上市日判定：上市滿一年前都是新上市（估算），不看歷史長短推得的 new_listing。"""
    return listing_date >= yield_window_start(as_of)


def check_yield_basis(code, b, price):
    bad = lambda why: DataInvalid(f"{code} yield_basis {why}")
    if not isinstance(b, dict) or set(b) - {"unit_changes"} != _YIELD_KEYS:
        raise bad("欄位不符")
    if b["method"] not in _YIELD_METHODS:
        raise bad(f"方法無效：{b['method']!r}")
    if not _is_date(b["as_of"]) or not _is_date(b["listing_date"]):
        raise bad("日期無效")
    as_of, listing = datetime.date.fromisoformat(b["as_of"]), datetime.date.fromisoformat(b["listing_date"])
    if b["as_of"] > datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat():
        raise bad(f"資料日在未來：{b['as_of']}")
    if b["window_start"] != yield_window_start(as_of).isoformat():
        raise bad(f"窗口不是一年：{b['window_start']!r}／{b['as_of']}")
    if listing > as_of or (b["method"] == "annualized_estimate") is not yield_is_new(listing, as_of):
        raise bad(f"方法與上市日不符：{b['method']}／{b['listing_date']}")
    if not isinstance(b["source_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", b["source_sha256"]):
        raise bad("來源原文 hash 無效")
    if not _fin(price) or price <= 0 or not _fin(b["price"]) or b["price"] != price:
        raise bad(f"價格與該檔不符：{b['price']!r}／{price!r}")
    per = b["periods_per_year"]
    if b["frequency"] is None:
        if per is not None:
            raise bad("頻率與次數不符")
    elif isinstance(b["frequency"], bool) or not isinstance(b["frequency"], str) \
            or isinstance(per, bool) or _YIELD_PER_YEAR.get(b["frequency"]) != per:
        raise bad("頻率與次數不符")
    changes = b.get("unit_changes", [])
    if "unit_changes" in b and (not isinstance(changes, list) or not changes or not all(
            isinstance(c, dict) and set(c) == {"date", "ratio", "source"} and _is_date(c["date"])
            and isinstance(c["source"], str) and c["source"] for c in changes)):
        raise bad("單位變更紀錄無效")
    ev = b["events"]
    if not isinstance(ev, list) or not ev:
        raise bad("沒有配息事件")
    latest = (as_of + datetime.timedelta(days=366)).isoformat()
    dates, total = [], Decimal(0)
    for x in ev:
        if not isinstance(x, dict) or not _YIELD_EVENT_KEYS <= set(x) or not set(x) <= _YIELD_EVENT_KEYS | {"raw_amount"}:
            raise bad("事件欄位不符")
        if not _is_date(x["ex_date"]) or not _is_date(x["pay_date"]) or x["pay_date"] < x["ex_date"]:
            raise bad("事件日期無效")
        if x["ex_date"] < b["window_start"] or x["ex_date"] > latest or x["future"] is not (x["ex_date"] > b["as_of"]):
            raise bad("事件超出窗口或未來標記不符")
        if x["source"] not in (YIELD_SOURCE_TWSE, YIELD_SOURCE_TPEX) or not isinstance(x["source_name"], str):
            raise bad("事件來源無效")
        amount = _yield_dec(code, x["amount"])
        total += amount
        ratio = Decimal(1)
        for c in changes:
            if x["ex_date"] < c["date"]:
                ratio *= _yield_dec(code, c["ratio"])
        if "raw_amount" in x:
            if ratio == 1 or abs(_yield_dec(code, x["raw_amount"]) / ratio - amount) > Decimal("1e-12"):
                raise bad("換算金額與原公告不符")
        elif ratio != 1:
            raise bad("單位變更前的事件沒有保留原公告金額")
        dates.append(x["ex_date"])
    if dates != sorted(set(dates)):
        raise bad("事件日期重複或未排序")
    if b["method"] == "trailing_12m":
        expected = total
        if any(x["future"] for x in ev):
            raise bad("近12月不得含未來事件")
    else:
        if not per or len(ev) > per:
            raise bad("年化估算期數無效")
        expected = total / len(ev) * per
    annual = _yield_dec(code, b["annual_cash"])
    if abs(annual - expected) > Decimal("1e-12"):
        raise bad(f"分子與事件不符：{annual}／{expected}")
    if not _fin(b["rate"]) or b["rate"] <= 0 or abs(b["rate"] - float(annual / Decimal(str(price)) * 100)) > 1e-9:
        raise bad(f"比率與分子價格不符：{b['rate']!r}")


def yield_verification_problem(row, *, base_price=False):
    """Optional legacy high-yield proof. It preserves the existing average-times-frequency formula."""
    p = row.get("yield_verification")
    if p is None:
        return "missing proof"
    try:
        keys = {"format", "code", "source", "url", "sha256", "checked_at", "query_date",
                "baseline_price", "frequency", "method", "payments", "annual_cash", "rate"}
        if not isinstance(p, dict) or set(p) != keys:
            return "proof fields"
        if p["format"] != "twse-legacy-yield-v1" or p["source"] != "TWSE" or p["code"] != row.get("code"):
            return "proof identity"
        if not isinstance(p["code"], str) or not re.fullmatch(r"[0-9]{4,6}[A-Z]?", p["code"]):
            return "code"
        if not isinstance(p["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", p["sha256"]):
            return "hash"
        if not _is_date(p["query_date"]):
            return "query date"
        query = datetime.date.fromisoformat(p["query_date"])
        checked = datetime.datetime.fromisoformat(p["checked_at"])
        if checked.utcoffset() is None or checked > datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5):
            return "checked time"
        if abs((checked.date() - query).days) > 1:
            return "query time"
        start = (query - datetime.timedelta(days=730)).strftime("%Y%m%d")
        expected = "https://www.twse.com.tw/rwd/zh/ETFortune/dividendList?stkNo=" + p["code"] + "&startDate=" + start
        if p["url"] != expected:
            return "source URL"
        for key in ("baseline_price", "annual_cash", "rate"):
            if not _fin(p[key]) or p[key] <= 0:
                return key
        if p["rate"] <= 20 or row.get("yld_verified") is not True or row.get("yld") != p["rate"]:
            return "yield binding"
        if row.get("div_freq", row.get("div_frequency")) != p["frequency"]:
            return "frequency binding"
        if base_price and row.get("price") != p["baseline_price"]:
            return "baseline price"
        payments = p["payments"]
        if not isinstance(payments, list) or not 1 <= len(payments) <= 60:
            return "payments"
        dates, cash = [], []
        for item in payments:
            if not isinstance(item, dict) or set(item) != {"date", "amount"} or not _is_date(item["date"]) or not _fin(item["amount"]) or item["amount"] <= 0:
                return "payment"
            d = datetime.date.fromisoformat(item["date"])
            if not query - datetime.timedelta(days=730) <= d <= query:
                return "payment period"
            dates.append(item["date"])
            cash.append(item["amount"])
        if dates != sorted(set(dates), reverse=True):
            return "payment order"
        n = {"月配": 12, "雙月配": 6, "季配": 4, "半年配": 2, "年配": 1}.get(p["frequency"], 0)
        if n:
            if p["method"] != "frequency_average" or len(cash) > n:
                return "method"
            annual = sum(cash) / len(cash) * n
        else:
            if p["method"] != "trailing_sum" or any(datetime.date.fromisoformat(d) < query - datetime.timedelta(days=365) for d in dates):
                return "trailing period"
            annual = sum(cash)
        if not math.isclose(annual, p["annual_cash"], rel_tol=0, abs_tol=1e-9) or round(annual / p["baseline_price"] * 100, 1) != p["rate"]:
            return "calculation"
    except (ValueError, TypeError, KeyError, OverflowError):
        return "malformed proof"
    return None


def _check_etf_common(e):
    code = e.get("code") if isinstance(e, dict) else None
    if not isinstance(code, str) or not code:
        raise DataInvalid(f"ETF 代號無效：{code!r}")
    if not isinstance(e.get("name"), str):
        raise DataInvalid(f"{code} name 無效")
    _req_num(code, e, "price", 0)
    for k in _ETF_NUM_OPT:
        _opt_num(code, e, k)
    for k in _ETF_BOOL_OPT:
        _opt_bool(code, e, k)
    _opt_num_list(code, e, "ret_months")
    _opt_str(code, e, "signal")
    _opt_str(code, e, "div_next", date=True)
    if e.get("yield_basis") is not None:
        check_yield_basis(code, e["yield_basis"], e.get("price"))
    if "yield_verification" in e:
        problem = yield_verification_problem(e)
        if problem:
            raise DataInvalid(f"{code} yield_verification: {problem}")
    return code


def _check_official(code, off):
    if off is None:
        return
    if not isinstance(off, dict) or off.get("src") not in _OFFICIAL_SRCS or not _is_date(off.get("date")):
        raise DataInvalid(f"{code} official_close 格式不符（src／date）：{off!r}")
    st, vs = off.get("status"), off.get("vol_shares")
    vs_ok = vs is None or (isinstance(vs, int) and not isinstance(vs, bool) and vs >= 0)
    if st == "traded":
        if not (_fin(off.get("price")) and off["price"] > 0) or not vs_ok:
            raise DataInvalid(f"{code} official_close traded 價格／股數無效")
        _opt_num(code + ".official_close", off, "change_pt")
        _opt_num(code + ".official_close", off, "prev_close", 0)
    elif st == "no_trade":
        if off.get("price") is not None or vs != 0 or isinstance(vs, bool):
            raise DataInvalid(f"{code} official_close no_trade 與價格／股數矛盾")
    else:
        raise DataInvalid(f"{code} official_close.status 無效")


def _check_index_close(where, m):
    """大盤官方收盤證據只認同一列、同一日期與官方漲跌，不能掛在MIS或舊價上。"""
    from decimal import Decimal, ROUND_HALF_UP
    import datetime
    c = m.get("index_close")
    keys = {"source", "date", "price", "prev_close", "change_pt", "change_pct"}
    if not isinstance(c, dict) or set(c) != keys or c.get("source") != "TWSE_MI_INDEX":
        raise DataInvalid(f"{where} 大盤收盤來源／欄位無效")
    if not _is_date(c.get("date")) or c["date"] > datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat():
        raise DataInvalid(f"{where} 大盤收盤日期無效")
    for key in ("price", "prev_close", "change_pt", "change_pct"):
        _req_num(where + ".index_close", c, key)
    if c["price"] <= 0 or c["prev_close"] <= 0:
        raise DataInvalid(f"{where} 大盤收盤／昨收必須正值")
    q = Decimal("0.01")
    price, prev, change, pct = (Decimal(str(c[k])) for k in ("price", "prev_close", "change_pt", "change_pct"))
    try:
        coherent = price - prev == change and (change / prev * 100).quantize(q, rounding=ROUND_HALF_UP) == pct
    except ArithmeticError:
        coherent = False
    if not coherent:
        raise DataInvalid(f"{where} 大盤官方數值關係不一致")
    if m.get("quote_date") != c["date"] or m.get("quote_src") != c["source"] or m.get("is_live") is not False or m.get("close_confirmed") is not True:
        raise DataInvalid(f"{where} 大盤收盤證據與行情狀態不一致")
    if any(not _fin(m.get(k)) or m[k] != c[k] for k in ("price", "change_pt", "change_pct")):
        raise DataInvalid(f"{where} 大盤收盤證據與顯示數值不同")


def confirmed_market_close(m):
    if not isinstance(m, dict) or m.get("index_close") is None:
        return False
    try:
        _check_index_close("market", m)
        return True
    except (DataInvalid, ArithmeticError, TypeError, ValueError):
        return False


def _check_market_block(where, m):
    if not isinstance(m, dict):
        raise DataInvalid(f"{where} market 不是物件")
    for k in ("price", "change_pt", "change_pct"):       # render.js renderMood 直接 toFixed
        _req_num(where + ".market", m, k)
    if m.get("index_close") is not None:
        _check_index_close(where + ".market", m)
    elif m.get("close_confirmed") is True:
        raise DataInvalid(f"{where} 大盤缺官方收盤證據卻標為已確認")


# ── 全池第三方預估契約（2026-11-30）──
# 可選欄位；沒有新欄位的舊資料照舊通過。新欄位一旦出現就逐層嚴格驗，壞了由原 Gate 拒用。
# 信任邊界：這裡只能驗「writer 宣稱的來源紀錄」內部一致（代號、除息日、金額、時序、URL、用語、hash 格式），
# 不能驗原件真偽（原件不進 repo）；所以預估永遠只是預估，不得升格官方。
EST_SOURCE_LABEL = "第三方預估"
_EST_TERMS = {"Yahoo股市": "現金股利", "MoneyDJ": "配息總額"}
_EST_TTL = datetime.timedelta(hours=72)
_EST_AMT_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_EST_RESULTS = ("found", "absent", "fail", "conflict")
_EST_ROUND_MAX = datetime.timedelta(minutes=15)
# R1 F2 時序（只用同一份快照裡的欄位，歷史 commit 可重放，不看本機今天）：
#   每筆證據 checked_at ≤ estimate_check.last_success ≤ last_attempt ≤ _meta.estimate_round.finished_at
#   estimate_round.at ≤ finished_at ≤ at＋15 分；at 的台北日期＝_meta.last_updated；expires_at（＝最早 checked_at＋72h）> finished_at
#   market：證據 checked_at ≤ market.updated（分鐘）＋60 秒、expires_at > market.updated（MIS 只保留當下未逾期、未來時間的會被拒）


def _aware(where, s):
    try:
        t = datetime.datetime.fromisoformat(s) if isinstance(s, str) else None
    except ValueError:
        t = None
    if t is None or t.tzinfo is None:
        raise DataInvalid(f"{where} 不是有時區的 ISO 時間：{s!r}")
    return t


def _est_amt(where, txt, value):
    if not (isinstance(txt, str) and _EST_AMT_RE.match(txt.strip()) and float(txt) == value):
        raise DataInvalid(f"{where} 來源原文金額 {txt!r} 與預估值 {value!r} 不符")


def check_estimate(where, code, ex, amount, est):
    """estimate 物件：{code, ex_dividend_date, value, expires_at, evidence: [{source, url, source_term, value, checked_at, sha256, record}]}"""
    if not isinstance(est, dict) or set(est) != {"code", "ex_dividend_date", "value", "expires_at", "evidence"}:
        raise DataInvalid(f"{where} estimate 欄位不符：{sorted(est) if isinstance(est, dict) else est!r}")
    v = est["value"]
    if not (_fin(v) and v > 0) or isinstance(v, bool):
        raise DataInvalid(f"{where} estimate.value 必須是有限正數：{v!r}")
    if est["code"] != code or est["ex_dividend_date"] != ex or not _is_date(ex):
        raise DataInvalid(f"{where} estimate 代號／除息日與本筆不同：{est['code']!r} {est['ex_dividend_date']!r} vs {code!r} {ex!r}")
    if amount != v:
        raise DataInvalid(f"{where} 金額 {amount!r} 與 estimate.value {v!r} 不一致")
    evs = est["evidence"]
    if not isinstance(evs, list) or not evs:
        raise DataInvalid(f"{where} estimate.evidence 必須是非空陣列")
    seen, times = set(), []
    for i, ev in enumerate(evs):
        w = f"{where}.estimate.evidence[{i}]"
        if not isinstance(ev, dict) or set(ev) != {"source", "url", "source_term", "value", "checked_at", "sha256", "record"}:
            raise DataInvalid(f"{w} 欄位不符")
        src = ev["source"]
        if src not in _EST_TERMS or src in seen:
            raise DataInvalid(f"{w} 來源未知或重複：{src!r}")
        seen.add(src)
        if ev["source_term"] != _EST_TERMS[src]:
            raise DataInvalid(f"{w} 來源用語不是頁面原文 {_EST_TERMS[src]!r}：{ev['source_term']!r}")
        if ev["value"] != v:
            raise DataInvalid(f"{w} 金額 {ev['value']!r} 與預估值 {v!r} 不同（矛盾不得寫成預估）")
        if not (isinstance(ev["sha256"], str) and _SHA_RE.match(ev["sha256"])):
            raise DataInvalid(f"{w} sha256 格式不符")
        times.append(_aware(w + ".checked_at", ev["checked_at"]))
        rec = ev["record"]
        if not isinstance(rec, dict):
            raise DataInvalid(f"{w} record 不是物件")
        if src == "Yahoo股市":
            if ev["url"] not in (f"https://tw.stock.yahoo.com/quote/{code}.TW/dividend", f"https://tw.stock.yahoo.com/quote/{code}.TWO/dividend"):
                raise DataInvalid(f"{w} URL 不是本檔 Yahoo 股利頁：{ev['url']!r}")
            if set(rec) != {"symbol", "recordType", "exDate", "period", "cash"} or rec["symbol"] != code or rec["recordType"] != "SUB" \
                    or rec["exDate"] != ex + "T00:00:00+08:00" or not isinstance(rec["period"], str):
                raise DataInvalid(f"{w} Yahoo 紀錄身分不是 {code} {ex} SUB：{rec!r}")
            _est_amt(w, rec["cash"], v)
        else:
            if ev["url"] != f"https://www.moneydj.com/etf/x/basic/basic0005.xdjhtm?etfid={code}.tw":
                raise DataInvalid(f"{w} URL 不是本檔 MoneyDJ 配息記錄頁：{ev['url']!r}")
            if set(rec) != {"code", "base_date", "ex_date", "currency", "amount"} or rec["code"] != code or rec["ex_date"] != ex \
                    or rec["currency"] != "台幣" or not isinstance(rec["base_date"], str):
                raise DataInvalid(f"{w} MoneyDJ 紀錄身分不是 {code} 除息日 {ex}（col02）：{rec!r}")
            _est_amt(w, rec["amount"], v)
    if _aware(where + ".estimate.expires_at", est["expires_at"]) != min(times) + _EST_TTL:
        raise DataInvalid(f"{where} estimate.expires_at 必須＝最早 checked_at＋72 小時")


def _est_times(est):
    return [datetime.datetime.fromisoformat(ev["checked_at"]) for ev in est["evidence"]], datetime.datetime.fromisoformat(est["expires_at"])


def _check_estimate_time_cal(w, d, rnd):
    """dividend_calendar 列：預估證據與本快照的查核紀錄、本輪完成時間綁定。"""
    ck = d.get("estimate_check")
    if not isinstance(ck, dict) or "last_success" not in ck:
        raise DataInvalid(f"{w} 預估缺 estimate_check.last_success（查核時間無從核對）")
    if not isinstance(rnd, dict):
        raise DataInvalid(f"{w} 有預估但 _meta.estimate_round 缺（查核時間無從核對）")
    ls, fin = _aware(w + ".last_success", ck["last_success"]), _aware("estimate_round.finished_at", rnd.get("finished_at"))
    times, exp = _est_times(d["estimate"])
    if max(times) > ls:
        raise DataInvalid(f"{w} 預估 checked_at {max(times).isoformat()} 晚於本快照查核紀錄 last_success {ck['last_success']}")
    if exp <= fin:
        raise DataInvalid(f"{w} 預估在本輪完成時已逾 72 小時（expires_at {d['estimate']['expires_at']} ≤ {rnd.get('finished_at')}）")


def check_estimate_time_market(w, est, updated):
    """market.calendar 列：預估證據不得晚於 market 產生時間、在該時間不得已逾期。"""
    try:
        up = datetime.datetime.strptime(updated, "%Y-%m-%d %H:%M").replace(tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
    except (TypeError, ValueError):
        raise DataInvalid(f"{w} 有預估但 market.updated 無法判讀：{updated!r}")
    times, exp = _est_times(est)
    if max(times) > up + datetime.timedelta(seconds=60):
        raise DataInvalid(f"{w} 預估 checked_at {max(times).isoformat()} 晚於 market 產生時間 {updated}")
    if exp <= up:
        raise DataInvalid(f"{w} 預估在 market 產生時已逾 72 小時")


def _check_estimate_fields(w, code, ex, d, amount_key):
    """dividend_calendar 列（amount）與 market.calendar 列（amt）共用：amount_state／estimate／amount_source 一致性。"""
    state, est, src = d.get("amount_state"), d.get("estimate"), d.get("amount_source")
    if state == "official_estimate" and est is None:
        return                                   # 投信預估另由 _check_official_estimate_rows 對照同份 market 的 distribution_result
    if state is None and est is None and src != EST_SOURCE_LABEL:
        return
    if state != "estimate" or est is None or src != EST_SOURCE_LABEL:
        raise DataInvalid(f"{w} 預估欄位不一致（amount_state={state!r}、estimate {'有' if est is not None else '無'}、amount_source={src!r}）")
    check_estimate(w, code, ex, d.get(amount_key), est)


def _check_official_estimate_rows(obj, etfs):
    """market.calendar 的投信預估列（amount_state=official_estimate，2026-11-30）：
    必須對到同一份 market 該代號 distribution_result 的 estimate 期別（該 view 已由 result_view_problem 原文重算、
    並由 R2-B2 綁同版本 dividend_info）：同除息日、同金額、同公告網址／公告日／評價日，現金收益公布日＝原文重算值。"""
    import official_frequency
    rows = {e.get("code"): e for e in etfs if isinstance(e, dict)}
    for c in obj.get("calendar") or []:
        if not isinstance(c, dict):
            continue
        state, src = c.get("amount_state"), c.get("amount_source")
        is_oe = state == "official_estimate" or src == official_frequency.ESTIMATE_CAL_SOURCE or "official_estimate" in c
        if not is_oe:
            continue
        w = "market.json.calendar.%s" % c.get("code")
        oe, amt = c.get("official_estimate"), c.get("amt")
        if state != "official_estimate" or src != official_frequency.ESTIMATE_CAL_SOURCE or not isinstance(oe, dict) or \
                set(oe) != {"valuation_date", "announced_date", "cash_publish_date", "source_url"} or "estimate" in c:
            raise DataInvalid(f"{w} 投信預估欄位不一致")
        if isinstance(amt, bool) or not _fin(amt) or not amt > 0:
            raise DataInvalid(f"{w} 投信預估金額不是有限正數")
        v = (rows.get(c.get("code")) or {}).get("distribution_result") or {}
        hits = [p for p in v.get("periods") or [] if isinstance(p, dict) and p.get("status") == "estimate" and p.get("ex_date") == c.get("iso_date")]
        if len(hits) != 1:
            raise DataInvalid(f"{w} 投信預估沒有同份 market 已核的同除息日預估公告支撐")
        p = hits[0]
        if p.get("amount") != amt or p.get("source_url") != oe["source_url"] or p.get("announced_date") != oe["announced_date"] \
                or p.get("valuation_date") != oe["valuation_date"]:
            raise DataInvalid(f"{w} 投信預估與已核公告不同（金額／網址／公告日／評價日）")
        try:
            f = official_frequency.notice_fields("estimate", p["evidence"]["estimate"]["subject"], p["evidence"]["estimate"]["description"],
                                                 v["fund_name"])
        except (ValueError, TypeError, KeyError) as ex:
            raise DataInvalid(f"{w} 投信預估原文無法重算：{ex}")
        if f["cash_publish_date"] != oe["cash_publish_date"] or f["ex_date"] != c.get("iso_date"):
            raise DataInvalid(f"{w} 投信預估的現金收益公布日／除息日與原文不同")


def _check_estimate_check(w, ck):
    if not isinstance(ck, dict) or not set(ck) <= {"last_attempt", "attempts", "last_result", "last_success"} or "last_attempt" not in ck:
        raise DataInvalid(f"{w} estimate_check 欄位不符：{ck!r}")
    la = _aware(w + ".estimate_check.last_attempt", ck["last_attempt"])
    if not (isinstance(ck.get("attempts"), int) and not isinstance(ck["attempts"], bool) and ck["attempts"] >= 1):
        raise DataInvalid(f"{w} estimate_check.attempts 必須是正整數")
    if ck.get("last_result") not in _EST_RESULTS:
        raise DataInvalid(f"{w} estimate_check.last_result 未知：{ck.get('last_result')!r}")
    if ck.get("last_result") == "found" and "last_success" not in ck:
        raise DataInvalid(f"{w} estimate_check 最近一次 found 卻沒有 last_success")
    if "last_success" in ck and _aware(w + ".estimate_check.last_success", ck["last_success"]) > la:
        raise DataInvalid(f"{w} estimate_check.last_success 晚於 last_attempt")


def _check_estimate_round(r, last_updated=None):
    w = "dividend_calendar._meta.estimate_round"
    if not isinstance(r, dict):
        raise DataInvalid(f"{w} 不是物件")
    at, fin = _aware(w + ".at", r.get("at")), _aware(w + ".finished_at", r.get("finished_at"))
    if not (at <= fin <= at + _EST_ROUND_MAX):
        raise DataInvalid(f"{w} 完成時間須在開始後 15 分內：{r.get('at')} → {r.get('finished_at')}")
    if last_updated is not None and at.astimezone(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat() != last_updated:
        raise DataInvalid(f"{w}.at 的台北日期與 _meta.last_updated {last_updated!r} 不同")
    b, n = r.get("budget"), r.get("requests")
    if not (isinstance(b, int) and isinstance(n, int) and not isinstance(b, bool) and not isinstance(n, bool) and 0 <= n <= b <= 20):
        raise DataInvalid(f"{w} 請求數 {n!r} 超過上限 {b!r}（每次 writer 呼叫至多 20）")
    if not (isinstance(r.get("sources_enabled"), list) and set(r["sources_enabled"]) <= set(_EST_TERMS)):
        raise DataInvalid(f"{w}.sources_enabled 不合法")
    for k in ("deferred", "official", "no_official_event"):
        if not (isinstance(r.get(k), list) and all(isinstance(x, str) for x in r[k])):
            raise DataInvalid(f"{w}.{k} 不是代號陣列")
    if not isinstance(r.get("attempted"), list):
        raise DataInvalid(f"{w}.attempted 不是陣列")


def _check_calendar(where, cal):
    if cal is None:
        return
    if not isinstance(cal, list):
        raise DataInvalid(f"{where} calendar 不是陣列")
    for c in cal:
        # 配息日曆列（render.js 配息日曆直接顯示 code、name）：code／name 必要；
        # iso_date 舊資料有缺省（只有 mon／day），存在就須是合法日期
        if not isinstance(c, dict):
            raise DataInvalid(f"{where} calendar 項目不是物件")
        w = where + ".calendar"
        if not (isinstance(c.get("code"), str) and c["code"] and isinstance(c.get("name"), str)):
            raise DataInvalid(f"{w} 缺 code／name：{c!r}")
        _opt_str(w, c, "iso_date", date=True)
        _opt_num(w, c, "amt")
        _opt_str(w, c, "pay_date", date=True)     # 第 2 批：發放日（由 dividend_calendar 帶入）
        _check_estimate_fields(w + "." + c["code"], c["code"], c.get("iso_date"), c, "amt")
        _opt_num(w, c, "days_until")
        _opt_bool(w, c, "soon")
        for k in ("mon", "day", "source"):
            _opt_str(w, c, k)


_BASE_NUM_REQUIRED = ("ma60", "ma20", "low52", "high52", "avg_vol", "cur_vol")


def _check_no_excluded(where, obj, ctx=None):
    """商品收錄政策（PO 2026-10-10）：核心池不得含 K 尾碼或稽核清單（excluded_products.json）商品。
    清單讀不到／格式錯 → PolicyError（fail-closed：無法確認就不讓資料通過）。
    只用在「這次要寫出／發布的新資料」（*_policy 版、publish_gate、market_guard／bootstrap 的本機候選）；
    validate_base／validate_market 本身仍接受政策前的歷史版本（PG-5 不誤拒舊資料），讀遠端舊檔也不受影響。
    E-1 Phase 2：另外要求每一檔都有合格 ETF 類型證據（ISIN ETF 區段＋CFI CE…，見 product_policy.load_etf_evidence）；
    證據缺失／舊格式／損壞／日期晚於本份資料 → DataInvalid（不發布、既有正式資料保留）。
    ctx（D-014）：{"evidence": 證據文字, "excluded": 排除清單文字}——Publish Gate 傳入與被驗資料「同一版本」的內容
    （工作目錄／index／每個 outgoing commit／tip 各自的 blob），不讀工作目錄檔；版本中缺檔 → 無法確認 → DataInvalid。
    ctx 為 None：讀工作目錄檔（寫出端 fetch_etf／mis_fetcher 的既有行為）。"""
    import datetime
    import product_policy
    try:
        as_of = datetime.date.fromisoformat(str(obj.get("updated") or "")[:10])
    except ValueError:
        raise DataInvalid(f"{where} updated 無效，無法核對 ETF 類型證據日期：{obj.get('updated')!r}")
    try:
        if ctx is None:
            listed = product_policy.listed_codes()
            evidence = product_policy.load_etf_evidence(as_of=as_of, listed=listed)
        else:
            if ctx.get("excluded") is None or ctx.get("evidence") is None:
                raise product_policy.PolicyError("同一版本缺 excluded_products.json 或 etf_pool_cache.json")
            listed = product_policy.listed_codes(text=ctx["excluded"])
            evidence = product_policy.load_etf_evidence(as_of=as_of, listed=listed, text=ctx["evidence"])
    except product_policy.PolicyError as e:
        raise DataInvalid(f"{where} 無法確認商品類型：{e}")
    bad = [(e.get("code"), r) for e in obj["etfs"] for r in [product_policy.type_reason(e.get("code"), listed, evidence)] if r]
    if bad:
        raise DataInvalid(f"{where} 含不收錄或無合格 ETF 類型證據的商品：{bad[:6]}")


# D-044：已上市但歷史不足的 ETF（fetch_etf.history_fallback）。只有這個明確狀態、且官方收盤證據完整時，
# 歷史指標才允許是 null——而且必須是 null（不可填 0 或部分歷史冒完整期間）；其他 ETF 照舊要求有限數值。
INSUFFICIENT_HISTORY = "insufficient_history"
_INSUFFICIENT_NULL = ("ma60", "ma20", "low52", "high52", "avg_vol", "rsi", "maD", "vol_ratio", "heat",
                      "ret5d", "ret1m", "ret1y", "score_cont", "signal")


def _check_insufficient_nulls(code, e):
    """R1：每個已定不足欄位都必須「存在且為 null」（缺鍵不算 null）；ret_months 必須恰好是 6 個 null 的 list。"""
    missing = [k for k in _INSUFFICIENT_NULL if k not in e]
    bad = [k for k in _INSUFFICIENT_NULL if k in e and e[k] is not None]
    rm = e.get("ret_months", "<缺>")
    if missing or bad or not (isinstance(rm, list) and len(rm) == 6 and all(x is None for x in rm)):
        raise DataInvalid(f"{code} 歷史不足但指標／訊號不是如實 null：缺鍵 {missing}、非 null {bad}、ret_months {rm!r}")


def _check_insufficient_history(code, e):
    if e.get("indicator_status") != INSUFFICIENT_HISTORY:
        raise DataInvalid(f"{code} indicator_status 無效：{e.get('indicator_status')!r}")
    if not _is_date(e.get("listing_date")):
        raise DataInvalid(f"{code} 歷史不足但 listing_date 無效：{e.get('listing_date')!r}")
    off = e.get("official_close")
    if not isinstance(off, dict) or off.get("status") != "traded":
        raise DataInvalid(f"{code} 歷史不足但沒有有成交的官方收盤證據")
    if e.get("price_date") != off.get("date") or e.get("price") != off.get("price"):
        raise DataInvalid(f"{code} 歷史不足：price／price_date 必須等於官方收盤證據")
    if e["listing_date"] > off["date"]:
        raise DataInvalid(f"{code} 上市日 {e['listing_date']} 晚於官方收盤日 {off['date']}")
    _req_num(code, e, "cur_vol", 0)
    _check_insufficient_nulls(code, e)


# 00662 R1（2026-11-17 1拆5 incident）：價格／歷史單位待確認。只有一個合法狀態值；該狀態下依混合單位歷史算出的
# 指標／訊號必須「存在且為 null」。_base 的必要數值（_BASE_NUM_REQUIRED）仍須是有限數值（契約不放寬，前端不讀 _base），
# market（前端唯一讀的檔）所有歷史指標全部 null。不借用 insufficient_history，兩狀態不可並存。
# 移除標記＝恢復：無 price_unit_status 時不得殘留 price_unit_break，其餘照一般 ETF 規則驗。
PRICE_UNIT_UNVERIFIED = "unverified"
PRICE_UNIT_BASE_NULL = ("signal", "maD", "rsi", "ret5d", "ret1m", "ret1y", "vol_ratio", "heat", "score_cont")
PRICE_UNIT_MARKET_NULL = ("ma60", "ma20", "low52", "high52", "rsi", "maD", "signal", "ret5d", "ret1m", "ret1y",
                          "avg_vol", "vol_ratio", "heat", "score_cont")


def _check_price_unit(code, e, market):
    has_status, has_break = "price_unit_status" in e, "price_unit_break" in e
    if not has_status:
        if has_break:
            raise DataInvalid(f"{code} 沒有 price_unit_status 卻殘留 price_unit_break")
        return
    if e["price_unit_status"] != PRICE_UNIT_UNVERIFIED:
        raise DataInvalid(f"{code} price_unit_status 無效：{e['price_unit_status']!r}")
    if e.get("indicator_status") is not None:
        raise DataInvalid(f"{code} price_unit_status 不可與 indicator_status 並存")
    if not market and not has_break:
        raise DataInvalid(f"{code} 單位待確認但缺 price_unit_break 鍵（無斷點須明寫 null）")
    brk = e.get("price_unit_break")
    if brk is not None:
        if not _is_date(brk):
            raise DataInvalid(f"{code} price_unit_break 日期無效：{brk!r}")
        pd_ = e.get("price_date") if _is_date(e.get("price_date")) else e.get("quote_date")
        if _is_date(pd_) and brk > pd_:
            raise DataInvalid(f"{code} price_unit_break {brk} 晚於價格日 {pd_}")
    keys = PRICE_UNIT_MARKET_NULL if market else PRICE_UNIT_BASE_NULL
    missing = [k for k in keys if k not in e]
    bad = [k for k in keys if k in e and e[k] is not None]
    rm = e.get("ret_months", "<缺>")
    if missing or bad or not (isinstance(rm, list) and len(rm) == 6 and all(x is None for x in rm)):
        raise DataInvalid(f"{code} 單位待確認但指標／訊號不是如實 null：缺鍵 {missing}、非 null {bad}、ret_months {rm!r}")


def validate_base(obj):
    """_base.json：etfs 非空；每檔必要數值有限；新欄位（price_date／hist_date／price_prev／official_close）可缺省，
    存在就須合法；market 三個數值有限。"""
    if not isinstance(obj, dict):
        raise DataInvalid("_base.json 不是物件")
    etfs = obj.get("etfs")
    if not isinstance(etfs, list) or not etfs:
        raise DataInvalid("_base.json etfs 為空")
    for e in etfs:
        code = _check_etf_common(e)
        if "yield_verification" in e:
            problem = yield_verification_problem(e, base_price=True)
            if problem:
                raise DataInvalid(f"{code} yield_verification: {problem}")
        if e.get("indicator_status") is None:
            for k in _BASE_NUM_REQUIRED:
                _req_num(code, e, k, 0)
        _opt_str(code, e, "price_date", date=True)
        _opt_str(code, e, "hist_date", date=True)
        _check_official(code, e.get("official_close"))
        if e.get("indicator_status") is not None:
            _check_insufficient_history(code, e)
        _check_price_unit(code, e, market=False)
    _check_market_block("_base.json", obj.get("market"))
    _check_calendar("_base.json", obj.get("calendar"))
    v = obj.get("twse_price_check_date")
    if v is not None and not (isinstance(v, str) and re.fullmatch(r"\d{8}", v)):
        raise DataInvalid(f"twse_price_check_date 無效：{v!r}")


def validate_base_policy(obj, ctx=None):
    """寫出／發布用：validate_base＋商品收錄政策。"""
    validate_base(obj)
    _check_no_excluded("_base.json", obj, ctx)


_STATES = ("live", "closed", "stale", "holiday")


# R2-B2：market 的 distribution_result 必須逐欄等於「同版本 dividend_info」該代號已核紀錄（含 policy_source 身分）推出的 view。
# 身分三者（code／full／short）的關聯來自 dividend_info 的 policy_source（SITCA 同一列），不再由 view 自稱。
# Publish Gate 的 ctx 目前只帶 etf_pool_cache／excluded，所以這裡讀與被驗 market 同一 checkout 的 dividend_info（market 發布路徑只推
# market.json，工作目錄 dividend_info＝同版本）；讀不到 → fail-closed。精確同版本 blob 需要 publish_gate._ctx 加 dividend_info（八檔外，已列給 X）。
DIVIDEND_INFO_PATH = Path(__file__).resolve().parent.parent / "data" / "dividend_info.json"


def _check_result_binding(etfs, ctx=None):
    """ctx 為 None（非 Gate：mis 原子寫出、market_guard／bootstrap 本機候選）→ 讀同一 checkout 的 dividend_info；
    ctx 是 dict（Publish Gate 傳入被驗快照）→ 只用 ctx["dividend_info"]（同版本 blob 原文，嚴格解析），缺／壞 → fail-closed，絕不退回讀檔。
    沒有 distribution_result 的 market 不讀任何東西。"""
    views = [(e.get("code"), e["distribution_result"]) for e in etfs if isinstance(e, dict) and "distribution_result" in e]
    if not views:
        return
    import official_frequency
    try:
        if ctx is not None:
            text = ctx.get("dividend_info") if isinstance(ctx, dict) else None
            if not isinstance(text, str):
                raise DataInvalid("被驗版本缺 data/dividend_info.json")
            info_etfs = strict_loads(text)["etfs"]
        else:
            info_etfs = strict_loads(Path(DIVIDEND_INFO_PATH).read_text(encoding="utf-8"))["etfs"]
        if not isinstance(info_etfs, dict):
            raise DataInvalid("dividend_info etfs 不是物件")
    except Exception as ex:
        raise DataInvalid(f"market.json distribution_result：讀不到同版本 dividend_info，無法核對身分（{type(ex).__name__}: {str(ex)[:80]}）")
    for code, v in views:
        meta = info_etfs.get(code) if isinstance(info_etfs, dict) else None
        if official_frequency.result_market_view(code, meta) != v:
            raise DataInvalid(f"market.json {code} distribution_result 與同版本 dividend_info 已核紀錄／可信身分不符")


def validate_market(obj, ctx=None):
    """market.json：etfs 非空；每檔 price 有限 ≥ 0、可選數值有限或 null；新 metadata（quote_date／
    quote_time／quote_src／close_status／market_state／close_confirmed）可缺省（舊格式），存在就須合法；
    market 三個數值有限。"""
    if not isinstance(obj, dict):
        raise DataInvalid("market.json 不是物件")
    etfs = obj.get("etfs")
    if not isinstance(etfs, list) or not etfs:
        raise DataInvalid("market.json etfs 為空")
    for e in etfs:
        code = _check_etf_common(e)
        _opt_str(code, e, "quote_date", date=True)
        _opt_str(code, e, "mis_time", pattern=_HM_RE)
        _opt_str(code, e, "quote_src", choices=_QUOTE_SRCS)
        _opt_str(code, e, "close_status", choices=("traded", "no_trade"))
        if e.get("indicator_status") is not None:
            # D-044：歷史不足的 ETF 不得帶買賣訊號或歷史指標（不足期間的數值一律 null）
            if e["indicator_status"] != INSUFFICIENT_HISTORY or not _is_date(e.get("listing_date")):
                raise DataInvalid(f"{code} indicator_status／listing_date 無效")
            _check_insufficient_nulls(code, e)
        _check_price_unit(code, e, market=True)
        if "trading_halt" in e:              # 可選；只允許 price_unit.EVENTS 已核停牌期間原樣
            import price_unit
            th, ev = e["trading_halt"], price_unit.EVENTS.get(code) or {}
            if not isinstance(th, dict) or set(th) != {"from", "resume"} \
                    or th.get("from") != ev.get("halt_from") or th.get("resume") != ev.get("resume"):
                raise DataInvalid(f"{code} trading_halt 無效：{th!r}")
        if "distribution_result" in e:       # 可選；mis 重新核驗後才搬，存在但不合法 → 拒用
            import official_frequency
            why = official_frequency.result_view_problem(code, e["distribution_result"], e.get("name"))   # R1：身分＋原文證據
            if why:
                raise DataInvalid(f"{code} distribution_result 無效：{why}")
    _check_result_binding(etfs, ctx)
    if not isinstance(obj.get("updated"), str):
        raise DataInvalid("updated 無效")
    _opt_str("market.json", obj, "quote_date", date=True)
    _opt_str("market.json", obj, "quote_time", pattern=_STAMP_RE)
    if obj.get("quote_time") and not _is_date(obj["quote_time"][:10]):
        raise DataInvalid("quote_time 日期無效")
    _opt_str("market.json", obj, "market_state", choices=_STATES)
    _opt_str("market.json", obj, "last_trading_time", pattern=_HM_RE)
    for k in ("is_closed", "is_holiday"):
        _opt_bool("market.json", obj, k)
    cc = obj.get("close_confirmed")
    if cc is not None:
        if not isinstance(cc, dict) or cc.get("total") != len(etfs) or not all(
                isinstance(cc.get(k), int) and not isinstance(cc.get(k), bool) and cc[k] >= 0
                for k in ("etfs", "traded", "no_trade", "total")) or cc["etfs"] != cc["traded"] + cc["no_trade"]:
            raise DataInvalid(f"close_confirmed 無效：{cc!r}")
    us = obj.get("us_market")                # 可選：首頁開盤前標語用的美股前一晚漲跌幅（scripts/us_market.py）
    if us is not None and not (isinstance(us, dict) and set(us) == {"date", "ixic", "sox"} and _is_date(us["date"])
                               and all(_fin(us[k]) and abs(us[k]) < 30 for k in ("ixic", "sox"))):
        raise DataInvalid(f"us_market 無效：{us!r}")
    m = obj.get("market")
    _check_market_block("market.json", m)
    _opt_str("market.json.market", m, "quote_date", date=True)
    _opt_str("market.json.market", m, "mis_time", pattern=_HM_RE)
    _opt_bool("market.json.market", m, "is_live")
    _opt_bool("market.json.market", m, "close_confirmed")
    _check_calendar("market.json", obj.get("calendar"))
    for c in obj.get("calendar") or []:
        if isinstance(c, dict) and c.get("amount_state") == "estimate":
            check_estimate_time_market("market.json.calendar." + str(c.get("code")), c["estimate"], obj.get("updated"))
    _check_official_estimate_rows(obj, etfs)
    est_codes = {c.get("code") for c in obj.get("calendar") or [] if isinstance(c, dict)
                 and c.get("amount_state") in ("estimate", "official_estimate")}
    for e in etfs:
        if isinstance(e, dict) and e.get("code") in est_codes and (e.get("yld_source") == "official" or "官方公告推算" in str(e.get("yld_label") or "")):
            raise DataInvalid(f"market.json {e.get('code')} 日曆金額是第三方預估，卻標成官方殖利率")
    # R1-F4：本機制寫入的官方實際配發金額，只有同檔已核 actual（同除息日、同金額）在同一份 market 時才可出現；否則拒用
    import official_frequency
    rows = {e.get("code"): e for e in etfs if isinstance(e, dict)}
    for c in obj.get("calendar") or []:
        if isinstance(c, dict) and c.get("amount_source") == official_frequency.RESULT_CAL_SOURCE and c.get("amt") is not None:
            v = (rows.get(c.get("code")) or {}).get("distribution_result") or {}
            if not any(isinstance(p, dict) and p.get("status") == "actual" and p.get("ex_date") == c.get("iso_date")
                       and p.get("amount") == c.get("amt") for p in v.get("periods") or []):
                raise DataInvalid(f"market.json calendar {c.get('code')} {c.get('iso_date')} 官方實際配發金額沒有同檔已核結果支撐")


def validate_market_policy(obj, ctx=None):
    """寫出／發布用：validate_market＋商品收錄政策。"""
    validate_market(obj, ctx)
    _check_no_excluded("market.json", obj, ctx)


POLICY_VALIDATORS = {"_base.json": validate_base_policy, "market.json": validate_market_policy}


# ── fetch.yml 其他提交檔的結構契約（下游 Python／前端讀取所需的最小形狀）──
def _dict_of_dicts(where, d):
    if not isinstance(d, dict) or not all(isinstance(k, str) and isinstance(v, dict) for k, v in d.items()):
        raise DataInvalid(f"{where} 不是 {{代號: 物件}}")


def validate_dividend_info(obj):
    if not isinstance(obj, dict):
        raise DataInvalid("dividend_info.json 不是物件")
    _dict_of_dicts("dividend_info.etfs", obj.get("etfs"))
    for code, d in obj["etfs"].items():
        _opt_num("dividend_info." + code, d, "avg_dividend_per_share")
        _opt_str("dividend_info." + code, d, "frequency")
        # D-068：官方政策證據／待公告解除紀錄存在就必須完整有效（同一套規則：official_frequency）
        if "frequency_evidence" in d or "pending_resolution" in d:
            import official_frequency
            if "frequency_evidence" in d:
                why = official_frequency.policy_evidence_problem(code, d)
                if why:
                    raise DataInvalid(f"dividend_info.{code}.frequency_evidence 無效：{why}")
            if "pending_resolution" in d:
                why = official_frequency.pending_resolution_problem(code, d)
                if why:
                    raise DataInvalid(f"dividend_info.{code}.pending_resolution 無效：{why}")
        # D-071（安全版整合）：SITCA 等新來源採用紀錄存在就必須有效；不靠「舊驗證器忽略未知欄位」過關
        if "policy_source" in d:
            import official_frequency
            why = official_frequency.policy_source_problem(code, d)
            if why:
                raise DataInvalid(f"dividend_info.{code}.policy_source 無效：{why}")
        if 'tpex_calendar' in d:
            import official_frequency
            if official_frequency.stored_tpex_calendar(code, d) is None:
                raise DataInvalid(f"dividend_info.{code}.tpex_calendar 無效")
        if 'distribution_status' in d:
            import official_frequency
            why = official_frequency.distribution_status_problem(code, d['distribution_status'])
            if why:
                raise DataInvalid(f"dividend_info.{code}.distribution_status 無效：{why}")
        # 官方配息結果綁定評價期（可選；存在就必須通過原文交叉核對與承接規則）
        if 'distribution_result' in d:
            import official_frequency
            why = official_frequency.checked_result_problem(code, d)   # R1-F2：須對到同筆已核 policy_source 身分
            if why:
                raise DataInvalid(f"dividend_info.{code}.distribution_result 無效：{why}")
    _check_calendar("dividend_info.json", obj.get("calendar"))


# 第 2 批新增的 _meta 區塊（identity／mops_round／mops_checked）在 2026-12-12 第 3 批補上契約：
# 以前只驗 etfs 列，這三塊壞掉（欄位缺、上限被放大、已讀紀錄格式錯）也會整檔照樣通過。
# 上限與 scripts/mops_distribution.py 一致（清單 2 次、詳頁 4 篇）——這是 PO 拍板的公告讀取上限。
_MOPS_LIST_LIMIT = 2
_MOPS_DETAIL_LIMIT = 4
_CAL_IDENTITY_KEYS = {"source", "requests", "attempts", "report_month", "report_updated",
                      "codes", "verified", "absent", "conflict", "mismatch"}
_CAL_MOPS_ROUND_KEYS = {"ok", "list_requests", "list_request_limit", "detail_requests", "detail_limit",
                        "queue", "attempted", "carried", "events", "attempts"}


def _int0(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _check_calendar_identity_meta(w, m):
    if not isinstance(m, dict) or set(m) != _CAL_IDENTITY_KEYS:
        raise DataInvalid(f"{w} 欄位不符：{sorted(m) if isinstance(m, dict) else type(m).__name__}")
    if not (isinstance(m["source"], str) and m["source"]):
        raise DataInvalid(f"{w}.source 無效")
    if not (_int0(m["requests"]) and m["requests"] <= 2):
        raise DataInvalid(f"{w}.requests 無效（SITCA 月報每輪最多 2 次）：{m['requests']!r}")
    if not isinstance(m["attempts"], list) or not all(
            isinstance(a, dict) and isinstance(a.get("url"), str) and isinstance(a.get("status"), str)
            for a in m["attempts"]):
        raise DataInvalid(f"{w}.attempts 格式不符")
    if m["report_month"] is not None and not (isinstance(m["report_month"], str)
                                              and re.fullmatch(r"20\d{2}(0[1-9]|1[0-2])", m["report_month"])):
        raise DataInvalid(f"{w}.report_month 無效：{m['report_month']!r}")
    if m["report_updated"] is not None and not _is_date(m["report_updated"]):
        raise DataInvalid(f"{w}.report_updated 無效：{m['report_updated']!r}")
    for k in ("codes", "verified", "absent", "conflict"):
        if not _int0(m[k]) or (k != "codes" and m[k] > m["codes"]):
            raise DataInvalid(f"{w}.{k} 無效：{m[k]!r}（codes={m['codes']!r}）")
    if not isinstance(m["mismatch"], list) or not all(
            isinstance(x, dict) and isinstance(x.get("code"), str) and isinstance(x.get("detail"), str)
            and set(x) == {"code", "detail"} for x in m["mismatch"]):
        raise DataInvalid(f"{w}.mismatch 格式不符")


def _check_calendar_mops_round(w, r):
    if not isinstance(r, dict) or set(r) != _CAL_MOPS_ROUND_KEYS:
        raise DataInvalid(f"{w} 欄位不符：{sorted(r) if isinstance(r, dict) else type(r).__name__}")
    if not isinstance(r["ok"], bool):
        raise DataInvalid(f"{w}.ok 必須是 bool")
    for req, lim in (("list_requests", "list_request_limit"), ("detail_requests", "detail_limit")):
        if not _int0(r[req]) or not _int0(r[lim]) or r[lim] < 1 or r[req] > r[lim]:
            raise DataInvalid(f"{w}.{req}／{lim} 無效：{r[req]!r}／{r[lim]!r}")
    if r["list_request_limit"] > _MOPS_LIST_LIMIT or r["detail_limit"] > _MOPS_DETAIL_LIMIT:
        raise DataInvalid(f"{w} 公告讀取上限被放大：清單 {r['list_request_limit']}、詳頁 {r['detail_limit']}"
                          f"（上限 {_MOPS_LIST_LIMIT}／{_MOPS_DETAIL_LIMIT}）")
    if not _int0(r["queue"]):
        raise DataInvalid(f"{w}.queue 無效：{r['queue']!r}")
    if not isinstance(r["carried"], list) or not all(isinstance(c, str) for c in r["carried"]):
        raise DataInvalid(f"{w}.carried 不是代號陣列")
    if not isinstance(r["attempted"], list) or not all(isinstance(x, dict) for x in r["attempted"]):
        raise DataInvalid(f"{w}.attempted 不是物件陣列")
    if not isinstance(r["events"], list) or not all(
            isinstance(e, list) and len(e) == 3 and (e[0] is None or isinstance(e[0], str))
            and isinstance(e[1], str) and isinstance(e[2], str) for e in r["events"]):
        raise DataInvalid(f"{w}.events 格式不符（須為 [代號|null, 事件, 說明]）")
    if not isinstance(r["attempts"], list) or not all(isinstance(x, dict) for x in r["attempts"]):
        raise DataInvalid(f"{w}.attempts 不是物件陣列")


def _check_calendar_mops_checked(w, mc):
    if not isinstance(mc, dict):
        raise DataInvalid(f"{w} 不是 {{代號: [公告日, 序號]}}")
    for code, pair in mc.items():
        if not isinstance(code, str) or not code:
            raise DataInvalid(f"{w} 代號無效：{code!r}")
        if not (isinstance(pair, list) and len(pair) == 2 and _int0(pair[0]) and _int0(pair[1])
                and 20000101 <= pair[0] <= 99991231 and pair[1] >= 1):
            raise DataInvalid(f"{w}.{code} 格式不符（須為 [YYYYMMDD, 序號≥1]）：{pair!r}")


def _check_dividend_calendar_meta(meta):
    """_meta.identity／mops_round／mops_checked 可缺省（舊資料沒有），存在就必須完整有效。"""
    if meta is None:
        return
    if not isinstance(meta, dict):
        raise DataInvalid("dividend_calendar._meta 不是物件")
    if "identity" in meta:
        _check_calendar_identity_meta("dividend_calendar._meta.identity", meta["identity"])
    if "mops_round" in meta:
        _check_calendar_mops_round("dividend_calendar._meta.mops_round", meta["mops_round"])
    if "mops_checked" in meta:
        _check_calendar_mops_checked("dividend_calendar._meta.mops_checked", meta["mops_checked"])


def validate_dividend_calendar(obj):
    meta = obj.get("_meta") if isinstance(obj, dict) else None
    _check_dividend_calendar_meta(meta)
    if isinstance(meta, dict) and "estimate_round" in meta:
        _check_estimate_round(meta["estimate_round"], meta.get("last_updated"))
    _validate_dividend_calendar_rows(obj)
    rnd = meta.get("estimate_round") if isinstance(meta, dict) else None
    for code, d in obj["etfs"].items():
        w = "dividend_calendar." + code
        if d.get("amount_state") == "estimate":
            _check_estimate_time_cal(w, d, rnd)
        ck = d.get("estimate_check")
        if isinstance(ck, dict) and isinstance(rnd, dict) and _aware(w + ".last_attempt", ck["last_attempt"]) > _aware("estimate_round.finished_at", rnd.get("finished_at")):
            raise DataInvalid(f"{w} estimate_check.last_attempt 晚於本輪完成時間")


def import_mops():
    """第 2 批（本次配息）：MOPS 上櫃公告證據的共用檢查（延遲載入，不改變 json_safe 既有載入順序）。"""
    import mops_distribution
    return mops_distribution


# 與 mops_distribution.ACTUAL_SOURCE／ESTIMATE_SOURCE 相同。這裡先寫字串，讓「沒有 MOPS 列的舊資料」
# 在驗證時完全不需要匯入新模組（既有測試會把舊版 json_safe 解壓到 temp 再匯入，不能因此多一支依賴）。
MOPS_ACTUAL_SOURCE = "MOPS"
MOPS_ESTIMATE_SOURCE = "MOPS 投信預估"


def _looks_mops_row(d):
    return isinstance(d, dict) and (isinstance(d.get("mops_evidence"), dict)
                                    or d.get("amount_source") in (MOPS_ACTUAL_SOURCE, MOPS_ESTIMATE_SOURCE))


def _validate_dividend_calendar_rows(obj):
    """dividend_calendar.json → etfs → {代號: {name, ex_dividend_date, amount, …}}。
    mis_fetcher.build_calendar() 直接讀 d["name"]（缺了會 KeyError），所以每檔 name 必要且為字串；
    ex_dividend_date 存在須為合法日期（缺省時 build_calendar 會跳過該檔）；amount 有限或 null。"""
    if not isinstance(obj, dict):
        raise DataInvalid("dividend_calendar.json 不是物件")
    _dict_of_dicts("dividend_calendar.etfs", obj.get("etfs"))
    for code, d in obj["etfs"].items():
        w = "dividend_calendar." + code
        if not isinstance(d.get("name"), str):
            raise DataInvalid(f"{w} 缺 name（build_calendar 必要欄位）：{d!r}")
        _opt_num(w, d, "amount")
        _opt_str(w, d, "ex_dividend_date", date=True)
        _opt_str(w, d, "code")
        _opt_str(w, d, "amount_source")
        if "amount_period" in d:                 # 參考金額的同一期宣告：必須＝本筆除息日、且只在有正額時出現
            ap, amt = d["amount_period"], d.get("amount")
            if not _is_date(ap) or ap != d.get("ex_dividend_date") or not (_fin(amt) and amt > 0):
                raise DataInvalid(f"{w} amount_period 無效（須等於除息日且有正額）：{ap!r}")
        if d.get("amount_state") == "official_estimate" or "official_estimate" in d:
            raise DataInvalid(f"{w} 投信預估只由 MIS 依同版本 dividend_info 產生，不得寫進日曆檔")
        _opt_str(w, d, "pay_date", date=True)    # 第 2 批：收益分配發放日（TWSE 第 5 欄／MOPS 詳頁）
        _check_estimate_fields(w, d.get("code", code), d.get("ex_dividend_date"), d, "amount")
        if d.get("amount_state") == "estimate":
            if d.get("code", code) != code or d.get("amount_period") != d.get("ex_dividend_date"):
                raise DataInvalid(f"{w} 預估必須同代號、amount_period＝除息日")
        if "estimate_check" in d:
            _check_estimate_check(w, d["estimate_check"])
        if _looks_mops_row(d):
            why = import_mops().mops_calendar_problem(code, d)
            if why:
                raise DataInvalid(f"{w}: {why}")
        if d.get("amount_source") == "TPEx" or 'tpex_evidence' in d:
            import official_frequency
            problem = official_frequency.tpex_calendar_problem(code, d)
            if problem:
                raise DataInvalid(f"{w}: {problem}")


def validate_known_codes(obj):
    if not isinstance(obj, list) or not all(isinstance(c, str) and c for c in obj):
        raise DataInvalid("known_codes.json 不是代號字串陣列")


def validate_daily_state(obj):
    """daily_state.json：{狀態名: {代號: 數值}}（yld_prev、zero_vol_streak）；數值須有限或 null。"""
    if not isinstance(obj, dict):
        raise DataInvalid("daily_state.json 不是物件")
    for k, v in obj.items():
        if not isinstance(v, dict) or not all(isinstance(c, str) and (x is None or _fin(x)) for c, x in v.items()):
            raise DataInvalid(f"daily_state.{k} 不是 {{代號: 數值}}：{str(v)[:80]}")


def _pool_row_ok(r):
    if isinstance(r, list):                       # 舊格式 [代號, 名稱, is_otc]（讀取時走保守規則，不是類型證據）
        return len(r) >= 2 and all(isinstance(x, str) for x in r[:2])
    return (isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k] for k in ("code", "name", "cfi", "seen"))
            and r.get("section") == "ETF" and isinstance(r.get("is_otc"), bool) and _is_date(r["seen"])
            and ("absent_since" not in r or _is_date(r["absent_since"]))                     # D-014 選填
            and ("notified" not in r or (isinstance(r["notified"], str) and ":" in r["notified"]
                                         and _is_date(r["notified"].split(":", 1)[1]))))


def validate_pool_cache(obj):
    """新格式 [{code, name, is_otc, section: "ETF", cfi, seen}]（ISIN 區段＋CFI＋確認日，即 ETF 類型證據）；
    舊格式 [[代號, 名稱, …]] 仍可讀（但不算類型證據）。
    D-056：正式版 D-055 v2 完整性記錄 {format: "etf-pool-cache/v2", complete, markets, rows: [[代號, 名稱, is_otc]]}
    同樣可讀（過渡／歷史格式），但不是類型證據（product_policy 不採用，需完整查核初始化）。"""
    if isinstance(obj, dict) and obj.get("format") == "etf-pool-cache/v2":
        rows = obj.get("rows")
        if (obj.get("complete") is not True or not isinstance(obj.get("markets"), dict) or not isinstance(rows, list) or not rows
                or not all(isinstance(r, list) and len(r) == 3 and _pool_row_ok(r) and isinstance(r[2], bool) for r in rows)):
            raise DataInvalid("etf_pool_cache.json v2 記錄結構不合法")
        return
    if not isinstance(obj, list) or not obj or not all(_pool_row_ok(r) for r in obj):
        raise DataInvalid("etf_pool_cache.json 不是 [{code, name, is_otc, section: ETF, cfi}] 或 [[代號, 名稱, …]] 陣列")
    if any(isinstance(r, dict) for r in obj):
        if not all(isinstance(r, dict) for r in obj):
            raise DataInvalid("etf_pool_cache.json 新舊格式混雜")
        import product_policy
        try:
            product_policy.validate_evidence_rows(obj)          # 代號格式、CFI CE…、日期存在、代號不重複
        except product_policy.PolicyError as e:
            raise DataInvalid(str(e))


def validate_excluded_products(obj):
    import product_policy
    try:
        product_policy.validate_policy(obj)
    except product_policy.PolicyError as e:
        raise DataInvalid(str(e))


# ── 非股票部位狀態（PO 2026-11-07 核准，只限 00986D）：官方持股檔只有期貨／債券／基金且無可採正數持股時，
#    以此狀態取代「沒抓到」。帶欄位就必須完全有效，不能被當未知欄位略過。
NON_EQUITY_FORMAT = "non-equity-pcf/v1"
NON_EQUITY_FUNDS = {"00986D": "ETF25"}          # 代號 → 復華內部碼（決定唯一允許的官方網址）
NON_EQUITY_SECTIONS = ["futures", "bonds", "funds"]


def check_non_equity_status(where, code, st, checked_on):
    """st 是否為 code 的有效非股票狀態；checked_on＝該份輸出的實際查證日（YYYY-MM-DD 字串）。無效 → DataInvalid。"""
    if code not in NON_EQUITY_FUNDS:
        raise DataInvalid(f"{where} 不是允許非股票狀態的基金")
    if not isinstance(st, dict) or set(st) != {"format", "code", "status", "as_of", "sections", "source"}:
        raise DataInvalid(f"{where}.non_equity_status 欄位不符")
    if st["format"] != NON_EQUITY_FORMAT or st["code"] != code or st["status"] != "not_applicable" \
            or st["sections"] != NON_EQUITY_SECTIONS:
        raise DataInvalid(f"{where}.non_equity_status 常數不符")
    if not _is_date(st["as_of"]) or not _is_date(checked_on) or st["as_of"] > checked_on:
        raise DataInvalid(f"{where}.non_equity_status 資料日無效或晚於查證日：{st['as_of']!r}／{checked_on!r}")
    src = st["source"]
    if not isinstance(src, dict) or set(src) != {"url", "sha256"}:
        raise DataInvalid(f"{where}.non_equity_status.source 欄位不符")
    want = "https://www.fhtrust.com.tw/api/assetsExcel/%s/%s" % (NON_EQUITY_FUNDS[code], st["as_of"].replace("-", ""))
    if src["url"] != want:
        raise DataInvalid(f"{where}.non_equity_status 來源網址不符：{src['url']!r}")
    if not isinstance(src["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", src["sha256"]):
        raise DataInvalid(f"{where}.non_equity_status 原文 hash 無效")


# ── 00986D 三區部位（快照 non_equity_positions）與增減（active_flow non_equity_changes）──
#    單位：期貨「口」contracts、債券原幣「面額」face＋currency、基金「單位」units；一律非負整數（不收 bool／字串／浮點）。
#    增減只列有變動的列；不換算金額、不稱買賣。
NE_POSITIONS_FORMAT = "non-equity-positions/v1"
NE_CHANGES_FORMAT = "non-equity-changes/v1"
NE_ROW_KEYS = {"futures": ("contracts",), "bonds": ("currency", "face"), "funds": ("units",)}
NE_QTY = {"futures": "contracts", "bonds": "face", "funds": "units"}


def _ne_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _ne_source(where, code, as_of, src):
    if not isinstance(src, dict) or set(src) != {"url", "sha256"}:
        raise DataInvalid(f"{where}.source 欄位不符")
    want = "https://www.fhtrust.com.tw/api/assetsExcel/%s/%s" % (NON_EQUITY_FUNDS[code], as_of.replace("-", ""))
    if src["url"] != want or not isinstance(src["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", src["sha256"]):
        raise DataInvalid(f"{where}.source 網址或 hash 不符")


def _ne_head(where, code, d, keys, checked_on, day_key):
    if code not in NON_EQUITY_FUNDS:
        raise DataInvalid(f"{where} 不是允許非股票部位的基金")
    if not isinstance(d, dict) or set(d) != keys:
        raise DataInvalid(f"{where} 欄位不符")
    if d["code"] != code:
        raise DataInvalid(f"{where} 代號不符")
    if not _is_date(d[day_key]) or not _is_date(checked_on) or d[day_key] > checked_on:
        raise DataInvalid(f"{where} 資料日無效或晚於查證日：{d[day_key]!r}／{checked_on!r}")
    _ne_source(where, code, d[day_key], d["source"])


def check_non_equity_positions(where, code, p, checked_on):
    where += ".non_equity_positions"
    _ne_head(where, code, p, {"format", "code", "as_of", "source", "futures", "bonds", "funds"}, checked_on, "as_of")
    if p["format"] not in (NE_POSITIONS_FORMAT, "non-equity-positions/v2"):
        raise DataInvalid(f"{where} 格式不符")
    partial = p["format"] == "non-equity-positions/v2"
    if partial and p["funds"] is not None:
        raise DataInvalid(f"{where} v2基金區段必須明確為未提供")
    for sec, extra in NE_ROW_KEYS.items():
        rows = p[sec]
        if partial and sec == "funds":
            continue
        if not isinstance(rows, list):
            raise DataInvalid(f"{where}.{sec} 不是陣列")
        seen = set()
        for r in rows:
            if not isinstance(r, dict) or set(r) != {"code", "name", *extra} or not isinstance(r["code"], str) or not r["code"] \
                    or not isinstance(r["name"], str) or r["code"] in seen:
                raise DataInvalid(f"{where}.{sec} 列無效或代碼重複：{r!r}")
            seen.add(r["code"])
            if not _ne_int(r[NE_QTY[sec]]) or r[NE_QTY[sec]] < 0:
                raise DataInvalid(f"{where}.{sec}.{r['code']} 數量無效")
            if sec == "bonds" and (not isinstance(r["currency"], str) or not re.fullmatch(r"[A-Z]{3}", r["currency"])):
                raise DataInvalid(f"{where}.bonds.{r['code']} 幣別無效")
    if not any(r["face"] > 0 for r in p["bonds"]):
        raise DataInvalid(f"{where} 沒有正額債券部位")


def check_non_equity_changes(where, code, c, checked_on):
    where += ".non_equity_changes"
    _ne_head(where, code, c, {"format", "code", "status", "from", "to", "source", "futures", "bonds", "funds"}, checked_on, "to")
    if c["format"] not in (NE_CHANGES_FORMAT, "non-equity-changes/v2") or c["status"] not in ("baseline", "compared"):
        raise DataInvalid(f"{where} 格式或狀態不符")
    partial = c["format"] == "non-equity-changes/v2"
    if partial and c["funds"] is not None:
        raise DataInvalid(f"{where} v2基金區段不可冒稱已比較")
    for sec in NE_ROW_KEYS:                     # 任何狀態三區都必須是陣列（null／{}／""／false／0 都拒）
        if partial and sec == "funds":
            continue
        if not isinstance(c[sec], list):
            raise DataInvalid(f"{where}.{sec} 不是陣列：{c[sec]!r}")
    if c["status"] == "baseline":
        if c["from"] is not None or any(c[s] != [] for s in NE_ROW_KEYS if not (partial and s == "funds")):
            raise DataInvalid(f"{where} 基準不得帶前值或增減")
        return
    if not _is_date(c["from"]) or c["from"] >= c["to"]:
        raise DataInvalid(f"{where} 比較區間無效：{c['from']!r} → {c['to']!r}")
    for sec in NE_ROW_KEYS:
        if partial and sec == "funds":
            continue
        rows, seen = c[sec], set()
        if not isinstance(rows, list):
            raise DataInvalid(f"{where}.{sec} 不是陣列")
        for r in rows:
            keys = {"code", "name", "before", "after", "delta"} | ({"currency"} if sec == "bonds" else set())
            if not isinstance(r, dict) or set(r) != keys or not isinstance(r["code"], str) or not r["code"] \
                    or not isinstance(r["name"], str) or r["code"] in seen:
                raise DataInvalid(f"{where}.{sec} 列無效或代碼重複：{r!r}")
            seen.add(r["code"])
            if not all(_ne_int(r[k]) for k in ("before", "after", "delta")) or r["before"] < 0 or r["after"] < 0 \
                    or r["delta"] != r["after"] - r["before"] or r["delta"] == 0:
                raise DataInvalid(f"{where}.{sec}.{r['code']} 前後值／差額無效")
            if sec == "bonds" and (not isinstance(r["currency"], str) or not re.fullmatch(r"[A-Z]{3}", r["currency"])):
                raise DataInvalid(f"{where}.bonds.{r['code']} 幣別無效")


def _check_non_equity(where, code, e, stamp):
    day = stamp[:10] if isinstance(stamp, str) else None
    if "non_equity_status" in e:
        check_non_equity_status(where, code, e["non_equity_status"], day)
    if "non_equity_positions" in e:
        check_non_equity_positions(where, code, e["non_equity_positions"], day)
    if "non_equity_changes" in e:
        check_non_equity_changes(where, code, e["non_equity_changes"], day)


def validate_active_flow(obj):
    """active_flow.json（flow.js treemap 以 amount 算面積、buy／sell 顯示合計）：
    每檔 name 字串；buy／sell／scale_pct 有限或 null；holdings／changed 為整數或 null；
    flow 為 [{code, delta_shares, amount}]，數值有限。"""
    if not isinstance(obj, dict) or not isinstance(obj.get("updated"), str):
        raise DataInvalid("active_flow.json 缺 updated")
    _dict_of_dicts("active_flow.etfs", obj.get("etfs"))
    for code, e in obj["etfs"].items():
        w = "active_flow." + code
        _opt_str(w, e, "name")
        _check_non_equity(w, code, e, obj["updated"])
        if "non_equity_positions" in e:
            raise DataInvalid(f"{w} 部位只放快照，active_flow 只放增減")
        if ("non_equity_status" in e or "non_equity_changes" in e) and e.get("fetched") is True \
                and (e.get("advanced") is not False or e.get("reason") != "not_applicable"):
            raise DataInvalid(f"{w} 非股票狀態本輪取得時不得計股票 Flow")
        for k in ("buy", "sell", "scale_pct"):
            _opt_num(w, e, k)
        for k in ("holdings", "changed"):
            v = e.get(k)
            if v is not None and not (isinstance(v, int) and not isinstance(v, bool)):
                raise DataInvalid(f"{w}.{k} 不是整數：{v!r}")
        fl = e.get("flow")
        if fl is None:
            continue
        if not isinstance(fl, list):
            raise DataInvalid(f"{w}.flow 不是陣列")
        for r in fl:
            if not isinstance(r, dict) or not isinstance(r.get("code"), str):
                raise DataInvalid(f"{w}.flow 項目無效：{r!r}")
            _req_num(w + ".flow." + r["code"], r, "amount")
            _req_num(w + ".flow." + r["code"], r, "delta_shares")


def validate_active_snapshot(obj):
    """_active_snapshot.json（fetch_active_etf 下次比對用）：每檔 holdings 為 {股票代號: {shares}}，
    shares 為有限且 ≥ 0 的數值；data_date 為日期或 null。"""
    if not isinstance(obj, dict):
        raise DataInvalid("_active_snapshot.json 不是物件")
    _dict_of_dicts("_active_snapshot.etfs", obj.get("etfs"))
    for code, e in obj["etfs"].items():
        w = "_active_snapshot." + code
        _opt_str(w, e, "data_date", date=True)
        _check_non_equity(w, code, e, obj.get("fetched"))
        if "non_equity_changes" in e:
            raise DataInvalid(f"{w} 增減只放 active_flow，快照只放部位")
        h = e.get("holdings")
        if not isinstance(h, dict):
            raise DataInvalid(f"{w}.holdings 不是物件：{type(h).__name__}")
        for sc, x in h.items():
            if not isinstance(x, dict):
                raise DataInvalid(f"{w}.holdings.{sc} 不是物件")
            _req_num(f"{w}.holdings.{sc}", x, "shares", 0)


def validate_official_history(obj):
    """data/_official_history.json（00662 已核拆分重建用的已完成月份官方原文）：大小上限＋twse_history 共用契約
    （已核事件、欄位、網址、抓取日、base64 原文 SHA256 實際重算、parse_month 原文驗證）。
    price_unit／twse_history 於呼叫時才 import：price_unit 模組層級 import 本檔，延遲 import 不形成循環。"""
    import sys
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.append(here)
    import twse_history
    if len(strict_dumps(obj).encode("utf-8")) > twse_history.HIST_MAX_BYTES:
        raise DataInvalid("_official_history.json 超過 %d bytes" % twse_history.HIST_MAX_BYTES)
    try:
        twse_history.validate_history_doc(obj)
    except twse_history.Unusable as e:
        raise DataInvalid("_official_history.json：%s" % e) from e


def validate_nhi_supplement(obj):
    """data/nhi_supplement.json（二代健保：最近一次實際配發的股利／利息所得占比，PO 2026-12-15）。
    只收公告事實：每單位實際金額、兩項占比、日期、MOPS 詳頁出處與 SHA256；分類只限三種；不得有推算欄位。"""
    import re as _re
    from decimal import Decimal, InvalidOperation
    w = "nhi_supplement.json"
    if not isinstance(obj, dict) or set(obj) != {"schema", "updated", "rule", "etfs"} or obj["schema"] != 1:
        raise DataInvalid(f"{w} 頂層欄位不符")
    _aware(w + ".updated", obj["updated"])
    r = obj["rule"]
    if not isinstance(r, dict) or r.get("threshold_twd") != 20000 or r.get("rate_pct") != "2.11":
        raise DataInvalid(f"{w} rule 不符")
    if not isinstance(obj["etfs"], dict):
        raise DataInvalid(f"{w} etfs 不是物件")
    def dec(v, where):
        if not isinstance(v, str) or not _re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", v):
            raise DataInvalid(f"{where} 不是十進位字串：{v!r}")
        return Decimal(v)
    for code, e in obj["etfs"].items():
        ww = f"{w}.etfs.{code}"
        if not _re.fullmatch(r"[0-9]{4,6}[A-Z]?", str(code)) or not isinstance(e, dict):
            raise DataInvalid(f"{ww} 代號或格式不符")
        if not set(e) <= {"name", "class", "period", "category", "category_source"} or not {"name", "class", "period"} <= set(e):
            raise DataInvalid(f"{ww} 欄位不符：{sorted(e)}")
        if e["class"] not in ("domestic", "overseas", "unknown"):
            raise DataInvalid(f"{ww} class 不符")
        if e["class"] != "unknown" and "category" not in e:
            raise DataInvalid(f"{ww} 有分類結論卻沒有證券類別出處")
        if "category" in e:
            cs = e.get("category_source")
            if not isinstance(e["category"], str) or not isinstance(cs, dict) or set(cs) != {"url", "sha256", "checked_at"} \
                    or not _re.fullmatch(r"[0-9a-f]{64}", str(cs["sha256"])):
                raise DataInvalid(f"{ww} 證券類別出處不符")
            # 上市：證交所 etfInfo 單檔頁；上櫃：櫃買 etfFilter 依資產類別查詢，類別須與查詢參數一致
            tpex = {"https://info.tpex.org.tw/api/etfFilter?assetType=" + k: v for k, v in (
                ("domestic", "國內成分股ETF"), ("foreign", "國外成分股ETF"), ("bond", "債券及固定收益ETF"), ("multi", "多資產ETF"))}
            if cs["url"] != "https://www.twse.com.tw/zh/ETFortune/etfInfo/" + code and tpex.get(cs["url"]) != e["category"]:
                raise DataInvalid(f"{ww} 證券類別出處不符")
        p = e["period"]
        keys = {"amount", "dividend_pct", "interest_pct", "ex_dividend_date", "pay_date", "announced_date", "date1", "seq",
                "url", "request_params", "sha256", "checked_at"}
        if not isinstance(p, dict) or set(p) != keys:
            raise DataInvalid(f"{ww}.period 欄位不符")
        if not dec(p["amount"], ww + ".amount") > 0:
            raise DataInvalid(f"{ww}.amount 不是正數")
        for k in ("dividend_pct", "interest_pct"):
            if not 0 <= dec(p[k], ww + "." + k) <= 100:
                raise DataInvalid(f"{ww}.{k} 超出 0～100")
        for k in ("ex_dividend_date", "pay_date", "announced_date"):
            if not isinstance(p[k], str) or not _re.fullmatch(r"\d{4}-\d{2}-\d{2}", p[k]):
                raise DataInvalid(f"{ww}.{k} 日期格式不符")
        if p["ex_dividend_date"] > p["pay_date"]:
            raise DataInvalid(f"{ww} 除息日晚於發放日")
        rp = p["request_params"]
        if p["url"] != "https://mopsov.twse.com.tw/mops/web/ajax_t108sb19" or not isinstance(rp, dict) \
                or str(rp.get("DATE1")) != str(p["date1"]) or str(rp.get("SEQ_NO")) != str(p["seq"]):
            raise DataInvalid(f"{ww} 出處不符")
        if not _re.fullmatch(r"[0-9a-f]{64}", str(p["sha256"])):
            raise DataInvalid(f"{ww}.sha256 格式不符")


# 檔名 → 契約（publish_gate.py／validate_data.py 依實際要提交的檔名查表；查不到的 JSON 只做嚴格解析）
VALIDATORS = {
    "_base.json":             validate_base,
    "market.json":            validate_market,
    "dividend_info.json":     validate_dividend_info,
    "dividend_calendar.json": validate_dividend_calendar,
    "known_codes.json":       validate_known_codes,
    "daily_state.json":       validate_daily_state,
    "etf_pool_cache.json":    validate_pool_cache,
    "excluded_products.json": validate_excluded_products,
    "active_flow.json":       validate_active_flow,
    "_active_snapshot.json":  validate_active_snapshot,
    "_official_history.json": validate_official_history,
    "nhi_supplement.json":    validate_nhi_supplement,
}


def validate_text(name, text, policy=False, ctx=None):
    """以檔名查契約，驗證 JSON 文字（嚴格解析＋契約）。失敗丟 DataInvalid／ValueError。
    policy=True（要發布的新資料）：_base.json／market.json 另外套用商品收錄政策；
    ctx：同一版本的證據／排除清單文字（見 _check_no_excluded）。"""
    obj = strict_loads(text)
    pv = POLICY_VALIDATORS.get(Path(name).name) if policy else None
    if pv:
        pv(obj, ctx)
    else:
        v = VALIDATORS.get(Path(name).name)
        if v is validate_market:
            v(obj, ctx)                          # R3：policy=False 也把被驗版本的 dividend_info 送到配息結果核對
        elif v:
            v(obj)
    return obj
