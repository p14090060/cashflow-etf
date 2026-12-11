# -*- coding: utf-8 -*-
"""scripts/mops_distribution.py

上櫃 ETF「本次配息」：MOPS（公開資訊觀測站）分配收益公告。

來源與範圍（PO 2026-12-08 逐欄位定案，第 2 批）：
- 清單：`t108sb30`（ETF、ETN 及 REITs 公告彙總查詢 → 分配收益公告，TYPEK=otc 上櫃）。
- 詳頁：`t108sb19`（清單列「詳細資料」按鈕實際打開的端點）。

身分驗證：詳頁「交易證券代號」必須**等於**清單列的交易證券代號，且必須是●上櫃；
不符就是「不是這檔基金的公告」，一律不採用（不猜、不改標題、不用名稱模糊比對）。

參數來源：詳頁的 COMP／DATE1／SEQ_NO／TYPEK／SKIND 一律照清單列「詳細資料」按鈕的
onclick 原文取值，action 也照原文（只接受白名單端點），不自行拼端點或猜參數名。
按鈕所在表單的三個固定隱藏欄位（step=2、firstin=1、colorchg=1）一併帶上。

金額：只採公告原文寫的「新臺幣」每受益權單位金額，且同一階段必須只有一個數值。
- 評價結果（預估）→ `stage="estimate"`，來源標記 `ESTIMATE_SOURCE`（投信自己的預估，非正式金額）。
- 實際配發金額 → `stage="actual"`，來源標記 `ACTUAL_SOURCE`（官方實際金額）。
同一除息日以較晚公告的實際金額覆蓋預估；不同除息日＝不同期，不互相覆蓋。

讀取上限：與 ETFortune 公告讀取同一級的保守上限——清單每次最多 `LIST_MAX_REQUESTS` 個請求
（MOPS 一次回整個區間，不再分頁），詳頁每輪最多 `DETAIL_MAX_LIMIT` 篇、失敗不重試。
本模組不寫檔、不發通知、不改前端。
"""
import datetime
import hashlib
import html as _html
import re
import ssl
import urllib.parse
import urllib.request

LIST_PAGE = "https://mopsov.twse.com.tw/mops/web/t108sb30"
LIST_AJAX = "https://mopsov.twse.com.tw/mops/web/ajax_t108sb30"
DETAIL_AJAX = "https://mopsov.twse.com.tw/mops/web/ajax_t108sb19"
DETAIL_PATH = "/mops/web/ajax_t108sb19"        # 按鈕原文的 action；只接受這一個
MOPS_HOST = "mopsov.twse.com.tw"                # 上櫃公開資訊觀測站（唯一接受的主機）
UA = "ETF-dividend-fetcher/1.0 (github.com/p14090060/cashflow-etf)"

ACTUAL_SOURCE = "MOPS"                          # 實際配發金額（官方）
ESTIMATE_SOURCE = "MOPS 投信預估"                # 評價結果預估（官方預估、非正式金額）
OFFICIAL_SOURCES = (ACTUAL_SOURCE,)
REFERENCE_SOURCES = (ESTIMATE_SOURCE,)

LIST_MAX_REQUESTS = 2        # 清單請求上限（與 ETFortune 每輪 2 頁同級）
DETAIL_MAX_LIMIT = 4         # 詳頁上限（與 ETFortune 每輪 4 篇相同）
DATE_TYPE_RECENT_3M = "5"    # 清單表單的「最近 3 月」
BODY_MAX = 3_000_000
TIMEOUT_S = 30

CODE_RE = re.compile(r"^[0-9]{4,6}[A-Z]?$")
_TR_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S | re.I)
_TD_RE = re.compile(r"<td\b[^>]*>(.*?)</td>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_BTN_RE = re.compile(
    r"onclick=\"action='(?P<action>[^']+)';"
    r"document\.fm1\.COMP\.value='(?P<comp>[^']*)';"
    r"document\.fm1\.DATE1\.value='(?P<date1>[^']*)';"
    r"document\.fm1\.SEQ_NO\.value='(?P<seq>[^']*)';"
    r"document\.fm1\.TYPEK\.value='(?P<typek>[^']*)';"
    r"document\.fm1\.SKIND\.value='(?P<skind>[^']*)';\s*openWindow\(this\.form\s*,''\);")
_ROC_RE = re.compile(r"(\d{2,3})(?:年|/)(\d{1,2})(?:月|/)(\d{1,2})日?")
_HEAD_CELLS = ("公告", "交易證券", "類型", "主旨", "發行公司", "內容")


# ── 日期與文字工具 ────────────────────────────────────────────────

def roc(text):
    """民國日期字串 → datetime.date（不合法回 None）。"""
    m = _ROC_RE.search(str(text))
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _cell(x):
    return re.sub(r"\s+", " ", _html.unescape(_TAG_RE.sub(" ", x))).strip()


def _flat(x):
    """去掉所有空白（含換行）的純文字：公告原文的欄位名與數值之間常有換行。"""
    return re.sub(r"\s+", "", _html.unescape(_TAG_RE.sub(" ", x)))


# ── 清單（t108sb30）─────────────────────────────────────────────

def list_body():
    """清單表單送出的固定參數；日期區間用表單既有的「最近 3 月」（dateType=5），不自己算範圍。"""
    return {"encodeURIComponent": "1", "step": "1", "firstin": "true", "TYPEK": "otc",
            "announcementType": "1", "queryRange": "3", "noticeDate": "1",
            "dateType": DATE_TYPE_RECENT_3M, "yymmdd1": "", "yymmdd2": "",
            "funcName": "t108sb30", "searchtype": "", "inpuType": "keyword",
            "co_id": "", "tra_co_id": "", "commodityType": "", "keyword": "",
            "auto-more": "", "keycon": ""}


def parse_list(doc, stats=None):
    """清單頁 → [{announced, seq, code, name, type, subject, company, company_name, action, comp, date1, seq_no, typek, skind}]。

    只讀「分配收益公告」那一張表；表頭不符或有列讀不出按鈕參數 → ValueError（整頁不可用，不是空清單）。
    stats（可選 dict）：填入 rows／skipped／reasons／examples；被跳過的列一定計數並留原因，
    不靜默少列（2026-12-12 第 3 批強化）。
    """
    stats = stats if isinstance(stats, dict) else None
    if stats is not None:
        stats.setdefault("rows", 0)
        stats.setdefault("skipped", 0)
        stats.setdefault("reasons", {})
        stats.setdefault("examples", [])

    def skip(cells, why):
        if stats is None:
            return
        stats["skipped"] += 1
        stats["reasons"][why] = stats["reasons"].get(why, 0) + 1
        if len(stats["examples"]) < 10:
            stats["examples"].append({"reason": why, "cells": (cells or [])[:4]})

    if not isinstance(doc, str) or "分配收益公告" not in doc:
        raise ValueError("MOPS 清單不是分配收益公告頁")
    seg = doc.split("分配收益公告", 1)[1]
    table = re.search(r"<table\b[^>]*>(.*?)</table>", seg, re.S | re.I)
    if not table:
        return []                                   # 官方頁面明確的「查無資料」段落
    body = table.group(1)
    heads = [_cell(h) for h in re.findall(r"<th\b[^>]*>(.*?)</th>", body, re.S | re.I)]
    for want in _HEAD_CELLS:
        if not any(h.startswith(want) for h in heads):
            raise ValueError("MOPS 清單表頭不符：%s" % heads[:9])
    base = LIST_PAGE[: LIST_PAGE.index("/mops/web/")]
    rows = []
    for tr in _TR_RE.finditer(body):
        cells = [_cell(c) for c in _TD_RE.findall(tr.group(1))]
        if len(cells) < 9:
            skip(cells, "cells_lt_9")
            continue
        announced, seq, code = roc(cells[0]), cells[1], cells[2]
        if announced is None or not CODE_RE.match(code) or not seq.isdigit():
            skip(cells, "bad_date_code_seq")
            continue
        btn = _BTN_RE.search(tr.group(1))
        if not btn:
            skip(cells, "button_html_unmatched")
            continue
        rows.append({
            "announced": announced.isoformat(), "seq": int(seq), "code": code,
            "name": cells[3], "type": cells[4], "subject": cells[5],
            "company": cells[6], "company_name": cells[7],
            "action": base + btn.group("action"), "comp": btn.group("comp"),
            "date1": btn.group("date1"), "seq_no": btn.group("seq"),
            "typek": btn.group("typek"), "skind": btn.group("skind"),
        })
    if stats is not None:
        stats["rows"] = len(rows)
    return rows


def detail_request(row):
    """詳頁請求 → (url, params)。參數照清單列按鈕原文；端點必須是白名單主機＋路徑（不跟任何外部網址）。"""
    action = row.get("action") or ""
    try:
        sp = urllib.parse.urlsplit(action)
    except (TypeError, ValueError):
        raise ValueError("MOPS 詳細資料按鈕端點無法解析：%r" % action)
    if sp.scheme != "https" or sp.netloc != MOPS_HOST or sp.path != DETAIL_PATH \
            or sp.query or sp.fragment or sp.username or sp.password:
        raise ValueError("MOPS 詳細資料按鈕端點不是預期端點：%r" % action)
    if not re.fullmatch(r"[0-9]{8}", str(row.get("date1") or "")) or \
            not re.fullmatch(r"[0-9]+", str(row.get("seq_no") or "")) or \
            not re.fullmatch(r"[0-9A-Z]{4,8}", str(row.get("comp") or "")) or \
            not row.get("typek") or row.get("skind") is None:
        raise ValueError("MOPS 詳細資料按鈕參數格式不符")
    params = {"step": "2", "firstin": "1", "colorchg": "1",
              "TYPEK": row["typek"], "SKIND": row["skind"],
              "COMP": row["comp"], "DATE1": row["date1"], "SEQ_NO": row["seq_no"]}
    return DETAIL_AJAX, params


# ── 詳頁（t108sb19）─────────────────────────────────────────────

_AMOUNT_ACTUAL = (
    # 各投信公告的用語都不同（配發／發放／新臺幣／新台幣），只認「每受益權單位」那一句；
    # 不認「每壹仟個受益權單位分配現金收益新台幣 600 元」那種整批金額。
    re.compile(r"每受益權單位(?:實際配發金額為|將配發|將發放|配發|發放)新[臺台]幣([0-9]+(?:\.[0-9]+)?)元"),
    re.compile(r"實際配發金額為新[臺台]幣([0-9]+(?:\.[0-9]+)?)元"),
)
_AMOUNT_ESTIMATE = (
    re.compile(r"(?:預估|預計)(?:每受益權單位)?(?:配發)?金額為新[臺台]幣([0-9]+(?:\.[0-9]+)?)元"),
    re.compile(r"每受益權單位為(?:預估|預計)新[臺台]幣([0-9]+(?:\.[0-9]+)?)元"),
)


def _amount(flat, patterns):
    """同階段必須只有一個金額；0 個＝公告未寫（回 None），多個不同值＝無法判定（ValueError）。"""
    vals = set()
    for p in patterns:
        for m in p.finditer(flat):
            vals.add(float(m.group(1)))
    if len(vals) > 1:
        raise ValueError("MOPS 同階段金額不唯一：%s" % sorted(vals))
    return vals.pop() if vals else None


def _field(flat, label, pattern=None):
    m = re.search(pattern or (re.escape(label) + r"[:：]?(\d{2,3})年(\d{1,2})月(\d{1,2})日"), flat)
    if not m:
        return None
    try:
        return datetime.date(int(m.group(1)) + 1911, int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def parse_detail(doc, code):
    """詳頁 → 判讀結果；身分（交易證券代號／上櫃）不符、格式壞、日期互斥 → ValueError。"""
    if not isinstance(doc, str) or "分配收益公告" not in doc:
        raise ValueError("MOPS 詳頁不是分配收益公告")
    flat = _flat(doc)
    m = re.search(r"交易證券代號[:：]?([0-9]{4,6}[A-Z]?)", flat)
    if not m or m.group(1) != code:
        raise ValueError("MOPS 詳頁交易證券代號不符：%r ≠ %r" % (m.group(1) if m else None, code))
    if "●上櫃" not in flat:
        raise ValueError("MOPS 詳頁不是上櫃公告")
    name = re.search(r"交易證券名稱[:：]?(.*?)類型[:：]", flat)
    subject = re.search(r"二、主旨(.*?)三、公告事項", flat)
    desc = flat[flat.index("三、公告事項"):] if "三、公告事項" in flat else ""
    if not subject:
        raise ValueError("MOPS 詳頁缺主旨")
    subj = subject.group(1)
    if "實際配發金額" in subj:
        stage, amount = "actual", _amount(desc, _AMOUNT_ACTUAL)
    elif "評價結果" in subj or "預估" in subj or "預計" in subj:
        stage, amount = "estimate", _amount(desc, _AMOUNT_ESTIMATE)
    else:
        raise ValueError("MOPS 詳頁不是可判讀的分配收益公告（預估／實際）")
    ex = _field(flat, "除息交易日")
    pay = _field(flat, "收益分配發放日")
    rec = _field(flat, "收益分配基準日")
    cash = _field(flat, "現金收益公布日期", r"現金收益公布日期[:：]?(\d{2,3})年(\d{1,2})月(\d{1,2})日")
    if not ex or not pay:
        raise ValueError("MOPS 詳頁缺除息交易日或收益分配發放日")
    if not (ex <= pay) or (rec and not (ex <= rec <= pay)):
        raise ValueError("MOPS 詳頁日期互斥：除息 %s／基準 %s／發放 %s" % (ex, rec, pay))
    no = re.search(r"一、公告序號([0-9]+)", flat)
    return {"code": code, "name": _html.unescape(name.group(1)) if name else "",
            "market": "otc", "stage": stage, "amount": amount,
            "ex_dividend_date": ex, "pay_date": pay, "record_date": rec,
            "cash_publish_date": cash, "subject": subj,
            "announcement_no": int(no.group(1)) if no else None}


# ── 每輪讀取（有上限、依狀態輪替）──────────────────────────────

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _post(url, params):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    body = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "User-Agent": UA, "Content-Type": "application/x-www-form-urlencoded",
        "Referer": LIST_PAGE, "X-Requested-With": "XMLHttpRequest"})
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
    with opener.open(req, timeout=TIMEOUT_S) as r:
        if r.status != 200 or r.url != url:
            raise ValueError("MOPS 回應狀態或目的地不符")
        raw = r.read(BODY_MAX + 1)
    if len(raw) > BODY_MAX:
        raise ValueError("MOPS 回應超過大小上限")
    return raw


def _now_iso(now):
    return now.isoformat(timespec="seconds")


def _seen_pair(value):
    """_meta.mops_checked 的一筆 → (date, seq)；壞掉回 None（寧可重讀，不冒稱已讀）。
    接受 JSON 讀回來的 list 與程式內部的 tuple。"""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        d, s = value
        if isinstance(d, int) and not isinstance(d, bool) and isinstance(s, int) and not isinstance(s, bool) \
                and 20000101 <= d <= 99991231 and 0 <= s <= 999999:
            return d, s
    return None


def checked_map(meta):
    """舊日曆 _meta → {代號: (公告日 int, 序號)}。"""
    raw = (meta or {}).get("mops_checked") if isinstance(meta, dict) else None
    out = {}
    for code, v in (raw.items() if isinstance(raw, dict) else []):
        pair = _seen_pair(v)
        if isinstance(code, str) and pair is not None:
            out[code] = pair
    return out


def fetch_round(otc_codes, today, seen=None, get=None, now=None):
    """讀一輪 MOPS 分配收益公告（上櫃）。

    otc_codes：本輪母體內的上櫃代號集合；seen：{代號: (公告日 int, 序號)}，用來跳過已讀過的公告。
    get(url, params) → bytes（測試替身用；預設真的 POST）。
    回傳 {"ok", "entries", "events", "attempts", "checked", "meta"}：
    - entries：已判讀且身分相符的公告（同一檔只取最新一筆未讀者）。
    - checked：本輪應記為「已讀」的 {代號: [公告日, 序號]}（含判讀失敗但確定不再重試者）。
    """
    get = get or _post
    seen = seen or {}
    today = today if isinstance(today, datetime.date) else datetime.date.fromisoformat(str(today))
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    attempts, events, entries = [], [], []
    meta = {"at": _now_iso(now), "list_requests": 0, "detail_requests": 0,
            "detail_limit": DETAIL_MAX_LIMIT, "list_request_limit": LIST_MAX_REQUESTS,
            "queue": 0, "attempted": [], "date_type": DATE_TYPE_RECENT_3M}
    # 1) 清單：最多 LIST_MAX_REQUESTS 次；第一次就失敗不再重試（與 ETFortune 一樣不立即重試）
    rowset, list_ok = None, False
    list_stats = {}
    for _ in range(LIST_MAX_REQUESTS):
        meta["list_requests"] += 1
        try:
            raw = get(LIST_AJAX, list_body())
            if not isinstance(raw, bytes) or not raw:
                raise ValueError("MOPS 清單回應為空")
            doc = raw.decode("utf-8", errors="strict")
            rowset = parse_list(doc, list_stats)
            attempts.append({"url": LIST_AJAX, "status": "received",
                             "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(rowset),
                             "skipped": list_stats.get("skipped", 0),
                             "skip_reasons": dict(list_stats.get("reasons") or {}),
                             "skip_examples": list(list_stats.get("examples") or [])})
            if list_stats.get("skipped"):
                print("::warning::[MOPS] 清單有 %d 列被跳過（不靜默少列）：%s"
                      % (list_stats["skipped"], list_stats.get("reasons")))
            list_ok = True
            break
        except Exception as ex:                       # 讀取／格式失敗：本輪不推進狀態
            attempts.append({"url": LIST_AJAX, "status": "failed", "reason": type(ex).__name__})
            break
    meta["list_skipped"] = list_stats.get("skipped", 0)
    meta["list_skip_reasons"] = dict(list_stats.get("reasons") or {})
    if not list_ok:
        events.append((None, "list_failed", attempts[-1].get("reason") if attempts else ""))
        return {"ok": False, "entries": [], "events": events, "attempts": attempts,
                "checked": {}, "meta": meta}
    # 2) 待辦：母體內上櫃、公告日不晚於今天、且比已讀過的更新；每檔只取最新一筆（先廣度再深度）
    per_code = {}
    for row in rowset:
        if row["code"] not in otc_codes:
            continue
        if datetime.date.fromisoformat(row["announced"]) > today:
            continue
        prev = _seen_pair(seen.get(row["code"]))
        if prev is not None and (int(row["date1"]), row["seq"]) <= prev:
            continue
        per_code.setdefault(row["code"], []).append(row)
    queue = [sorted(v, key=lambda r: (r["date1"], r["seq"]), reverse=True)[0] for v in per_code.values()]
    queue.sort(key=lambda r: (r["date1"], r["seq"], r["code"]), reverse=True)
    meta["queue"] = len(queue)
    checked = {}
    # 3) 詳頁：最多 DETAIL_MAX_LIMIT 篇，不重試
    for row in queue:
        if meta["detail_requests"] >= DETAIL_MAX_LIMIT:
            break
        target = (int(row["date1"]), row["seq"])
        meta["detail_requests"] += 1
        try:
            url, params = detail_request(row)
        except ValueError as ex:
            events.append((row["code"], "button_rejected", str(ex)[:120]))
            checked[row["code"]] = list(target)        # 按鈕本身壞了：不重試同一列
            meta["attempted"].append({"code": row["code"], "date": row["date1"], "seq": row["seq"],
                                      "stage": None, "result": "button_rejected"})
            continue
        try:
            raw = get(url, params)
            if not isinstance(raw, bytes) or not raw:
                raise ValueError("MOPS 詳頁回應為空")
            doc = raw.decode("utf-8", errors="strict")
            try:
                parsed = parse_detail(doc, row["code"])
            except ValueError as ex:
                events.append((row["code"], "detail_rejected", str(ex)[:120]))
                checked[row["code"]] = list(target)    # 格式／身分確定不符：不重試同一份
                meta["attempted"].append({"code": row["code"], "date": row["date1"], "seq": row["seq"],
                                          "stage": None, "result": "detail_rejected"})
                attempts.append({"url": url, "status": "received",
                                 "sha256": hashlib.sha256(raw).hexdigest(), "code": row["code"]})
                continue
            parsed.update({
                "announced_date": row["announced"], "seq": row["seq"], "url": url,
                "request_params": dict(params), "sha256": hashlib.sha256(raw).hexdigest(),
                "checked_at": _now_iso(now), "market": "otc",
            })
            entries.append(parsed)
            checked[row["code"]] = list(target)
            meta["attempted"].append({"code": row["code"], "date": row["date1"], "seq": row["seq"],
                                      "stage": parsed["stage"], "result": "adopted"})
            attempts.append({"url": url, "status": "received",
                             "sha256": parsed["sha256"], "code": row["code"]})
        except Exception as ex:                        # 暫時失敗：不推進狀態，下輪公平再試
            attempts.append({"url": url, "status": "failed", "reason": type(ex).__name__,
                             "code": row["code"]})
            meta["attempted"].append({"code": row["code"], "date": row["date1"], "seq": row["seq"],
                                      "stage": None, "result": "failed"})
    return {"ok": True, "entries": entries, "events": events, "attempts": attempts,
            "checked": checked, "meta": meta}


# ── 日曆列契約（寫入端與 Gate 共用）────────────────────────────

EVIDENCE_KEYS = {"identity", "url", "sha256", "request_params", "announced_date",
                 "seq", "stage", "checked_at", "record_date", "cash_publish_date"}


def mops_calendar_problem(code, entry):
    """日曆列的 MOPS 證據必須自洽：同代號、同除息日、金額與階段一致、日期順序正確、端點與參數原樣保存。"""
    ev = entry.get("mops_evidence") if isinstance(entry, dict) else None
    if not isinstance(ev, dict):
        return "缺 mops_evidence"
    if set(ev) != EVIDENCE_KEYS:
        return "mops_evidence 欄位不符：%s" % sorted(ev)
    ident = ev["identity"]
    if not isinstance(ident, dict) or set(ident) != {"code", "name", "market"} or ident["code"] != code:
        return "mops_evidence 身分不符"
    if ident["market"] != "otc":
        return "mops_evidence 不是上櫃公告"
    if entry.get("code") != code:
        return "日曆列代號與 MOPS 證據不同"
    ex, pay = entry.get("ex_dividend_date"), entry.get("pay_date")
    if ev["stage"] not in ("estimate", "actual"):
        return "mops_evidence 階段未知"
    src = entry.get("amount_source")
    want = ACTUAL_SOURCE if ev["stage"] == "actual" else ESTIMATE_SOURCE
    if src != want:
        return "金額來源 %r 與階段 %r 不一致" % (src, ev["stage"])
    amount = entry.get("amount")
    if amount is not None and not (isinstance(amount, float) or (isinstance(amount, int) and not isinstance(amount, bool))):
        return "金額不是數字"
    if not (isinstance(ex, str) and isinstance(pay, str) and ex <= pay):
        return "除息日／發放日無效或順序錯誤"
    if ev["record_date"] is not None and not (isinstance(ev["record_date"], str) and ex <= ev["record_date"] <= pay):
        return "收益分配基準日不在除息日與發放日之間"
    if ev["cash_publish_date"] is not None and not isinstance(ev["cash_publish_date"], str):
        return "現金收益公布日期格式不符"
    try:
        url = urllib.parse.urlsplit(ev["url"])
    except (TypeError, ValueError):
        return "公告網址無效"
    if url.scheme != "https" or url.netloc != MOPS_HOST or url.path != DETAIL_PATH:
        return "公告網址不是 MOPS 詳頁"
    p = ev["request_params"]
    if not isinstance(p, dict) or set(p) != {"step", "firstin", "colorchg", "TYPEK", "SKIND", "COMP", "DATE1", "SEQ_NO"}:
        return "請求參數不是按鈕原文"
    if p["step"] != "2" or p["firstin"] != "1" or p["colorchg"] != "1" or not re.fullmatch(r"[0-9A-Z]{4,8}", str(p["COMP"])) \
            or not re.fullmatch(r"[0-9]{8}", p["DATE1"]) or not re.fullmatch(r"[0-9]+", p["SEQ_NO"]) \
            or p["TYPEK"] != "pub" or p["SKIND"] != "F":
        return "請求參數格式不符"
    if not (isinstance(ev["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", ev["sha256"])):
        return "公告 sha256 格式不符"
    if not (isinstance(ev["announced_date"], str) and datetime.date.fromisoformat(ev["announced_date"]).isoformat() == ev["announced_date"]):
        return "公告日期格式不符"
    if not (isinstance(ev["seq"], int) and not isinstance(ev["seq"], bool) and ev["seq"] >= 1):
        return "公告序號格式不符"
    try:
        datetime.datetime.fromisoformat(ev["checked_at"])
    except (TypeError, ValueError):
        return "查核時間格式不符"
    return None
