# -*- coding: utf-8 -*-
"""scripts/finmind_dividend.py — FinMind「除權息結果」整表 → 實際配息事件快取（第 3 批）。

PO 2026-12-08 拍板：殖利率自算的配息分子用 FinMind **整表**（帶 token；不逐檔打 data_id），
ETFortune 當備援。實測（2026-12-12）：`dataset=TaiwanStockDividend` 不帶 data_id、按日期
一次回全市場當日公告列，欄位：
  stock_id／CashEarningsDistribution（每受益權單位現金配息）／CashExDividendTradingDate（除息日）
  ／CashDividendPaymentDate（發放日）／date（公告日）。
所以「整表」＝逐日全市場快照，存成 `.finmind/dividend_cache.json`（不進 git；Actions 用
actions/cache 保存 `.finmind`）；只有夜間（20:00）輪更新，日間輪只讀快取。

本模組不推測：金額只收 CashEarningsDistribution > 0 且除息日合法的列；同一除息日出現不同金額
（同一天內矛盾）→ 該檔回 None，呼叫端改用 ETFortune 備援。token 只從 finmind_source.get_token()
讀成變數，不印出、不寫檔。
"""
import datetime as _dt
import json
import os
from pathlib import Path

import finmind_source as fm

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "finmind-dividend-cache/v1"
BACKFILL_DAYS = 550          # 冷啟動回補：約 18 個月（年配 ETF 的「最新一次」也抓得到）
CALL_CAP = 600               # 單輪整表呼叫上限（一個日期一發）
GAP_FILL_MAX = 14            # 缺口 ≤14 天走日常補抓
REVISION_WINDOW = 4          # 夜間重抓最近 4 個日曆日（捕捉回溯修訂／週末公告）
TRAILING_DAYS = 366          # 「近一年」窗口
MAX_LAG_DAYS = 4             # 允許尚未補抓的尾端天數（日間輪在 20:00 整表更新前看的是昨日快取）
SLEEP_BETWEEN_CALLS = 0.15
SOURCE = "finmind_dividend"


def default_cache_path():
    return Path(os.environ.get("FINMIND_CACHE_DIR") or (ROOT / ".finmind")) / "dividend_cache.json"


def _iso(d):
    return d.isoformat()


def _valid_date(s):
    try:
        return _dt.date.fromisoformat(str(s)).isoformat() == str(s)
    except (TypeError, ValueError):
        return False


class DividendCache:
    """days＝{公告日: {代號: [除息日, 金額]}}。只留 ETF 代號（0 開頭）與本輪資料池。"""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_cache_path()
        self.days = {}
        self.empty_dates = []
        self.updated_at = None
        self.load_note = None
        self._codes = None
        self.load()

    def load(self):
        self.days, self.empty_dates, self.updated_at, self.load_note = {}, [], None, None
        if not self.path.exists():
            self.load_note = "cold"
            return
        try:
            obj = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as ex:
            self.load_note = "corrupt:%s" % type(ex).__name__
            return
        if not isinstance(obj, dict) or obj.get("format") != FORMAT or not isinstance(obj.get("days"), dict):
            self.load_note = "corrupt:format"
            return
        self.days = {d: v for d, v in obj["days"].items() if isinstance(v, dict)}
        self.empty_dates = [d for d in (obj.get("empty_dates") or []) if isinstance(d, str)]
        self.updated_at = obj.get("updated_at")

    def save(self):
        self.updated_at = fm._now_tw().strftime("%Y-%m-%d %H:%M:%S")
        obj = {"format": FORMAT, "updated_at": self.updated_at,
               "empty_dates": sorted(set(self.empty_dates)), "days": self.days}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)

    @property
    def day_count(self):
        return len(self.days)

    @property
    def first_date(self):
        return min(self.days) if self.days else None

    @property
    def last_date(self):
        return max(self.days) if self.days else None

    def coverage_gaps(self, as_of):
        """回傳「近一年窗口」內沒被查過的日期清單（空清單＝完整覆蓋）。

        冷啟動若中途失敗，只會完成前面幾天，但 `first_date` 仍可能看起來夠舊；只看第一天會把它
        誤判成整年都有覆蓋、殖利率被低估。這裡逐日檢查：
        - 窗口起日到今天之間，每一天都必須在 `days`（有公告）或 `empty_dates`（已查、無公告）；
        - 尾端最多容許 MAX_LAG_DAYS 天還沒補（日間輪在 20:00 前讀的是昨日快取）。
        任何中間缺口或尾端過舊 → 回缺口（呼叫端標「不足」，不拿半份當全年）。
        """
        start = as_of - _dt.timedelta(days=TRAILING_DAYS)
        if not self.first_date or not self.last_date:
            return ["no-cache"]
        try:
            first = _dt.date.fromisoformat(self.first_date)
            last = _dt.date.fromisoformat(self.last_date)
        except ValueError:
            return ["bad-date"]
        gaps = []
        d = start
        if first > start:                       # 窗口起日到快取第一天之間：沒查過
            while d < first:
                gaps.append(_iso(d))
                d += _dt.timedelta(days=1)
        d = max(start, first)
        end = min(as_of, last)
        probed = set(self.days) | set(self.empty_dates)
        while d <= end:
            if _iso(d) not in probed:
                gaps.append(_iso(d))
            d += _dt.timedelta(days=1)
        if last < as_of - _dt.timedelta(days=MAX_LAG_DAYS):
            gaps.append("stale:%s" % self.last_date)
        return gaps[:400]

    def coverage_ok(self, as_of):
        """整段期間沒有缺口才算「近一年」成立（不是只看快取第一天）。"""
        return not self.coverage_gaps(as_of)

    def events(self, code):
        """{代號: [{"ex_date","amount","announce_date"}, …]}（依除息日排序）。同除息日金額矛盾 → 回 None。"""
        merged, bad = {}, set()
        for announce in sorted(self.days):
            for c, v in self.days[announce].items():
                if c != code:
                    continue
                if not (isinstance(v, list) and len(v) == 2 and _valid_date(v[0])):
                    bad.add(c)
                    continue
                try:
                    amount = float(v[1])
                except (TypeError, ValueError):
                    bad.add(c)
                    continue
                if amount <= 0:
                    continue
                prev = merged.get(v[0])
                if prev is not None and abs(prev["amount"] - amount) > 1e-9:
                    bad.add(c)                       # 同一除息日不同金額：不挑，交給備援
                    continue
                merged[v[0]] = {"ex_date": v[0], "amount": amount, "announce_date": announce}
        if code in bad:
            return None
        return [merged[k] for k in sorted(merged)]

    def codes(self):
        out = set()
        for rows in self.days.values():
            out.update(rows)
        return out


def _dates_inclusive(start, end):
    """含起訖的**每一個日曆日**。配息公告日會落在週末（實測 009814 的 2026-10-25 是週日，
    只抓平日的話會整筆漏掉），所以這裡不能用 weekdays_inclusive。"""
    out, d = [], start
    while d <= end:
        out.append(d)
        d += _dt.timedelta(days=1)
    return out


def merge_day(cache, day, rows):
    """某公告日的全市場列 → 快取。只收 ETF（0 開頭）或本輪資料池代號、金額 > 0、除息日合法。回筆數。"""
    day_obj = cache.days.setdefault(day, {})
    targets = cache._codes
    n = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = r.get("stock_id")
        if not isinstance(code, str) or not code:
            continue
        if not code.startswith("0") and (targets is None or code not in targets):
            continue
        try:
            amount = float(r.get("CashEarningsDistribution") or 0)
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue
        ex = str(r.get("CashExDividendTradingDate") or "").strip()
        if not _valid_date(ex):
            continue
        day_obj[code] = [ex, amount]
        n += 1
    return n


class DividendSource:
    """fetch_etf.py 的配息事件來源：evening=True 才打整表；日間只讀快取。"""

    def __init__(self, evening=False, codes=None, cache=None, now_fn=None):
        self.evening = bool(evening)
        self.cache = cache if cache is not None else DividendCache()
        self.cache._codes = set(codes or ()) or None
        self._now = now_fn or fm._today_tw
        self._events = {}

    def refresh(self):
        if not self.evening:
            fm.record_source(SOURCE, status="skipped",
                             reason="日間輪唯讀快取（整表更新在 20:00 輪）",
                             days=self.cache.day_count, last_date=self.cache.last_date)
            return self
        if not fm.get_token():
            fm.record_source(SOURCE, status="skipped",
                             reason="沒有 FINMIND_TOKEN（Actions secrets／本機 .env 未提供）；本輪沿用既有快取",
                             days=self.cache.day_count, last_date=self.cache.last_date)
            return self
        try:
            mode, dates = self._plan()
            today = self._now()
            calls = merged_days = rows_total = 0
            errors = []
            for d in dates:
                day = _iso(d)
                try:
                    rows, err = fm.fetch_dataset("TaiwanStockDividend", start_date=day)
                except fm.FinMindHTTPError as ex:
                    errors.append("%s 4xx 停手：%s" % (day, ex))
                    break
                calls += 1
                if err:
                    errors.append("%s %s" % (day, err))
                else:
                    rows_total += len(rows)
                    if rows:
                        merge_day(self.cache, day, rows)
                        merged_days += 1
                    elif d < today:                          # 當天還沒過完，0 列不代表沒有公告 → 下一輪重抓
                        self.cache.empty_dates.append(day)   # 當日沒有公告（或非交易日）
                fm.time.sleep(SLEEP_BETWEEN_CALLS)
            self.cache.empty_dates = sorted(set(self.cache.empty_dates))
            status = "fail" if errors and rows_total == 0 else ("degraded" if errors else "ok")
            fm.record_source(SOURCE, status=status, mode=mode, planned_days=len(dates),
                             calls=calls, rows=rows_total, merged_days=merged_days,
                             days=self.cache.day_count, last_date=self.cache.last_date,
                             reason="；".join(errors[:5]) or None)
            print("[FINMIND] 配息整表（%s）：Planned %d 日、%d 列／%d 發、有資料日 %d、快取 %d 日、失敗 %d"
                  % (mode, len(dates), rows_total, calls, merged_days, self.cache.day_count, len(errors)))
            try:
                self.cache.save()
            except Exception as ex:
                fm.record_source(SOURCE + "_cache_save", status="fail", reason="%s: %s" % (type(ex).__name__, ex))
        except Exception as ex:
            fm.record_source(SOURCE, status="fail", reason="%s: %s" % (type(ex).__name__, ex))
        return self

    def _plan(self):
        today = self._now()
        have = set(self.cache.days) | set(self.cache.empty_dates)
        last = self.cache.last_date
        last_d = _dt.date.fromisoformat(last) if last else None
        if last_d is None or self.cache.day_count < 60:
            start = today - _dt.timedelta(days=BACKFILL_DAYS)
            dates = [d for d in _dates_inclusive(start, today) if _iso(d) not in have]
            return "backfill", dates[:CALL_CAP]
        missing = [d for d in _dates_inclusive(last_d + _dt.timedelta(days=1), today) if _iso(d) not in have]
        if len(missing) > GAP_FILL_MAX:
            start = today - _dt.timedelta(days=BACKFILL_DAYS)
            dates = [d for d in _dates_inclusive(start, today) if _iso(d) not in have]
            return "backfill", dates[:CALL_CAP]
        rev = _dates_inclusive(today - _dt.timedelta(days=7), today)[-REVISION_WINDOW:]
        dates = sorted(set(missing) | set(rev))
        return ("gap_fill" if any(d < rev[0] for d in missing) else "daily"), [d for d in dates if _iso(d) not in set(self.cache.empty_dates)]

    def events(self, code):
        if code not in self._events:
            self._events[code] = self.cache.events(code)
        return self._events[code]

    def coverage_ok(self, as_of):
        return self.cache.coverage_ok(as_of)

    def coverage_gaps(self, as_of):
        return self.cache.coverage_gaps(as_of)
