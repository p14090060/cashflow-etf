"""
scripts/fetch_dividend_calendar.py
多源除息行事曆抓取：TWSE ETFortune（主）→ 上櫃 MOPS 分配收益公告 → FinMind（副）→ MoneyDJ（三源）
- TWSE 金額為 0 時自動向 FinMind 補查
- TWSE + FinMind 都查無時，再試 MoneyDJ HTML 解析
- 三源全無且距除息日 ≤ 7 天 → TG 通知
- amount=null 代表真正查無，前端顯示「待公告」
- 發放日：TWSE bulk 第 5 欄（收益分配發放日）與 MOPS 詳頁（收益分配發放日）都存成 pay_date
輸出 data/dividend_calendar.json

2026-12-12（第 2 批・本次配息）：
- 上櫃 ETF 新增 MOPS 分配收益公告（t108sb30 清單／t108sb19 詳頁，見 scripts/mops_distribution.py），
  身分以詳頁「交易證券代號」核對；投信預估（評價結果）先寫入，較晚的實際配發金額公告同日覆蓋。
- 上市身分驗證：每輪一次載入 SITCA 公會 ETF 基本資料月報（整張代號↔簡稱／全名表，
  最多 2 次請求），上市列以同代號＋同簡稱核對；月報沒有該代號（新上市）不阻擋，只記數。
- 公告讀取上限不動：ETFortune 仍是每輪 2 頁、4 篇詳頁；MOPS 另計 1 次清單＋每輪最多 4 篇詳頁。

收錄母體（2026-11-17 漏收修補）：本輪有效 data/_base.json 的 ETF 全池（與 mis_fetcher 同一套商品政策：
K 尾碼／ETN／無合格 ETF 類型證據一律不收），主動／被動同規則；不再用固定 20 檔白名單。
- 新覆蓋商品只採 TWSE bulk 官方公告：日期照列，官方正額才採，空白／無法判讀 → null（不填 0、不用別期補）。
- 逐檔補查（TWSE per-ETF／FinMind／MoneyDJ）與 TG 告警只限 SUPPLEMENT_CODES（原 20 檔），不因擴池放大。
- 同代號同除息日官方金額矛盾 → null 並告警，不挑其中一筆；保留前值只限同一除息日（不跨期沿用）。
- _base／商品政策讀不到 → 保留現有檔案不寫；bulk 部分月份失敗 → 本輪沒抓到的既有未過期公告保留。

全池第三方預估（2026-11-30，契約見證據 c-all-dividend-estimate-implementation/CONTRACT.md）：
- 待辦＝全池中「有官方除息事件、沒有官方正額」的全部未來事件（不限 20 檔、TOP100、投信或代號；無事件者列缺口表）。
- 同基金＋同除息日的第三方正額（Yahoo股市 QuoteDividendStore／MoneyDJ 配息記錄 col02 除息日）→ amount_state=estimate；
  官方正額一出現就直接取代（不因差異拒用、不發 TG）；兩源矛盾／來源確認撤回 → 未知；暫時失敗保留舊預估至 72 小時。
- 每次 writer 呼叫第三方 HTTP 至多 20 次（兩源合計、不跟轉址、間隔 ≥1 秒、逾時即止、不重試）；
  workflow 失敗重來 3 次時每次各自計 20，不是三次合計 20。
- 預設不發任何第三方請求：環境變數 DIV_ESTIMATE_SOURCES（yahoo,moneydj）由正式發布方案決定是否啟用；未啟用時既有預估照 72 小時過期。
"""
import json, sys, ssl, os, datetime, re, time, urllib.request, urllib.parse, urllib.error, hashlib, html as _html, math
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mops_distribution                                     # 第 2 批：上櫃 MOPS 分配收益公告

ROOT     = Path(__file__).parent.parent
OUT      = ROOT / "data" / "dividend_calendar.json"
BASE     = ROOT / "data" / "_base.json"
BASE_URL = "https://www.twse.com.tw/rwd/zh/ETFortune/dividendList"
HEADERS  = {"User-Agent": "ETF-dividend-fetcher/1.0 (github.com/p14090060/cashflow-etf)"}

FINMIND_TOKEN = os.environ.get("FINMIND_TOKEN", "")
TG_TOKEN      = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID    = os.environ.get("TELEGRAM_CHAT_ID", "")
ALERT_DAYS    = 7   # 歷史常數（2026-12-14 起 TG 改由 alert_due 判斷：除息前最後一個交易日仍查無才發）

# 逐檔補查名單（原 LAZY_WATCHLIST）：只決定誰可以多打 per-ETF／FinMind／MoneyDJ 與 TG 告警，不是收錄白名單
SUPPLEMENT_CODES = LAZY_WATCHLIST = {
    '0050', '0056', '006208', '00878', '00919', '00929', '00940', '00939',
    '00936', '00930', '00932', '00713', '00701', '00850', '00757',
    '00646', '00662', '00679B', '00687B', '00772B',
}

# 人工確認的配息金額（僅在自動源查無時補入，自動源有資料則以官方為準）
# 同一期規則：必須寫明 ex_dividend_date 且等於目標除息日才套用；沒有日期的舊條目（下面 00939）不再跨期套用，也不替它補日期。
_MANUAL_OVERRIDE: dict = {
    "00939": {"amount": 0.072, "amount_source": "Gavin 人工確認"},
    # 2026-12 期：PO 2026-12-14 要求「上 google 查，不要再給待公告」。以下皆為投信期前「預估」金額（WebSearch 查證 12-14），
    # 非實際配發；官方實際金額一出現（TWSE／MOPS）即以官方為準（本清單只在自動源查無時套用）。查無或來源矛盾者不列（12-14 起已全數補上）。
    "00404A": {"amount": 0.3, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：工商時報 12-02／12-10）"},
    "00730": {"amount": 0.12, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人 12 月除息 ETF 一覽）"},
    "00896": {"amount": 0.3, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人一覽／口袋證券（PO 截圖））"},
    "00900": {"amount": 0.125, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人 12 月除息 ETF 一覽）"},
    "00915": {"amount": 0.6, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人一覽／口袋證券（PO 截圖））"},
    "00919": {"amount": 1.25, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：群益 11-30 期前公告（經理人、工商時報））"},
    "00926": {"amount": 1.9, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：數位時代／CMoney（PO 截圖））"},
    "00934": {"amount": 0.4, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人一覽（PO 截圖））"},
    "00944": {"amount": 0.109, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽）"},
    "00952": {"amount": 0.12, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽）"},
    "00963": {"amount": 0.1, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽）"},
    "00964": {"amount": 0.08, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽）"},
    "00971": {"amount": 1.0, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：數位時代 12 月除息 ETF）"},
    "00972": {"amount": 0.22, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽）"},
    "009802": {"amount": 0.189, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人 12 月除息 ETF 一覽）"},
    "009803": {"amount": 0.48, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：玉山投信公告（TVBS、三立））"},
    "00981A": {"amount": 0.47, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：統一投信 12-01 期前公告（聯合報、數位時代））"},
    "00982D": {"amount": 0.052, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人 12 月除息 ETF 一覽）"},
    "00983D": {"amount": 0.061, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人 12 月除息 ETF 一覽）"},
    "00929": {"amount": 0.38, "ex_dividend_date": "2026-12-17", "amount_source": "投信預估（人工查證 12-14：工商時報／數位時代 12 月一覽）"},
    "00728": {"amount": 2.706, "ex_dividend_date": "2026-12-18", "amount_source": "投信預估（人工查證 12-14：工商時報／數位時代 12 月一覽）"},
    "00918": {"amount": 1.55, "ex_dividend_date": "2026-12-18", "amount_source": "投信預估（人工查證 12-14：工商時報 12-01）"},
    "00713": {"amount": 1.25, "ex_dividend_date": "2026-12-21", "amount_source": "投信預估（人工查證 12-14：工商時報／數位時代 12 月一覽）"},
    "00907": {"amount": 0.268, "ex_dividend_date": "2026-12-23", "amount_source": "投信預估（人工查證 12-14：工商時報／數位時代 12 月一覽）"},
    "00961": {"amount": 0.06, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（PO 提供 12-14：Gemini 摘要，引 ETF資訊網等）"},
    "009809": {"amount": 0.215, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（PO 提供 12-14：Gemini 摘要，引永豐金證券等；WebSearch 另一來源亦為 0.215）"},
    "00999A": {"amount": 0.132, "ex_dividend_date": "2026-12-16", "amount_source": "投信預估（人工查證 12-14：經理人／新光證券 12 月一覽 0.132、口袋證券 0.13；另有報導稱淨值低於面額可能受限）"},
}
# 官方金額來源（可帶「（保留前值）」）；其餘一律是參考金額，只有寫了同一除息日的 amount_period 才能沿用（契約見證據 CONTRACT.md）
# MOPS＝上櫃分配收益公告的「實際配發金額」（2026-12-12 第 2 批新增）
OFFICIAL_AMOUNT_RE = re.compile(r"^(TWSE|TWSE × FinMind 核實|TWSE（FinMind 差異 [0-9]+%）|MOPS)(（保留前值）)?$")


def is_official_amount_source(src) -> bool:
    return isinstance(src, str) and OFFICIAL_AMOUNT_RE.match(src) is not None


def manual_for(code, ex_date):
    m = _MANUAL_OVERRIDE.get(code)
    if not m or m.get("ex_dividend_date") != ex_date:
        return None
    return {"amount": m["amount"], "amount_source": m["amount_source"], "amount_period": ex_date}

ROC_DATE_RE = re.compile(r'(\d{3})年(\d{2})月(\d{2})日')
TR_RE       = re.compile(r'<tr[^>]*>(.*?)</tr>', re.DOTALL | re.IGNORECASE)
TD_RE       = re.compile(r'<t[dh][^>]*>(.*?)</t[dh]>', re.DOTALL | re.IGNORECASE)
TAG_RE      = re.compile(r'<[^>]+>')
CODE_RE     = re.compile(r'^[0-9]{4,6}[A-Z]?$')


def roc_to_iso(text: str) -> str:
    m = ROC_DATE_RE.search(str(text).strip())
    if not m:
        return ""
    try:
        year  = int(m.group(1)) + 1911
        month = int(m.group(2))
        day   = int(m.group(3))
        datetime.date(year, month, day)
        return f"{year:04d}-{month:02d}-{day:02d}"
    except ValueError:
        return ""


def strip_tags(html: str) -> str:
    return TAG_RE.sub("", html).strip()


def ssl_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode    = ssl.CERT_NONE
    return ctx


def notify_tg(msg: str):
    print(f"[TG] {msg}")
    if not TG_TOKEN or not TG_CHAT_ID:
        return False
    try:
        data = json.dumps({"chat_id": TG_CHAT_ID, "text": msg}).encode()
        req  = urllib.request.Request(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            data=data,
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
        return True
    except Exception as e:
        print(f"[TG ERROR] {e}", file=sys.stderr)
        return False


def _alert_key(code, ex_date):
    return f"{code}|{ex_date}"


def split_no_amount_alerts(alerts, old_meta, today_str):
    """同一檔＋同一除息日，同一個台北日只推一次「配息金額查無」（PO 2026-12-08 同意）。

    已推紀錄存在上一份 dividend_calendar.json 的 _meta.no_amount_alerted = {date, keys}；
    日期不是今天就當作沒推過（隔天照常提醒）。紀錄缺漏或格式不符 → 視為沒推過（寧可重複，不漏推）。
    回傳 (本輪要推的, 今天已推過而略過的, 今天已推過的 keys)。
    """
    rec = (old_meta or {}).get("no_amount_alerted")
    sent = set()
    if isinstance(rec, dict) and rec.get("date") == today_str and isinstance(rec.get("keys"), list):
        sent = {k for k in rec["keys"] if isinstance(k, str)}
    send, skip = [], []
    for a in alerts:
        (skip if _alert_key(a[0], a[2]) in sent else send).append(a)
    return send, skip, sent


# ── Source 1: TWSE ETFortune bulk list ──────────────────────────────

def _parse_twse_html(html: str) -> list:
    results = []
    for tr_m in TR_RE.finditer(html):
        cells = [strip_tags(td_m.group(1)) for td_m in TD_RE.finditer(tr_m.group(1))]
        if len(cells) < 6:
            continue
        code = cells[0]
        if not CODE_RE.match(code):
            continue
        ex_date = roc_to_iso(cells[2])
        if not ex_date:
            continue
        try:
            amount = float(cells[5].replace(",", ""))
        except (ValueError, IndexError):
            amount = None                      # 空白／無法判讀＝金額未定，不是 0
        if amount is not None and not (amount > 0 and amount == amount and amount != float("inf")):
            amount = None                      # 只有官方正額才採用
        results.append({"code": code, "name": cells[1], "ex_dividend_date": ex_date, "amount": amount,
                        # 第 4 欄＝收益分配基準日、第 5 欄＝收益分配發放日（表頭已在 _parse_twse_report 核對）
                        "record_date": roc_to_iso(cells[3]) or None,
                        "pay_date": roc_to_iso(cells[4]) or None})
    return results


# bulk 月份「成功」＝確認是本程式支援的官方配息清單（R1 F2）：HTTP 200 的維護頁／登入頁／改版或損壞頁面
# 不是「完整的空清單」，必須計為該月份失敗（沿既有 partial 保留）。合法空結果＝官方表頭完整、tbody 沒有任何資料列。
_REPORT_TABLE_RE = re.compile(r'<table[^>]*\bid="myTable"[^>]*>(.*?)</table>', re.DOTALL | re.IGNORECASE)
_THEAD_RE = re.compile(r'<thead[^>]*>(.*?)</thead>', re.DOTALL | re.IGNORECASE)
_TBODY_RE = re.compile(r'<tbody[^>]*>(.*?)</tbody>', re.DOTALL | re.IGNORECASE)
_REPORT_HEAD = ("證券代號", "證券簡稱", "除息交易日", "收益分配基準日", "收益分配發放日", "收益分配金額")


def _parse_twse_report(html: str):
    """回傳 (rows, None)＝確認為官方清單（rows 可為空＝合法空結果）；(None, 原因)＝不是可用的官方報表。"""
    tables = _REPORT_TABLE_RE.findall(html)
    if len(tables) != 1:
        return None, f"找不到唯一的官方配息表（myTable×{len(tables)}）"
    head, body = _THEAD_RE.search(tables[0]), _TBODY_RE.search(tables[0])
    if not head or not body:
        return None, "官方配息表缺 thead／tbody"
    cols = [strip_tags(m.group(1)) for m in TD_RE.finditer(head.group(1))]
    if len(cols) < 6 or any(not c.startswith(want) for c, want in zip(cols, _REPORT_HEAD)):
        return None, f"官方配息表欄位不符：{cols[:6]}"
    trs = TR_RE.findall(body.group(1))
    rows = _parse_twse_html(body.group(1))
    if len(rows) != len(trs):
        return None, f"官方配息表有 {len(trs) - len(rows)} 列無法判讀（共 {len(trs)} 列）"
    return rows, None


def fetch_twse_bulk(status=None) -> list:
    """status（dict，選填）：寫入 {"failed": 失敗月份數}，供 main 判斷本輪清單是否完整。"""
    today = datetime.date.today()
    all_rows = []
    failed = 0
    d = today.replace(day=1)
    for _ in range(3):
        ds = d.strftime("%Y%m%d")
        try:
            print(f"[TWSE] 抓取 {ds} …")
            req = urllib.request.Request(f"{BASE_URL}?date={ds}", headers=HEADERS)
            with urllib.request.urlopen(req, timeout=15, context=ssl_ctx()) as r:
                html = r.read().decode("utf-8")
            rows, why = _parse_twse_report(html)
            if rows is None:
                raise ValueError(f"回應不是可用的官方配息清單（{why}）")
            print(f"[TWSE] 解析 {len(rows)} 筆")
            all_rows.extend(rows)
        except Exception as e:
            print(f"[TWSE] ⚠ {ds} 失敗：{e}", file=sys.stderr)
            failed += 1
        d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    if status is not None:
        status["failed"] = failed
    return all_rows


# ── Source 2: TWSE ETFortune per-ETF query ─────────────────────────

def fetch_twse_per_etf(code: str, today_str: str, ex_date: str = None) -> float:
    """逐支查 TWSE ETFortune，可能比 bulk 早出現金額。只採「代號＝目標基金」且「除息日＝目標除息日」的列（同基金同一期）。
    URL 的 stkNo 不是回應的身分證明：別基金的列（即使同日）不採用、也不參與衝突判斷。"""
    start = datetime.date.today().strftime("%Y%m%d")
    url   = f"{BASE_URL}?stkNo={code}&startDate={start}"
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=15, context=ssl_ctx()) as r:
            html = r.read().decode("utf-8")
        rows = _parse_twse_html(html)
        same = {r["amount"] for r in rows
                if ex_date and r["code"] == code and r["ex_dividend_date"] == ex_date and (r["amount"] or 0) > 0}
        if len(same) == 1:
            return same.pop()
        if len(same) > 1:
            print(f"[TWSE-ETF] {code} 除息日 {ex_date} 金額矛盾 {sorted(same)}，不採用", file=sys.stderr)
    except Exception as e:
        print(f"[TWSE-ETF] {code} 失敗：{e}", file=sys.stderr)
    return 0.0


# ── Source 3: FinMind TaiwanStockDividend ──────────────────────────


def finmind_amount_for(records, code, ex_date):
    """同基金、CashExDividendTradingDate＝目標除息日的正額；缺欄位／壞日期／只有資料日或上期／同日矛盾 → 0（未知）。"""
    if not isinstance(ex_date, str):
        return 0.0
    amounts = set()
    for x in records if isinstance(records, list) else []:
        if not isinstance(x, dict) or x.get("stock_id", code) != code:
            continue
        d = x.get("CashExDividendTradingDate")
        try:
            if not isinstance(d, str) or datetime.date.fromisoformat(d).isoformat() != d or d != ex_date:
                continue
        except ValueError:
            continue
        vals = set()
        for field in ("cash_dividend", "CashEarningsDistribution"):
            try:
                v = float(x.get(field) or 0)
            except (TypeError, ValueError):
                continue
            if v > 0 and v == v and v != float("inf"):
                vals.add(v)
        amounts |= vals
    if len(amounts) == 1:
        return amounts.pop()
    if len(amounts) > 1:
        print(f"[FinMind] {code} 除息日 {ex_date} 金額矛盾 {sorted(amounts)}，不採用", file=sys.stderr)
    return 0.0


def fetch_finmind_dividend(code: str, ex_date: str = None) -> float:
    """FinMind 近 90 天現金配息中，除息交易日＝目標除息日的金額（同一期）；不再取最新一筆。"""
    if not FINMIND_TOKEN:
        print(f"[FinMind] 無 token，跳過 {code}")
        return 0.0
    start  = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()
    params = urllib.parse.urlencode({
        "dataset":    "TaiwanStockDividend",
        "data_id":    code,
        "start_date": start,
        "token":      FINMIND_TOKEN,
    })
    try:
        req = urllib.request.Request(
            f"https://api.finmindtrade.com/api/v4/data?{params}",
            headers={"User-Agent": HEADERS["User-Agent"]},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode())
        if data.get("status") == 402:
            print(f"[FinMind] 配額用完，跳過 {code}")
            return 0.0
        return finmind_amount_for(data.get("data", []), code, ex_date)
    except Exception as e:
        print(f"[FinMind] {code} 失敗：{e}", file=sys.stderr)
    return 0.0



# ── Source 4: MoneyDJ（已併入下方全池預估；col01＝配息基準日、col02＝除息日）──


# ── 全池第三方預估（2026-11-30）─────────────────────────────────────
# 信任邊界：writer 讀到原始回應 → 只取目標基金＋目標除息日那一列 → 存「來源 URL、來源用語、原件 sha256、取到的那一列」。
# Gate 只能驗這些欄位彼此一致（代號、除息日、金額、時序、URL 樣式），驗不了原件真偽；原件不進 repo。
EST_SOURCE_LABEL = "第三方預估"
EST_BUDGET       = 20          # 每次 writer 呼叫的第三方 HTTP 上限（兩源合計）
EST_GAP_S        = 1.0         # 請求間隔下限
EST_TIMEOUT_S    = 15
EST_TTL          = datetime.timedelta(hours=72)
EST_NEAR_DAYS    = 30          # 近期優先區（只影響排序，不是覆蓋上限）
YAHOO, MONEYDJ   = "Yahoo股市", "MoneyDJ"
THIRD_PARTY_TERMS = {   # 實際來源頁樣式與官方條款頁；只陳述條件，不代表已獲授權
    "Yahoo股市": {"page": "https://tw.stock.yahoo.com/quote/<代號>.TW|TWO/dividend",
                 "terms": "https://legal.yahoo.com/tw/zh-hant/yahoo/terms/otos/index.html", "authorization": "未取得"},
    "MoneyDJ":   {"page": "https://www.moneydj.com/etf/x/basic/basic0005.xdjhtm?etfid=<代號>.tw",
                 "terms": "https://www.moneydj.com/z/ABMoneydj/aboutTermsService.djhtm", "authorization": "未取得"},
}
EST_TERMS        = {YAHOO: "現金股利", MONEYDJ: "配息總額"}       # 來源頁面實際欄名，不改寫成「預估」
TZ_TW            = datetime.timezone(datetime.timedelta(hours=8))


def _now():
    """有時區的絕對時間（測試可替換）。"""
    return datetime.datetime.now(TZ_TW)


def _today_tw():
    """台北日期。Runner 跑在 UTC，date.today() 在台北 00:00～08:00 會落後一天，
    與 estimate_round.at（台北時間）不同日 → publish_gate 擋下（2026-12-01 16:20Z 實例）。"""
    return _now().date()


def _iso(t):
    return t.astimezone(TZ_TW).isoformat(timespec="seconds")


def yahoo_url(code, otc):
    return f"https://tw.stock.yahoo.com/quote/{code}.{'TWO' if otc else 'TW'}/dividend"


def moneydj_url(code):
    return f"https://www.moneydj.com/etf/x/basic/basic0005.xdjhtm?etfid={code}.tw"


def est_sources_enabled():
    raw = os.environ.get("DIV_ESTIMATE_SOURCES", "")
    names = {"yahoo": YAHOO, "moneydj": MONEYDJ}
    return [names[x] for x in ("yahoo", "moneydj") if x in {p.strip().lower() for p in raw.split(",")}]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                           # 3xx 直接當失敗，不跟轉址（轉址也算一次請求）


def _est_http(url):
    """單次 GET（不跟轉址、不重試、逾時即止）。回 (HTTP 狀態, bytes)；網路／逾時例外往上丟。測試以替身取代這個函式。"""
    opener = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=ssl_ctx()))
    req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
    try:
        with opener.open(req, timeout=EST_TIMEOUT_S) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def _undefined_to_null(s):
    """SSR 內嵌物件含 JavaScript undefined：只在字串外改成 null，不 eval。"""
    out, i, inside, esc, n = [], 0, False, False, len(s)
    while i < n:
        c = s[i]
        if inside:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                inside = False
            i += 1
            continue
        if c == '"':
            inside = True
        if c == "u" and s.startswith("undefined", i) and not (i and (s[i - 1].isalnum() or s[i - 1] == "_")):
            out.append("null"); i += 9
            continue
        out.append(c); i += 1
    return "".join(out)


_AMT_TXT_RE = re.compile(r"^[0-9]+(\.[0-9]+)?$")
_YH_EXDATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})T00:00:00\+08:00$")


def _pos_amount(txt):
    if not isinstance(txt, str) or not _AMT_TXT_RE.match(txt.strip()):
        return None
    v = float(txt)
    return v if v > 0 and math.isfinite(v) else None


def parse_yahoo(raw, code, otc):
    """('ok', rows)＝目標 QuoteDividendStore key 下的 dividends 陣列；('bad', 原因)＝不是可用的股利頁（維護／驗證／改版）。"""
    try:
        s = raw.decode("utf-8")
        marker = "root.App.main = "
        if s.count(marker) != 1:
            return "bad", f"root.App.main ×{s.count(marker)}"
        obj, _ = json.JSONDecoder().raw_decode(_undefined_to_null(s.split(marker, 1)[1]))
        store = obj["context"]["dispatcher"]["stores"]["QuoteDividendStore"]
        node = store[f"dividend-combineCashAndStock--payYear-{code}.{'TWO' if otc else 'TW'}-true"]
        rows = node["data"]["dividends"]
        if not isinstance(rows, list):
            return "bad", "dividends 不是陣列"
        return "ok", rows
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, IndexError) as e:
        return "bad", f"{type(e).__name__}: {e}"[:160]


_EMPTY_AMT = ("-", "")       # 頁面合法空值（尚未公布）；其他不能判定的金額字串＝格式損壞


def _legal_empty(txt):
    return isinstance(txt, str) and txt.strip() in _EMPTY_AMT


def _valid_iso_day(s):
    try:
        return datetime.date.fromisoformat(s).isoformat() == s
    except (TypeError, ValueError):
        return False


def yahoo_event(rows, code, ex_date):
    """目標基金＋目標除息日的 SUB 列。回 ('found', 金額, 原列) ／ ('absent', None, None) ／ ('conflict', 金額集合, 原列們)
    ／ ('bad', 原因, None)。
    R1 F1：整張表先逐列核對結構——頁面既有的年度合計列（recordType=YEAR，symbol 為空或本檔）照常略過；
    SUB 列必須是本檔、exDate 是合法日期、現金欄是正額或合法空值（'-'／''）。任何一列不能判定 → bad（暫時失敗），
    不能略過後當成「事件不存在」去撤回舊預估；只有整張表都合法、且目標事件確實不存在或合法空值時才 absent。"""
    hits = []
    for r in rows:
        if not isinstance(r, dict):
            return "bad", "股利表有非物件列", None
        rt = r.get("recordType")
        if rt == "YEAR":
            if r.get("symbol") not in (None, code):
                return "bad", f"年度列代號不是本檔：{r.get('symbol')!r}", None
            continue
        if rt != "SUB":
            return "bad", f"未知列型：{rt!r}", None
        if r.get("symbol") != code:
            return "bad", f"目標 key 內出現其他代號：{r.get('symbol')!r}", None
        m = _YH_EXDATE_RE.match(r["exDate"]) if isinstance(r.get("exDate"), str) else None
        if not m or not _valid_iso_day(m.group(1)):
            return "bad", f"事件列除息日無法判讀：{r.get('exDate')!r}", None
        exd = r.get("exDividend")
        cash = exd.get("cash") if isinstance(exd, dict) else None
        v = _pos_amount(cash)
        if v is None and not _legal_empty(cash):
            return "bad", f"事件列現金欄無法判讀：{cash!r}", None
        if m.group(1) == ex_date and v is not None:
            hits.append((v, {"symbol": r["symbol"], "recordType": "SUB", "exDate": r["exDate"],
                             "period": r.get("period") if isinstance(r.get("period"), str) else "", "cash": cash}))
    vals = {v for v, _ in hits}
    if len(vals) == 1:
        return "found", vals.pop(), hits[0][1]
    if len(vals) > 1:
        return "conflict", sorted(vals), [h for _, h in hits]
    return "absent", None, None


_MDJ_TABLE_RE  = re.compile(r'<table[^>]*\bid="ctl00_ctl00_MainContent_MainContent_gvTbl"[^>]*>(.*?)</table>', re.S | re.I)
_MDJ_ACTION_RE = re.compile(r'<form[^>]*\baction="\./basic0005\.aspx\?etfid=([0-9A-Za-z]+)\.tw"', re.I)
_MDJ_HEAD      = ["配息基準日", "除息日", "登記日", "發放日", "幣別", "配息總額", "年化配息率(%)"]
_MDJ_DATE_RE   = re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$")


def _cell(x):
    return _html.unescape(TAG_RE.sub("", x)).replace("\xa0", " ").strip()


def parse_moneydj(raw, code):
    """('ok', rows)＝本檔（表單 etfid 與標題〈代號.TW〉）的配息記錄表、表頭完全相符；col01＝配息基準日，col02＝除息日。"""
    try:
        s = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return "bad", f"UnicodeDecodeError: {e}"[:160]
    act = _MDJ_ACTION_RE.findall(s)
    if len(act) != 1 or act[0].upper() != code.upper() or f"〈{code}.TW〉" not in s.upper():
        return "bad", f"頁面身分不是 {code}（etfid={act[:2]}）"
    tables = _MDJ_TABLE_RE.findall(s)
    if len(tables) != 1:
        return "bad", f"配息記錄表 ×{len(tables)}"
    head = [_cell(x) for x in re.findall(r"<th[^>]*>(.*?)</th>", tables[0], re.S | re.I)]
    if head != _MDJ_HEAD:
        return "bad", f"表頭不符：{head[:7]}"
    body = re.search(r"<tbody[^>]*>(.*?)</tbody>", tables[0], re.S | re.I)
    if not body:
        return "bad", "缺 tbody"
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body.group(1), re.S | re.I):
        tds = [_cell(x) for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
        if len(tds) != 7:
            return "bad", f"資料列欄數 {len(tds)}"
        m = _MDJ_DATE_RE.match(tds[1])
        try:
            ex = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat() if m else None
        except ValueError:
            ex = None
        # R1 F1：除息日（col02）不是合法日期、幣別空白、金額不是正額也不是合法空值 → 整頁 bad（暫時失敗），
        # 不略過該列再把目標事件判成「不存在」
        if ex is None:
            return "bad", f"除息日無法判讀：{tds[1]!r}"
        if not tds[4]:
            return "bad", "幣別空白"
        if _pos_amount(tds[5]) is None and not _legal_empty(tds[5]):
            return "bad", f"配息總額無法判讀：{tds[5]!r}"
        rows.append({"base_date": tds[0], "ex_date": ex, "ex_date_text": tds[1], "currency": tds[4], "amount_text": tds[5]})
    return "ok", rows


def moneydj_event(rows, code, ex_date):
    hits = [(v, {"code": code, "base_date": r["base_date"], "ex_date": r["ex_date"], "currency": r["currency"], "amount": r["amount_text"]})
            for r in rows if r["ex_date"] == ex_date and r["currency"] == "台幣"
            for v in [_pos_amount(r["amount_text"])] if v is not None]
    vals = {v for v, _ in hits}
    if len(vals) == 1:
        return "found", vals.pop(), hits[0][1]
    if len(vals) > 1:
        return "conflict", sorted(vals), [h for _, h in hits]
    return "absent", None, None


def fetch_moneydj_dividend(code: str, ex_date_str: str) -> float:
    """相容舊呼叫：單次讀 MoneyDJ，只採除息日（col02）＝目標除息日的正額；不再當補查來源（見 estimate_round）。"""
    try:
        st, raw = _est_http(moneydj_url(code))
    except Exception as e:
        print(f"  [MoneyDJ] {code} 失敗：{e}", file=sys.stderr)
        return 0.0
    ok, rows = parse_moneydj(raw, code) if st == 200 else ("bad", st)
    if ok != "ok":
        return 0.0
    r, v, _ = moneydj_event(rows, code, ex_date_str)
    return v if r == "found" else 0.0


def _check_one(source, code, ex_date, otc):
    """回 (結果, 證據或原因)。結果：found／absent／conflict／fail。"""
    url = yahoo_url(code, otc) if source == YAHOO else moneydj_url(code)
    at = _now()
    try:
        status, raw = _est_http(url)
    except Exception as e:
        return "fail", f"{type(e).__name__}: {e}"[:160], url, at
    if status != 200:
        return "fail", f"HTTP {status}", url, at
    ok, rows = parse_yahoo(raw, code, otc) if source == YAHOO else parse_moneydj(raw, code)
    if ok != "ok":
        return "fail", rows, url, at
    res, val, rec = yahoo_event(rows, code, ex_date) if source == YAHOO else moneydj_event(rows, code, ex_date)
    if res == "bad":
        return "fail", val, url, at                     # 結構不能判定＝暫時失敗，不是來源撤回
    if res == "found":
        return "found", {"source": source, "url": url, "source_term": EST_TERMS[source], "value": val,
                         "checked_at": _iso(at), "sha256": hashlib.sha256(raw).hexdigest(), "record": rec}, url, at
    return res, (val if res == "conflict" else None), url, at


def _otc_evidence():
    """已驗商品市場證據：etf_pool_cache.json 新格式列的 is_otc（ISIN 上市／上櫃區段）。讀不到或格式不符 → {}（該檔不查 Yahoo）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import product_policy
        rows = json.loads(product_policy.EVIDENCE_FILE.read_text(encoding="utf-8"))
        product_policy.validate_evidence_rows(rows)
        return {r["code"]: r["is_otc"] for r in rows if isinstance(r, dict) and isinstance(r.get("is_otc"), bool)}
    except Exception as e:
        print(f"  [EST] 讀不到商品市場證據（{type(e).__name__}），本輪不查 Yahoo", file=sys.stderr)
        return {}


EST_ROUND_MAX = datetime.timedelta(minutes=15)   # 一輪 writer 的時間上限（20 請求 ×（逾時 15 秒＋間隔 1 秒）≈ 5.3 分，留餘裕）


def _fresh(evs, now):
    """now＝本輪完成時間。滿 72 小時即逾期（與 MIS expires_at <= now 一致）；晚於完成時間的 checked_at 不可能是真的查核 → 丟棄。"""
    out = []
    for ev in evs or []:
        try:
            t = datetime.datetime.fromisoformat(ev["checked_at"])
        except (KeyError, TypeError, ValueError):
            continue
        if t.tzinfo is not None and now - EST_TTL < t <= now:
            out.append(ev)
    return out


def _apply_estimate(entry, evidence, now, code):
    """依目前有效證據決定 entry 的預估狀態（沒有官方正額時才呼叫）。"""
    for k in ("amount_state", "estimate"):
        entry.pop(k, None)
    evs = _fresh(evidence, now)
    vals = {ev["value"] for ev in evs}
    if len(vals) == 1:
        v = vals.pop()
        first = min(datetime.datetime.fromisoformat(ev["checked_at"]) for ev in evs)
        entry.update({"amount": v, "amount_source": EST_SOURCE_LABEL, "amount_period": entry["ex_dividend_date"],
                      "amount_state": "estimate",
                      "estimate": {"code": code, "ex_dividend_date": entry["ex_dividend_date"], "value": v,
                                   "expires_at": _iso(first + EST_TTL), "evidence": sorted(evs, key=lambda e: e["source"])}})
        return "estimate"
    if entry.get("amount_source") == EST_SOURCE_LABEL:
        entry.update({"amount": None, "amount_source": None})
        entry.pop("amount_period", None)
    return "conflict" if len(vals) > 1 else "unknown"


EST_RESULT_CAL_SOURCE = "TWSE 收益分配公告（實際配發金額）"   # 與 official_frequency.RESULT_CAL_SOURCE 相同（R3）


def _est_official(entry):
    """官方正額（TWSE bulk／逐檔、TPEx、MOPS 實際配發、R3 官方實際配發公告）→ 不進預估、直接取代。"""
    src = entry.get("amount_source")
    amt = entry.get("amount")
    return (isinstance(amt, (int, float)) and not isinstance(amt, bool) and amt > 0
            and (is_official_amount_source(src) or src in ("TPEx", EST_RESULT_CAL_SOURCE)
                 or src in mops_distribution.OFFICIAL_SOURCES or "tpex_evidence" in entry))


def estimate_round(candidates, conflicts, old_etfs, pool, today):
    """全池預估一輪：建待辦 → 公平排序 → 在請求上限內查 → 依證據更新 entry。回傳 _meta.estimate_round。"""
    now = _now()
    sources = est_sources_enabled()
    otc_map = _otc_evidence() if YAHOO in sources else {}
    queue, official, attempted, deferred = [], [], [], []
    for code, entry in candidates.items():
        ex = entry.get("ex_dividend_date")
        if code in conflicts or not isinstance(ex, str) or ex < today.isoformat():
            continue
        old = old_etfs.get(code) if isinstance(old_etfs.get(code), dict) else {}
        same = old.get("ex_dividend_date") == ex                     # 官方日期變動 → 舊預估與輪替紀錄全部失效
        if _est_official(entry):
            if same and old.get("amount_state") == "estimate" and entry.get("amount") != (old.get("estimate") or {}).get("value"):
                print(f"  [EST→OFFICIAL] {code} {ex} 官方 {entry.get('amount')} 取代預估 {(old.get('estimate') or {}).get('value')}")
            for k in ("amount_state", "estimate", "estimate_check"):
                entry.pop(k, None)
            official.append(code)
            continue
        if entry.get("amount") is not None and entry.get("amount_source") != EST_SOURCE_LABEL:
            continue                                                 # FinMind／人工等同期參考金額：沿用既有語意，不進預估
        entry["estimate_check"] = dict(old["estimate_check"]) if same and isinstance(old.get("estimate_check"), dict) else {}
        entry["_est_evidence"] = list(((old.get("estimate") or {}).get("evidence") or [])) if same else []
        queue.append(code)

    def key(code):
        e, ex = candidates[code], candidates[code]["ex_dividend_date"]
        last = e["estimate_check"].get("last_attempt") or ""
        near = (datetime.date.fromisoformat(ex) - today).days <= EST_NEAR_DAYS
        return (last, not near, ex, code)                            # 未查／最久未嘗試優先，其次近期，再依日期

    queue.sort(key=key)
    used, last_req = 0, None
    for code in queue:
        entry = candidates[code]
        ex = entry["ex_dividend_date"]
        srcs = [s for s in sources if s != YAHOO or code in otc_map]
        if not srcs:
            continue
        if used + len(srcs) > EST_BUDGET:
            deferred.append(code)
            continue
        results = {}
        for s in srcs:
            if last_req is not None:
                wait = EST_GAP_S - (time.monotonic() - last_req)
                if wait > 0:
                    time.sleep(wait)
            res = _check_one(s, code, ex, otc_map.get(code, False))
            last_req = time.monotonic(); used += 1
            results[s] = res
        evs = {ev["source"]: ev for ev in entry["_est_evidence"]}
        summary = []
        for s, (res, val, url, at) in results.items():
            summary.append(f"{s}:{res}")
            if res == "found":
                evs[s] = val
            elif res in ("absent", "conflict"):
                evs.pop(s, None)                                     # 完整有效回應：該源撤回／無金額／自相矛盾 → 不再採用
            # fail：暫時失敗，不冒稱撤回，舊證據照 72 小時規則
        entry["_est_evidence"] = list(evs.values())
        any_found = any(r[0] == "found" for r in results.values())
        ck = entry["estimate_check"]
        done = _now()                                                # 該檔請求全部完成的時間（≥ 各來源 checked_at）
        ck["last_attempt"] = _iso(done)
        ck["attempts"] = int(ck.get("attempts") or 0) + 1
        ck["last_result"] = "found" if any_found else ("fail" if all(r[0] == "fail" for r in results.values()) else
                                                        "conflict" if any(r[0] == "conflict" for r in results.values()) else "absent")
        if any_found:
            ck["last_success"] = _iso(done)
        attempted.append({"code": code, "ex_dividend_date": ex, "results": summary})
        print(f"  [EST] {code} {ex} → {', '.join(summary)}")

    fin = _now()                                                     # 本輪完成時間：72 小時與時序都以它判定
    for code in queue:
        entry = candidates[code]
        state = _apply_estimate(entry, entry.pop("_est_evidence"), fin, code)
        if state == "conflict":
            entry["estimate_check"]["last_result"] = "conflict"
            print(f"  [EST-CONFLICT] {code} {entry['ex_dividend_date']} 第三方來源金額互相矛盾 → 未知")
        if not entry["estimate_check"]:
            entry.pop("estimate_check")
    no_event = sorted(set(pool) - set(candidates))
    return {"at": _iso(now), "finished_at": _iso(fin), "sources_enabled": sources, "budget": EST_BUDGET, "requests": used,
            "per_call_limit_note": "上限為每次 writer 呼叫；workflow 重來時每次各自計算",
            "queue": len(queue), "attempted": attempted, "deferred": deferred, "official": sorted(official),
            "no_official_event": no_event}


# ── 收錄母體：本輪有效 _base.json 全池 ─────────────────────────────

def load_pool(today):
    """回傳 (合格代號集合, 被政策拿掉的 [(代號, 原因)], {代號: {name, otc}})；_base 無效、商品政策讀不到、
    有未核實的拿掉原因或母體為空 → (None, 原因, {})。與 mis_fetcher 同一套政策與安全語意：
    只有 K 尾碼／排除清單可逐檔拿掉。第三項是上櫃 MOPS 需要的名稱與市場別（全部來自同一份已驗過的 _base）。"""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from json_safe import load_strict, validate_base
        import product_policy
        base = load_strict(BASE)
        validate_base(base)
        listed = product_policy.listed_codes()
        evidence = product_policy.load_etf_evidence(as_of=today, listed=listed)
        keep, dropped = product_policy.split_etfs(base["etfs"], listed, evidence)
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", {}
    # R1 F1：與 MIS 相同的安全語意——只有已核實的不收錄商品（K 尾碼、排除清單）可以拿掉；
    # 缺證據／證據日期異常等未核實原因或空母體 → 本輪不能更新（不縮池發布、不刪既有公告、不推定退市）
    unverified = [(c, r) for c, r in dropped if r not in ("suffix-K", "excluded-list")]
    if unverified or not keep:
        return (None, f"{len(unverified)} 檔沒有有效的 ETF 類型證據 {unverified[:10]}" if unverified else "合格母體為空", {})
    rows = {e["code"]: {"name": e.get("name") or "", "otc": bool(e.get("otc"))} for e in keep}
    return {e["code"] for e in keep}, dropped, rows


def alert_due(today, ex_date, schedule):
    """「配息金額查無」TG 只在除息前最後一個交易日（含除息日當天以後）仍查無時發（PO 2026-12-14）。

    投信通常除息前 1～3 天才公告實際金額，7 天窗口前幾天推的幾乎都是「還沒公告，屬正常」。
    today 與 ex_date 之間（不含兩端）還有交易日 → 還不到時候，回 False。
    休市表（mis_fetcher.fetch_holiday_schedule）不可用時，國定假日無法排除 → 改容許 1 個工作日，
    寧可早一天推，也不要因為漏算假日而拖到除息日之後。"""
    if isinstance(ex_date, str):
        ex_date = datetime.date.fromisoformat(ex_date)
    known = bool(schedule) and any(d.year == today.year for d in schedule) and \
        any(d.year == ex_date.year for d in schedule)
    between = 0
    d = today + datetime.timedelta(days=1)
    while d < ex_date:
        if d.weekday() < 5:
            name = (schedule or {}).get(d) if known else None
            if name is None or any(k in name for k in ("開始交易", "最後交易")):
                between += 1
        d += datetime.timedelta(days=1)
    return between <= (0 if known else 1)


_HOLIDAYS = []


def _holiday_schedule():
    """TWSE 休市表（同 mis_fetcher 那支、每輪最多請求 1 次）；抓不到回 None。"""
    if not _HOLIDAYS:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import mis_fetcher
            _HOLIDAYS.append(mis_fetcher.fetch_holiday_schedule())
        except Exception as e:
            print(f"  [HOLIDAY] 休市表讀取失敗（{type(e).__name__}），改用工作日保守判斷")
            _HOLIDAYS.append(None)
    return _HOLIDAYS[0]


def official_estimate_pending(code, ex_date, today):
    """同除息日已有「已核」TWSE 收益分配評價公告（投信預估）且尚未到公告寫明的現金收益公布日 → 該預估摘要；否則 None。

    2026-12-03/04：00940（除息 12-10）在 7 天告警窗內一天推 2 次「查無配息金額」，但網站早已顯示
    TWSE 11-25 公告的投信預估 0.06，實際金額依公告第 2 項於 12-08 才公布——在那之前「查無正額」是正常狀態。
    驗證與網站同一套（mis_fetcher.official_estimate_for：同代號、同除息日、唯一、原文重算、可信身分）；
    任何讀檔／驗證失敗 → None（照常告警，不因本函式出錯而靜音）。到了公布日當天仍無正額就恢復告警。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import mis_fetcher
        meta = json.load(open(ROOT / "data" / "dividend_info.json", encoding="utf-8"))["etfs"].get(code)
        names = {e.get("code"): e.get("name") for e in json.load(open(BASE, encoding="utf-8"))["etfs"] if isinstance(e, dict)}
        hit = mis_fetcher.official_estimate_for(code, meta, ex_date, names.get(code))
        if hit is None:
            return None
        oe = hit["official_estimate"]
        if not (today < datetime.date.fromisoformat(oe["cash_publish_date"])):
            return None
        return {"amount": hit["amount"], "announced_date": oe["announced_date"], "cash_publish_date": oe["cash_publish_date"]}
    except Exception as e:
        print(f"  [EST-PENDING] {code} 投信預估核對失敗（{type(e).__name__}: {e}），照常告警")
        return None


# ── 身分驗證：TWSE 一次載入 SITCA 整張代號↔全名表（PO 2026-12-08）────────────

def load_sitca_table(today):
    """一次載入 SITCA 投資投顧公會「ETF 基本資料」月報（整張代號↔簡稱／基金全名／分類）。

    回傳 (statement 或 None, attempts)。用 official_frequency 既有的讀取器，最多 SITCA_MONTHS＝2 次請求；
    讀不到只記事件、不阻擋日曆更新（沒有身分證據就不冒稱已核）。
    """
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import official_frequency
        return official_frequency.load_sitca(today)
    except Exception as e:                                  # 讀取器本身出錯：本輪沒有身分證據
        return None, [{"url": "sitca", "status": "failed", "reason": type(e).__name__}]


def listed_identity_problem(code, name, statement):
    """上市列身分：月報有同代號 → 簡稱必須相同（NFKC＋空白正規化，臺／台不互換）。
    月報沒有該代號（新上市、月報還沒更新）不算不符 → "absent"，照原行為收列、只記數；
    回傳 (status, detail／None)：verified／absent／conflict／unavailable。"""
    if not statement:
        return "unavailable", None
    rows = statement["rows"].get(code)
    if not rows:
        return "absent", None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import official_frequency
        if any(official_frequency._norm(r[0]) != official_frequency._norm(name) for r in rows):
            return "conflict", "SITCA %s 簡稱 %r ≠ TWSE 簡稱 %r" % (statement["report_month"], rows[0][0], name)
        return "verified", rows[0][1]
    except Exception:
        return "unavailable", None


# ── 上櫃 MOPS 分配收益公告（第 2 批・本次配息）─────────────────────────

def mops_calendar_entry(m, name):
    """MOPS 判讀結果 → 日曆列。預估（評價結果）標「MOPS 投信預估」並寫同一期 amount_period；
    實際配發金額標「MOPS」（官方金額）。兩者都留原文證據（網址／sha256／按鈕參數／公告日／序號／階段）。"""
    src = mops_distribution.ACTUAL_SOURCE if m["stage"] == "actual" else mops_distribution.ESTIMATE_SOURCE
    entry = {
        "code": m["code"], "name": name or m["name"],
        "ex_dividend_date": m["ex_dividend_date"], "pay_date": m["pay_date"],
        "amount": m["amount"], "amount_source": src,
        "mops_evidence": {
            "identity": {"code": m["code"], "name": m["name"], "market": "otc"},
            "url": m["url"], "sha256": m["sha256"],
            "request_params": dict(m["request_params"]),
            "announced_date": m["announced_date"], "seq": m["seq"], "stage": m["stage"],
            "checked_at": m["checked_at"],
            "record_date": m.get("record_date"), "cash_publish_date": m.get("cash_publish_date"),
        },
    }
    if m["stage"] == "estimate" and m["amount"] is not None:
        entry["amount_period"] = m["ex_dividend_date"]    # 參考金額：只認同一除息日（沿用既有契約）
    return entry


def _mops_stage(entry):
    ev = entry.get("mops_evidence") if isinstance(entry, dict) else None
    return ev.get("stage") if isinstance(ev, dict) else None


def apply_mops(candidates, m, name, today_str, events):
    """把一份 MOPS 判讀併進候選表；回傳動作（adopted／estimate_overridden／kept_older／kept_period／
    kept_twse／ignored_past）。規則：
    - 上市 TWSE 列是主來源：同除息日只補發放日，不覆蓋金額。
    - 上櫃：同除息日實際金額覆蓋預估；較早公告不覆蓋較晚公告；不同除息日只收「較近的未來期」。
    - 除息日已過 → 不進本次配息。
    """
    code = m["code"]
    if m["ex_dividend_date"] < today_str:
        return "ignored_past"
    new = mops_calendar_entry(m, name)
    cur = candidates.get(code)
    if cur is None:
        candidates[code] = new
        events.append((code, "mops_adopted",
                       "%s %s 除息 %s 發放 %s（公告 %s #%s）" % (
                           m["stage"], m["amount"], m["ex_dividend_date"], m["pay_date"],
                           m["announced_date"], m["seq"])))
        return "adopted"
    if cur.get("amount_source") in (None, "TWSE", "TWSE × FinMind 核實") or \
            str(cur.get("amount_source") or "").startswith("TWSE"):
        if cur.get("ex_dividend_date") == m["ex_dividend_date"] and not cur.get("pay_date"):
            cur["pay_date"] = m["pay_date"]
            events.append((code, "mops_pay_date_filled", m["pay_date"]))
        return "kept_twse"                                   # 主來源 TWSE：不動金額
    old_ex = cur.get("ex_dividend_date")
    if old_ex != m["ex_dividend_date"]:
        if old_ex < today_str or m["ex_dividend_date"] < old_ex:
            candidates[code] = new
            events.append((code, "mops_period_replaced", "%s → %s" % (old_ex, m["ex_dividend_date"])))
            return "adopted"
        return "kept_period"                                 # 既有列是更近的未來期
    old_ev = cur.get("mops_evidence") or {}
    if old_ev.get("stage") == "actual" and m["stage"] == "estimate":
        return "kept_older"                                  # 實際金額已是定案，不被預估蓋回
    if str(m["announced_date"]) < str(old_ev.get("announced_date") or ""):
        return "kept_older"
    old_amt = cur.get("amount")
    candidates[code] = new
    if _mops_stage(cur) == "estimate" and m["stage"] == "actual":
        events.append((code, "mops_estimate_overridden",
                       "%s → %s（預估公告 %s、實際公告 %s）" % (
                           old_amt, m["amount"], old_ev.get("announced_date"), m["announced_date"])))
        return "estimate_overridden"
    events.append((code, "mops_updated", "%s %s（公告 %s #%s）" % (
        m["stage"], m["amount"], m["announced_date"], m["seq"])))
    return "adopted"


def carry_mops(old_etfs, candidates, pool, today_str, max_future):
    """舊日曆列的 MOPS 金額／發放日：本輪沒重讀到時沿用（只限同一期、仍在母體內、除息日未過）。
    這是「來源暫時讀不到／清單窗口滑過」時不倒退的既有語意，不是新的推算。"""
    kept = []
    for code, old in (old_etfs or {}).items():
        if code not in pool or not isinstance(old, dict) or code in candidates:
            continue
        if not isinstance(old.get("mops_evidence"), dict):
            continue
        ex = old.get("ex_dividend_date")
        if not (isinstance(ex, str) and today_str <= ex <= max_future):
            continue
        if mops_distribution.mops_calendar_problem(code, old) is not None:
            continue
        candidates[code] = dict(old)
        kept.append(code)
    return kept


# ── Main ────────────────────────────────────────────────────────────

def main():
    today     = _today_tw()
    today_str = today.isoformat()
    print(f"[DIV-CAL] 除息行事曆抓取 ({today_str})")

    # Step 0: 收錄母體＝本輪有效 _base.json 全池（不再用固定 20 檔）
    pool, dropped, pool_rows = load_pool(today)
    if pool is None:
        print(f"::warning::[DIV-CAL] 無法確認收錄母體（_base.json／商品政策／類型證據：{dropped}），保留現有檔案、本輪不請求不寫", file=sys.stderr)
        sys.exit(0)
    print(f"[DIV-CAL] 收錄母體：_base.json 合格 ETF {len(pool)} 檔（政策拿掉 {len(dropped)} 檔）")

    # 舊日曆（本輪要在同一份基礎上併：MOPS 已讀紀錄、保留前值、預估輪替）
    old_data: dict = {}
    if OUT.exists():
        try:
            old_data = json.load(open(OUT, encoding="utf-8"))
        except Exception as e:
            print(f"  [OLD] 讀舊日曆失敗，本輪從頭開始：{type(e).__name__}: {e}", file=sys.stderr)
    old_meta = (old_data.get("_meta") if isinstance(old_data, dict) else None) or {}
    old_etfs = (old_data.get("etfs") if isinstance(old_data, dict) else None) or {}

    # Step 1: TWSE bulk
    bulk_status: dict = {}
    all_rows = fetch_twse_bulk(bulk_status)
    if not all_rows:
        print("[DIV-CAL] ⚠ 無任何資料，保留現有檔案", file=sys.stderr)
        sys.exit(0)

    # 篩選全池 + 未來日期；同代號取最近未來日期
    max_future = (today + datetime.timedelta(days=730)).isoformat()
    by_date: dict = {}
    for row in all_rows:
        code = row["code"]
        if code not in pool:
            continue
        iso = row["ex_dividend_date"]
        if iso < today_str:
            continue
        if iso > max_future:
            print(f"[SKIP] {code} 除息日 {iso} 疑似 ROC 日期解析錯誤（超過2年），略過")
            continue
        by_date.setdefault(code, {}).setdefault(iso, []).append(row)

    candidates: dict = {}
    conflicts: set = set()      # 同代號同除息日官方金額矛盾：不挑、不補查、不保留前值
    for code, dates in by_date.items():
        iso  = min(dates)
        rows = dates[iso]
        amounts = sorted({r["amount"] for r in rows if r["amount"] is not None})
        if len(amounts) > 1:
            conflicts.add(code)
            print(f"::warning::[CONFLICT] {code} 除息日 {iso} 官方金額矛盾 {amounts}，不挑其中一筆，金額 null")
            amount = None
        else:
            amount = amounts[0] if amounts else None
        candidates[code] = {
            **rows[0],
            "amount":        amount,
            "amount_source": "TWSE" if amount is not None else None,
        }

    # Step 1a: 上市身分驗證——每輪一次載入 SITCA 公會月報的整張「代號↔簡稱／全名」表（最多 2 次請求）
    statement, sitca_attempts = load_sitca_table(today)
    identity_meta = {"source": "SITCA 投信投顧公會 ETF 基本資料月報",
                     "requests": len(sitca_attempts), "attempts": sitca_attempts,
                     "report_month": (statement or {}).get("report_month"),
                     "report_updated": (statement or {}).get("updated"),
                     "codes": len((statement or {}).get("rows") or {}),
                     "verified": 0, "absent": 0, "conflict": 0, "mismatch": []}
    for code in list(candidates):
        status, detail = listed_identity_problem(code, candidates[code].get("name", ""), statement)
        if status == "conflict":
            identity_meta["conflict"] += 1
            identity_meta["mismatch"].append({"code": code, "detail": detail})
            print(f"::warning::[IDENTITY] {code} 身分不符（{detail}），本輪不收列")
            candidates.pop(code, None)
            conflicts.add(code)                    # 身分未核不沿用舊值、不進預估
        elif status == "verified":
            identity_meta["verified"] += 1
        elif status == "absent":
            identity_meta["absent"] += 1
    print(f"[IDENTITY] SITCA {identity_meta['report_month'] or '未取得'}（更新 {identity_meta['report_updated'] or '—'}）"
          f"請求 {identity_meta['requests']} 次、{identity_meta['codes']} 檔；上市列 已核 {identity_meta['verified']}／"
          f"月報未列 {identity_meta['absent']}／不符 {identity_meta['conflict']}")

    # Step 1b: 上櫃 MOPS 分配收益公告（第 2 批新增來源；清單 1 次＋詳頁最多 4 篇、不重試）
    mops_events: list = []
    otc_codes = {c for c, r in pool_rows.items() if r.get("otc") and c in pool}
    mops_checked = mops_distribution.checked_map(old_meta)
    mops_checked = {c: p for c, p in mops_checked.items() if c in otc_codes}   # 只留本輪母體內的上櫃代號
    mops_seen = dict(mops_checked)
    # 先沿用舊日曆的 MOPS 金額／發放日（本輪重讀到就以新公告覆蓋），再套本輪新判讀
    mops_carried = carry_mops(old_etfs, candidates, pool, today_str, max_future)
    mops_result = mops_distribution.fetch_round(
        otc_codes, today, seen=mops_seen, now=datetime.datetime.now(TZ_TW))
    for m in mops_result.get("entries") or []:
        action = apply_mops(candidates, m, (pool_rows.get(m["code"]) or {}).get("name"), today_str, mops_events)
        print(f"  [MOPS] {m['code']} {m['stage']} {m['amount']} 除息 {m['ex_dividend_date']} "
              f"發放 {m['pay_date']}（公告 {m['announced_date']} #{m['seq']}）→ {action}")
    for code, pair in (mops_result.get("checked") or {}).items():
        mops_checked[code] = list(pair)
    for code, kind, detail in mops_events:
        print(f"  [MOPS-EVENT] {code} {kind}: {detail}")
    if mops_result["ok"]:
        print(f"[MOPS] 清單 {mops_result['meta']['list_requests']} 次、詳頁 {mops_result['meta']['detail_requests']}/"
              f"{mops_result['meta']['detail_limit']} 篇、待辦 {mops_result['meta']['queue']}、沿用舊值 {len(mops_carried)}")
    else:
        print(f"::warning::[MOPS] 本輪清單讀取失敗（{mops_result['events']}），沿用舊值 {len(mops_carried)} 檔")

    # Step 2: 距除息日 ≤ 14 天 → 強制雙源查詢（TWSE × FinMind）
    # 只限補查名單（原 20 檔）：擴池不增加逐檔請求與 TG 告警；新覆蓋商品等 bulk 自然更新
    DUAL_DAYS = 14
    dual_targets = [
        c for c, d in candidates.items()
        if c in SUPPLEMENT_CODES and c not in conflicts
        and (datetime.date.fromisoformat(d["ex_dividend_date"]) - today).days <= DUAL_DAYS
    ]

    alerts = []
    if dual_targets:
        print(f"\n[DIV-CAL] {len(dual_targets)} 支進入 {DUAL_DAYS} 天雙源核查視窗…")

        for code in dual_targets:
            entry     = candidates[code]
            ex_date   = entry["ex_dividend_date"]
            days_left = (datetime.date.fromisoformat(ex_date) - today).days
            twse_amt  = entry.get("amount") or 0.0

            # 若 TWSE bulk 無金額，先試 TWSE per-ETF
            if twse_amt == 0:
                time.sleep(0.5)
                twse_amt = fetch_twse_per_etf(code, today_str, ex_date)
                if twse_amt > 0:
                    print(f"  [TWSE-ETF] {code} 補到 {twse_amt:.4f} 元")

            # 一律查 FinMind（雙源核對）
            time.sleep(0.3)
            fm_amt = fetch_finmind_dividend(code, ex_date)

            # 比對並設定來源
            if twse_amt > 0 and fm_amt > 0:
                diff = abs(twse_amt - fm_amt) / twse_amt
                if diff <= 0.05:
                    entry["amount"]        = twse_amt
                    entry["amount_source"] = "TWSE × FinMind 核實"
                    print(f"  [OK]  {code} TWSE={twse_amt} FM={fm_amt} 雙源吻合")
                else:
                    entry["amount"]        = twse_amt  # 以 TWSE 為準
                    entry["amount_source"] = f"TWSE（FinMind 差異 {diff*100:.0f}%）"
                    print(f"  [DIFF] {code} TWSE={twse_amt} vs FM={fm_amt} 差 {diff*100:.0f}%")
            elif twse_amt > 0:
                entry["amount"]        = twse_amt
                entry["amount_source"] = "TWSE"
                print(f"  [TWSE] {code} {twse_amt:.4f} 元（FinMind 無資料）")
            elif fm_amt > 0:
                entry["amount"]        = fm_amt
                entry["amount_source"] = "FinMind（估算）"
                entry["amount_period"] = ex_date             # 參考金額：已核同基金同除息日
                print(f"  [FM]   {code} {fm_amt:.4f} 元（TWSE 無資料）")
            else:
                # 先查人工確認值，有的話直接套用，不發 TG
                if manual_for(code, ex_date):
                    entry.update(manual_for(code, ex_date))
                    print(f"  [MANUAL] {code} 自動源查無，套用同一除息日的人工確認值 {entry['amount']}")
                else:
                    # MoneyDJ 改由全池預估流程（同一請求上限、同一除息日核對 col02）處理，這裡不再另打
                    entry["amount"]        = None
                    entry["amount_source"] = None
                    print(f"  [NO DATA] {code} 除息日 {ex_date}，距今 {days_left} 天，官方／FinMind／人工查無金額")
                    if days_left <= ALERT_DAYS and not alert_due(today, ex_date, _holiday_schedule()):
                        print(f"  [WAIT] {code} 除息前還有交易日，實際金額通常除息前 1～3 天才公告 → 今天不發 TG")
                    elif days_left <= ALERT_DAYS:
                        est = official_estimate_pending(code, ex_date, today)
                        if est is not None:
                            print(f"  [EST-PENDING] {code} 已有已核 TWSE 投信預估 {est['amount']}（公告 {est['announced_date']}），"
                                  f"實際金額預定 {est['cash_publish_date']} 公布 → 公布日前不發 TG")
                        else:
                            alerts.append((code, entry.get("name", code), ex_date, days_left))

    send_alerts, skip_alerts, alerted_keys = split_no_amount_alerts(alerts, old_meta, today_str)
    for code, _name, ex_date, _d in skip_alerts:
        print(f"  [TG-SKIP] {code} 除息日 {ex_date} 今天（{today_str}）已推過「配息金額查無」，本輪不重複推")
    if send_alerts:
        lines = ["⚠️ 配息金額查無通知"]
        for code, name, ex_date, days_left in send_alerts:
            lines.append(f"• {code} {name}\n  除息日 {ex_date}（距今 {days_left} 天）")
        lines.append("TWSE ETFortune 及 FinMind 均查無配息金額，請人工確認")
        if notify_tg("\n".join(lines)):        # 真的送出才記；沒送出下一輪照推
            alerted_keys |= {_alert_key(a[0], a[2]) for a in send_alerts}

    # 套用人工確認值（僅在自動源查無時補入）
    for code in _MANUAL_OVERRIDE:
        if code in candidates and code not in conflicts and candidates[code].get("amount") is None:
            m = manual_for(code, candidates[code]["ex_dividend_date"])
            if m:
                candidates[code].update(m)
                print(f"  [MANUAL] {code} 自動源查無，套用同一除息日的人工確認值 {m['amount']}")
            else:
                print(f"  [NO-MANUAL] {code} 人工值沒有寫明屬於 {candidates[code]['ex_dividend_date']} 這一期，不套用")

    # 保留前值：若本次查無（null）但舊檔「同一除息日」已有有效金額，不倒退覆蓋
    # 避免第二次執行因 TWSE 回傳空值而把已知正確金額洗掉；不同除息日＝另一期，不跨期沿用舊金額
    # MOPS 列有自己的沿用規則（carry_mops，只沿用同一份公告證據），不進這裡的通用保留前值，
    # 否則會在 amount_source 後面接「（保留前值）」而破壞 mops_evidence 的來源／階段對應。
    if old_etfs:
        try:
            for code, entry in candidates.items():
                if entry.get("amount") is None and code not in conflicts and "mops_evidence" not in entry:
                    old = old_etfs.get(code, {})
                    old_amt = old.get("amount")
                    valid = isinstance(old_amt, (int, float)) and not isinstance(old_amt, bool) and old_amt > 0
                    if old.get("ex_dividend_date") != entry["ex_dividend_date"]:
                        if valid:
                            print(f"  [NO-CARRY] {code} 舊金額 {old_amt} 屬 {old.get('ex_dividend_date')}，"
                                  f"不帶到新除息日 {entry['ex_dividend_date']}")
                        continue
                    src = old.get("amount_source") or ""
                    if old.get("amount_state") == "estimate" or src == EST_SOURCE_LABEL:
                        continue                       # 預估有自己的複查／72 小時規則（estimate_round），不當成保留前值
                    if valid and not is_official_amount_source(src) and old.get("amount_period") != entry["ex_dividend_date"]:
                        print(f"  [NO-KEEP] {code} 舊參考金額 {old_amt}（{src or '未標示'}）沒有同一期證據，不保留")
                        continue
                    if valid:
                        entry["amount"]        = old_amt
                        entry["amount_source"] = src.replace("（保留前值）", "") + "（保留前值）"
                        if not is_official_amount_source(src):
                            entry["amount_period"] = entry["ex_dividend_date"]
                        print(f"  [KEEP] {code} 本次查無，保留前值 {old_amt}")
            # bulk 有月份抓取失敗：本輪清單可能不完整 → 既有未過期公告（仍在母體內）不被新清單洗掉
            if bulk_status.get("failed"):
                for code, old in old_etfs.items():
                    if code not in pool or not isinstance(old, dict):
                        continue
                    old_iso = old.get("ex_dividend_date")
                    if not isinstance(old_iso, str) or not (today_str <= old_iso <= max_future):
                        continue
                    new = candidates.get(code)
                    if new is None or old_iso < new["ex_dividend_date"]:
                        candidates[code] = old
                        print(f"  [KEEP-PARTIAL] {code} bulk 有 {bulk_status['failed']} 個月份失敗，保留既有公告 {old_iso}")
        except Exception as e:
            print(f"  [KEEP] 讀取舊檔失敗: {e}", file=sys.stderr)

    # 全池第三方預估（官方正額優先；同基金同除息日；公平輪替；72 小時）
    est_meta = estimate_round(candidates, conflicts, old_etfs, pool, today)

    # 印出結果
    print(f"\n[DIV-CAL] 全池有公告：{len(candidates)} 支")
    for code, d in sorted(candidates.items(), key=lambda x: x[1]["ex_dividend_date"]):
        amt = d.get("amount")
        amt_str = f"{amt:.4f} 元" if amt is not None else "待公告"
        src_str = d.get("amount_source") or "--"
        pay_str = d.get("pay_date") or "--"
        print(f"  {code:8s}  {d['name']:<22s}  除息 {d['ex_dividend_date']}  發放 {pay_str}  {amt_str}  [{src_str}]")

    # 來源敘述（R1）：官方開放資料說明只適用 TWSE 官方來源；第三方另列實際來源與取用條件，不宣稱已取得授權。
    used_third = sorted({ev["source"] for d in candidates.values() if d.get("amount_state") == "estimate"
                         for ev in d["estimate"]["evidence"]})
    used_fm = any(str(d.get("amount_source") or "").startswith("FinMind") for d in candidates.values())
    used_mops = any("mops_evidence" in d for d in candidates.values())
    output = {
        "_meta": {
            "last_updated": today_str,
            "sources":      " → ".join(["TWSE ETFortune", "TWSE per-ETF"] + (["MOPS 分配收益公告"] if used_mops else [])
                                       + (["FinMind"] if used_fm else [])
                                       + [f"第三方預估：{s}" for s in used_third]),
            "source_url":   BASE_URL,
            "source_urls":  [BASE_URL] + ([mops_distribution.LIST_PAGE] if used_mops else [])
                            + (["https://api.finmindtrade.com/api/v4/data"] if used_fm else [])
                            + [THIRD_PARTY_TERMS[s]["page"] for s in used_third],
            "license":      "TWSE／MOPS 官方資料：政府開放資料 (data.gov.tw/license)；不適用於第三方預估金額",
            "license_scope": "official-only",
            "third_party": {
                "enabled": est_meta["sources_enabled"],
                "used":    [dict(THIRD_PARTY_TERMS[s], source=s) for s in used_third],
                "note":    "第三方頁面金額只作預估顯示，未取得資料授權；各來源條款限制未經同意的自動化存取，啟用與否依正式發布方案",
            },
            "identity": identity_meta,
            "mops_round": {
                "ok": mops_result["ok"],
                "list_requests": mops_result["meta"]["list_requests"],
                "list_request_limit": mops_result["meta"]["list_request_limit"],
                "detail_requests": mops_result["meta"]["detail_requests"],
                "detail_limit": mops_result["meta"]["detail_limit"],
                "queue": mops_result["meta"]["queue"],
                "attempted": mops_result["meta"]["attempted"],
                "carried": sorted(mops_carried),
                "events": [[e[0], e[1], e[2]] for e in mops_events],
                "attempts": mops_result["attempts"],
            },
            "mops_checked": {c: list(mops_checked[c]) for c in sorted(mops_checked)},
            "estimate_round": est_meta,
            "no_amount_alerted": {"date": today_str, "keys": sorted(alerted_keys)},
        },
        "etfs": candidates,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n[DIV-CAL] OK → {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
