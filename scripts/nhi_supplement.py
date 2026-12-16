# -*- coding: utf-8 -*-
"""scripts/nhi_supplement.py — 二代健保補充保費：每檔 ETF 最近一次「實際配發」的股利／利息所得占比（PO 2026-12-15）。

產出 data/nhi_supplement.json（由 scripts/fetch_nhi_supplement.py 寫入；前端「二代健保」工具頁讀取）。
只存公告裡的事實（每單位實際金額、股利所得占比、利息所得占比、除息日、出處與 SHA256），
張數與金額由前端用當下股價計算；本模組不推算、不估填。

來源：
- MOPS 公開資訊觀測站 t108sb30（上市 sii＋上櫃 otc，最近 1 年）清單 → t108sb19 詳頁。
  只採主旨含「配發金額」的實際配發公告；評價結果（預估金額）不採。
  每單位金額須同時對上「每壹仟個受益權單位分配現金收益新台幣 X 元」÷1000，兩者不符就拒用。
  占比取公告「預估收益分配組成占比」的 (1)股利所得、(2)利息所得；投信於實際配發公告中揭露的仍標「預估」，前端照實標示。
- 證交所 ETFortune etfInfo「證券類別」（台股ETF／國外股票ETF／主動式ETF…）：上市 ETF。
- 櫃買中心 ETF 篩選器 info.tpex.org.tw/api/etfFilter「資產類別」（國內成分股ETF／國外成分股ETF／債券及固定收益ETF／多資產ETF）：上櫃 ETF。

國內／海外判定（健保署：補充保費只計中華民國來源所得；大陸地區來源視為中華民國來源）：
- domestic：證券類別＝台股ETF 且名稱不含跨境字樣；或 主動式ETF 且最新 PCF 持股代碼全為台股格式、名稱不含跨境字樣；
  上櫃 國內成分股ETF 比照台股ETF（有 PCF 持股時另需全為台股格式）
- overseas：證券類別＝國外股票ETF 且名稱不含中國／大陸／港等字樣；
  上櫃 國外成分股ETF 比照國外股票ETF（有 PCF 持股時另需沒有任何台股格式代碼，混合持股不下結論）
- unknown：其餘（含債券、多資產、中國相關、名稱跨境、混合持股）→ 前端不給結論
"""
import datetime
import hashlib
import html as _html
import re
import urllib.parse
import urllib.request

import mops_distribution as md

SCHEMA = 1
LIST_DATE_TYPE = "7"                # MOPS 清單表單「最近1年」
DETAIL_LIMIT = 4                    # 每輪詳頁上限（與 MOPS 既有上限同級）
INFO_LIMIT = 4                      # 每輪 etfInfo 上限
INFO_URL = "https://www.twse.com.tw/zh/ETFortune/etfInfo/"
TPEX_FILTER = "https://info.tpex.org.tw/api/etfFilter"
TPEX_ASSET_TYPES = {"domestic": "國內成分股ETF", "foreign": "國外成分股ETF",
                    "bond": "債券及固定收益ETF", "multi": "多資產ETF"}
CLASSES = ("domestic", "overseas", "unknown")
CROSS_BORDER = re.compile(r"韓|日本|日經|美國|美股|全球|亞|歐|越南|印度|中國|陸|滬|深|港|香港|新興|北美|國際|海外|費城|S&P|標普|道瓊|NASDAQ|那斯達克")
CHINA = re.compile(r"中國|大陸|陸股|滬|深|港|香港|大中華|A股|中概|亞")   # 亞太／亞洲等可能含陸港股 → 不判海外
_AMT = re.compile(r"每受益(?:權)?單位(?:實際配發金額為|實際配發額為|將配發金額為|將配發|將發放|配發|發放)新[臺台]幣([0-9]+(?:\.[0-9]+)?)元")
_K = re.compile(r"每壹仟個受益權單位分配現金收益新[臺台]幣([0-9]+(?:\.[0-9]+)?)元")
_COMP = re.compile(r"\(([12])\)(股利所得|利息所得)占比([0-9]+(?:\.[0-9]+)?)%")
_TW_CODE = re.compile(r"[0-9]{4,6}[A-Z]?")


def _flat(doc):
    return re.sub(r"\s+", "", _html.unescape(re.sub(r"<[^>]+>", " ", doc)))


def _dec(s):
    from decimal import Decimal, InvalidOperation
    try:
        return Decimal(s)
    except (InvalidOperation, TypeError):
        return None


def list_body(typek):
    b = md.list_body()
    b["TYPEK"] = typek
    b["dateType"] = LIST_DATE_TYPE
    return b


def parse_actual(doc, code):
    """詳頁 → 實際配發占比紀錄；不是該檔／不是實際配發／金額或占比讀不到或互相矛盾 → ValueError。"""
    if not isinstance(doc, str) or "分配收益公告" not in doc:
        raise ValueError("不是分配收益公告")
    x = _flat(doc)
    m = re.search(r"交易證券代號[:：]?([0-9]{4,6}[A-Z]?)", x)
    if not m or m.group(1) != code:
        raise ValueError("交易證券代號不符")
    subj = re.search(r"二、主旨(.*?)三、公告事項", x)
    if not subj or "配發金額" not in subj.group(1):
        raise ValueError("不是實際配發金額公告")
    a = {_dec(v) for v in _AMT.findall(x)} - {None}
    k = {_dec(v) for v in _K.findall(x)} - {None}
    if len(a) == 1:
        amt = a.pop()
        if k and {v / 1000 for v in k} != {amt}:
            raise ValueError("每單位金額與每千單位金額不符")
    elif not a and len(k) == 1:
        amt = k.pop() / 1000
    else:
        raise ValueError("讀不到唯一的每單位實際金額")
    if not amt > 0:
        raise ValueError("金額不是正數")
    comp = {}
    for _, label, pct in _COMP.findall(x):
        if label in comp and comp[label] != pct:
            raise ValueError("占比重複且不一致")
        comp[label] = pct
    if set(comp) != {"股利所得", "利息所得"}:
        raise ValueError("讀不到股利所得／利息所得占比")
    for v in comp.values():
        if not (0 <= _dec(v) <= 100):
            raise ValueError("占比超出 0～100")
    def dt(label):
        return md._field(x, label) or md._field(x, label, re.escape(label) + r"[:：]?(\d{2,3})/(\d{1,2})/(\d{1,2})")
    ex, pay = dt("除息交易日"), dt("收益分配發放日")
    if not ex or not pay or not ex <= pay:
        raise ValueError("缺除息日／發放日或日期互斥")
    return {"amount": format(amt.normalize(), "f"), "dividend_pct": comp["股利所得"], "interest_pct": comp["利息所得"],
            "ex_dividend_date": ex, "pay_date": pay}


def parse_category(doc, code):
    """etfInfo 商品頁 → 證券類別；頁面代號不符 → ValueError。"""
    t = re.sub(r"<script.*?</script>", "", doc, flags=re.S)
    x = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", t)))
    m = re.search(r"證券代號\s*([0-9A-Z]{4,8})\s*證券簡稱\s*(.{1,30}?)\s*證券類別\s*(\S+)", x)
    if not m or m.group(1) != code:
        raise ValueError("商品頁身分不符")
    return m.group(3)


def parse_tpex_filter(raw):
    """櫃買 etfFilter 回應 → 代號集合；status 不是 success 或格式不符 → ValueError。"""
    import json
    d = json.loads(raw.decode("utf-8", errors="strict"))
    if not isinstance(d, dict) or d.get("status") != "success" or not isinstance(d.get("data"), list):
        raise ValueError("櫃買 etfFilter 回應不是 success")
    codes = set()
    for r in d["data"]:
        c = r.get("stockNo") if isinstance(r, dict) else None
        if not isinstance(c, str) or not re.fullmatch(r"0[0-9]{3,5}[A-Z]?", c):
            raise ValueError("櫃買 etfFilter 代號格式不符")
        codes.add(c)
    return codes


def _post_tpex(url, params):
    body = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), data=body, method="POST",
                                 headers={"User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest"})
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise ValueError("HTTP %s" % r.status)
        raw = r.read(md.BODY_MAX + 1)
    if len(raw) > md.BODY_MAX:
        raise ValueError("回應過大")
    return raw


def classify(code, name, category, holdings):
    name = name or ""
    if category == "國內成分股ETF":
        if CROSS_BORDER.search(name) or (holdings and not all(_TW_CODE.fullmatch(str(c)) for c in holdings)):
            return "unknown"
        return "domestic"
    if category == "國外成分股ETF":
        if CHINA.search(name) or (holdings and any(_TW_CODE.fullmatch(str(c)) for c in holdings)):
            return "unknown"
        return "overseas"
    if category == "台股ETF":
        return "unknown" if CROSS_BORDER.search(name) else "domestic"
    if category == "主動式ETF":
        if CROSS_BORDER.search(name) or not holdings:
            return "unknown"
        return "domestic" if all(_TW_CODE.fullmatch(str(c)) for c in holdings) else "unknown"
    if category == "國外股票ETF":
        return "unknown" if CHINA.search(name) else "overseas"
    return "unknown"


def _get_page(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise ValueError("HTTP %s" % r.status)
        raw = r.read(md.BODY_MAX + 1)
    if len(raw) > md.BODY_MAX:
        raise ValueError("回應過大")
    return raw


def run_round(prev, pool, holdings, today, post=None, get_page=None, detail_limit=DETAIL_LIMIT, info_limit=INFO_LIMIT, now=None,
              post_tpex=None):
    """讀一輪並回傳新文件。prev＝上一版 data/nhi_supplement.json（或 None）；pool＝{代號: 名稱}（資料池）；
    holdings＝{代號: [持股代碼…]}（主動式最新 PCF）。失敗的請求不推進該檔狀態、不重試。"""
    post = post or md._post
    get_page = get_page or _get_page
    post_tpex = post_tpex or _post_tpex
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    prev = prev if isinstance(prev, dict) and prev.get("schema") == SCHEMA else {"schema": SCHEMA, "etfs": {}}
    etfs = {c: dict(v) for c, v in (prev.get("etfs") or {}).items() if c in pool}
    log = {"list": [], "detail": [], "info": [], "tpex": []}
    rows = []
    for typek in ("sii", "otc"):
        try:
            raw = post(md.LIST_AJAX, list_body(typek))
            rs = md.parse_list(raw.decode("utf-8", errors="strict"))
            for r in rs:
                r["_list"] = typek
            rows += rs
            log["list"].append({"typek": typek, "rows": len(rs), "sha256": hashlib.sha256(raw).hexdigest()})
        except Exception as ex:
            log["list"].append({"typek": typek, "error": type(ex).__name__})
    latest = {}
    for r in rows:
        if r["code"] not in pool or "配發金額" not in (r.get("subject") or ""):
            continue
        if datetime.date.fromisoformat(r["announced"]) > today:
            continue
        k = (int(r["date1"]), int(r["seq_no"]))
        if r["code"] not in latest or k > latest[r["code"]][0]:
            latest[r["code"]] = (k, r)
    todo = []
    for code, (k, r) in latest.items():
        have = (etfs.get(code) or {}).get("period") or {}
        if (have.get("date1"), have.get("seq")) == (k[0], k[1]):
            continue
        todo.append((k, code, r))
    todo.sort(reverse=True)
    for k, code, r in todo[:detail_limit]:
        try:
            url, params = md.detail_request(r)
            raw = post(url, params)
            rec = parse_actual(raw.decode("utf-8", errors="strict"), code)
        except Exception as ex:
            log["detail"].append({"code": code, "error": "%s: %s" % (type(ex).__name__, str(ex)[:80])})
            continue
        rec.update({"announced_date": r["announced"], "date1": k[0], "seq": k[1], "url": url,
                    "request_params": dict(params), "sha256": hashlib.sha256(raw).hexdigest(),
                    "checked_at": now.isoformat(timespec="seconds")})
        ent = etfs.setdefault(code, {})
        ent["period"] = rec
        log["detail"].append({"code": code, "ok": True})
    # 證券類別取得後不再重抓（商品分類很少變動；要重抓就刪除該檔的 category 欄位）
    need = [c for c in sorted(etfs) if "category" not in etfs[c] and c in latest and latest[c][1].get("_list") == "sii"]
    for code in need[:info_limit]:
        url = INFO_URL + code
        try:
            raw = get_page(url)
            cat = parse_category(raw.decode("utf-8", errors="strict"), code)
        except Exception as ex:
            log["info"].append({"code": code, "error": type(ex).__name__})
            continue
        etfs[code]["category"] = cat
        etfs[code]["category_source"] = {"url": url, "sha256": hashlib.sha256(raw).hexdigest(),
                                         "checked_at": now.isoformat(timespec="seconds")}
        log["info"].append({"code": code, "ok": True})
    # 上櫃：櫃買 ETF 篩選器按資產類別各查一次（只在有上櫃 ETF 尚無類別時；4 次 POST）。
    # 任一類別查詢失敗 → 本輪全部不採用（少一類會把該類的 ETF 誤看成「不在任何類別」）。
    need_otc = [c for c in sorted(etfs) if "category" not in etfs[c] and c in latest and latest[c][1].get("_list") == "otc"]
    if need_otc:
        found = {}
        try:
            for key, label in TPEX_ASSET_TYPES.items():
                params = {"assetType": key}
                raw = post_tpex(TPEX_FILTER, params)
                url = TPEX_FILTER + "?" + urllib.parse.urlencode(params)
                sha = hashlib.sha256(raw).hexdigest()
                for c in parse_tpex_filter(raw):
                    found.setdefault(c, []).append((label, url, sha))
                log["tpex"].append({"assetType": key, "sha256": sha})
        except Exception as ex:
            log["tpex"].append({"error": "%s: %s" % (type(ex).__name__, str(ex)[:80])})
            found = None
        for code in need_otc if found is not None else []:
            hits = found.get(code) or []
            if len(hits) != 1:                      # 不在任何類別或同時在兩類 → 不分類
                log["tpex"].append({"code": code, "error": "類別數 %d" % len(hits)})
                continue
            label, url, sha = hits[0]
            etfs[code]["category"] = label
            etfs[code]["category_source"] = {"url": url, "sha256": sha, "checked_at": now.isoformat(timespec="seconds")}
            log["tpex"].append({"code": code, "ok": True})
    out = {}
    for code, ent in sorted(etfs.items()):
        if "period" not in ent:
            continue
        ent["name"] = pool[code]
        ent["class"] = classify(code, pool[code], ent.get("category"), holdings.get(code))
        out[code] = ent
    return {"schema": SCHEMA, "updated": now.isoformat(timespec="seconds"),
            "rule": {"threshold_twd": 20000, "rate_pct": "2.11",
                     "basis": "單次股利所得、利息所得各自達 2 萬元扣取；只計中華民國來源所得（健保署問答）",
                     "source_note": "占比為投信於實際配發公告揭露之預估收益分配組成，以收益分配通知書為準"},
            "etfs": out}, log
