# -*- coding: utf-8 -*-
"""scripts/mis_all_etf.py — TWSE MIS「ETF 預估淨值」整表（all_etf.txt）。

PO 2026-12-08 拍板（第 3 批，取代已失效的 ETF_SEARCH 端點）：
  - 淨值與發行單位數取自 TWSE MIS `all_etf.txt`（一次抓全市場）。
  - 溢價＝MIS 現價對「盤中預估淨值」自己算：premium = (price − nav) / nav × 100。
  - 規模＝發行單位數 × 前日淨值。兆豐證券 emega 降為備援；兩邊差 >10% 才發警報（由呼叫端比對）。

欄位（實測 2026-12-12，檔頭各發行人群組的 msgArray）：
  a=代號 b=名稱 c=發行單位數（可能帶千分位字串） d=單位數增減
  e=市價 f=盤中預估淨值 g=折溢價（官方算的，本模組用自己的定義重算核對）
  h=前日淨值 i=資料日期(YYYYMMDD) j=時間 k=市場別
本模組不寫檔、不發通知、不改前端；格式不符的列只跳過並計數（不補 0、不猜）。
"""
import json
import re

URL = "https://mis.twse.com.tw/stock/data/all_etf.txt"
CODE_RE = re.compile(r"[0-9A-Z]{4,8}")
DATE_RE = re.compile(r"\d{8}")
PREM_TOLERANCE = 0.05      # 官方折溢價與自算值容許的絕對差（百分點）；超過只記 warning，不採官方值


def _num(v):
    """數字或帶千分位的字串 → float；不合法回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.replace(",", "").strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _units(v):
    """發行單位數（整數）。字串可能帶千分位；非正整數回 None。"""
    f = _num(v)
    if f is None or f <= 0 or abs(f - round(f)) > 1e-6:
        return None
    return int(round(f))


def parse_all_etf(doc, stats=None):
    """all_etf.txt 原文 → {代號: row}。

    row = {code, name, units, price, nav, prev_nav, premium, scale, date, official_premium}
    - price／nav／prev_nav 都是正數才收；units > 0；date 須 YYYYMMDD。
    - premium／scale 由本模組自算（不採用官方 g 欄）；official_premium 只留作核對。
    格式不符的列跳過並記入 stats（不靜默少列）。
    """
    stats = stats if isinstance(stats, dict) else None
    if stats is not None:
        stats.setdefault("groups", 0)
        stats.setdefault("rows", 0)
        stats.setdefault("skipped", 0)
        stats.setdefault("reasons", {})
        stats.setdefault("examples", [])
    if isinstance(doc, bytes):
        doc = doc.decode("utf-8-sig", errors="strict")
    obj = json.loads(doc)
    groups = obj.get("a1") if isinstance(obj, dict) else None
    if not isinstance(groups, list):
        raise ValueError("all_etf.txt 不是預期的 {a1: [...]} 格式")
    out = {}
    if stats is not None:
        stats["groups"] = len(groups)

    def skip(code, why):
        if stats is None:
            return
        stats["skipped"] += 1
        stats["reasons"][why] = stats["reasons"].get(why, 0) + 1
        if code and len(stats["examples"]) < 10:
            stats["examples"].append({"code": code, "reason": why})

    for group in groups:
        rows = (group or {}).get("msgArray") if isinstance(group, dict) else None
        if not isinstance(rows, list):
            continue
        for r in rows:
            if stats is not None:
                stats["rows"] += 1
            if not isinstance(r, dict):
                skip(None, "row_not_object")
                continue
            code = r.get("a")
            if not isinstance(code, str) or not CODE_RE.fullmatch(code):
                skip(code if isinstance(code, str) else None, "bad_code")
                continue
            if code in out:
                skip(code, "duplicate_code")
                continue
            date = str(r.get("i") or "").strip()
            if not DATE_RE.fullmatch(date):
                skip(code, "bad_date")
                continue
            price = _num(r.get("e"))
            nav = _num(r.get("f"))
            prev_nav = _num(r.get("h"))
            units = _units(r.get("c"))
            if units is None:
                skip(code, "bad_units")
                continue
            if price is None or price <= 0:
                skip(code, "bad_price")
                continue
            if nav is None or nav <= 0:
                skip(code, "bad_nav")
                continue
            if prev_nav is None or prev_nav <= 0:
                skip(code, "bad_prev_nav")
                continue
            premium = round((price - nav) / nav * 100, 2)
            official = _num(r.get("g"))
            out[code] = {
                "code": code,
                "name": r.get("b") if isinstance(r.get("b"), str) else "",
                "units": units,
                "price": price,
                "nav": nav,
                "prev_nav": prev_nav,
                "premium": premium,
                "scale": int(round(units * prev_nav)),
                "date": date,
                "official_premium": None if official is None else round(official, 2),
            }
            if official is not None and abs(official - premium) > PREM_TOLERANCE:
                if stats is not None:
                    stats.setdefault("premium_mismatch", []).append(
                        {"code": code, "official": round(official, 2), "self": premium})
    return out


def fetch_all_etf(get=None, timeout=20):
    """抓一次全市場 all_etf.txt。回傳 (rows, stats, err)；err 非 None 時 rows={}。"""
    import ssl
    import urllib.request

    stats = {}
    try:
        if get is None:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (ETF-radar fetcher)"})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                raw = r.read(5_000_001)
        else:
            raw = get(URL)
        if len(raw) > 5_000_000:
            raise ValueError("all_etf.txt 超過大小上限")
        rows = parse_all_etf(raw, stats)
        return rows, stats, None
    except Exception as ex:
        return {}, stats, "%s: %s" % (type(ex).__name__, str(ex)[:120])


def aum_conflict(code, mis_scale, emega_scale, limit=0.10):
    """規模兩來源比對：差超過 limit（預設 10%）→ 回衝突紀錄；否則 None。"""
    try:
        m, e = float(mis_scale), float(emega_scale)
    except (TypeError, ValueError):
        return None
    if m <= 0 or e <= 0:
        return None
    diff = abs(m - e) / e
    if diff <= limit:
        return None
    return {"code": code, "mis_scale": int(round(m)), "emega_scale": int(round(e)),
            "diff_pct": round(diff * 100, 2), "kept": "mis_all_etf"}
