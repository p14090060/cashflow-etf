"""
scripts/daily_check.py
每日收盤後驗證 market.json 資料品質，有異常發 Telegram 通知。
自動修正：TWSE 官方新配息金額 vs 儲存 avg 差 >15% → 更新 dividend_info.json
"""
import ast, datetime, hashlib, json, math, os, re, ssl, sys, time, urllib.parse, urllib.request
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))
from json_safe import atomic_write_json, VALIDATORS, validate_pool_cache, DataInvalid, check_non_equity_status, check_non_equity_changes   # noqa: E402
import product_policy   # noqa: E402

# Windows 本機主控台常是 cp950，print() 遇到 emoji/特殊符號會 UnicodeEncodeError 整支腳本崩潰
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT        = Path(__file__).parent.parent
MARKET      = ROOT / "data" / "market.json"
DIV_INFO    = ROOT / "data" / "dividend_info.json"
DIV_CAL     = ROOT / "data" / "dividend_calendar.json"
KNOWN_CODES = ROOT / "data" / "known_codes.json"
DAILY_STATE = ROOT / "data" / "daily_state.json"

LAZY_WATCHLIST = {
    '0050','0056','006208',
    '00878','00919','00929','00940','00939',
    '00936','00930','00932',
    '00713','00701','00850','00757',
    '00646','00662',
    '00679B','00687B','00772B',
    '00403A',
}

TG_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


NOTIFY_FAILED = []      # 本次有通知沒送成 → 結束碼非零（fetch.yml 此步 continue-on-error：步驟失敗，但 job 不因此紅燈）


def notify(msg: str) -> bool:
    """送 Telegram；確認送達（API 回 ok=true）才回傳 True。未設定 secrets、HTTP／連線錯誤、逾時、API 失敗
    → False 並記入 NOTIFY_FAILED。錯誤訊息不含 token。"""
    print(f"[NOTIFY] {msg}")
    if not TG_TOKEN or not TG_CHAT_ID:
        print("[NOTIFY FAILED] 未設定 TELEGRAM_BOT_TOKEN／TELEGRAM_CHAT_ID，訊息未發送", file=sys.stderr)
        NOTIFY_FAILED.append("no-secrets")
        return False
    try:
        data = json.dumps({"chat_id": TG_CHAT_ID, "text": msg}).encode()
        req  = urllib.request.Request(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        if body.get("ok") is not True:
            raise RuntimeError(f"Telegram 回應失敗：{body.get('error_code')} {body.get('description')}")
    except Exception as e:
        print(f"[NOTIFY FAILED] {type(e).__name__}: {str(e).replace(TG_TOKEN, '***')}", file=sys.stderr)
        NOTIFY_FAILED.append(type(e).__name__)
        return False
    return True


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_json(path, obj):
    """原子寫入（依檔名套資料契約）；失敗原檔保留、例外往上丟。"""
    atomic_write_json(path, obj, validate=VALIDATORS.get(Path(path).name))


FETCH_ETF          = ROOT / "fetch_etf.py"
STALE_PENDING_DAYS = 90

ACTIVE_FLOW      = ROOT / "data" / "active_flow.json"
ACTIVE_MIN_ETFS  = 26    # 目前接 31 檔；本次實抓掉到 26 以下 = 約兩家投信的 adapter 壞了
                         # （少 3 檔以內由下面的 kept 檢查負責，這條是整批掛掉的後盾）
ACTIVE_STALE_ALL = 1     # 全部 ETF 的最新資料日都落後「最後交易日」超過這幾個交易日 → 整條抓取停擺
                         # 2026-12-12 owner 決定：1＝落後 2 個交易日以上才告警。
                         # ⚠ 不能用日曆天：週末／連假會讓週一盤前或 15:00 的 gap 變成 3～5 天，
                         #   門檻 1 就會天天誤報。正式比較用 TWSE FMTQIK 的真實交易日（見 _trading_lag）。
ACTIVE_STALE_ALL_FALLBACK = 4   # 交易日曆抓不到時退回舊的日曆天門檻（寧可晚 1~2 天，也不在假日誤報）
ACTIVE_STALE_ONE = 7     # 單一 ETF 資料日落後這麼多天 → 那家投信可能改版或擋我們
# 「本次抓不到（fetched=False）」而且資料已經舊了，性質跟「投信公告慢」完全不同：
# 前者是我們這邊回空，門檻要嚴很多。base 取的是最後一個交易日而不是今天，
# 放假不會把 lag 撐大，所以不必為了連假留寬容。
# 2026-10-02 用 git 回放 34 個 active_flow.json 版本校準：門檻 2/3/4 結果一模一樣
# （00996A 13 次、00997A 1 次），全是真的斷線，零誤報，取最寬的 4。
ACTIVE_DEAD_ONE  = 4
ACTIVE_NO_CHANGE = 21    # 資料日持續前進、卻這麼多天沒記錄到任何換股 → 值得看一眼。
                         # 主動式 ETF 三週不動有可能（富邦 00405A 就真的沒動），
                         # 所以這條是提醒不是錯誤；真正的 bug 由 anomaly 那條精準抓。

# ── 「落後幾個交易日」：TWSE FMTQIK 月度交易日 ─────────────────────
# 為什麼不用日曆天：base（twse_price_check_date）是最後一個有行情的交易日，newest 是
# 最新資料日；兩者之間夾週末或連假時，日曆天會多算 2~4 天。門檻改成 1 之後，
# 週一盤前／收盤後與連假後的第一個交易日都會天天誤報。這裡只數「真的有人交易」的日子。
FMTQIK_URL = "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK"
_FMTQIK_CACHE = {}


def _fmtqik_trading_days(year, month):
    """TWSE FMTQIK 該月有交易的日子（set[date]）；抓不到／格式不對回 None。"""
    key = (year, month)
    if key in _FMTQIK_CACHE:
        return _FMTQIK_CACHE[key]
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE          # 與 fetch_etf／fetch_active_etf 的 TWSE 連線一致
        req = urllib.request.Request(
            f"{FMTQIK_URL}?date={year}{month:02d}01&response=json",
            headers={"User-Agent": "Mozilla/5.0 (compatible; ETF-fetcher/1.0)"})
        with urllib.request.urlopen(req, timeout=15, context=ctx) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = payload.get("data")
        if payload.get("stat") != "OK" or not isinstance(rows, list) or not rows:
            raise ValueError("empty FMTQIK")
        out = set()
        for row in rows:
            try:
                y, m, d = (int(x) for x in str(row[0]).strip().split("/"))
                out.add(datetime.date(y + 1911, m, d))
            except (TypeError, ValueError):
                continue
        if not out:
            raise ValueError("no dates")
        _FMTQIK_CACHE[key] = out
        return out
    except Exception as e:
        print(f"[ACTIVE] 交易日曆讀取失敗（{year}-{month:02d}）：{type(e).__name__}",
              file=sys.stderr)
        _FMTQIK_CACHE[key] = None
        return None


def _trading_lag(newest, base):
    """newest → base 之間隔了幾個交易日（不含 newest、含 base）。
    例：newest=週五、base=下週一（中間週末）→ 1；base 當天就是 newest → 0。
    交易日曆抓不到回 None（呼叫端必須退回保守的舊門檻，不能因此誤報）。"""
    if base <= newest:
        return 0
    days = set()
    y, m = newest.year, newest.month
    while (y, m) <= (base.year, base.month):
        got = _fmtqik_trading_days(y, m)
        if got is None:
            return None
        days |= got
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    days.add(base)          # base 由 TWSE MI_INDEX 確認；FMTQIK 當天可能還沒更新
    return sum(1 for d in days if newest < d <= base)


HIST_STALE_LAG   = 2     # 歷史價落後幾個交易日才叫。落後 1 日是正常節奏：15:00 輪只有當日官方收盤，
                         # 歷史價要等當晚夜間輪。2026-12-24 以 59 版 _base.json 回放：2 只命中真的漏抓
                         # （12-12、12-21、12-23），正常日零誤報。2026-12-27 起 price_date 有官方收盤證據
                         # 時用官方收盤日（PO item 7 選 C），歷史價來源整批停住改看 fetch_sources 的
                         # FinMind 快取最後日（check_history_stale），門檻沿用。
HIST_STALE_MIN   = 10    # 至少幾檔同時落後才叫（單檔停牌／暫停交易不算來源停擺）
HIST_STALE_FALLBACK_DAYS = 4   # 交易日曆抓不到時的日曆天門檻（寧可晚叫，不在假日誤報）


def check_history_stale(base) -> list:
    """_base.json 的歷史價是否整批停住。

    5 日漲幅／RSI／均線／訊號都由歷史價計算；它停住時現價仍正常更新，畫面看不出異狀
    （2026-12-23：209 檔停在 12-21、過熱多標 90 檔，沒有任何提醒）。只通知，不改資料。

    2026-12-27 起（PO item 7 選 C）有官方收盤證據的檔 price_date＝官方收盤日（沒有官方收盤
    才退回歷史價來源最後日），逐檔 price_date 看不出歷史價來源的鮮度——整批停住改由
    fetch_sources 的 FinMind 快取最後日判斷（_finmind_cache_stale）；逐檔分組保留，
    覆蓋沒有官方證據的檔（無成交／報表沒有／上櫃官方來源失敗）。

    2026-12-28 起逐檔分組優先看 hist_date（歷史價來源真正的最後日）：橋接停用、改用 yfinance 而
    yfinance 也停住時，快取判斷不報，只有它看得到。舊資料沒有這欄就照舊看 price_date。
    """
    if not isinstance(base, dict):
        return []
    try:
        last = datetime.datetime.strptime(str(base.get("twse_price_check_date") or ""), "%Y%m%d").date()
    except ValueError:
        print("[HIST-STALE] 沒有最後交易日，本輪無法檢查歷史價是否落後", file=sys.stderr)
        return []
    issues = []
    groups = {}
    for e in base.get("etfs") or []:
        try:
            groups.setdefault(datetime.date.fromisoformat(str(e.get("hist_date") or e.get("price_date"))), []).append(e.get("code"))
        except ValueError:
            continue
    hit = {}
    for day, codes in groups.items():
        lag = _trading_lag(day, last)
        if (lag >= HIST_STALE_LAG) if lag is not None else ((last - day).days > HIST_STALE_FALLBACK_DAYS):
            hit[day] = codes
    n = sum(len(c) for c in hit.values())
    print(f"[HIST-STALE] 最後交易日 {last}，歷史價落後 {n} 檔（門檻 {HIST_STALE_MIN}）")
    if n >= HIST_STALE_MIN:
        main_day = max(hit, key=lambda d: len(hit[d]))
        issues.append(f"• {n} 檔歷史價落後（多數停在 {main_day}，最後交易日 {last}），"
                      f"5 日漲幅、RSI、均線與訊號可能不準；現價不受影響，請查夜間輪是否漏抓")
    cache_issues = _finmind_cache_stale(base, last)
    # 逐檔已經叫了就不再為同一件事多叫一則
    return issues or cache_issues


def _finmind_cache_stale(base, last):
    """FinMind 歷史價來源整批停住：fetch_sources 記的快取最後日落後最後交易日 ≥2 個交易日。

    price_date 改用官方收盤日優先後，逐檔 price_date 反映的是官方收盤日（現價也有官方收盤覆蓋），
    歷史價來源（FinMind 快取橋接）停住只能由快取最後日看到。gates.stale_global > 0 代表橋接整輪
    已停用（快取落後超過 GLOBAL_FRESH_DAYS），歷史價已降 yfinance 備援（fresh），不報。
    """
    src = base.get("fetch_sources")
    src = src if isinstance(src, dict) else {}
    cache = (src.get("sources") or {}).get("finmind_cache") if isinstance(src.get("sources"), dict) else None
    if not isinstance(cache, dict):
        return []
    try:
        cache_last = datetime.date.fromisoformat(str(cache.get("last_date") or ""))
    except ValueError:
        return []
    lag = _trading_lag(cache_last, last)
    if lag is not None:
        stale, lag_txt = lag >= HIST_STALE_LAG, f"落後 {lag} 個交易日"
    else:
        stale, lag_txt = (last - cache_last).days > HIST_STALE_FALLBACK_DAYS, \
                         f"落後 {(last - cache_last).days} 個日曆天（交易日曆不可用）"
    gates = src.get("history_bridge", {}).get("gates") if isinstance(src.get("history_bridge"), dict) else None
    try:
        bridge_off = int((gates or {}).get("stale_global") or 0) > 0
    except (TypeError, ValueError):
        bridge_off = False
    print(f"[HIST-STALE] FinMind 快取最後日 {cache_last}，{lag_txt}（閾值 {HIST_STALE_LAG}）"
          + ("；橋接已停用、降 yfinance，不報" if bridge_off else ""))
    if not stale or bridge_off:
        return []
    return [f"• FinMind 歷史價快取整批停住（停在 {cache_last}，最後交易日 {last}，{lag_txt}），"
            f"5 日漲幅、RSI、均線與訊號可能不準；現價不受影響，請查夜間輪是否漏抓"]


def _non_trading_today(mkt, today=None):
    """今天（台北）是否確定休市：週六日，或 market.json「今天寫的」且標 is_holiday。
    market.json 若是前一天留下的（例如週一 09:00 還是週末那份），不採它的 is_holiday，當交易日處理。"""
    if today is None:
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    if today.weekday() >= 5:
        return True
    return (mkt or {}).get("is_holiday") is True and str((mkt or {}).get("updated") or "")[:10] == today.isoformat()


def check_active_flow(today=None) -> list:
    """主動式 ETF 持股資料的健康檢查。

    fetch.yml 裡這個步驟是 continue-on-error，抓取整個失敗也不會讓 workflow 紅燈；
    加上 PCF 本來就有 1~2 天公告延遲，「數字沒動」看起來很正常——沒有這個檢查，
    投信改版或擋 IP 會完全靜默，只能等人察覺。這是本專案反覆出現的失效模式。
    """
    issues = []
    data = load(ACTIVE_FLOW)
    if not data:
        return ["• active_flow.json 讀取失敗或不存在"]

    from active_holdings_coverage import out_of_scope
    etfs = {c: e for c, e in (data.get("etfs") or {}).items() if not out_of_scope(c)}
    # 只算「本次真的抓到」的。輸出會保留抓不到的 ETF（fetched:false）避免它從畫面
    # 消失，所以 len(etfs) 只增不減——拿總數當警戒線的話，全部投信掛掉也不會叫。
    live = [c for c, e in etfs.items() if e.get("fetched") is not False]
    if len(live) < ACTIVE_MIN_ETFS:
        issues.append(f"• 主動式 ETF 本次只抓到 {len(live)} 檔（低於 {ACTIVE_MIN_ETFS}，"
                      f"檔案共 {len(etfs)} 檔），可能有投信 adapter 壞了")

    # 本次沒抓到、沿用舊資料的（fetch_active_etf 會標 fetched:false）
    # 門檻 3 是「一次掉一批」的訊號，單檔偶爾回空很常見（連假、投信晚公告）。
    # ⚠ 但單檔**一直**回空就是壞了，這條完全看不到：2026-09-28~10-02 的 00996A
    #   連續 18 次排程沒抓到，kept 始終是 1，所有監控全綠，是使用者自己發現的。
    #   那個缺口現在由下面的 ACTIVE_DEAD_ONE 補，這裡維持只管「一次掉一批」。
    kept = [c for c, e in etfs.items() if e.get("fetched") is False]
    mkt = load(MARKET) or {}
    # 2026-12-13 PO 核准：週末／休市日投信不出新 PCF，「本次沒抓到」是正常空窗，只記 log 不發 TG。
    #   真的壞掉（連續回空）仍由下面以「最後交易日」為基準的落後門檻負責，不受這條影響。
    if len(kept) >= 3 and _non_trading_today(mkt, today):
        print(f"[ACTIVE] 休市日 {len(kept)} 檔本次沒抓到（投信不出新 PCF，屬正常空窗，不通知）：{'、'.join(sorted(kept))}")
    elif len(kept) >= 3:
        issues.append(f"• 有 {len(kept)} 檔本次沒抓到，沿用舊資料：{'、'.join(sorted(kept))}")

    # **基準是最後一個交易日，不是日曆上的今天**。國定假日（如 2026-09-25 中秋）
    # 和週末不會有新的 PCF，用 today 比會在每個連假都誤報一次「資料停更」。
    # twse_price_check_date 由 fetch_etf.py 寫入，是 TWSE 實際有行情的那天。
    raw = str(mkt.get("twse_price_check_date") or "")
    try:
        base = datetime.datetime.strptime(raw, "%Y%m%d").date()
    except ValueError:
        base = datetime.date.today()      # 抓不到就退回今天，寧可誤報也不要漏報

    # 非股票狀態（00986D）：只有通過同一套嚴格判定才採信，落後監控改看官方真正的 as_of，
    # 不用舊股票 data_date；本輪沒取得（fetched:false）仍照一般失敗門檻告警
    non_equity = {}
    for code, e in etfs.items():
        if "non_equity_status" not in e and "non_equity_changes" not in e:
            continue
        try:
            day = str(data.get("updated") or "")[:10]
            if "non_equity_status" in e:
                check_non_equity_status("active_flow." + code, code, e["non_equity_status"], day)
            if "non_equity_changes" in e:
                check_non_equity_changes("active_flow." + code, code, e["non_equity_changes"], day)
            non_equity[code] = max(x for x in ((e.get("non_equity_status") or {}).get("as_of"),
                                               (e.get("non_equity_changes") or {}).get("to")) if x)
            if e.get("fetched") is True:
                print(f"[ACTIVE] {code} 官方非股票資料已取得（資料日 {non_equity[code]}），不適用股票 Flow")
        except DataInvalid as ex:
            issues.append(f"• {code} {e.get('name','')}：非股票狀態無法驗證，未採用（{ex}）")

    dates = {}
    for code, e in etfs.items():
        if code in non_equity:
            dates[code] = datetime.date.fromisoformat(non_equity[code])
            continue
        try:
            dates[code] = datetime.date.fromisoformat(str(e.get("data_date")))
        except (TypeError, ValueError):
            issues.append(f"• {code} {e.get('name','')}：沒有有效的資料日")

    if dates:
        newest = max(dates.values())
        lag = _trading_lag(newest, base)
        if lag is None:
            gap = (base - newest).days
            stale_all = gap > ACTIVE_STALE_ALL_FALLBACK
            print(f"[ACTIVE] 交易日曆不可用，全面停更檢查暫用日曆天門檻 "
                  f"{ACTIVE_STALE_ALL_FALLBACK}（gap={gap}）", file=sys.stderr)
        else:
            stale_all = lag > ACTIVE_STALE_ALL
        if stale_all:
            detail = (f"已 {gap} 天（交易日曆不可用）" if lag is None
                      else f"已落後 {lag} 個交易日")
            issues.append(f"• 主動式 ETF 全面停更：最新資料日 {newest}，"
                          f"距最後交易日 {base} {detail}")
        else:
            # 只有個別投信落後才逐檔列，否則全面停更時會洗版
            for code, d in sorted(dates.items(), key=lambda x: x[1]):
                lag = (base - d).days
                e = etfs[code]
                dead = e.get("fetched") is False
                limit = ACTIVE_DEAD_ONE if dead else ACTIVE_STALE_ONE
                if lag > limit:
                    issues.append(
                        f"• {code} {e.get('name','')}："
                        + (f"連續抓不到，資料停在 {d}（落後最後交易日 {lag} 天）"
                           if dead else
                           f"資料日 {d} 落後最後交易日 {lag} 天")
                        + f"（{e.get('issuer','')}投信）")

    # ── A. 不變量自檢：fetch_active_etf 算出「股數有差卻沒產出異動」 ──
    # 這是精準訊號，代表異動在寫檔前被程式吃掉了，不是投信沒動。
    # 2026-09-30 抓到的 00989A（一次 37 檔全美股）就是這種，當時所有監控都顯示健康。
    for code, e in sorted(etfs.items()):
        if e.get("anomaly"):
            issues.append(f"• 🐛 {code} {e.get('name','')}：{e['anomaly']}")

    # ── B. 廣角網：資料日一直前進，卻很久沒記錄到任何換股 ──
    # 用 first_seen 扣掉「才剛開始追蹤」的，否則新接的投信會整批誤報。
    for code, e in sorted(etfs.items()):
        if e.get("fetched") is False or code not in dates or code in non_equity:
            continue                      # 沒抓到的另有 kept 檢查負責；非股票部位沒有「換股」可言
        if (base - dates[code]).days > ACTIVE_STALE_ONE:
            continue                      # 資料本來就停更，上面已經報過
        try:
            seen = datetime.date.fromisoformat(str(e.get("first_seen"))[:10])
        except (TypeError, ValueError):
            continue                      # 沒有追蹤起點就無從判斷，寧可不報
        last = e.get("last_change_date")
        try:
            since = datetime.date.fromisoformat(str(last)[:10]) if last else seen
        except ValueError:
            since = seen
        quiet = (base - since).days
        if quiet > ACTIVE_NO_CHANGE:
            what = f"最後換股 {last}" if last else f"自 {seen} 開始追蹤以來從未換股"
            issues.append(f"• {code} {e.get('name','')}：{what}，已 {quiet} 天"
                          f"（資料日 {dates[code]} 仍正常更新，請確認不是又被吃掉）")
    return issues


PENDING_CHECK_LIMIT = 4          # D-068：每輪最多查證幾檔逾期待公告（公平輪替，其餘 deferred 下輪優先）
# D-068 R1（F3）：本輪提醒「要求」的送達回執 {daily_state 欄位: [代號]} 與承載它的訊息。
# 準備時不寫回執；只有該則訊息確認送達（notify 回 True）且回執可靠保存後，才啟動 REMIND_DAYS 去重。
ACK = {}
ACK_MESSAGE = [None]


def _now():
    return time.time()


def _apply_ack(state, ack, now=None):
    now = _now() if now is None else now
    for key, codes in ack.items():
        cur = state.get(key) if isinstance(state.get(key), dict) else {}
        cur.update({c: now for c in codes})
        state[key] = cur


def _pending_dates():
    """_YLD_PENDING 是 {代碼: "最後查證日"} 的 dict 字面值，直接從原始碼取出後用
    ast.literal_eval 解析（不 import fetch_etf，那支在 import 時就會打 TWSE API）。
    解析失敗就安靜跳過，寧可不提醒也不要誤報。"""
    try:
        src = FETCH_ETF.read_text(encoding="utf-8")
        m = re.search(r"_YLD_PENDING\s*=\s*(\{.*?\n\})", src, re.S)
        if not m:
            return []
        pending = ast.literal_eval(m.group(1))
        if not isinstance(pending, dict):
            return []                      # 還是舊的 set 格式，沒有日期可判
    except Exception as e:
        print(f"[WARN] _YLD_PENDING 解析失敗，跳過逾期檢查: {e}")
        return []
    return pending


def _conflict_sig(today, item):
    """同日同內容只通知一次：日期 × 1e8 ＋ 內容 hash 前 8 碼（存 daily_state 的數值欄位）。"""
    raw = "|".join(str(item.get(k)) for k in ("code", "chosen", "other", "chosen_source", "other_source",
                                               "mis_scale", "emega_scale"))
    h = int(hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8], 16)
    return int(today.strftime("%Y%m%d")) * 100_000_000 + h


# 2026-12-13 PO 定案的來源衝突：內容（代號、保留值、另一來源值、兩邊來源）完全一致才不再通知、只記 log。
#   任何一項變了（例如 SITCA 改報別的頻率、或人工值被改）就照常通知。
CONFLICT_ACKED = {
    ("0053", "不配息", "manual_confirmed", "年配", "sitca_etf_statement"):
        "PO 2026-12-13 定案不配息（受益人會議 2026-10-08 決議、2026-11-20 生效）；SITCA 月報尚未跟上",
}


def _conflict_acked(c):
    return CONFLICT_ACKED.get((c.get("code"), c.get("chosen"), c.get("chosen_source"),
                               c.get("other"), c.get("other_source")))


# 2026-12-13 PO 核准：同一天、同樣內容的異常行只發一次（手動重跑 fetch 不再整份重發）。
# 送達並保存回執後才算「已發過」（沿用 ACK 回執機制：直接模式 _apply_ack、延後模式 persist_ack），
# 沒送成或回執沒存到就照舊下輪重發（寧可重複也不壓掉）。內容一變（例如檔數不同）就是新的一行，照發。
NOTIFIED_LINE_KEY = "notified_line"
NOTIFIED_LINE_KEEP_DAYS = 3
_TZ8 = datetime.timezone(datetime.timedelta(hours=8))


def _line_key(line):
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:16]


def dedupe_today(items, state, now):
    """回 (今天還沒發過的行, 這些行的鍵)。now＝epoch 秒；「今天」以台北日期計。"""
    seen = state.get(NOTIFIED_LINE_KEY) if isinstance(state.get(NOTIFIED_LINE_KEY), dict) else {}
    today = datetime.datetime.fromtimestamp(now, _TZ8).date()
    fresh, keys = [], []
    for line in items:
        k = _line_key(line)
        t = seen.get(k)
        if isinstance(t, (int, float)) and datetime.datetime.fromtimestamp(t, _TZ8).date() == today:
            print(f"[DEDUP] 今天已送過同樣內容，不重發：{line}")
            continue
        if k not in keys:
            fresh.append(line)
            keys.append(k)
    return fresh, keys


def prune_notified(state, now):
    seen = state.get(NOTIFIED_LINE_KEY)
    if not isinstance(seen, dict):
        return
    floor = now - NOTIFIED_LINE_KEEP_DAYS * 86400
    state[NOTIFIED_LINE_KEY] = {k: t for k, t in seen.items() if isinstance(t, (int, float)) and t >= floor}


def yield_alert(e):
    """殖利率 >20% 防呆（15% 以上有合法高息 ETF）。有 yld_trailing（近一年實際）就看它，沒有才看 yld。"""
    code, name = e.get("code", ""), e.get("name", e.get("code", ""))
    trailing = e.get("yld_trailing")
    if isinstance(trailing, (int, float)) and not isinstance(trailing, bool):
        return f"• {code} {name}：殖利率 {trailing}% 異常（>20%，近一年實際）" if trailing > 20 else None
    yld = e.get("yld") or 0
    return f"• {code} {name}：殖利率 {yld}% 異常（>20%）" if yld > 20 else None


def check_source_conflicts(base, state, today):
    """第 3 批：配息頻率／規模兩來源不一致 → TG 通知（只提醒，不覆蓋資料）。

    fetch_etf 把衝突寫在 _base.json 的 fetch_sources.frequency_policy.conflicts／aum_conflicts；
    這裡只讀、不修資料。同一天同一個衝突只通知一次（daily_state.source_conflict 存簽章）。
    回傳 (要顯示的行, {代號: 簽章})。
    """
    src = (base or {}).get("fetch_sources") if isinstance(base, dict) else None
    if not isinstance(src, dict):
        return [], {}
    seen = state.get("source_conflict") if isinstance(state.get("source_conflict"), dict) else {}
    lines, sigs = [], {}
    fp = src.get("frequency_policy") if isinstance(src.get("frequency_policy"), dict) else {}
    for c in (fp.get("conflicts") or [])[:10]:
        if not isinstance(c, dict) or not isinstance(c.get("code"), str):
            continue
        why = _conflict_acked(c)
        if why:
            print("[CONFLICT] %s %s vs %s（%s）已定案，不通知：%s" % (c["code"], c.get("chosen"), c.get("other"),
                                                              c.get("other_source"), why))
            continue
        sig = _conflict_sig(today, c)
        if seen.get(c["code"]) == sig:
            continue
        lines.append("• 配息頻率 %s %s：保留 %s（%s）；另有 %s（%s）不一致 → 未覆蓋，請人工確認"
                     % (c["code"], c.get("name", ""), c.get("chosen"), c.get("chosen_source"),
                        c.get("other"), c.get("other_source")))
        sigs[c["code"]] = sig
    # 規模兩來源差異：網站固定採 MIS、不會被覆蓋，PO 2026-12-14 決定只記 log、不發 TG
    for c in (src.get("aum_conflicts") or [])[:10]:
        if not isinstance(c, dict) or not isinstance(c.get("code"), str):
            continue
        print("[AUM-CONFLICT] 規模 %s：MIS %.1f 億 vs 兆豐 emega %.1f 億（差 %.2f%%）→ 保留 MIS、未覆蓋（只記 log）"
              % (c["code"], c.get("mis_scale", 0) / 1e8, c.get("emega_scale", 0) / 1e8, c.get("diff_pct", 0)))
    return lines, sigs


def check_stale_pending(info_map=None, cal_map=None, state=None, today=None, otc_codes=None, otc_checks=None):
    """_YLD_PENDING 是人工維護的清單（2026-09-23 就發現有 8 支滿 1 歲、最久 2.2 年沒人回頭查）。
    所有待公告都依額度輪替查證；STALE_PENDING_DAYS 只控制未解提醒，不延後查證。
    D-068：先用既有可信的 TWSE 配息日曆（dividend_calendar.json）查證：
    - 有效同檔官方公告（除息日在上次查證之後、TWSE 官方金額 > 0）→ 在 dividend_info 寫入 pending_resolution
      （綁定同一段 pending_since），fetch 之後也不會被靜態清單蓋回；不試算、不改殖利率、不宣稱已發放。
    - 仍無／只有非官方金額／資料壞掉 → 保留待公告，附本輪查證結果提醒；同一檔「確認送達後」REMIND_DAYS 天內不重複催
      （R1：這裡只讀 pending_notified 回執，不寫；送達回執由 _apply_ack 在送達＋保存後寫入）。
    - 每輪最多 PENDING_CHECK_LIMIT 檔，依上次查證時間由舊到新；超出的 deferred（不當成已查無、不提醒、不記查證時間）。
    回傳 (提醒行, 已解除代號, 說明行, deferred 代號)。state 只放 {代號: epoch 秒數}（daily_state 數值契約）。"""
    import official_frequency
    pending = _pending_dates()
    if not isinstance(pending, dict):
        return [], [], [], []                    # 還是舊的 set 格式，沒有日期可判
    info_map = info_map if info_map is not None else {}
    cal_map = cal_map or {}
    state = state if state is not None else {}
    today = today or datetime.date.today()
    otc_codes = set(otc_codes or ())
    otc_checks = otc_checks or {}
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
    rech = {c: v for c, v in (state.get("pending_recheck") or {}).items() if isinstance(c, str) and num(v)}
    notif = {c: v for c, v in (state.get("pending_notified") or {}).items() if isinstance(c, str) and num(v)}
    now = time.time()
    stale = []
    for code, checked in pending.items():
        try:
            since = datetime.date.fromisoformat(str(checked))
        except ValueError:
            continue
        days = (today - since).days
        if days < 0:
            continue
        if official_frequency.pending_resolution_problem(code, info_map.get(code), since.isoformat()) is None:
            continue                             # 這段待公告已有有效官方公告解除紀錄
        stale.append((code, since, days))
    stale.sort(key=lambda x: (rech.get(x[0], 0), -x[2], x[0]))
    out, resolved, notes, deferred = [], [], [], []
    for i, (code, since, days) in enumerate(stale):
        if i >= PENDING_CHECK_LIMIT:
            deferred.append(code)
            continue
        if code in otc_codes:
            entry = cal_map.get(code)
            record = official_frequency.tpex_pending_resolution(code, entry, since.isoformat())
            if record is not None:
                meta = dict(info_map.get(code) or {})
                meta["name"] = entry["name"]      # 同代號、已核官方簡稱，避免舊暱稱破壞證據讀回
                meta["pending_resolution"] = record
                info_map[code] = meta
                rech[code] = now
                resolved.append(code)
                notes.append(f"• {code}：已核到 TPEx 官方配息公告（除息 {record['ex_dividend_date']}、每單位 {record['amount']}），"
                             "解除待公告（以發布核驗後為準；未宣稱已發放、殖利率未改）")
                continue
            result = otc_checks.get(code, {"status": "queued", "detail": "TPEx 查證尚未排到"})
            if result["status"] != "queued":
                rech[code] = now
            if result["status"] not in ("no_record", "zero_record"):
                print(f"[PENDING-TPEX] {code} {result['status']}：未取得可解除紀錄，不提醒PO代查")
                if result["status"] == "queued":
                    deferred.append(code)
                continue
            if days > STALE_PENDING_DAYS and now - notif.get(code, 0) >= REMIND_DAYS * 86400:
                ACK.setdefault("pending_notified", []).append(code)
                out.append((days, f"• {code}：已 {days} 天未人工複查（上次 {since}）；"
                            f"本輪已自動核對TPEx同基金身分及歷史清單：{result['detail']}"))
            continue
        status, detail = official_frequency.pending_announcement(code, since, cal_map.get(code))
        source = "TWSE 配息日曆（dividend_calendar.json）"
        if status != "announced":
            # 10/26 補修：日曆只含未來除息，已除息的公告會漏 → 同一輪再查 TWSE 逐檔歷史配息清單（同一額度內）
            hstatus, hdetail = official_frequency.twse_history_announcement(code, since)
            print("[PENDING-HISTORY] %s since %s → %s %s" % (code, since, hstatus, hdetail))
            if hstatus == "announced":
                status, detail, source = hstatus, hdetail, official_frequency.HISTORY_SOURCE
            elif hstatus == "error":
                rech[code] = now
                print("[PENDING-RECHECK] %s 歷史清單暫時失敗：本輪不算查完、不提醒（下輪重試）" % code)
                continue
            else:
                detail = "%s；%s" % (detail, hdetail)
        rech[code] = now
        print("[PENDING-RECHECK] %s since %s → %s %s" % (code, since, status, detail))
        if status == "announced":
            meta = dict(info_map.get(code) or {})
            meta.setdefault("name", (cal_map.get(code) or {}).get("name", code))
            meta["pending_resolution"] = dict(detail, status="announced", code=code, pending_since=since.isoformat(),
                                              source=source,
                                              checked_at=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat())
            info_map[code] = meta
            resolved.append(code)
            notes.append(f"• {code}：已核到 TWSE 官方配息公告（除息 {detail['ex_dividend_date']}、每單位 {detail['amount']}），"
                         f"解除待公告（以發布核驗後為準；未宣稱已發放、殖利率未改）")
            continue
        if days <= STALE_PENDING_DAYS:
            continue                             # 尚未逾提醒門檻：已查證，但不催 PO
        if now - notif.get(code, 0) < REMIND_DAYS * 86400:
            continue                             # 已確認送達過，REMIND_DAYS 天內不重複催
        ACK.setdefault("pending_notified", []).append(code)
        out.append((days, f"• {code}：已 {days} 天未人工複查（上次 {since}）；本輪已自動核對 TWSE 官方配息日曆與逐檔歷史配息清單：{detail}"))
    if deferred:
        print("[PENDING-RECHECK] deferred（查證額度已用完，下輪優先）：" + ",".join(deferred))
    state["pending_recheck"], state["pending_notified"] = rech, notif
    out.sort(reverse=True)
    return [t for _, t in out], resolved, notes, deferred


def check_new_in_top100(etfs: list) -> list:
    top100 = sorted(
        [e for e in etfs if (e.get("cur_vol") or 0) > 0 and e.get("price", 0) > 0],
        key=lambda e: e.get("heat") or 0,   # D-047：歷史不足 ETF 的熱度是 null（資料不改），排序時當 0，不讓 None 比較崩潰
        reverse=True,
    )[:100]
    current_codes = {e["code"] for e in top100}

    try:
        with open(KNOWN_CODES, encoding="utf-8") as f:
            known = set(json.load(f))
    except Exception:
        known = None

    save_json(KNOWN_CODES, sorted(current_codes))

    if known is None:
        print("[INFO] known_codes.json 初始化完成，下次執行才開始偵測新進")
        return []

    new_codes = current_codes - known
    code_map  = {e["code"]: e for e in top100}
    return [code_map[c] for c in new_codes if c in code_map]


# ── CLOSE_TOP100_RECOVERY（2026-11-12）：收盤成交量前 100 名（＝網站排行，scripts/close_top100.py）全部查缺值 ──
# 取代上面 heat 排序、只看新進、首次初始化跳過的舊名單（check_new_in_top100 留作舊流程對照，不再呼叫）。
# daily_state 數值契約：close_top100_rank {代號: 名次}；close_top100_meta {trade_day: YYYYMMDD, checked_at, size, origin(1 market/2 base),
#   waiting}；close_top100_sha {0..4: 來源檔 sha256 分段}；top100_issue_kind {代號: 位元}；top100_issue_day {代號: 上次計輪交易日}；
#   top100_issue_first／top100_issue_rounds／top100_issue_notified（同 D-071：≥3 輪、跨 24h、送達後 14 天冷卻）。
# 一個交易日最多計一輪（同快照、同日重跑都不增輪）；收盤未確認／休市／不完整 → 不計、不記為查核成功。
# 政策未知交給 recover_policies（本輪已以榜內優先）、歷史不足交給 update_history_state、上櫃殖利率交給 check_unverified_otc_yields，
# 各自有門檻；這裡只計「沒有自動來源可查」的缺口（覆蓋不足）與上櫃官方已完成判讀仍查無的殖利率。
TOP_POLICY, TOP_YIELD, TOP_RETURN = 1, 2, 4
TOP_KIND_TEXT = {TOP_POLICY: "配息政策不明", TOP_YIELD: "殖利率依據（官方配息金額／日期）缺", TOP_RETURN: "近1年報酬缺（非新上市、非已知歷史不足）"}
TOP_KEYS = ("top100_issue_kind", "top100_issue_day", "top100_issue_first", "top100_issue_rounds", "top100_issue_notified")


def _day_int(iso):
    return int(iso.replace("-", ""))


def record_close_board(state, board, now):
    """保存可追溯紀錄；回傳 True＝這是新的交易日（可計輪）。同交易日重跑不覆寫第一份紀錄。"""
    import close_top100
    meta = _num_map(state.get("close_top100_meta"))
    if meta.get("trade_day") == _day_int(board["trade_day"]):
        return False
    state["close_top100_rank"] = {c: i + 1 for i, c in enumerate(board["codes"])}
    state["close_top100_meta"] = {"trade_day": _day_int(board["trade_day"]), "checked_at": now, "size": board["size"],
                                  "origin": 1 if board["origin"] == "market" else 2, "waiting": len(board["waiting"])}
    state["close_top100_sha"] = close_top100.digest_ints(board["source_sha256"] or "0" * 64)
    return True


def unit_pending(e, market):
    """2026-11-23：已核官方事件（price_unit.EVENTS，目前只有 00662）且 json_safe 原嚴格契約有效的「單位待確認」→ True。
    market＝這一列實際來自 market.json（True）或 _base.json（False），由呼叫端依來源指定，不從欄位猜；
    契約無效（壞狀態、非 null 指標、壞斷點）或非事件代號 → False，照原規則警報。"""
    import json_safe, price_unit
    code = e.get("code") if isinstance(e, dict) else None
    if not price_unit.event_active(code) or e.get("price_unit_status") != json_safe.PRICE_UNIT_UNVERIFIED:
        return False
    try:
        json_safe._check_price_unit(code, e, market)
    except json_safe.DataInvalid:
        return False
    return True


def top100_issues(board, rows, info_map, cal_map, recovery, yield_checks, today, base_codes=frozenset()):
    """榜內每檔的缺值位元與說明。正常狀態（新上市未滿一年、已確認不配息、本期不分配、已公告日期金額未定、待公告）不算。
    base_codes：rows 中來自 _base.json 的代號（其餘來自 market.json）；board["rows"] 依 board["origin"]。"""
    import official_frequency
    out = {}
    for code in board["codes"]:
        e = rows.get(code) or board["rows"][code]
        e_market = (code not in base_codes) if code in rows else board.get("origin") != "base"
        meta = info_map.get(code)
        freq = official_frequency.known_policy(code, meta) or e.get("div_freq") or e.get("div_frequency")
        bits, why = 0, []
        if freq in official_frequency.UNKNOWN:
            bits |= TOP_POLICY
            why.append("政策：" + official_frequency.STATUS_TEXT.get(recovery["status"].get(code), "本輪未列入查證")
                       + ("；" + recovery["detail"][code] if recovery["detail"].get(code) else ""))
        yld = e.get("yld")
        if not (isinstance(yld, (int, float)) and yld > 0) and freq not in official_frequency.UNKNOWN + ("不配息",) \
                and not e.get("new_listing") and not e.get("yld_pending"):
            note, _ = no_distribution_note(code, meta, cal_map.get(code), today)
            yc = (yield_checks.get(code) or {}).get("status")
            if note is None and yc not in ("positive", "future", "zero_record", "amount_pending", "error", "queued"):
                bits |= TOP_YIELD
                why.append("殖利率：" + ((yield_checks[code].get("detail") or "上櫃官方查證查無") if yc == "no_record"
                                       else "上市殖利率沒有已支援的自動官方來源（覆蓋不足，不是官方查無）"))
        if e.get("ret1y") is None and not e.get("new_listing") and not _hist_insufficient(e):
            if unit_pending(e, e_market):
                print("[TOP100] %s 報酬缺值：價格單位待確認（斷點 %s），依已審政策如實 null，不列覆蓋不足"
                      % (code, e.get("price_unit_break")))
            else:
                bits |= TOP_RETURN
                why.append("報酬：沒有自動查證來源（覆蓋不足）")
        if bits:
            out[code] = (bits, why)
    return out


def update_top100_state(state, board, issues, new_day, now):
    """跨輪狀態；只在新交易日計輪。政策位元由 D-071 門檻處理，這裡不重複計輪。回傳達門檻代號。"""
    st = {k: _num_map(state.get(k)) for k in TOP_KEYS}
    tracked = {c for c, (bits, _) in issues.items() if bits & ~TOP_POLICY}
    for k in TOP_KEYS:
        st[k] = {c: v for c, v in st[k].items() if c in tracked}          # 已恢復或離榜者清除，不再重報
    day = _day_int(board["trade_day"])
    for c in sorted(tracked):
        bits = issues[c][0] & ~TOP_POLICY
        if st["top100_issue_kind"].get(c) not in (None, bits):
            for k in TOP_KEYS[1:4]:
                st[k].pop(c, None)                                         # 缺口種類變了：重新起算
        st["top100_issue_kind"][c] = bits
        if new_day and st["top100_issue_day"].get(c, 0) < day:
            st["top100_issue_day"][c] = day
            st["top100_issue_first"].setdefault(c, now)
            st["top100_issue_rounds"][c] = st["top100_issue_rounds"].get(c, 0) + 1
    state.update(st)
    due = [c for c in tracked if st["top100_issue_rounds"].get(c, 0) >= POLICY_HELP_ROUNDS
           and now - st["top100_issue_first"].get(c, now) >= POLICY_HELP_SECONDS
           and now - st["top100_issue_notified"].get(c, 0) >= POLICY_REMIND_DAYS * 86400]
    return sorted(due, key=lambda c: (board["codes"].index(c), c))


def top100_help_lines(due, board, issues, rows, state):
    if not due:
        return []
    out = ["🔎 收盤成交量前 100 名缺值，自動查證已跨 %d 個交易日、24 小時以上仍未解（%d 檔）" % (POLICY_HELP_ROUNDS, len(due)),
           "交易日 %s 收盤榜（與網站排行同規則）。各檔列實際查過的來源與結果；「覆蓋不足」指本系統沒有該項的自動官方來源，"
           "不是宣稱所有官方都查無，也不是要求你代查。" % board["trade_day"]]
    for c in due:
        e = rows.get(c) or board["rows"][c]
        keep = "現存：配息頻率 %s、殖利率 %s、近1年報酬 %s" % (e.get("div_freq") or e.get("div_frequency") or "不明",
                                                       e.get("yld"), e.get("ret1y"))
        bits = issues[c][0] & ~TOP_POLICY
        out.append("• 第 %d 名 %s %s：缺 %s；%s；%s（%d 輪）" % (
            board["codes"].index(c) + 1, c, e.get("name", ""), "、".join(t for b, t in TOP_KIND_TEXT.items() if bits & b),
            "；".join(w for w in issues[c][1] if not w.startswith("政策：")), keep, state["top100_issue_rounds"][c]))
    ACK.setdefault("top100_issue_notified", []).extend(due)
    return out


NO_DIST = "no_distribution_this_period"


def _twse_announcement_ok(url, code: str, announced: datetime.date) -> bool:
    """TWSE e添富公告網址精確驗證：https、www.twse.com.tw、/zh/ETFortune/announcement、無 fragment，
    query 的 fund 與 date 各只有一個值，fund＝代號、date＝公告日（YYYYMMDD）。"""
    if not isinstance(url, str) or not url:
        return False
    try:
        u = urllib.parse.urlsplit(url)
        q = urllib.parse.parse_qs(u.query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return False
    return (u.scheme == "https" and u.netloc == "www.twse.com.tw" and u.path == "/zh/ETFortune/announcement"
            and not u.fragment and q.get("fund") == [code] and q.get("date") == [announced.strftime("%Y%m%d")])


def no_distribution_note(code: str, info: dict, cal: dict, today: datetime.date, paid_events=()):
    """官方確認「本期收益不分配」紀錄（dividend_info.json 的 distribution_status）。
    回傳 (說明文字, None)＝有效；(None, 原因)＝有紀錄但不能採用（缺值警報照報並附原因）；(None, None)＝沒有紀錄。
    只認格式完整、代號一致、TWSE 公告來源、評價日≤公告日≤今天、在有效期內的紀錄；
    有效期不得跨過下一次收益評價日（每年 9 月最後日曆日，即 9/30），到期就回復原缺值診斷。
    之後若出現實際配息（配息日曆有除息日晚於評價日、金額 > 0），舊的不分配紀錄不再採用。
    paid_events：已核驗、已除息的事件（[{"ex_date","amount"}]）。日曆只留未來除息日，除息隔天那筆就消失，
    評價間隔不等的基金（例 7 月／11 月配息）沒有這份證據，舊紀錄會在除息後又變回有效。"""
    st = (info or {}).get("distribution_status")
    if st is None:
        return None, None
    import official_frequency
    problem = official_frequency.distribution_status_problem(code, st)
    if problem:
        return None, problem
    if not isinstance(st, dict) or st.get("status") != NO_DIST:
        return None, "不分配紀錄格式不符"
    if st.get("code") != code:
        return None, f"不分配紀錄代號 {st.get('code')!r} 與 {code} 不符"
    try:
        val, ann, until = (datetime.date.fromisoformat(st.get(k)) for k in ("valuation_date", "announced_date", "valid_until"))
    except (TypeError, ValueError):
        return None, "不分配紀錄日期不合法"
    src = st.get("source")
    if not (isinstance(src, dict) and isinstance(src.get("name"), str) and src["name"].strip()
            and _twse_announcement_ok(src.get("url"), code, ann)):
        return None, "不分配紀錄缺少官方來源"
    if not (val <= ann <= val + datetime.timedelta(days=31)):
        return None, "不分配紀錄公告日與評價日不合理"
    if not (ann <= until < datetime.date(val.year + 1, 9, 30)):
        return None, "不分配紀錄有效期跨過下一次收益評價"
    if today < ann:
        return None, "不分配紀錄尚未生效（公告日在未來）"
    if today > until:
        return None, f"不分配紀錄已於 {until} 到期"
    if cal is not None:
        if not isinstance(cal, dict):
            return None, "配息日曆格式不合法，不採用不分配紀錄"
        try:
            ex = datetime.date.fromisoformat(cal.get("ex_dividend_date"))
        except (TypeError, ValueError):
            return None, "配息日曆日期無法比較，不採用不分配紀錄"
        if ex > val:
            amt = cal.get("amount")
            # 只有有限、非負的真數字才判斷；null／缺欄位／字串／bool／NaN／Infinity／負數 → 未知，不當 0
            if isinstance(amt, bool) or not isinstance(amt, (int, float)) or not math.isfinite(amt) or amt < 0:
                return None, f"{ex} 配息金額無法確認（{amt!r}），不採用不分配紀錄"
            if amt > 0:
                return None, f"已有 {ex} 實際配息，不分配紀錄不再適用"
    for ev in paid_events:
        if val < datetime.date.fromisoformat(ev["ex_date"]) <= today and float(ev["amount"]) > 0:
            return None, f"已有 {ev['ex_date']} 實際配息，不分配紀錄不再適用"
    return f"本期不分配（評價日 {val}）", None


# ── ETF 資格 60 天查核（D-013／D-014）──
# fetch_etf.py 每次都向官方 ISIN（上市＋上櫃）查核：完整成功時列出的 ETF seen 更新為當天（＝查核成功，不通知）。
# 這裡只處理「距最後一次成功官方確認已滿 60 天」的檔：附上**本輪** fetch 的官方查核摘要（來源、時間、兩市場結果）通知 PO。
# 摘要必須屬於本輪執行（run 相同）且對應目前的證據／排除清單內容（SHA256 相同）；缺失／過期／損壞 → 不發資格 TG、
# 不宣稱已查核，以非零結束交給既有失敗監控。行情與資料池不受影響。同一檔同一狀態 14 天內不重複；送達後才記 notified。
# 自動登錄的 ETN（excluded_products.json notify_pending=true）：送達才清除，失敗留待下輪重送。
REMIND_DAYS = 14
_STATE_TEXT = {
    "absent":      "官方 ISIN 本輪完整查核未列出此檔（不推定下市，需 PO 判斷是否不再收錄）",
    "source_fail": "官方 ISIN 本輪查核不完整（來源失敗），工程端無法確認",
}
ELIG_FAILED = []        # 資格查核無法完成（摘要無效等）→ 結束碼非零


def _check_report_path():
    import tempfile
    return os.environ.get("ETF_POOL_CHECK_REPORT") or os.path.join(tempfile.gettempdir(), "etf_pool_check.json")


def _run_id():
    if os.environ.get("GITHUB_RUN_ID"):
        return "%s-%s" % (os.environ["GITHUB_RUN_ID"], os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    return os.environ.get("ETF_RUN_ID") or None


def _sha256_file(path):
    import hashlib
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def load_check_report():
    """回傳 (摘要, None) 或 (None, 無效原因)。只接受本輪 fetch 寫出、且證據／排除清單內容與現在相同的摘要。"""
    run = _run_id()
    if not run:
        return None, "沒有本輪執行識別（GITHUB_RUN_ID／ETF_RUN_ID）"
    try:
        rep = json.load(open(_check_report_path(), encoding="utf-8"))
    except FileNotFoundError:
        return None, "本輪 fetch 沒有產生查核摘要"
    except Exception as e:
        return None, f"查核摘要損壞（{type(e).__name__}）"
    if not isinstance(rep, dict) or not isinstance(rep.get("markets"), dict) or not isinstance(rep.get("full"), bool) \
            or not isinstance(rep.get("checked_at"), str):
        return None, "查核摘要格式不符"
    if rep.get("run") != run:
        return None, f"查核摘要不是本輪執行（摘要 {rep.get('run')}、本輪 {run}）"
    if rep.get("evidence_sha256") != _sha256_file(product_policy.EVIDENCE_FILE) \
            or rep.get("excluded_sha256") != _sha256_file(product_policy.POLICY_FILE):
        return None, "查核摘要與目前的證據／排除清單內容不符"
    return rep, None


def _published_excluded():
    """已正式發布（HEAD）的排除清單代號；讀不到 → 空集合（訊息就不宣稱已生效）。"""
    import subprocess
    repo = Path(product_policy.POLICY_FILE).resolve().parent.parent
    r = subprocess.run(["git", "-C", str(repo), "show", "HEAD:data/excluded_products.json"], capture_output=True)
    try:
        return set(json.loads(r.stdout.decode("utf-8"))["products"]) if r.returncode == 0 else set()
    except Exception:
        return set()


def _pool_cache_is_v2_record():
    """D-056：etf_pool_cache.json 仍是 D-055 v2 完整性記錄（沒有 ISIN 區段／CFI）→ 尚未初始化資格證據（不是損壞）。"""
    try:
        obj = json.load(open(product_policy.EVIDENCE_FILE, encoding="utf-8"))
    except Exception:
        return False
    return isinstance(obj, dict) and obj.get("format") == "etf-pool-cache/v2"


def check_eligibility(today=None):
    """回傳 True＝沒有需要通知或通知已送達；False＝通知沒送成（不記錄，下輪重送）或查核摘要無效（不發資格 TG）。"""
    tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    today = today or tw.date()
    try:
        rows = None if _pool_cache_is_v2_record() else product_policy.read_evidence_file()
        pol = product_policy.load_policy()
    except product_policy.PolicyError as e:
        return notify(f"🚨 ETF 資格證據或排除清單無法讀取（fail-closed，行情不會用它放行）：{e}")
    listed = set(pol["products"])
    lines, touched, etn_sent = [], [], []
    pending = sorted(c for c, r in pol["products"].items() if r.get("notify_pending") is True)
    if pending:
        published = _published_excluded()
        for c in pending:
            r = pol["products"][c]
            state = "已正式發布生效" if c in published else "已登錄，隨本輪資料發布後生效（發布前尚未生效）"
            lines.append(f"• {c} {r['name']}：{r['reason']}（{r['source']}，{r['confirmed']}），依政策排除（D-004）—{state}")
            etn_sent.append(c)
    overdue = [r for r in (rows or []) if not product_policy.exclusion_reason(r["code"], listed)
               and product_policy.eligibility_status(r, today) == "overdue"]
    rep, why = load_check_report() if (overdue or rows is None) else (None, None)
    head = None
    if overdue and rep is None:
        print(f"::error::[ELIG] {len(overdue)} 檔滿 60 天未確認，但{why}；不發資格通知、不宣稱已查核", file=sys.stderr)
        ELIG_FAILED.append(why)
    elif rep is not None:
        head = f"查核來源：{rep.get('source', 'TWSE ISIN')}；本輪時間 {rep['checked_at']}；結果 {rep['markets']}"
        if rep.get("init_missing"):
            lines.append(f"• 首次資格證據未涵蓋現有 {len(rep['init_missing'])} 檔一般 ETF，未發布：{rep['init_missing'][:20]}")
        for r in overdue:
            state = "absent" if rep["full"] else "source_fail"
            prev = r.get("notified", "")
            if prev.startswith(state + ":"):
                try:
                    if (today - datetime.date.fromisoformat(prev.split(":", 1)[1])).days < REMIND_DAYS:
                        continue
                except ValueError:
                    pass
            lines.append(f"• {r['code']} {r['name']}：最後官方確認 {r['seen']}"
                         f"{'；完整查核缺席起 ' + r['absent_since'] if r.get('absent_since') else ''}；{_STATE_TEXT[state]}")
            touched.append((r, state))
    if rows is None:
        print("[ELIG] etf_pool_cache.json 尚未初始化為新格式資格證據，略過 60 天查核")
    if not lines:
        print("[ELIG] 沒有需要通知的資格查核結果")
        return not ELIG_FAILED
    text = "🔎 ETF 資格查核" + ("（本輪已先查官方來源，仍需 PO 知悉／判斷）\n" + head if head else "") + "\n" + "\n".join(lines) \
        + "\n行情照常更新；一般 ETF 只有 PO 明確批准才會移除。"
    ok = notify(text)
    if ok and touched:
        for r, state in touched:
            r["notified"] = f"{state}:{today.isoformat()}"
        try:
            atomic_write_json(product_policy.EVIDENCE_FILE, rows, validate=validate_pool_cache)
        except Exception as e:
            print(f"[ELIG] 通知已送達，但 notified 寫入失敗（下次可能重送）：{e}", file=sys.stderr)
    if ok and etn_sent:
        for c in etn_sent:
            pol["products"][c].pop("notify_pending", None)
        try:
            atomic_write_json(product_policy.POLICY_FILE, pol, validate=VALIDATORS["excluded_products.json"])
        except Exception as e:
            print(f"[ELIG] 通知已送達，但 notify_pending 清除失敗（下次可能重送）：{e}", file=sys.stderr)
    return ok and not ELIG_FAILED


# ── D-071（安全版整合）：配息政策缺值自動查證的跨輪狀態與求助門檻（取代 D-068 R1 F4 的 frequency_unresolved 摘要，
#    單一流程、不重複通知）。daily_state 只放 {欄位: {代號: 數值}}（json_safe.validate_daily_state）：
#   frequency_recovery 上次 TWSE 逐檔查詢 epoch；policy_status 狀態碼（official_frequency.QUEUED…NO_RESULT）；
#   policy_first 第一次「完成判讀仍無解」epoch；policy_rounds 完成判讀仍無解的輪數；policy_notified 求助確認送達 epoch。
POLICY_HELP_ROUNDS  = 3
POLICY_HELP_SECONDS = 24 * 3600
POLICY_REMIND_DAYS  = 14
POLICY_HELP_MAX     = 15
POLICY_KEYS = ("frequency_recovery", "policy_status", "policy_first", "policy_rounds", "policy_notified", "policy_round_day")


def _num_map(v):
    return {c: x for c, x in (v or {}).items() if isinstance(c, str) and isinstance(x, (int, float))
            and not isinstance(x, bool) and math.isfinite(x)} if isinstance(v, dict) else {}


def update_policy_state(state, result, now, day_codes=(), round_day=None):
    """依本輪查證結果更新跨輪狀態；回傳達求助門檻的代號（未在 POLICY_REMIND_DAYS 內確認送達過）。
    CLOSE_TOP100 R1（F2）：收盤榜（已確認或暫定）上的代號，完成判讀輪數以「榜的交易日」去重——同一交易日重跑
    （0h／1h／25h、重播同份證據）只計一次；policy_round_day 記上次計輪的交易日（YYYYMMDD）。榜外代號照舊。"""
    import official_frequency as of
    st = {k: _num_map(state.get(k)) for k in POLICY_KEYS}
    for c in result["twse_tried"]:
        st["frequency_recovery"][c] = now
    tracked = set(result["status"])
    for k in ("policy_status", "policy_first", "policy_rounds", "policy_notified", "policy_round_day"):
        st[k] = {c: v for c, v in st[k].items() if c in tracked}        # 已不再未知／衝突者清除
    day_codes = set(day_codes or ())
    for c, s in result["status"].items():
        if s == of.ADOPTED:
            for k in ("policy_status", "policy_first", "policy_rounds", "policy_notified", "policy_round_day"):
                st[k].pop(c, None)
            continue
        st["policy_status"][c] = s                   # 照實記錄本輪狀態（排隊／暫時失敗不沿用舊的無解）
        if c in result["completed"]:
            if c in day_codes:
                if round_day is None or st["policy_round_day"].get(c, 0) >= round_day:
                    continue                         # 同一收盤交易日已計過（或無有效交易日）：狀態照實更新，不增輪
                st["policy_round_day"][c] = round_day
            st["policy_first"].setdefault(c, now)
            st["policy_rounds"][c] = st["policy_rounds"].get(c, 0) + 1
    state.update(st)
    # 只有本輪所有適用來源都實際讀完（completed）仍無解／矛盾才可能求助；歷史輪數保留但不冒充本輪已查完
    due = [c for c, s in st["policy_status"].items()
           if c in result["completed"] and s in (of.CONFLICT, of.NO_RESULT) and st["policy_rounds"].get(c, 0) >= POLICY_HELP_ROUNDS
           and now - st["policy_first"].get(c, now) >= POLICY_HELP_SECONDS
           and now - st["policy_notified"].get(c, 0) >= POLICY_REMIND_DAYS * 86400]
    return sorted(due, key=lambda c: (st["policy_first"][c], c))


# ── 2026-10-27（00972 歷史缺口）：歷史不足（insufficient_history）先看自動查證進度，跨輪仍無解才彙整求助 ──
# fetch_etf 在一年歷史不足時做同 Yahoo 來源的替代區間查證，狀態寫到執行期檔 logs/history_check.json（同一 job、不發布），
# 只採用綁定目前 _base.json updated 的那份；讀不到／不是同一份 → 本輪視為未查證（unchecked），不算完成、不求助。
# 完成判讀＝rejected（替代區間實際讀到但不合格）或 no_range（來源沒有比一年長的支援區間）；queued／error 不算。
# daily_state 數值契約：history_recheck 上次實際查證 epoch（fetch 輪替用）；history_status 狀態碼；history_first 第一次完成判讀
# 仍不足 epoch；history_rounds 完成判讀仍不足的輪數；history_notified 求助確認送達 epoch（沿用送達才寫回執）。
# R1（2026-10-28）：紀錄須同一執行識別（_run_id）且 base_sha256＝daily 回填政策前讀到的 _base 內容；缺識別／錯 run／錯 hash／
# 損壞 → 整份不採用。history_recheck 改記紀錄的 fetch 查證時間 checked_at，同一份紀錄（同 checked_at）重讀不再計輪。
HIST_CHECK_FILE   = Path(os.environ.get("ETF_HISTORY_CHECK") or (ROOT / "logs" / "history_check.json"))
HIST_HELP_ROUNDS  = 3
HIST_HELP_SECONDS = 24 * 3600
HIST_REMIND_DAYS  = 14
HIST_CODES = {"queued": 0, "error": 1, "rejected": 2, "no_range": 3, "recovered": 4, "new_listing": 5, "no_listing": 6, "unchecked": 7}
HIST_DONE  = ("rejected", "no_range")
HIST_KEYS  = ("history_recheck", "history_status", "history_first", "history_rounds", "history_notified")


def load_history_checks():
    """須在 daily 回填政策（改寫 _base）之前呼叫：比對的是 fetch 寫出的原基線內容。回傳 ({代號: 紀錄}, checked_at)。"""
    doc, run, at = load(HIST_CHECK_FILE), _run_id(), None
    if isinstance(doc, dict):
        at = doc.get("checked_at")
    if not (run and isinstance(doc, dict) and doc.get("run") == run and doc.get("base_sha256")
            and doc.get("base_sha256") == _sha256_file(ROOT / "data" / "_base.json")
            and isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)):
        return {}, None
    checks = doc.get("checks")
    if not isinstance(checks, dict):
        return {}, None
    return {c: v for c, v in checks.items() if isinstance(c, str) and isinstance(v, dict) and v.get("status") in HIST_CODES}, at


def _hist_insufficient(e):
    return isinstance(e, dict) and e.get("indicator_status") == "insufficient_history"


def update_history_state(state, etfs, checks, now, checked_at=None):
    """依本輪查證結果更新跨輪狀態；回傳達求助門檻的代號（未在 HIST_REMIND_DAYS 內確認送達過）。
    checked_at：紀錄的 fetch 查證時間；已計過的同一份紀錄（checked_at 不比 history_recheck 新）不再計輪。"""
    st = {k: _num_map(state.get(k)) for k in HIST_KEYS}
    if checked_at is None:
        checks = {}
    fresh = {c for c in checks if checked_at > st["history_recheck"].get(c, float("-inf"))}
    tracked = {e["code"] for e in etfs if _hist_insufficient(e) and not e.get("new_listing") and isinstance(e.get("code"), str)}
    tracked |= {c for c, v in checks.items() if v["status"] not in ("recovered", "new_listing")}
    for k in HIST_KEYS[1:]:
        st[k] = {c: v for c, v in st[k].items() if c in tracked}          # 已不再不足者清除
    for c, v in checks.items():
        if c in fresh and v["status"] in HIST_DONE + ("error", "recovered"):
            st["history_recheck"][c] = checked_at                         # 實際發過替代請求（或確認無區間）才算輪到
    done = set()
    for c in sorted(tracked):
        s = (checks.get(c) or {}).get("status", "unchecked")
        st["history_status"][c] = HIST_CODES[s]                          # 照實記錄本輪狀態（排隊／暫時失敗不沿用舊的無解）
        if s in HIST_DONE and c in fresh:
            done.add(c)
            st["history_first"].setdefault(c, now)
            st["history_rounds"][c] = st["history_rounds"].get(c, 0) + 1
        print("[HISTORY] %s %s %s" % (c, s, (checks.get(c) or {}).get("detail", "本輪沒有替代查證紀錄")))
    state.update(st)
    due = [c for c in done if st["history_rounds"].get(c, 0) >= HIST_HELP_ROUNDS
           and now - st["history_first"].get(c, now) >= HIST_HELP_SECONDS
           and now - st["history_notified"].get(c, 0) >= HIST_REMIND_DAYS * 86400]
    return sorted(due, key=lambda c: (st["history_first"][c], c))


def history_help_lines(due, state, checks, names):
    """達門檻的彙整求助：列查證來源／區間／判讀／輪數，不要求 PO 代查。列出者才要求送達回執。"""
    if not due:
        return []
    fmt = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=8))).strftime("%m/%d %H:%M")
    out = ["🔎 歷史資料自動查證仍不足（%d 檔；已跨 %d 輪、24 小時以上）" % (len(due), HIST_HELP_ROUNDS),
           "已保留官方收盤價，均線／報酬等指標維持空值、不判訊號；各檔列本輪實際查證來源與結果，排隊／暫時失敗不算查完。不是要求你手填資料。"]
    for c in due:
        ck = checks.get(c) or {}
        out.append("• %s %s：%s區間判讀：%s（完成判讀 %d 輪，首次 %s）" % (
            c, names.get(c, ""), (ck.get("range") + " ") if ck.get("range") else "", ck.get("detail", ""),
            state["history_rounds"][c], fmt(state["history_first"][c])))
    ACK.setdefault("history_notified", []).extend(due)
    return out


def policy_help_lines(due, result, state, names, board=None):
    """達門檻的彙整求助（工程摘要）：列已查來源／輪數／時間／缺口，不要求 PO 代查官網。列出者才要求送達回執。"""
    import official_frequency as of
    if not due:
        return []
    fmt = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone(datetime.timedelta(hours=8))).strftime("%m/%d %H:%M")
    shown = due[:POLICY_HELP_MAX]
    sitca = result["sitca"]
    out = ["🔎 配息政策自動查證仍無解（%d 檔；已跨 %d 輪、24 小時以上）" % (len(due), POLICY_HELP_ROUNDS),
           "支援的自動來源只有投信投顧公會 ETF 基本資料月報（本輪 %s，更新 %s）、TWSE ETFortune 政策公告，"
           "以及兩個發行人入口（復華 ETF 商品頁［目前僅 00418A］、玉山專頁連出的簡式公開說明書）；"
           "其他發行人網站未自動支援（覆蓋不足），不代表所有官方皆查無。每檔列本輪實際讀過的來源" % (sitca.get("report_month") or "未取得", sitca.get("updated") or "—")]
    rank = {c: i + 1 for i, c in enumerate(board["codes"])} if board else {}
    for c in shown:
        out.append("• %s%s %s：%s；本輪已查 %s；%s（完成判讀 %d 輪，首次 %s）" % (
            ("收盤 %s 第 %d 名 " % (board["trade_day"], rank[c])) if c in rank else "", c, names.get(c, ""), of.STATUS_TEXT[state["policy_status"][c]], "＋".join(result["checked"].get(c) or []),
            result["detail"].get(c, ""), state["policy_rounds"][c], fmt(state["policy_first"][c])))
    if len(due) > len(shown):
        out.append("…其餘 %d 檔下輪接續列出" % (len(due) - len(shown)))
    ACK.setdefault("policy_notified", []).extend(shown)
    return out


def check_unverified_otc_yields(etfs, state, now, resolver=None, limit=4, pending_codes=None, tracked_codes=None, priority=None):
    """Mature OTC missing yields: bounded official checks, not immediate PO homework.

    Numeric state only; transient errors get a separate engineering-source alert
    after3 actual attempts spanning24h, delivery-acknowledged14-day cooldown.
    """
    keys = ('yield_recheck', 'yield_status', 'yield_error_first', 'yield_error_rounds', 'yield_error_notified')
    pending_codes = set(pending_codes or ())
    tracked_codes = set(tracked_codes or ())
    eligible = {e['code']:e for e in etfs if e.get('otc') is True and
                (e['code'] in pending_codes or (e['code'] in tracked_codes and e.get('yld') == 0) or (not e.get('new_listing') and not e.get('yld_pending')
                 and e.get('yld') == 0 and (e.get('div_freq') or e.get('div_frequency')) not in ('不配息', '不明', '?', '', None)))}
    if not eligible and not any(k in state for k in keys):
        return {}, []
    import official_yield_check
    resolver = resolver or official_yield_check.diagnose
    st = {k:{c:v for c,v in _num_map(state.get(k)).items() if c in eligible} for k in keys}
    today = datetime.datetime.fromtimestamp(now, datetime.timezone(datetime.timedelta(hours=8))).date()
    result, due = {}, []
    import official_frequency
    codes = official_frequency.prioritized(list(eligible), st['yield_recheck'], priority, limit)   # CLOSE_TOP100：榜內優先、榜外保底一格
    for i,c in enumerate(codes):
        if i >= limit:
            result[c] = {'status':'queued','detail':'本輪官方殖利率查證額度已滿，排隊下輪；未完成判讀'}
            st['yield_status'][c] = 0
            continue
        try:
            r = resolver(c, eligible[c].get('name',''), today)
            if not isinstance(r,dict) or r.get('status') not in ('error','no_record','positive','future','zero_record','amount_pending'):
                raise ValueError('invalid official diagnosis')
        except Exception:
            r = {'status':'error','detail':'官方殖利率查證未完成，下輪續查；不是查無','attempts':[]}
        result[c] = r
        st['yield_recheck'][c] = now
        st['yield_status'][c] = {'error':1,'no_record':2,'positive':3,'future':4,'zero_record':5,'amount_pending':6}[r['status']]
        if r['status'] == 'error':
            if r.get('attempts'):
                st['yield_error_first'].setdefault(c, now)
                st['yield_error_rounds'][c] = st['yield_error_rounds'].get(c,0) + 1
                if st['yield_error_rounds'][c] >= 3 and now-st['yield_error_first'][c] >= 24*3600 and now-st['yield_error_notified'].get(c,0) >= 14*86400:
                    due.append(c)
        else:
            for key in keys[2:]:
                st[key].pop(c,None)
        print('[YIELD-CHECK] %s %s %s' % (c,r['status'],r.get('detail','')))
    state.update(st)
    return result,due


def apply_distribution_results(decisions, info_map, cal_map, div_cal):
    """官方配息結果（distribution_result）：記錄本輪事件，衝突／更正沿既有 issues 延後通知；
    有效 actual 只接到「既有、同代號、同除息日」的日曆那筆（金額空才填，不同不覆蓋），不新建事件、不帶舊期金額。
    R1-F4：有效狀態為 unknown（衝突／更正／對撞）時，撤銷本機制先前寫入、同代號、該期除息日的日曆金額；別來源／別期／別檔不動。"""
    import official_frequency
    out, fresh = [], set()
    for code, ev, val in decisions.get("result_events") or []:
        print(f"[DIST-RESULT] {code} {ev} {val or ''}")
        name = (info_map.get(code) or {}).get("name", "")
        if ev == "actual":
            fresh.add(code)
        elif ev in ("conflict", "stage_conflict", "correction"):
            what = {"conflict": "同一評價期同階段官方公告內容不一致", "stage_conflict": "同一評價期同時有不分配與配息公告",
                    "correction": "出現更正公告（目前不接受更正格式）"}[ev]
            out.append(f"• {code} {name}：{what}（評價日 {val}），該期保留未知、不採用")
        elif ev == "backfill_rejected":
            out.append(f"• {code} {name}：前一份公告無法承接實際配發公告（{val}），該結果保留未知")
    changed = False
    for code, meta in info_map.items():
        entry = cal_map.get(code)
        if not isinstance(entry, dict):
            continue
        for p, st, why in official_frequency.effective_periods(code, meta):
            if st == "unknown":
                if entry.get("amount_source") == official_frequency.RESULT_CAL_SOURCE and                         entry.get("ex_dividend_date") in official_frequency.period_ex_dates(p):
                    old = entry.get("amount")
                    entry["amount"] = None
                    entry.pop("amount_source", None)
                    changed = True
                    print(f"[DIST-RESULT] {code} 日曆 {entry.get('ex_dividend_date')} 撤銷本機制寫入的官方實際配發金額 {old}（{why}）")
                    out.append(f"• {code} {(meta or {}).get('name', '')}：評價日 {p['valuation_date']} 狀態未知（{why}），"
                               f"撤銷先前依官方實際配發公告填入的日曆金額 {old}")
                continue
            if st != "actual":
                continue
            f = p["actual"]["fields"]
            if entry.get("ex_dividend_date") != f["ex_date"]:
                continue
            old = entry.get("amount")
            if old is None or not official_frequency.calendar_amount_official(entry):
                # R1：同基金同除息日的可信官方實際配發，取代空白或低優先參考金額（第三方預估／FinMind／人工）；
                # 這不是兩份官方衝突，不發告警。已是官方正額（TWSE／TPEx／本機制）者走下面原本的保守處理。
                if old is not None:
                    print(f"[DIST-RESULT] {code} 日曆 {f['ex_date']} 參考金額 {old}（{entry.get('amount_source')}）由官方實際配發 {f['amount']} 取代")
                entry["amount"] = f["amount"]
                entry["amount_source"] = official_frequency.RESULT_CAL_SOURCE
                for k in ("amount_period", "amount_state", "estimate", "estimate_check"):
                    entry.pop(k, None)
                changed = True
                print(f"[DIST-RESULT] {code} 日曆 {f['ex_date']} 填入官方實際配發金額 {f['amount']}")
            elif old != f["amount"]:
                print(f"[DIST-RESULT-CONFLICT] {code} 日曆 {f['ex_date']} 既有金額 {old} 與官方實際配發 {f['amount']} 不同，保留既有")
                if code in fresh:
                    out.append(f"• {code} {(meta or {}).get('name', '')}：除息日 {f['ex_date']} 日曆金額 {old} 與官方實際配發金額 "
                               f"{f['amount']} 不同，保留既有、不覆蓋")
    if changed:
        div_cal = div_cal if isinstance(div_cal, dict) else {}
        div_cal["etfs"] = cal_map
        save_json(DIV_CAL, div_cal)
    return out


def yld_zero_alert(e, prev_yld):
    """殖利率從有到 0 的通知文字；不需通知回 None。

    2026-12-18：除息後日曆不再帶官方本期金額 → yld 回 0，但前端改顯示同檔 yield_basis
    （近一年實際除息事件）的配息率，畫面沒有歸零（00929 12-17 除息後畫面 ~13.8%）。
    只有連 yield_basis 都沒有、畫面真的會變「待確認」時才通知。
    """
    code, name, yld = e.get("code", ""), e.get("name", e.get("code", "")), e.get("yld", 0)
    if not (prev_yld and prev_yld > 0 and yld == 0):
        return None
    rate = (e.get("yield_basis") or {}).get("rate")
    if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0:
        print(f"[YLD-ZERO-SHOWN] {code} yld {prev_yld}→0，畫面改顯示 yield_basis {rate:.2f}%，不推播")
        return None
    return (f"• {code} {name}：殖利率歸零（上次 {prev_yld}%），"
            f"可能 FinMind 無資料或該檔已停止配息")


def main():
    ACK.clear()
    ACK_MESSAGE[0] = None
    # ── 0. market.json 過期檢查（30 小時）──
    # ⚠ 以前這裡看檔案 mtime，在 GitHub Actions 上**永遠不會觸發**：
    #   git 不保存 mtime，每次 actions/checkout 拿到的都是「剛剛」。
    #   這條是專門要抓「整條 pipeline 掛掉」的守門員，結果它自己在 CI 是瞎的。
    #   改看 market.json 裡的 updated 欄位（mis_fetcher 寫入，台北時間）。
    #   2026-09-30 實測：mtime 09-30 01:03，updated 09-29 21:52，差 3 小時。
    if not MARKET.exists():
        notify("🚨 market.json 不存在，請確認 Action 是否正常執行")
        return
    stamp = str((load(MARKET) or {}).get("updated") or "")
    age_hours = None
    try:
        # updated 是台北時間，CI 跑在 UTC，比較前要對齊時區
        wrote = datetime.datetime.strptime(stamp[:16], "%Y-%m-%d %H:%M")
        now_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
        age_hours = (now_tw.replace(tzinfo=None) - wrote).total_seconds() / 3600
    except ValueError:
        # 讀不到就退回 mtime，本機仍然準；CI 上等於不檢查，但至少不會誤報
        age_hours = (time.time() - MARKET.stat().st_mtime) / 3600
        print(f"[WARN] market.json 沒有可解析的 updated（{stamp!r}），退回用 mtime")
    if age_hours > 30:
        notify(f"🚨 market.json 資料過期（updated={stamp}，已 {age_hours:.0f} 小時未更新），"
               f"Action 可能執行失敗")
        return

    market   = load(MARKET)
    div_info = load(DIV_INFO)
    div_cal  = load(DIV_CAL)

    if not market or not div_info:
        notify("⚠ ETF存股雷達：market.json 或 dividend_info.json 讀取失敗")
        return

    etfs     = market.get("etfs", [])
    info_map = div_info.get("etfs", {})
    cal_map  = (div_cal or {}).get("etfs", {})

    # 新基金先出現在本輪_base，market要等後面的MIS才更新；政策盤點不能漏掉它。
    # 僅查證對象取新基線，原市場監控／TOP100仍用實際market，不假造盤中資料。
    hist_checks, hist_at = load_history_checks()
    base_path = ROOT / "data" / "_base.json"
    current_base = load(base_path)
    policy_rows = {e["code"]: e for e in etfs}
    if isinstance(current_base, dict):
        for row in current_base.get("etfs", []):
            if isinstance(row, dict) and isinstance(row.get("code"), str):
                policy_rows[row["code"]] = dict(row)
    policy_etfs = list(policy_rows.values())

    # CLOSE_TOP100：收盤成交量前 100 名（＝網站排行）。只讀 market／_base，在任何回填改寫 _base 之前判定。
    import close_top100
    board, board_why, round_board = close_top100.closing_board(ROOT)   # board＝已確認；round_board＝已確認或暫定（只供優先／去重）
    top_codes = set(round_board["codes"]) if round_board else set()
    round_day = _day_int(round_board["trade_day"]) if round_board else None
    if board:
        print("[TOP100] 收盤榜 %s（來源 %s，%d 檔，未就緒 %s，來源 sha256 %s）：%s" % (
            board["trade_day"], board["origin"], board["size"], ",".join(board["waiting"]) or "無",
            board["source_sha256"], ",".join(board["codes"])))
    else:
        print("[TOP100] 本輪沒有已確認的收盤榜，不記為查核成功：%s" % board_why)
        if round_board:
            print("[TOP100] 暫定榜 %s（%d 檔，僅供補查優先次序；不寫紀錄、不計完成）" % (round_board["trade_day"], round_board["size"]))

    # D-071（安全版整合）：全體未知政策（不限 TOP100／新進）先自動查證；合格就同輪寫入候選，經原 Gate 發布採用。
    import official_frequency
    now_ts = _now()
    tz8 = datetime.timezone(datetime.timedelta(hours=8))
    policy_state = load(DAILY_STATE) or {}
    recovery = official_frequency.recover_policies(
        policy_etfs, info_map, _num_map(policy_state.get("frequency_recovery")),
        datetime.datetime.fromtimestamp(now_ts, tz8).date(), datetime.datetime.fromtimestamp(now_ts, tz8).isoformat(),
        priority=top_codes)
    for c, s in sorted(recovery["status"].items()):
        print("[POLICY] %s %s %s" % (c, official_frequency.STATUS_TEXT[s], recovery["detail"].get(c, "")))
    print("[POLICY] SITCA %s" % json.dumps(recovery["sitca"], ensure_ascii=False))
    if recovery["adopted"]:
        div_info["etfs"] = info_map
        save_json(DIV_INFO, div_info)
        print("[AUTO-RECOVERY] official policy adopted: " + ",".join(recovery["adopted"]))
    # Propagate verified static policy to this run's baseline, without changing
    # any quote, yield, date, signal or unrelated product field.
    if isinstance(current_base, dict):
        changed = False
        for row in current_base.get("etfs", []):
            meta = info_map.get(row.get("code"), {})
            if (row.get("div_freq") or row.get("div_frequency")) in official_frequency.UNKNOWN:
                frequency = official_frequency.known_policy(row.get("code"), meta)   # D-071：失效證據不疊回
                if frequency not in official_frequency.UNKNOWN:
                    key = "div_frequency" if "div_frequency" in row else "div_freq"
                    row[key] = frequency
                    changed = True
        if changed:
            save_json(base_path, current_base)

    # ── 0b. ETF 筆數異常（TWSE ISIN 抓取失敗時縮水到精選清單 13 支）──
    if len(etfs) < 50:
        notify(f"🚨 ETF清單異常：market.json 只有 {len(etfs)} 支（正常應 >100），\n"
               f"TWSE ISIN 頁面可能抓取失敗，_base.json 已 fallback，請確認")

    # ── 0c. TWSE 官方收盤核對來源抓取失敗（price 僅靠 yfinance，可能有整批 NaN 延遲風險）──
    if not market.get("twse_price_check_date"):
        notify("⚠ ETF存股雷達：本次 fetch_etf.py 未能取得 TWSE 官方收盤核對來源，\n"
               "price 僅來自 yfinance，若當天 yfinance 剛好整批延遲/NaN 將無法自動修正，請人工確認現價")

    # ── 載入跨日狀態 ──
    state      = load(DAILY_STATE) or {}
    decisions = official_frequency.recover_distribution_decisions(
        policy_etfs, info_map, state, recovery.get("statement"),
        datetime.datetime.fromtimestamp(now_ts, tz8).date(), now_ts, cal_events=cal_map)   # R1：既有日曆只供排序
    print("[DISTRIBUTION] " + json.dumps(decisions, ensure_ascii=False))
    if decisions["adopted"] or decisions.get("results"):
        div_info["etfs"] = info_map
        save_json(DIV_INFO, div_info)
    dist_result_issues = apply_distribution_results(decisions, info_map, cal_map, div_cal)
    for k in ("frequency_unresolved", "frequency_notified"):      # D-068 R1 F4 舊欄位（未曾正式發布）由 D-071 狀態取代
        state.pop(k, None)
    policy_due = update_policy_state(state, recovery, now_ts, top_codes, round_day)
    hist_due   = update_history_state(state, etfs, hist_checks, now_ts, hist_at)
    pending_dates = _pending_dates()
    pending_codes = {c for c, since in pending_dates.items()
                     if official_frequency.pending_resolution_problem(c, info_map.get(c), since) is not None} if isinstance(pending_dates, dict) else set()
    stored_tpex = {c: entry for c, meta in info_map.items()
                   if (entry := official_frequency.stored_tpex_calendar(c, meta)) is not None}
    yield_checks, yield_source_due = check_unverified_otc_yields(
        policy_etfs, state, now_ts, pending_codes=pending_codes, tracked_codes=set(stored_tpex), priority=top_codes)
    # The profile/history queries above already contain the raw hashes. Reuse
    # them, never query again just to turn a diagnosis into an adopted record.
    import official_yield_check
    today_tpex = datetime.datetime.fromtimestamp(now_ts, tz8).date()
    names = {e['code']: e.get('name', '') for e in policy_etfs}
    tpex_adopted = []
    for code, entry in stored_tpex.items():
        if code in names and not cal_map.get(code):
            cal_map[code] = entry
            tpex_adopted.append(code)
    for code, result in yield_checks.items():
        entry = official_yield_check.calendar_candidate(code, names.get(code, ''), result, today_tpex)
        if entry is None:
            continue
        old = cal_map.get(code) or {}
        if (old.get('ex_dividend_date') == entry['ex_dividend_date'] and
                old.get('amount') not in (None, 0, entry['amount'])):
            print(f"[TPEX-CONFLICT] {code} 同日金額與候選不同，保留既有資料、不自動覆蓋")
            continue
        try:
            old_date = datetime.date.fromisoformat(old.get('ex_dividend_date'))
        except (TypeError, ValueError):
            old_date = None
        if old_date is not None and old_date > datetime.date.fromisoformat(entry['ex_dividend_date']):
            continue                             # 保留所有合法較新日期（包含原TWSE列），不向舊公告倒退
        if old != entry:
            cal_map[code] = entry
            tpex_adopted.append(code)
            meta = dict(info_map.get(code) or {})
            meta['name'], meta['tpex_calendar'] = entry['name'], entry
            info_map[code] = meta
    if tpex_adopted:
        div_cal = div_cal if isinstance(div_cal, dict) else {}
        div_cal['etfs'] = cal_map
        save_json(DIV_CAL, div_cal)
        div_info['etfs'] = info_map
        save_json(DIV_INFO, div_info)
        print('[AUTO-TPEX] verified calendar candidates: ' + ','.join(tpex_adopted))
    yld_prev   = state.get("yld_prev", {})
    vol_streak = state.get("zero_vol_streak", {})

    issues        = list(dist_result_issues)
    updated       = []
    div_alerts    = []
    # 第 3 批：配息頻率／規模來源不一致（fetch_etf 只記錄、不覆蓋；這裡發 TG，同一天同內容只發一次）
    try:
        conflict_lines, conflict_sigs = check_source_conflicts(
            current_base, state,
            datetime.datetime.fromtimestamp(_now(), datetime.timezone(datetime.timedelta(hours=8))).date())
    except Exception as _ce:
        print("[CONFLICT] 來源衝突檢查失敗（不影響其他檢查）：%s: %s" % (type(_ce).__name__, _ce))
        conflict_lines, conflict_sigs = [], {}

    # ── 1. 報酬率異常（台股 AI 行情 100-230% 屬正常，門檻設 300%）──
    for e in etfs:
        ret1y = e.get("ret1y")
        new_listing = e.get("new_listing", False)
        if ret1y is not None and abs(ret1y) > 300:
            issues.append(
                f"• {e['code']} {e.get('name','')}：近1年報酬 {ret1y:+.1f}%，"
                f"數值異常（>300%），疑似拆分未修正，請人工確認"
            )
        elif ret1y is None and not new_listing and not _hist_insufficient(e) and unit_pending(e, True):
            # 2026-11-23：00662 已知單位待確認（market 嚴格契約有效）→ 不誤報抓取失敗，只在 log 交代
            print(f"[UNIT] {e['code']} {e.get('name','')}：近1年報酬依單位待確認政策如實 null（斷點 {e.get('price_unit_break')}），不列抓取失敗")
        elif ret1y is None and not new_listing and not _hist_insufficient(e):
            # 2026-10-27：已知歷史不足（官方價保留、指標 null）改由 update_history_state 依查證進度與門檻彙整，不在此第一次就求助
            issues.append(
                f"• {e['code']} {e.get('name','')}：近1年報酬無法計算（非新上市），"
                f"疑似資料抓取失敗或拆分問題，請確認"
            )

    # ── 2-6. LAZY_WATCHLIST 各項檢查 ──
    for e in etfs:
        code    = e.get("code", "")
        name    = e.get("name", code)
        price   = e.get("price", 0)
        yld     = e.get("yld", 0)
        cur_vol = e.get("cur_vol") or 0

        # ── 3. 成交量消失連追（LAZY_WATCHLIST）──
        if code in LAZY_WATCHLIST:
            if cur_vol == 0:
                vol_streak[code] = vol_streak.get(code, 0) + 1
                if vol_streak[code] >= 3:
                    issues.append(
                        f"• {code} {name}：連續 {vol_streak[code]} 天無成交量，"
                        f"可能下市、暫停交易或資料抓取失敗"
                    )
            else:
                vol_streak[code] = 0

        if code not in LAZY_WATCHLIST:
            continue

        # ── 2. 價格異常 ──
        if price <= 0:
            issues.append(f"• {code} {name}：現價為 0，資料抓取失敗")
            continue

        # ── 殖利率 >20%（防呆，15% 以上有合法高息 ETF）──
        # 2026-12-13 PO 核准：改看「近一年實際」yld_trailing。畫面的 yld 是「最新一次×頻率」年化，
        #   單月配得多就會被放大（00929 0.38×12＝20.6%，近一年實際 12.7%），天天撞線卻不是資料錯。
        #   沒有 yld_trailing（舊資料）才退回看 yld。
        line = yield_alert(e)
        if line:
            issues.append(line)

        # ── 2. 殖利率從有到 0 ──
        prev_yld = yld_prev.get(code, 0)
        line = yld_zero_alert(e, prev_yld)
        if line:
            issues.append(line)
        yld_prev[code] = yld

        # ── 5. 配息 7 天內 ──
        days = e.get("days")
        est  = e.get("est")
        if days is not None and 0 <= days <= 7:
            est_str = f"，預估 {est:.2f} 元/張" if est else ""
            div_alerts.append(f"• {code} {name}：{days} 天後配息{est_str}")

        # ── TWSE 官方配息 vs avg 差 >15% → 自動更新 ──
        cal        = cal_map.get(code)
        info       = info_map.get(code, {})
        stored_avg = info.get("avg_dividend_per_share")
        if cal and (cal.get('amount_source') == 'TPEx' or 'tpex_evidence' in cal):
            try:
                ex = datetime.date.fromisoformat(cal['ex_dividend_date'])
                if (official_frequency.tpex_calendar_problem(code, cal) is not None or
                        not today_tpex - datetime.timedelta(days=365) <= ex <= today_tpex):
                    cal = None
            except (KeyError, ValueError, TypeError):
                cal = None
        if cal and stored_avg and stored_avg > 0:
            official_amt = cal.get("amount") or 0
            if official_amt > 0:
                diff = abs(official_amt - stored_avg) / stored_avg
                if diff > 0.15:
                    info_map[code]["avg_dividend_per_share"] = official_amt
                    updated.append(
                        f"• {code} {name}：avg {stored_avg}→{official_amt}"
                        f"（{'TPEx' if cal.get('amount_source') == 'TPEx' else 'TWSE'}官方公告，差{diff*100:.0f}%）"
                    )

    # ── 儲存自動更新 ──
    if updated:
        div_info["etfs"] = info_map
        save_json(DIV_INFO, div_info)
        print(f"[AUTO-FIX] 更新 {len(updated)} 支 avg")

    # ── _YLD_PENDING 逾期：先查證再決定通知（D-068）──
    stale, pending_resolved, pending_notes, _ = check_stale_pending(
        info_map, cal_map, state, today=today_tpex,
        otc_codes={e['code'] for e in policy_etfs if e.get('otc') is True}, otc_checks=yield_checks)
    if pending_resolved:
        div_info["etfs"] = info_map
        save_json(DIV_INFO, div_info)
        cur_base = load(ROOT / "data" / "_base.json")
        if isinstance(cur_base, dict):
            for row in cur_base.get("etfs", []):
                if row.get("code") in pending_resolved:
                    row["yld_pending"] = False
            save_json(ROOT / "data" / "_base.json", cur_base)

    # ── CLOSE_TOP100：收盤榜全部查缺值（不只新進；首次也查）──
    new_entries, top_due, top_issues, top_rows = [], [], {}, {e["code"]: e for e in policy_etfs if isinstance(e.get("code"), str)}
    if board:
        new_day = record_close_board(state, board, now_ts)
        _base_codes = {r.get("code") for r in (current_base or {}).get("etfs", []) if isinstance(r, dict)} if isinstance(current_base, dict) else set()
        top_issues = top100_issues(board, top_rows, info_map, cal_map, recovery, yield_checks, today_tpex, _base_codes)
        top_due = update_top100_state(state, board, top_issues, new_day, now_ts)
        for c, (bits, why) in sorted(top_issues.items(), key=lambda x: board["codes"].index(x[0])):
            print("[TOP100] 第 %d 名 %s 缺值 %d：%s" % (board["codes"].index(c) + 1, c, bits, "；".join(why)))
        if not new_day:
            print("[TOP100] 交易日 %s 已查核過：本輪照常查證，但不重複計輪" % board["trade_day"])
        known = load(KNOWN_CODES)
        save_json(KNOWN_CODES, sorted(board["codes"]))
        if isinstance(known, list):                       # 新進只用於「說明」訊息；檢查本身涵蓋全榜
            new_entries = [top_rows.get(c) or board["rows"][c] for c in board["codes"] if c not in set(known)]

    # Whole official active universe, not just old adapters or TOP100. This is
    # monitoring only: no qualification changes, new prices or extra requests.
    import active_holdings_coverage
    active_coverage, active_coverage_lines = active_holdings_coverage.check(ROOT, state)
    if active_coverage.get('due'):
        ACK.setdefault('active_gap_notified', []).extend(active_coverage['due'][:15])
    if active_coverage.get('integrity_due'):              # R1 F1：送達＋回執保存後才啟動 14 天冷卻
        ACK.setdefault('active_integrity_notified', []).append('monitor')

    # ── 儲存跨日狀態 ──
    prune_notified(state, now_ts)
    state["yld_prev"]        = yld_prev
    state["zero_vol_streak"] = vol_streak
    save_json(DAILY_STATE, state)


    # ── 歷史價整批落後檢查（看本輪 _base.json，不等 market.json）──
    issues.extend(check_history_stale(current_base))

    # ── 主動式 ETF 持股資料健康檢查 ──
    active_issues = check_active_flow()

    # ── 同一天同樣內容只發一次（PO 2026-12-13）──
    issues, _k1 = dedupe_today(issues, state, now_ts)
    active_issues, _k2 = dedupe_today(active_issues, state, now_ts)
    conflict_lines, _k3 = dedupe_today(conflict_lines, state, now_ts)
    if not conflict_lines:
        conflict_sigs = {}
    if _k1 or _k2 or _k3:
        ACK.setdefault(NOTIFIED_LINE_KEY, []).extend(_k1 + _k2 + _k3)

    # ── 發通知（PO已取消便宜訊號TG；資料故障／配息等通知保留）──
    lines = []
    if issues:
        lines.append("🚨 ETF存股雷達 資料異常")
        lines.extend(issues)
    if updated:
        lines.append("✅ ETF存股雷達 avg 自動更新")
        lines.extend(updated)
    if active_issues:
        lines.append("📉 主動式 ETF 持股資料異常")
        lines.extend(active_issues)
    if stale:
        lines.append(f"⏰ 待公告 ETF 逾 {STALE_PENDING_DAYS} 天未人工複查，本輪自動查證仍未能解除")
        lines.extend(stale)
    if pending_notes:
        lines.append("ℹ 待公告自動查證結果")
        lines.extend(pending_notes)
    # 新進榜只在有資料問題時通知
    problem_entries = []
    note_entries    = []
    today_tw = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
    for e in new_entries:
        freq    = e.get("div_freq") or e.get("div_frequency") or ""
        no_div  = freq == "不配息"
        pending = e.get("yld_pending", False)
        is_new  = e.get("new_listing", False)
        yld     = e.get("yld", 0)
        ret1y   = e.get("ret1y", 0)
        warn = []
        # D-071：政策未知不在這裡直接求助（一次查無／排隊／暫時失敗都不是 PO 工作），交給下方達門檻的彙整求助
        recovery_deferred = (e["code"] in recovery["status"] and e["code"] not in recovery["conflicts_known"]) or freq in ("不明", "待確認", "?", "")
        if not yld and not is_new and not no_div and not pending and not recovery_deferred:
            note, why = no_distribution_note(e["code"], info_map.get(e["code"]), cal_map.get(e["code"]), today_tw)
            if note:
                note_entries.append(f"• {e['code']} {e.get('name','')}：{note}（官方公告，屬正常）")
            elif e['code'] in yield_checks:
                result = yield_checks[e['code']]
                if result['status'] in ('no_record','future','zero_record','amount_pending'):
                    note_entries.append(f"• {e['code']} {e.get('name','')}：{result['detail']}；殖利率暫未核實，系統持續查證")
                elif result['status'] == 'positive':
                    entry = cal_map.get(e['code'])
                    if official_frequency.tpex_calendar_problem(e['code'], entry) is None:
                        note_entries.append(f"• {e['code']} {e.get('name','')}：已採用TPEx正額配息紀錄"
                                            f"（除息 {entry['ex_dividend_date']}）；未宣稱已發放，殖利率依原規則處理")
                    else:
                        warn.append('官方有正額配息，但候選尚未通過採用核對')
                # queued/error are not a completed no-data result; retry independently
                # of TOP100 entry, with separately rate-limited source-failure reporting.
            # CLOSE_TOP100：殖利率／報酬查無不再第一次就通知，改由全榜跨輪門檻（top100_help_lines）彙整
        if warn:
            problem_entries.append(
                f"• {e['code']} {e.get('name','')}：{'、'.join(warn)}"
            )
    lines.extend(active_coverage_lines)
    lines.extend(policy_help_lines(policy_due, recovery, state, {e.get("code"): e.get("name", "") for e in policy_etfs}, board))
    lines.extend(history_help_lines(hist_due, state, hist_checks, {e.get("code"): e.get("name", "") for e in etfs}))
    lines.extend(top100_help_lines(top_due, board, top_issues, top_rows, state))
    if yield_source_due:
        lines.append('🔧 殖利率官方來源持續未完成（至少3次、跨24小時；不是宣稱官方查無）')
        lines.extend('• %s %s：%s' % (c, next((e.get('name','') for e in etfs if e['code']==c),c), yield_checks[c]['detail']) for c in yield_source_due)
        ACK.setdefault('yield_error_notified', []).extend(yield_source_due)
    if problem_entries:
        lines.append("🆕 新進 TOP 100 資料異常")
        lines.extend(problem_entries)
    if note_entries:
        lines.append("ℹ 新進 TOP 100 說明")
        lines.extend(note_entries)
    if conflict_lines:
        lines.append("⚠ 資料來源不一致（保留原值、未覆蓋）")
        lines.extend(conflict_lines)

    _notified_ok = False
    if lines:
        msg = "\n".join(lines)
        ok = notify(msg)
        _notified_ok = ok is True
        if any(ACK.values()):
            ACK_MESSAGE[0] = msg
            if ok is True:                       # 直接模式：確認送達才寫回執；延後模式（notify＝收集）由 --send-prepared 處理
                _apply_ack(state, ACK)
                save_json(DAILY_STATE, state)
        if _notified_ok and conflict_sigs:
            # 來源衝突簽章：送出成功才記錄，下輪同一天同內容不再重發
            state.setdefault("source_conflict", {}).update(conflict_sigs)
            save_json(DAILY_STATE, state)
    elif conflict_sigs:
        print("[CONFLICT] 有來源衝突但本輪沒有其他訊息可送（不應發生）")
    elif any(r['status'] in ('error','queued','amount_pending') for r in yield_checks.values()):
        print('[PENDING] 官方殖利率查證尚未完成，留待下輪；本輪無需即時通知，不宣稱全部恢復')
    elif not active_coverage['complete'] or any(active_coverage['counts'].get(s, 0) for s in ('missing_adapter','missing_output','missing_display_rows')):
        print('[PENDING] 主動ETF完整覆蓋尚未完成；已列工程追蹤，不宣稱全正常')
    else:
        print("[OK] 所有監控 ETF 資料正常，TOP 100 無新進")


def run():
    """資格查核獨立於下方行情檢查（行情檢查有提早 return）；任何通知沒送成 → 1。"""
    check_eligibility()
    main()
    return 1 if (NOTIFY_FAILED or ELIG_FAILED) else 0


def persist_ack(codes, head, published, prepared_digest):
    """提醒／求助確認送達後保存回執（D-068 經原 Gate ＋ D-071 不碰共用現場）。
    以「已發布版（＝本輪 HEAD）」的 daily_state 為底套上回執，在 `git worktree add --detach` 的隔離工作樹寫入候選，
    於該工作樹執行原 publish_gate.run（--base head、--expect 候選 hash、只列 data/daily_state.json：只推直接後代、
    非 force、被拒不重試）。共用 index／HEAD／工作目錄完全不碰，失敗也不需清理；隔離工作樹用完即移除。
    遠端已前進／內容不符／Gate 失敗 → 不推、不假稱已保存，回 False（下輪重送；寧可重複提醒也不壓掉）。"""
    import shutil, subprocess, tempfile
    if published != head:
        print("[ACK] 遠端 main 已被其他 writer 前進：回執不保存（不覆蓋他人資料），下輪仍會重送")
        return False
    git = lambda *a, cwd=ROOT: subprocess.run(["git", *a], cwd=cwd, capture_output=True)
    base = git("show", head + ":data/daily_state.json")
    if base.returncode != 0 or hashlib.sha256(base.stdout.replace(b"\r\n", b"\n")).hexdigest() != prepared_digest:
        print("[ACK] 已發布的 daily_state 不是本輪核驗那份：回執不保存，下輪仍會重送")
        return False
    state = json.loads(base.stdout.decode("utf-8"))
    _apply_ack(state, codes)
    tmp = Path(tempfile.mkdtemp(prefix="ack_wt_"))
    wt = tmp / "wt"
    cwd = os.getcwd()
    rc = 1
    try:
        if git("worktree", "add", "-q", "--detach", str(wt), head).returncode != 0:
            raise RuntimeError("worktree add failed")
        target = wt / "data" / "daily_state.json"
        atomic_write_json(target, state, validate=VALIDATORS.get("daily_state.json"))
        import publish_gate
        os.chdir(wt)
        rc = publish_gate.run(["data/daily_state.json"], "chore: record notification receipt", base=head,
                              expect={"data/daily_state.json": hashlib.sha256(target.read_bytes()).hexdigest()})
    except Exception as e:
        print(f"[ACK] 回執保存失敗：{type(e).__name__}")
        rc = 1
    finally:
        os.chdir(cwd)
        git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
    if rc != 0:
        print("[ACK] 回執未能經發布關卡保存（未改動共用 index／HEAD／工作目錄）：下輪仍會重送")
        return False
    print("[ACK] 送達回執已保存：" + "；".join(f"{k}={','.join(v)}" for k, v in codes.items()))
    return True


def cli():
    import argparse
    import hashlib
    import subprocess
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--defer-notifications")
    modes.add_argument("--send-prepared")
    args = parser.parse_args()
    if args.send_prepared:
        path = Path(args.send_prepared)
        if os.environ.get("ETF_PUBLISH_OK") != "true" or not path.is_file():
            notify("🚨 自動修復流程或資料發布未完成；系統將於下輪再試，尚未宣告恢復")
            return 1
        prepared = json.loads(path.read_text(encoding="utf-8"))
        # The notification must describe data that actually reached origin/main,
        # not an uncommitted local repair. No force, reset, or publication here.
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip()
        remote = subprocess.check_output(["git", "ls-remote", "origin", "refs/heads/main"], cwd=ROOT).decode().split()
        published = remote[0] if remote else None
        if published and published != head:
            # Another writer may legitimately have advanced main after our push.
            subprocess.check_call(["git", "fetch", "--no-tags", "--depth=20", "origin", published], cwd=ROOT)
            if subprocess.run(["git", "merge-base", "--is-ancestor", head, published], cwd=ROOT).returncode:
                published = None
        if not published:
            notify("🚨 自動修復發布結果無法確認；系統保留原警報待下輪重新核對")
            return 1
        for name, digest in prepared["data_sha256"].items():
            blob = subprocess.check_output(["git", "show", published + ":data/" + name], cwd=ROOT)
            if hashlib.sha256(blob.replace(b"\r\n", b"\n")).hexdigest() != digest:
                notify("🚨 自動修復候選與已發布資料不一致；系統下輪重新核對")
                return 1
        ack = prepared.get("ack") or {}
        ack_ok = True
        for i, message in enumerate(prepared["messages"]):
            delivered = notify(message)
            if ack and i == ack.get("message_index"):
                if delivered is True:
                    ack_ok = persist_ack(ack["codes"], head, published, prepared["data_sha256"].get("daily_state.json"))
                else:
                    print("[ACK] 承載提醒的訊息未送達：不寫回執，下輪仍會重送")
        return 1 if (NOTIFY_FAILED or not ack_ok) else 0   # 通知沒送達／回執沒保存都不能算成功（心跳依此步 outcome）
    if not args.defer_notifications:
        return run()
    ACK.clear()
    # D-063：資格查核照底版原樣先執行、以真實 notify 送出（其訊息本身標明「發布前尚未生效」，
    # notified／notify_pending 只在確認送達後才寫入，失敗下輪重送）；行情／補查等 main() 訊息才延到發布核驗後。
    check_eligibility()
    messages = []
    original = globals()["notify"]
    globals()["notify"] = messages.append
    try:
        main()
        data_hashes = {}
        for name in ("dividend_info.json", "_base.json", "daily_state.json", "known_codes.json",
                     "etf_pool_cache.json", "excluded_products.json"):
            path = ROOT / "data" / name
            if path.is_file():
                data_hashes[name] = hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        path = Path(args.defer_notifications)
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {"messages": messages, "data_sha256": data_hashes}
        if any(ACK.values()) and ACK_MESSAGE[0] in messages:
            doc["ack"] = {"message_index": messages.index(ACK_MESSAGE[0]), "codes": {k: v for k, v in ACK.items() if v}}
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        print("[NOTIFY] 一般／補查通知 %d 則已準備，待發布核驗後才送；資格查核通知另依底版流程（送達才記錄）"
              % len(messages))
    finally:
        globals()["notify"] = original
    return 1 if (NOTIFY_FAILED or ELIG_FAILED) else 0


if __name__ == "__main__":
    sys.exit(cli())

