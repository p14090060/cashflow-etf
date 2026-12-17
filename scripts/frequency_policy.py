# -*- coding: utf-8 -*-
"""scripts/frequency_policy.py — 配息頻率「官方優先、不再推測」的共用規則（第 3 批）。

PO 2026-12-08 拍板（拍板紀錄「ETF存股雷達抓取層逐欄位定案」）與 2026-12-12 人工查證：
  查詢順序：1. 人工確認表（附來源）→ 2. SITCA ETF 基本資料月報整表 →
            3. 上櫃新檔 TPEx etfProduct／上市新檔 TWSE 公告 → 4. 都查不到顯示「待確認」。
  - 舊的「先 yfinance 推測、推不出才查官方」邏輯已移除（頻率推錯的根因）。
  - 來源之間不一致：保留高優先來源的值，**不覆蓋**，由呼叫端記錄衝突並發 TG。
  - 「一年兩次配息」＝「半年配」等口語寫法在本模組統一對照（FREQ_ALIASES）。

本模組只提供政策判讀與單一來源查詢，不寫檔、不發通知、不改前端。
"""
import datetime
import json
import re
import ssl
import urllib.request

PENDING = "待確認"

FREQ_PER_YEAR = {"月配": 12, "雙月配": 6, "季配": 4, "半年配": 2, "年配": 1}
FREQ_VALUES = tuple(FREQ_PER_YEAR) + ("不配息",)

MANUAL_SOURCE = "manual_confirmed"
SITCA_SOURCE = "sitca_etf_statement"
TPEX_SOURCE = "tpex_etf_product"
TWSE_SOURCE = "twse_etfortune_notice"
DIVIDEND_INFO_SOURCE = "dividend_info"
DIVIDEND_INFO_EVIDENCE_SOURCE = "dividend_info_evidence"
LEGACY_SOURCE = "legacy_manual"
UNRESOLVED_SOURCE = "unresolved"

# ── 人工確認表（2026-12-12 查證；每檔都有官方來源）──────────────────────
# 來源報告：E:\黑曜石\黑盒子系統索引\ETF存股雷達\2026-12-12 配息頻率官方查證與當 0053 FinMind 驗證.md
# 金額與頻率分開寫：0057／00660 官方頻率是年配，但 2026 年評價結果「不予分配」，金額不猜。
MANUAL_CONFIRMED = {
    "009814": {
        "frequency": "季配",
        "issuer": "富邦投信",
        "source": "富邦投信配息資訊頁「新台幣／季配息」＋櫃買中心 ETF 商品資料 API 配息紀錄",
        "url": "https://etrade.fsit.com.tw/asset-management/fund/info/dividends?Fd=105",
        "extra_urls": ["https://info.tpex.org.tw/api/etfProduct?lang=zh-tw&query=009814"],
        "checked_at": "2026-12-12",
    },
    "00986D": {
        "frequency": "月配",
        "issuer": "復華投信",
        "source": "復華投信官網基本資料「收益分配／評價日 月配／每月底」＋櫃買中心 ETF 商品資料 API「月配/不含收益平準金」",
        "url": "https://www.fhtrust.com.tw/ETF/etf_detail/ETF25",
        "extra_urls": ["https://info.tpex.org.tw/api/etfProduct?lang=zh-tw&query=00986D"],
        "checked_at": "2026-12-12",
    },
    "009813": {
        "frequency": "半年配",
        "issuer": "貝萊德投信",
        "source": "證交所 ETF e添富「ETF配息頻率/次數：半年配息」＋貝萊德官網「收益分配 半年」",
        "url": "https://www.twse.com.tw/zh/ETFortune/newsDetail/8a8216d6993bf1510199e0a528f7029a",
        "extra_urls": ["https://www.blackrock.com/tw/ishares/ishares-sp-50-etf"],
        "checked_at": "2026-12-12",
    },
    "0057": {
        "frequency": "年配",
        "issuer": "富邦投信",
        "source": "富邦投信配息資訊頁「新台幣／年配息」；2026 年證交所收益分配公告「本次將不予分配收益」",
        "url": "https://etrade.fsit.com.tw/asset-management/fund/info/dividends?Fd=29",
        "extra_urls": ["https://wwwc.twse.com.tw/zh/ETFortune/announcement?company=A00010&date=20260630&seq=2&fund=0057&type=all"],
        "checked_at": "2026-12-12",
        # 頻率≠有沒有配錢：官方頻率年配，但本年度公告不予分配、近年金額 0。
        "amount_state": "official_no_distribution",
        "amount_note": "2026 年評價結果「不予分配」；金額 0，不猜",
    },
    "00660": {
        "frequency": "年配",
        "issuer": "元大投信",
        "source": "證交所收益分配公告：每年 9/30 評價、115 年度「不予分配」",
        "url": "https://wwwc.twse.com.tw/zh/ETFortune/announcement?company=A00005&date=20261001&seq=1&fund=00660&type=all",
        "extra_urls": ["https://www.yuantaetfs.com/product/detail/00660/Basic_information"],
        "checked_at": "2026-12-12",
        "amount_state": "official_no_distribution",
        "amount_note": "115 年度評價結果「不予分配」；金額 0，不猜",
    },
    # 2026-12-12 官方定案（查證報告：2026-12-12 0053與00985A配息頻率官方定案）：
    # 0053 的「不配息」是 2026-11-20 起生效的現行政策，不是舊手動表誤填；但不可回溯說它以前沒配。
    "0053": {
        "frequency": "不配息",
        "issuer": "元大投信",
        "source": "受益人會議 2026-10-08 決議收益分配由「年配」改為「不配息」，金管會 115-11-18 金管證投字第 1150358808 號函同意，自 2026-11-20 生效；公開說明書（115-11-19 刊印）「收益全部併入基金資產，不予分配」",
        "url": "https://wwwc.twse.com.tw/zh/ETFortune/announcement?company=A00005&date=20261008&seq=1&fund=0053&type=all",
        "extra_urls": ["https://doc.twse.com.tw/server-java/t57sb01?step=9&kind=E&co_id=A00005&filename=202611_A00005_E92_3.pdf",
                       "https://www.twse.com.tw/zh/ETFortune/etfInfo/0053"],
        "checked_at": "2026-12-12",
        # 頻率＝不配息，金額端不猜：不配息的基金不該有預估金額與未來除息日。
        "amount_state": "official_no_distribution",
        "amount_note": "2016–2025 為年配、每年都有實際分配；最後一次 2025 年度發放日 2025-12-12、每受益權單位 3.0 元（1 拆 8 分割前）；2026 年度查無配息紀錄，2026-11-20 起官方不配息",
    },
    # 2026-12-12 官方定案：2026-07-23 生效、2026-09-22 施行，由年配改半年配（年化係數 2）。
    "00985A": {
        "frequency": "半年配",
        "issuer": "野村投信",
        "source": "野村臺灣增強50主動式ETF公開說明書（115-10-29 刊印）「配息頻率調整自 115-07-23 生效、115-09-22 施行，由每年變更為每半年」＋SITCA ETF 基本資料月報（202610）「不分級別/分配(半年配)」",
        "url": "https://doc.twse.com.tw/server-java/t57sb01?step=9&kind=E&co_id=A00032&filename=202609_A00032_E81_4.pdf",
        "extra_urls": ["https://mopsov.twse.com.tw/mops/web/ajax_t108sb19?step=2&firstin=1&TYPEK=all&SKIND=F&SEQ_NO=2&DATE1=20260930&COMP=A00032",
                       "https://www.twse.com.tw/zh/ETFortune/etfInfo/00985A"],
        "checked_at": "2026-12-12",
        "last_distribution": {"ex_date": "2026-10-19", "pay_date": "2026-11-13", "amount": 2.15},
    },
    # 2026-12-17 PO 定案「既然公告了就改季配，前面兩次配息加註（半年配）」。
    # 實際除息 2025-07-16、2026-04-20、2026-07-16 都是半年配；新制季配月份尚未公告（不猜）。
    # prior_frequency：最後一次半年配（含）以前的配息照半年配年化（×2），不拿半年配金額×4。
    "009804": {
        "frequency": "季配",
        "issuer": "聯邦投信",
        "source": "SITCA ETF 基本資料月報（202611）「季配」＋聯邦投信 2026-12 公告由半年配改為季配息（自由時報、聯合報 2026-12-02 報導）",
        "url": "https://www.sitca.org.tw/ROC/SITCA_ETF/etf_statement2.aspx?txtR1=0&txtYM=202611",
        "extra_urls": ["https://ec.ltn.com.tw/article/breakingnews/5660745",
                       "https://www.twse.com.tw/zh/ETFortune/etfInfo/009804"],
        "checked_at": "2026-12-17",
        "prior_frequency": {"frequency": "半年配", "last_ex_date": "2026-07-16"},
    },
}

# 「一年兩次配息」＝半年配，其餘口語寫法一併對照（只做語意對照，不做推測）。
FREQ_ALIASES = {
    "一年兩次配息": "半年配", "一年兩次": "半年配", "每年兩次": "半年配", "1年2次": "半年配",
    "一年四次配息": "季配", "一年四次": "季配", "每季配息": "季配",
    "一年一次配息": "年配", "一年一次": "年配", "每年配息": "年配",
    "每月配息": "月配", "每兩個月配息": "雙月配", "雙月配息": "雙月配",
    "半年配息": "半年配", "季配息": "季配", "月配息": "月配", "年配息": "年配",
    "收益不分配": "不配息", "不分配收益": "不配息", "不分級別/不分配": "不配息",
}


def normalize_frequency(text):
    """把官方欄位原文（含「一年兩次配息」等口語）對照成標準值；不認得回 None（不推測）。"""
    if not isinstance(text, str):
        return None
    s = re.sub(r"\s+", "", text)
    if s in FREQ_VALUES:
        return s
    if s in FREQ_ALIASES:
        return FREQ_ALIASES[s]
    m = re.search(r"分配\((月配|季配|半年配|年配|雙月配)\)", s)
    if m:
        return m.group(1)
    # 「月配/不含收益平準金」「半年配息（每年6、12月）」這類：取開頭可辨識的標準詞
    for key in ("雙月配", "半年配", "月配", "季配", "年配", "不配息"):
        if s.startswith(key):
            return key
    return None


def manual_frequency(code):
    """人工確認表查詢（回傳副本，呼叫端不得改寫表）。查無回 None。"""
    m = MANUAL_CONFIRMED.get(code)
    return dict(m) if m else None


def prior_frequency(code):
    """改制前的配息頻率（{"frequency", "last_ex_date"}）或 None：last_ex_date（含）以前的配息屬舊頻率。"""
    m = MANUAL_CONFIRMED.get(code) or {}
    pf = m.get("prior_frequency")
    if not isinstance(pf, dict) or pf.get("frequency") not in FREQ_PER_YEAR or not isinstance(pf.get("last_ex_date"), str):
        return None
    return dict(pf)


def evidence_for_manual(code):
    """人工確認表的來源描述（給 _base 逐檔 div_freq_source 的附註用，不含金額推測）。"""
    m = manual_frequency(code)
    if not m:
        return None
    return {"frequency": m["frequency"], "source": m["source"], "url": m["url"],
            "checked_at": m["checked_at"], "amount_note": m.get("amount_note")}


# ── 上櫃新檔：TPEx ETF 商品資料 API（只採明確 dividendInfo）─────────────
TPEX_PRODUCT_URL = "https://info.tpex.org.tw/api/etfProduct?lang=zh-tw&query={code}"
TPEX_HOST = "info.tpex.org.tw"
UA = "ETF-frequency-check/1.0 (github.com/p14090060/cashflow-etf)"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _tpex_get(url):
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ctx)).open(req, timeout=20) as r:
        if r.status != 200:
            raise ValueError("TPEx 回應狀態不符")
        final = urllib.parse.urlsplit(r.url)
        if final.hostname != TPEX_HOST:
            raise ValueError("TPEx 回應目的地不符")
        raw = r.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ValueError("TPEx 回應超過大小上限")
    return raw


def parse_tpex_product(doc, code):
    """TPEx etfProduct → (frequency 或 None, detail)。只接受 stockNo 精確等於 code 的單筆；
    dividendInfo 必須是明確頻率（null／空白＝官方沒有填，不是推測依據）。"""
    obj = json.loads(doc)
    if not isinstance(obj, dict):
        raise ValueError("TPEx 商品資料不是物件")
    if obj.get("stockNo") != code:
        raise ValueError("TPEx 商品代號不符：%r" % (obj.get("stockNo"),))
    info = obj.get("dividendInfo")
    if info is None or (isinstance(info, str) and not info.strip()):
        return None, "TPEx dividendInfo 未填（不以配息紀錄推測頻率）"
    freq = normalize_frequency(str(info))
    if freq is None:
        return None, "TPEx dividendInfo 不是明確頻率：%r" % (info,)
    return freq, {"kind": TPEX_SOURCE, "code": code, "frequency": freq, "dividendInfo": str(info),
                  "listing_date": obj.get("listingDate"), "issuer": obj.get("issuer"),
                  "url": TPEX_PRODUCT_URL.format(code=code)}


def resolve_tpex_frequency(code, get=None):
    """查上櫃新檔的官方頻率。回傳 {"status": "verified"/"unresolved", ...}；任何失敗都不猜。"""
    get = get or _tpex_get
    url = TPEX_PRODUCT_URL.format(code=code)
    try:
        raw = get(url)
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="strict")
        freq, detail = parse_tpex_product(raw, code)
    except Exception as ex:
        return {"status": "unresolved", "reason": "%s: %s" % (type(ex).__name__, str(ex)[:120]),
                "url": url}
    if freq is None:
        return {"status": "unresolved", "reason": detail, "url": url}
    return {"status": "verified", "frequency": freq, "source": detail, "url": url,
            "checked_at": datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()}


def daily_state_signature(*parts):
    """衝突通知去重用的穩定整數（同日同內容只通知一次）。"""
    import hashlib
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:8]
    return int(h, 16)
