"""FinMind 整表來源層（2026-12-08 第1批）：token 解析、整表下載、快取合併、橋接 Gate、
逐來源紀錄、拆分偵測。全程離線：requests.get 與 fetch_dataset 都以假資料接手。

用法：python -m pytest tests/test_finmind_source.py -q
"""
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import finmind_source as fm  # noqa: E402

TODAY = dt.date(2026, 12, 8)          # 週二
FAKE_TOKEN = "FAKE-TOKEN-DO-NOT-USE"


def _weekday(d):
    return d.weekday() < 5


def _last_weekdays(n, end):
    out, d = [], end
    while len(out) < n:
        if _weekday(d):
            out.append(d)
        d -= dt.timedelta(days=1)
    return sorted(out)


class _Base(unittest.TestCase):
    """共用環境隔離：tmp 目錄、ROOT／env／token cache 還原、每-test 重設來源紀錄。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fm_test_")
        self._saved = (fm.ROOT, os.environ.get("FINMIND_TOKEN"), os.environ.get("FINMIND_TOKEN_FILE"),
                       fm._TOKEN_CACHE["resolved"], fm._TOKEN_CACHE["token"], fm._TOKEN_CACHE["origin"])
        fm.ROOT = Path(self.tmp)
        os.environ.pop("FINMIND_TOKEN", None)
        os.environ.pop("FINMIND_TOKEN_FILE", None)
        fm._TOKEN_CACHE.update(resolved=False, token=None, origin=None)
        fm.reset_log()

    def tearDown(self):
        (fm.ROOT, tok_env, file_env, resolved, token, origin) = self._saved
        os.environ.pop("FINMIND_TOKEN", None)
        if tok_env is not None:
            os.environ["FINMIND_TOKEN"] = tok_env
        if file_env is not None:
            os.environ["FINMIND_TOKEN_FILE"] = file_env
        fm._TOKEN_CACHE.update(resolved=resolved, token=token, origin=origin)

    def _cache(self, days=None, empty=None, path=None):
        c = fm.PriceCache(path or os.path.join(self.tmp, "cache", "price_cache.json"))
        if days:
            c.days = days
        if empty:
            c.empty_dates = list(empty)
        return c


# ── token 解析（只讀成變數；不印出）────────────────────────────────
class TestToken(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fm_tok_")
        self._saved_root = fm.ROOT
        self._saved_env = dict(os.environ)
        self._saved_cache = (fm._TOKEN_CACHE["resolved"], fm._TOKEN_CACHE["token"], fm._TOKEN_CACHE["origin"])
        fm.ROOT = Path(self.tmp)
        os.environ.pop("FINMIND_TOKEN", None)
        os.environ.pop("FINMIND_TOKEN_FILE", None)
        fm._TOKEN_CACHE.update(resolved=False, token=None, origin=None)

    def tearDown(self):
        fm.ROOT = self._saved_root
        os.environ.clear()
        os.environ.update(self._saved_env)
        fm._TOKEN_CACHE.update(resolved=self._saved_cache[0], token=self._saved_cache[1], origin=self._saved_cache[2])

    def test_env_var(self):
        os.environ["FINMIND_TOKEN"] = "  tok-from-env  "
        self.assertEqual(fm.get_token(), "tok-from-env")
        self.assertEqual(fm.token_origin(), "env")

    def test_env_file_key_value(self):
        (Path(self.tmp) / ".env").write_text("OTHER=1\nFINMIND_TOKEN=\"tok-from-dotenv\"\n", encoding="utf-8")
        self.assertEqual(fm.get_token(), "tok-from-dotenv")
        self.assertEqual(fm.token_origin(), ".env")

    def test_env_finmind_raw_file(self):
        (Path(self.tmp) / ".env_FinMind").write_text("raw-token-line\n", encoding="utf-8")
        self.assertEqual(fm.get_token(), "raw-token-line")

    def test_token_file_env_pointer(self):
        p = Path(self.tmp) / "elsewhere.txt"
        p.write_text("ptr-token\n", encoding="utf-8")
        os.environ["FINMIND_TOKEN_FILE"] = str(p)
        self.assertEqual(fm.get_token(), "ptr-token")
        self.assertEqual(fm.token_origin(), "FINMIND_TOKEN_FILE")

    def test_no_token_returns_none(self):
        self.assertIsNone(fm.get_token())
        self.assertEqual(fm.auth_headers(), {})

    def test_token_never_in_logs(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        buf = io.StringIO()
        with redirect_stdout(buf):
            fm.record_source("x", status="ok", rows=1)
            fm.record_yld_call("0050", True, None)
            s = json.dumps(fm.SOURCE_LOG, ensure_ascii=False)
        self.assertNotIn(FAKE_TOKEN, s)
        self.assertNotIn(FAKE_TOKEN, buf.getvalue())


# ── 整表下載 ────────────────────────────────────────────────────────
class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


class TestFetchDataset(unittest.TestCase):
    def setUp(self):
        self._saved_get = fm.requests.get
        self._saved_cache = (fm._TOKEN_CACHE["resolved"], fm._TOKEN_CACHE["token"], fm._TOKEN_CACHE["origin"])
        self._saved_tok_env = os.environ.pop("FINMIND_TOKEN", None)
        fm._TOKEN_CACHE.update(resolved=False, token=None, origin=None)
        fm._FIN_CALLS.update(total=0, retry=0)
        self._saved_sleep = fm.time.sleep
        fm.time.sleep = lambda s: None
        self.calls = []

    def tearDown(self):
        fm.requests.get = self._saved_get
        fm._TOKEN_CACHE.update(resolved=self._saved_cache[0], token=self._saved_cache[1], origin=self._saved_cache[2])
        fm.time.sleep = self._saved_sleep
        if self._saved_tok_env is not None:
            os.environ["FINMIND_TOKEN"] = self._saved_tok_env

    def _patch(self, handler):
        def fake(url, params=None, headers=None, timeout=None):
            self.calls.append((url, dict(params or {}), dict(headers or {})))
            return handler(len(self.calls))
        fm.requests.get = fake

    def test_success_no_data_id(self):
        self._patch(lambda n: _Resp(200, {"data": [{"stock_id": "0050", "close": 96.4}]}))
        rows, err = fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        self.assertIsNone(err)
        self.assertEqual(rows[0]["stock_id"], "0050")
        url, params, headers = self.calls[0]
        self.assertEqual(url, fm.API_URL)
        self.assertNotIn("data_id", params)          # 整表下載：不帶 data_id（owner 明令）
        self.assertEqual(params["dataset"], "TaiwanStockPrice")
        self.assertEqual(params["start_date"], "2026-12-04")

    def test_headers_are_latin1_encodable(self):
        # 2026-12-08 incident：User-Agent 含中文 → requests 在用戶端就 UnicodeEncodeError、整輪 0 成功
        self._patch(lambda n: _Resp(200, {"data": []}))
        fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        _, _, headers = self.calls[0]
        for k, v in headers.items():
            k.encode("latin-1")
            v.encode("latin-1")

    def test_4xx_raises_without_retry(self):
        self._patch(lambda n: _Resp(429, {"msg": "quota"}))
        with self.assertRaises(fm.FinMindHTTPError) as ctx:
            fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(len(self.calls), 1)          # 4xx 不重試（LESSON-023）

    def test_5xx_retries_once_then_succeeds(self):
        self._patch(lambda n: _Resp(500, {"msg": "oops"}) if n < 2 else _Resp(200, {"data": []}))
        rows, err = fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        self.assertIsNone(err)
        self.assertEqual(rows, [])
        self.assertEqual(len(self.calls), 2)          # 首次 500＋重試一次成功
        self.assertEqual(fm._FIN_CALLS["retry"], 1)

    def test_5xx_twice_returns_err(self):
        self._patch(lambda n: _Resp(500, {"msg": "oops"}))
        rows, err = fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        self.assertEqual(rows, [])
        self.assertEqual(err, "HTTP 500")
        self.assertEqual(len(self.calls), 2)

    def test_network_error_twice(self):
        def handler(n):
            raise OSError("net down")
        self._patch(handler)
        rows, err = fm.fetch_dataset("TaiwanStockPrice", start_date="2026-12-04")
        self.assertEqual(rows, [])
        self.assertIn("net down", err)
        self.assertEqual(len(self.calls), 2)


# ── 快取合併 ────────────────────────────────────────────────────────
class TestCache(unittest.TestCase):
    def test_roundtrip_and_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "price_cache.json")
            c = fm.PriceCache(p)
            self.assertEqual(c.load_note, "cold")
            c.days = {"2026-12-04": {"0050": [96.4, 96.4, 100787564.0]}}
            c.save()
            c2 = fm.PriceCache(p)
            self.assertEqual(c2.days["2026-12-04"]["0050"][0], 96.4)
            self.assertIsNone(c2.load_note)
            Path(p).write_text("{corrupt", encoding="utf-8")
            c3 = fm.PriceCache(p)
            self.assertTrue(c3.load_note.startswith("corrupt"))
            self.assertEqual(c3.day_count, 0)

    def test_field_level_merge_keeps_old_adj(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = fm.PriceCache(os.path.join(tmp, "p.json"))
            c.add_target_codes({"0050"})
            fm.merge_price_day(c, "2026-12-04", [{"stock_id": "0050", "close": 96.4, "Trading_Volume": 100}])
            fm.merge_adj_day(c, "2026-12-04", [{"stock_id": "0050", "close": 95.0}])
            # PriceAdj 整表失敗（0 列）重跑：既有 a 值保留，c／v 更新
            fm.merge_price_day(c, "2026-12-04", [{"stock_id": "0050", "close": 96.5, "Trading_Volume": 110}])
            self.assertEqual(c.days["2026-12-04"]["0050"], [96.5, 95.0, 110.0])

    def test_merge_filters_to_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = fm.PriceCache(os.path.join(tmp, "p.json"))
            c.add_target_codes({"0050"})
            n = fm.merge_price_day(c, "2026-12-04", [
                {"stock_id": "0050", "close": 96.4, "Trading_Volume": 1},
                {"stock_id": "2330", "close": 1000, "Trading_Volume": 2},   # 非資料池：不留
            ])
            self.assertEqual(n, 1)
            self.assertEqual(list(c.days["2026-12-04"]), ["0050"])

    def test_series_sorted_and_skips_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = fm.PriceCache(os.path.join(tmp, "p.json"))
            c.days = {
                "2026-12-04": {"0050": [96.4, None, 100.0]},
                "2026-12-03": {"0050": [96.0, 96.0, 90.0]},
                "2026-12-02": {"0050": [None, None, 0]},       # 無效 close：跳過
            }
            s = c.series()["0050"]
            self.assertEqual([r[0] for r in s], ["2026-12-03", "2026-12-04"])
            self.assertIsNone(s[1][2])                          # adj 缺 → None（橋接以 raw 代）

    def test_zero_close_rows_are_garbage_and_filtered(self):
        # 2026-12-08 實測：FinMind 對低成交量檔偶發 raw close=0 但 PriceAdj 有實價的垃圾列
        # （00840B／00886／00972／009806／009807 共 13 列）。三層都要濾掉：merge 不收、series 不讀、
        # 拆分偵測不誤報。
        with tempfile.TemporaryDirectory() as tmp:
            c = fm.PriceCache(os.path.join(tmp, "p.json"))
            c.add_target_codes({"00840B"})
            n = fm.merge_price_day(c, "2026-01-02", [
                {"stock_id": "00840B", "close": 0.0, "Trading_Volume": 0},      # 垃圾：不收
                {"stock_id": "00840B", "close": -1, "Trading_Volume": 0},       # 垃圾：不收
            ])
            self.assertEqual(n, 0)
            self.assertNotIn("00840B", c.days["2026-01-02"])
            n = fm.merge_adj_day(c, "2026-01-02", [{"stock_id": "00840B", "close": 0.0}])
            self.assertEqual(n, 0)
            # 既有快取殘留垃圾列 → series() 讀取端濾掉
            c.days = {"2026-01-02": {"00840B": [0.0, 29.22, 0.0]},
                      "2026-01-05": {"00840B": [29.5, 29.5, 100.0]}}
            s = c.series()["00840B"]
            self.assertEqual([r[0] for r in s], ["2026-01-05"])


# ── StockInfo ETF 清單 ──────────────────────────────────────────────
class TestUniverse(unittest.TestCase):
    def test_etf_categories_only_and_latest_wins(self):
        rows = [
            {"stock_id": "0050", "stock_name": "元大台灣50", "type": "twse", "industry_category": "ETF", "date": "2026-12-05"},
            {"stock_id": "00928", "stock_name": "中信上櫃ESG30", "type": "tpex", "industry_category": "上櫃ETF", "date": "2026-12-05"},
            {"stock_id": "00928", "stock_name": "舊名", "type": "tpex", "industry_category": "上櫃指數股票型基金(ETF)", "date": "2024-12-30"},
            {"stock_id": "020039", "stock_name": "某ETN", "type": "twse", "industry_category": "ETN", "date": "2026-12-05"},      # ETN 排除
            {"stock_id": "020040", "stock_name": "某ETN2", "type": "twse", "industry_category": "指數投資證券(ETN)", "date": "2026-12-05"},
            {"stock_id": "2330", "stock_name": "台積電", "type": "twse", "industry_category": "半導體業", "date": "2026-12-05"},   # 一般股排除
            {"stock_id": "0050", "stock_name": "元大台灣50", "type": "twse", "industry_category": "ETF", "date": "2025-01-02"},
        ]
        uni = fm.etf_universe(rows)
        self.assertEqual(set(uni), {"0050", "00928"})
        self.assertEqual(uni["00928"]["type"], "tpex")


# ── FinMindSource：refresh 排程與呼叫量 ─────────────────────────────
class TestRefresh(_Base):
    def setUp(self):
        super().setUp()
        self.fetch_calls = []
        self._saved_fetch = fm.fetch_dataset
        self._saved_sleep = fm.time.sleep
        fm.time.sleep = lambda s: None

    def tearDown(self):
        fm.fetch_dataset = self._saved_fetch
        fm.time.sleep = self._saved_sleep
        super().tearDown()

    def _fake_fetch(self, empty_dates=(), error_on=None):
        """整表假回應：Price／PriceAdj 回 0050 一列；error_on 的 (dataset, date) 回 err。
        empty_dates 內的日期回 0 列（模擬非交易日）。"""
        def fake(dataset, start_date=None, timeout=None):
            self.fetch_calls.append((dataset, start_date))
            if dataset == "TaiwanStockInfo":
                return [{"stock_id": "0050", "stock_name": "元大台灣50", "type": "twse",
                         "industry_category": "ETF", "date": "2026-12-05"}], None
            if error_on and (dataset, start_date) in error_on:
                return [], error_on[(dataset, start_date)]
            if start_date in empty_dates:
                return [], None
            close = 111.0 if dataset == "TaiwanStockPrice" else 110.0
            return [{"stock_id": "0050", "close": close, "Trading_Volume": 5}], None
        fm.fetch_dataset = fake

    def _src(self, evening=True, codes=None, cache=None, now=TODAY):
        return fm.FinMindSource(evening=evening, codes=codes if codes is not None else {"0050"},
                                listing_dates={"0050": "2020-01-01"}, cache=cache,
                                now_fn=lambda: now)

    def _full_year_days(self, until=None, codes=None):
        until = until or TODAY - dt.timedelta(days=1)
        days, d = {}, until - dt.timedelta(days=400)
        codes = codes or {"0050": [100.0, 100.0, 10.0]}
        while d <= until:
            if _weekday(d):
                days[d.isoformat()] = {k: list(v) for k, v in codes.items()}
            d += dt.timedelta(days=1)
        return days

    def test_day_mode_makes_zero_calls(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        self._fake_fetch()
        src = self._src(evening=False)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        self.assertEqual(self.fetch_calls, [])                 # 日間輪 0 發（只讀快取）
        s = src.summary()["sources"]
        self.assertEqual(s["finmind_price"]["status"], "skipped")

    def test_evening_no_token_skips(self):
        self._fake_fetch()
        src = self._src(evening=True)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        self.assertEqual(self.fetch_calls, [])
        self.assertEqual(src.summary()["sources"]["finmind"]["status"], "skipped")
        self.assertFalse(src.summary()["token_present"])

    def test_evening_daily_mode_call_budget(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        cache = self._cache(days=self._full_year_days())
        self._fake_fetch()
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        rev = [d.isoformat() for d in _last_weekdays(fm.REVISION_WINDOW, TODAY)]
        price_dates = sorted(d for ds, d in self.fetch_calls if ds == "TaiwanStockPrice")
        adj_dates = sorted(d for ds, d in self.fetch_calls if ds == "TaiwanStockPriceAdj")
        self.assertEqual(price_dates, rev)                     # 日常：最近 3 個工作日
        self.assertEqual(adj_dates, rev)
        self.assertEqual(len(self.fetch_calls), 7)             # 3 日 ×2 表 ＋ StockInfo＝7 發／日
        s = src.summary()["sources"]
        self.assertEqual(s["finmind_price"]["status"], "ok")
        self.assertEqual(s["finmind_price_adj"]["status"], "ok")
        self.assertEqual(s["finmind_stock_info"]["status"], "ok")
        self.assertEqual(cache.days[TODAY.isoformat()]["0050"], [111.0, 110.0, 5.0])
        self.assertEqual(s["finmind_prices"]["mode"], "daily")

    def test_evening_cold_cache_backfills(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        self._fake_fetch()
        cache = self._cache()                                   # 空快取
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        s = src.summary()["sources"]
        self.assertEqual(s["finmind_prices"]["mode"], "backfill")
        price_days = sorted(d for ds, d in self.fetch_calls if ds == "TaiwanStockPrice")
        self.assertGreater(len(price_days), 200)                # 最近 400 曆日的工作日
        self.assertLessEqual(len(price_days), fm.BACKFILL_CALL_CAP // 2)
        self.assertEqual(len(price_days) * 2 + 1, len(self.fetch_calls))   # 每日 2 表＋StockInfo，沒有逐檔呼叫

    def test_backfill_call_cap(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        saved_w, saved_c = fm.BACKFILL_WINDOW_DAYS, fm.BACKFILL_CALL_CAP
        fm.BACKFILL_WINDOW_DAYS, fm.BACKFILL_CALL_CAP = 900, 20
        try:
            self._fake_fetch()
            src = self._src(evening=True, cache=self._cache())
            with redirect_stdout(io.StringIO()):
                src.refresh()
            price_days = [d for ds, d in self.fetch_calls if ds == "TaiwanStockPrice"]
            self.assertEqual(len(price_days), fm.BACKFILL_CALL_CAP // 2)   # 到頂就停，下輪由缺口繼續
        finally:
            fm.BACKFILL_WINDOW_DAYS, fm.BACKFILL_CALL_CAP = saved_w, saved_c

    def test_evening_gap_fill(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        cache = self._cache(days=self._full_year_days(until=TODAY - dt.timedelta(days=6)))  # 缺 4 個工作日
        self._fake_fetch()
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        s = src.summary()["sources"]
        self.assertEqual(s["finmind_prices"]["mode"], "gap_fill")
        price_dates = [d for ds, d in self.fetch_calls if ds == "TaiwanStockPrice"]
        self.assertIn("2026-12-03", price_dates)                # 缺口日（修訂窗之外的較舊日）也補抓
        self.assertIn("2026-12-07", price_dates)
        self.assertIn(TODAY.isoformat(), price_dates)
        self.assertIn("2026-12-04", price_dates)                # 修訂回補窗照常重抓

    def test_holiday_both_tables_empty_marks_empty_date(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        cache = self._cache(days=self._full_year_days(until=TODAY - dt.timedelta(days=3)))
        self._fake_fetch(empty_dates={"2026-12-07", TODAY.isoformat()})   # 假設這兩天非交易日
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        self.assertIn("2026-12-07", cache.empty_dates)
        self.assertNotIn(TODAY.isoformat(), cache.empty_dates)  # 當天還沒過完，0 列不能當成非交易日

    def test_after_midnight_run_does_not_poison_today(self):
        """夜間輪延到台北隔天凌晨才跑：當天 0 列，隔一輪必須能抓到（2026-12-22／23 實況）。"""
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        thu = dt.date(2026, 12, 10)
        cache = self._cache(days=self._full_year_days(until=thu - dt.timedelta(days=1)))
        self._fake_fetch(empty_dates={thu.isoformat()})
        with redirect_stdout(io.StringIO()):
            self._src(cache=cache, now=thu).refresh()
        self.assertNotIn(thu.isoformat(), cache.days)
        self._fake_fetch(empty_dates={"2026-12-11"})
        with redirect_stdout(io.StringIO()):
            self._src(cache=cache, now=dt.date(2026, 12, 11)).refresh()
        self.assertEqual(cache.last_date, thu.isoformat())

    def _write_cache(self, days, empty, rule=None):
        path = Path(self.tmp) / "cache" / "price_cache.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        obj = {"format": fm.PriceCache.FORMAT, "updated_at": "x", "empty_dates": empty, "days": days}
        if rule:
            obj["empty_rule"] = rule
        path.write_text(json.dumps(obj), encoding="utf-8")
        return path

    def test_poisoned_cache_heals(self):
        """正式快取現況：12-18、12-22、12-23 被誤記；12-24 凌晨那輪要全部補回，舊假日紀錄不動。"""
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        now = dt.date(2026, 12, 24)
        days = self._full_year_days(until=dt.date(2026, 12, 21))
        for d in ("2026-12-18", "2026-10-09"):
            days.pop(d)
        path = self._write_cache(days, ["2026-10-09", "2026-12-18", "2026-12-22", "2026-12-23"])
        saved = fm._today_tw
        fm._today_tw = lambda: now
        try:
            cache = fm.PriceCache(path)
            self._fake_fetch(empty_dates={"2026-12-24"})
            with redirect_stdout(io.StringIO()):
                self._src(cache=cache, now=now).refresh()
            for d in ("2026-12-18", "2026-12-22", "2026-12-23"):
                self.assertIn(d, cache.days)
            fetched = sorted(d for ds, d in self.fetch_calls if ds == "TaiwanStockPrice")
            self.assertEqual(fetched, ["2026-12-18", "2026-12-22", "2026-12-23", "2026-12-24"])
            again = fm.PriceCache(path)
            self.assertEqual(again.empty_dates, ["2026-10-09"])
        finally:
            fm._today_tw = saved

    def test_new_rule_keeps_recent_holidays(self):
        """新規則存的假日照常信任，不會每晚重探。"""
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        days = self._full_year_days()
        days.pop("2026-11-30")
        path = self._write_cache(days, ["2026-11-30"], rule=fm.EMPTY_RULE)
        cache = fm.PriceCache(path)
        self._fake_fetch()
        with redirect_stdout(io.StringIO()):
            self._src(cache=cache).refresh()
        self.assertNotIn("2026-11-30", [d for _, d in self.fetch_calls])
        self.assertEqual(len(self.fetch_calls), 7)

    def test_big_gap_triggers_backfill(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        cache = self._cache(days=self._full_year_days(until=TODAY - dt.timedelta(days=40)))
        self._fake_fetch()
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        self.assertEqual(src.summary()["sources"]["finmind_prices"]["mode"], "backfill")

    def test_4xx_stops_round_and_keeps_partial(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        cache = self._cache(days=self._full_year_days())
        inner_calls = []

        def wrapper(dataset, start_date=None, timeout=None):
            inner_calls.append((dataset, start_date))
            if dataset == "TaiwanStockPriceAdj" and start_date == TODAY.isoformat():
                raise fm.FinMindHTTPError(429, "quota")        # 4xx：整輪停手（LESSON-023）
            if dataset == "TaiwanStockInfo":
                return [{"stock_id": "0050", "stock_name": "x", "type": "twse",
                         "industry_category": "ETF", "date": "2026-12-05"}], None
            close = 111.0 if dataset == "TaiwanStockPrice" else 110.0
            return [{"stock_id": "0050", "close": close, "Trading_Volume": 5}], None
        fm.fetch_dataset = wrapper
        src = self._src(evening=True, cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        s = src.summary()["sources"]
        self.assertEqual(s["finmind_prices"]["status"], "degraded")   # 部分成功＋部分失敗
        self.assertIn("429", s["finmind_prices"]["reason"])
        # 4xx 前已合併的日子保留；4xx 當天 Price 已入、PriceAdj 未入（a 留 None）
        self.assertEqual(cache.days[TODAY.isoformat()]["0050"][0], 111.0)
        adj_calls = [d for ds, d in inner_calls if ds == "TaiwanStockPriceAdj"]
        self.assertEqual(adj_calls[-1], TODAY.isoformat())     # 停在 4xx 那發，没有繼續往後打

    def test_token_never_in_summary(self):
        os.environ["FINMIND_TOKEN"] = FAKE_TOKEN
        self._fake_fetch()
        src = self._src(evening=True, cache=self._cache())
        buf = io.StringIO()
        with redirect_stdout(buf):
            src.refresh()
        self.assertNotIn(FAKE_TOKEN, buf.getvalue())
        self.assertNotIn(FAKE_TOKEN, json.dumps(src.summary(), ensure_ascii=False))
        self.assertTrue(src.summary()["token_present"])        # 只出現 true/false


# ── 橋接 Gate ───────────────────────────────────────────────────────
class TestBridge(_Base):
    pass

    def _src(self, cache, now=TODAY, listing=None):
        return fm.FinMindSource(evening=False, codes={"0050", "NEW1"},
                                listing_dates=listing or {"0050": "2020-01-01", "NEW1": "2026-06-01"},
                                cache=cache, now_fn=lambda: now)

    def _hist_cache(self, n_days=270, last=None, stop_0050_before=None):
        """約 n_days 個工作日、一路產到 last（含）的快取；stop_0050_before：0050 只到該日（模擬停牌），NEW1 繼續。"""
        last = last or TODAY - dt.timedelta(days=1)
        days, d, made = {}, last - dt.timedelta(days=int(n_days * 7 / 5) + 10), 0
        while d <= last:
            if _weekday(d):
                row = {}
                if stop_0050_before is None or d <= stop_0050_before:
                    row["0050"] = [100.0 + made * 0.1, 100.0 + made * 0.1, 1000.0 + made]
                row["NEW1"] = [10.0, 10.0, 500.0]
                if row:
                    days[d.isoformat()] = row
                made += 1
            d += dt.timedelta(days=1)
        return self._cache(days=days)

    def test_bridge_returns_yfinance_shaped_frame(self):
        src = self._src(self._hist_cache())
        hist = src.history("0050")
        self.assertIsNotNone(hist)
        self.assertEqual(list(hist.columns), ["Close", "Adj Close", "Volume"])
        self.assertGreaterEqual(len(hist), 5)
        self.assertTrue(hist.attrs.get("finmind"))
        self.assertIsNone(hist.index.tz)                       # tz-naive，與既有 .date() 用法相容
        # 裁剪成最近 365 曆日（對齊 yfinance period="1y"）
        cutoff = (TODAY - dt.timedelta(days=365)).isoformat()
        self.assertGreaterEqual(hist.index[0].date().isoformat(), cutoff)

    def test_global_stale_disables_bridge(self):
        src = self._src(self._hist_cache(), now=TODAY + dt.timedelta(days=10))
        self.assertIsNone(src.history("0050"))
        self.assertEqual(src.summary()["history_bridge"]["gates"]["stale_global"], 1)

    def test_ramping_cache_blocks_old_listing_allows_young(self):
        cache = self._hist_cache(n_days=100)
        src = self._src(cache)
        self.assertIsNone(src.history("0050"))                  # 老上市＋快取成長期 → 降備援
        self.assertEqual(src.summary()["history_bridge"]["gates"]["ramping"], 1)
        self.assertIsNotNone(src.history("NEW1"))               # 新上市：快取短也准走橋接

    def test_code_stale_falls_back(self):
        cache = self._hist_cache(stop_0050_before=TODAY - dt.timedelta(days=12))
        src = self._src(cache)
        self.assertIsNone(src.history("0050"))                  # 停牌超過 CODE_FRESH_DAYS → 降備援
        self.assertEqual(src.summary()["history_bridge"]["gates"]["code_stale"], 1)
        self.assertIsNotNone(src.history("NEW1"))

    def test_missing_code_returns_none(self):
        src = self._src(self._hist_cache())
        self.assertIsNone(src.history("99999"))
        self.assertEqual(src.summary()["history_bridge"]["gates"]["insufficient_rows"], 1)

    def test_adj_fallback_counts(self):
        cache = self._hist_cache()
        last = max(cache.days)
        cache.days[last]["0050"][1] = None                      # 當日 PriceAdj 尚未取得（16:45 前）
        src = self._src(cache)
        hist = src.history("0050")
        self.assertIsNotNone(hist)
        self.assertEqual(hist["Adj Close"].iloc[-1], hist["Close"].iloc[-1])
        self.assertEqual(src.summary()["history_bridge"]["adj_fallback_rows"], 1)

    def test_observed_split_dates(self):
        # 拆分日：raw close 跳變（117.8→23.56 級），PriceAdj 已回溯還原（連續）→ 偵測到
        cache = self._cache(days={
            "2026-12-01": {"SP0": [117.8, 29.45, 10.0]},
            "2026-12-02": {"SP0": [30.0, 30.0, 10.0]},
        })
        cache.add_target_codes({"SP0"})
        src = fm.FinMindSource(codes={"SP0"}, cache=cache, now_fn=lambda: TODAY)
        self.assertEqual(src.observed_split_dates("SP0"), [dt.date(2026, 12, 2)])
        # 無拆分：raw 與 adj 同步微幅波動 → 空清單（不是 None）
        cache.days = {
            "2026-12-01": {"SP0": [29.0, 29.0, 10.0]},
            "2026-12-02": {"SP0": [29.5, 29.5, 10.0]},
        }
        src2 = fm.FinMindSource(codes={"SP0"}, cache=cache, now_fn=lambda: TODAY)
        self.assertEqual(src2.observed_split_dates("SP0"), [])
        # 代號不在快取 → None（＝沒有歷史可核對，與 yfinance 無 Stock Splits 欄位同語意）
        self.assertIsNone(src2.observed_split_dates("NOPE"))

    def test_zero_close_gap_not_a_split(self):
        # 垃圾 close=0 的缺日不得被誤報為拆分（2026-12-08 實測 00840B／009806／009807 曾誤報）
        cache = self._cache(days={
            "2026-01-02": {"00840B": [30.58, 29.22, 0.0]},
            "2026-01-05": {"00840B": [29.50, 29.50, 100.0]},
        })
        cache.add_target_codes({"00840B"})
        src = fm.FinMindSource(codes={"00840B"}, cache=cache, now_fn=lambda: TODAY)
        self.assertEqual(src.observed_split_dates("00840B"), [])


# ── 逐來源紀錄 ──────────────────────────────────────────────────────
class TestSourceLog(_Base):
    def test_yld_call_aggregate(self):
        fm.record_yld_call("0050", True, None)
        fm.record_yld_call("0056", False, "HTTP 500")
        s = fm.SOURCE_LOG["sources"]["finmind_yld_per_code"]
        self.assertEqual((s["calls"], s["fail"]), (2, 1))
        self.assertEqual(s["status"], "degraded")
        self.assertEqual(s["failures"][0]["code"], "0056")

    def test_record_source_has_time_and_reason(self):
        fm.record_source("twse_official_closes", status="fail", rows=0, reason="MI_INDEX 掛了")
        e = fm.SOURCE_LOG["sources"]["twse_official_closes"]
        self.assertEqual(e["status"], "fail")
        self.assertIn("fetched_at", e)
        self.assertEqual(e["reason"], "MI_INDEX 掛了")

    def test_day_summary_shape(self):
        cache = fm.PriceCache(os.path.join(self.tmp, "p.json"))
        src = fm.FinMindSource(evening=False, codes=set(), cache=cache)
        with redirect_stdout(io.StringIO()):
            src.refresh()
        s = src.summary()
        for k in ("mode", "sources", "finmind_calls", "token_present", "history_bridge"):
            self.assertIn(k, s)
        self.assertEqual(s["mode"], "day")
        self.assertEqual(s["sources"]["finmind_cache"]["days"], 0)


if __name__ == "__main__":
    unittest.main()