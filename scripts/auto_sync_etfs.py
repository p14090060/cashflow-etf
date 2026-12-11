"""
scripts/auto_sync_etfs.py
每週同步 ETF 配息資訊（validate-freq.yml）：

1. 從 TWSE ETFortune 配息清單抓近 15 個月＋未來 2 個月（配息事實：除息日／金額／名稱）。
2. 新 ETF（有配息紀錄但不在 dividend_info.json）→ 自動加入。
3. 由實際配息紀錄填 avg_dividend_per_share、months（事實）。
4. 配息頻率：**官方優先、不再推測**（2026-12-12 第 3 批）
   順序：frequency_policy 人工確認表（附來源）→ SITCA ETF 基本資料月報整表
        → 上櫃新檔 TPEx etfProduct／上市新檔 TWSE 公告 → 查不到「待確認」。
   - 舊的配息頻率查詢端點已失效，整段移除，不再呼叫。
   - 不再用「配息月份數」推測頻率（那正是頻率推錯的根因）。
   - 既有已核頻率不被這個每週工作覆蓋；SITCA 不一致只印警告（由 fetch/daily_check 的 TG 路徑處理）。
"""
import datetime
import json
import ssl
import re
import time
import urllib.request
from collections import defaultdict
from pathlib import Path

import frequency_policy as fp
import official_frequency as of

ROOT     = Path(__file__).parent.parent
DIV_JSON = ROOT / "data" / "dividend_info.json"
BASE_JSON = ROOT / "data" / "_base.json"
BASE_URL = "https://www.twse.com.tw/rwd/zh/ETFortune/dividendList"

ROC_DATE_RE = re.compile(r'(\d{3})年(\d{2})月(\d{2})日')
TR_RE       = re.compile(r'<tr[^>]*>(.*?)</tr>', re.DOTALL | re.IGNORECASE)
TD_RE       = re.compile(r'<t[dh][^>]*>(.*?)</t[dh]>', re.DOTALL | re.IGNORECASE)
TAG_RE      = re.compile(r'<[^>]+>')
CODE_RE     = re.compile(r'^[0-9]{4,6}[A-Z]?$')

TPEX_LIMIT = 4          # 每輪最多查 4 檔上櫃新檔（單純 GET，非公告閱讀）
TWSE_LIMIT = 4          # 每輪最多查 4 檔上市新檔（resolve_frequency 內部 ≤1 搜尋＋3 篇）


def roc_to_iso(text):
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


def strip_tags(html):
    return TAG_RE.sub("", html).strip()


def fetch_month_dividends(yyyymmdd, retries=2):
    """抓 TWSE ETFortune dividendList 單月資料（含重試）。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode    = ssl.CERT_NONE
    url = f"{BASE_URL}?date={yyyymmdd}"
    req = urllib.request.Request(url, headers={"User-Agent": "ETF-auto-sync/1.0"})
    last_err = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=20, context=ctx) as r:
                html = r.read().decode("utf-8")
            break
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(2)
    else:
        raise last_err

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
        except ValueError:
            amount = 0.0
        results.append({"code": code, "name": cells[1],
                         "ex_dividend_date": ex_date, "amount": amount})
    return results


def iter_months(start: datetime.date, count: int, forward=True):
    """從 start 往前或往後產生 count 個月的第一天。"""
    d = start.replace(day=1)
    for _ in range(count):
        yield d
        if forward:
            d = (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        else:
            if d.month == 1:
                d = d.replace(year=d.year - 1, month=12)
            else:
                d = d.replace(month=d.month - 1)


def load_otc_map():
    """data/_base.json 的 otc 註記：{代號: 是否上櫃}。讀不到回空 dict（新檔仍可用 TPEx 先試）。"""
    try:
        rows = json.loads(BASE_JSON.read_text(encoding="utf-8")).get("etfs") or []
        return {e["code"]: bool(e.get("otc")) for e in rows if isinstance(e, dict) and isinstance(e.get("code"), str)}
    except Exception:
        return {}


def resolve_official_frequency(code, name, otc, sitca, today, budgets,
                               tpex_resolver=None, twse_resolver=None):
    """回 (frequency, source)。只走官方鏈；查不到回 ("待確認", "unresolved")，不推測。

    otc：True＝上櫃、False＝上市、None＝不在本輪 _base（先試 TPEx 的身分檢查，再試 TWSE 公告）。
    budgets：{"tpex": n, "twse": n}（會被扣減）。
    """
    m = fp.manual_frequency(code)
    if m:
        return m["frequency"], fp.MANUAL_SOURCE
    if sitca:
        try:
            status, freq, detail = of.sitca_policy(code, name, sitca, today)
        except Exception:
            status, freq, detail = "absent", None, None
        if status == "verified" and freq:
            return freq, fp.SITCA_SOURCE
    tpex_resolver = tpex_resolver or fp.resolve_tpex_frequency
    if otc is not False and budgets.get("tpex", 0) > 0:
        budgets["tpex"] -= 1
        try:
            r = tpex_resolver(code)
        except Exception:
            r = {"status": "unresolved"}
        if r.get("status") == "verified":
            return r["frequency"], fp.TPEX_SOURCE
        if otc is True:
            return fp.PENDING, fp.UNRESOLVED_SOURCE
    if otc is not True and budgets.get("twse", 0) > 0:
        budgets["twse"] -= 1
        try:
            r = (twse_resolver or of.resolve_frequency)(code)
        except Exception:
            r = {"status": "unresolved"}
        if r.get("status") == "verified":
            return r["frequency"], fp.TWSE_SOURCE
    return fp.PENDING, fp.UNRESOLVED_SOURCE


def apply_frequency_updates(etfs, history, sitca, today, otc_map, budgets,
                            tpex_resolver=None, twse_resolver=None):
    """把官方頻率套進 dividend_info 的 etfs。

    回傳 {"new": [...], "updated_freq": [...], "conflicts": [(code, old, new, source)], "unresolved": [...]}。
    既有已核頻率不覆蓋；SITCA 與現值不一致只記 conflicts（不寫入）。
    """
    out = {"new": [], "updated_freq": [], "conflicts": [], "unresolved": []}
    now_iso = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat()
    for code, recs in history.items():
        name = (recs[-1].get("name") or code) if recs else code
        otc = otc_map.get(code)
        known = of.known_policy(code, etfs.get(code)) if code in etfs else None
        if code in etfs and known is not None:
            # 已核頻率：不覆蓋；只把本輪 SITCA 讀到的不同值記下來（給人看，不寫檔）
            if sitca:
                try:
                    status, freq, _ = of.sitca_policy(code, name, sitca, today)
                except Exception:
                    status, freq = "absent", None
                if status == "verified" and freq and freq != known:
                    out["conflicts"].append((code, known, freq, fp.SITCA_SOURCE))
            continue
        freq, source = resolve_official_frequency(code, name, otc, sitca, today, budgets,
                                                  tpex_resolver=tpex_resolver, twse_resolver=twse_resolver)
        if freq == fp.PENDING:
            if code in etfs:
                etfs[code]["frequency"] = fp.PENDING
            out["unresolved"].append((code, name))
            continue
        if code in etfs:
            old = etfs[code].get("frequency")
            etfs[code]["frequency"] = freq
            if source == fp.SITCA_SOURCE and sitca:
                try:
                    _, _, detail = of.sitca_policy(code, name, sitca, today)
                    etfs[code]["policy_source"] = dict(detail, checked_at=now_iso)
                except Exception:
                    pass
            out["updated_freq"].append((code, name, old, freq, source))
        else:
            # 新 ETF：months／avg 由實際配息紀錄填（事實），頻率只來自官方鏈
            paid = [r for r in recs if r.get("amount", 0) > 0]
            months = sorted(set(int(r["date"][5:7]) for r in paid))
            amounts = [r["amount"] for r in paid]
            etfs[code] = {
                "name": name,
                "frequency": freq,
                "months": months,
                "category": "高股息",   # 預設；_todo=True 代表還要人工核金額／分類
                "avg_dividend_per_share": round(sum(amounts) / len(amounts), 4) if amounts else None,
                "_todo": True,
            }
            if source == fp.SITCA_SOURCE and sitca:
                try:
                    _, _, detail = of.sitca_policy(code, name, sitca, today)
                    etfs[code]["policy_source"] = dict(detail, checked_at=now_iso)
                except Exception:
                    pass
            out["new"].append((code, name, freq, source, months))
    return out


def main():
    today = datetime.date.today()
    print(f"[AUTO-SYNC] 開始同步 ETF 配息資訊 ({today})")

    # ── Phase 1: 抓配息公告（過去 15 個月 + 未來 2 個月）──
    fetch_targets = []
    for d in iter_months(today, 15, forward=False):
        fetch_targets.append(d.strftime("%Y%m%d"))
    nxt = today.replace(day=1)
    for _ in range(2):
        nxt = (nxt.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
        fetch_targets.append(nxt.strftime("%Y%m%d"))

    history: dict[str, list] = defaultdict(list)
    print(f"[AUTO-SYNC] 抓取 {len(fetch_targets)} 個月資料...")
    for ds in fetch_targets:
        try:
            rows = fetch_month_dividends(ds)
            for row in rows:
                history[row["code"]].append({
                    "date":   row["ex_dividend_date"],
                    "amount": row["amount"],
                    "name":   row["name"],
                })
            time.sleep(0.35)
        except Exception as e:
            print(f"[AUTO-SYNC] !! {ds} 失敗：{e}")

    # 去重（同日期只保留一筆），再按日期排序
    for code in history:
        seen, deduped = set(), []
        for rec in history[code]:
            if rec["date"] not in seen:
                seen.add(rec["date"])
                deduped.append(rec)
        history[code] = sorted(deduped, key=lambda x: x["date"])

    print(f"[AUTO-SYNC] 蒐集到 {len(history)} 支 ETF 的配息紀錄")

    # ── Phase 2: 載入 dividend_info.json ──
    with open(DIV_JSON, encoding="utf-8") as f:
        data = json.load(f)
    etfs = data["etfs"]

    # ── Phase 3: 官方頻率鏈（SITCA 月報一次讀全表；新檔才用 TPEx/TWSE，有上限）──
    try:
        sitca, sitca_attempts = of.load_sitca(today)
    except Exception as e:
        sitca, sitca_attempts = None, []
        print(f"[AUTO-SYNC] SITCA 月報取得失敗（頻率鏈降下一層）：{e}")
    print(f"[AUTO-SYNC] SITCA 月報：{(sitca or {}).get('report_month') or '未取得'}"
          f"（請求 {len(sitca_attempts)} 次、{(len((sitca or {}).get('rows') or {}))} 檔）")

    budgets = {"tpex": TPEX_LIMIT, "twse": TWSE_LIMIT}
    result = apply_frequency_updates(etfs, history, sitca, today, load_otc_map(), budgets)
    print(f"[AUTO-SYNC] 頻率鏈預算：TPEx 用 {TPEX_LIMIT - budgets['tpex']}、TWSE 用 {TWSE_LIMIT - budgets['twse']}")

    # ── Phase 4: 既有 ETF 的 avg／months（由實際配息紀錄填；與頻率無關）──
    updated_avg, updated_months = [], []
    for code, meta in etfs.items():
        recs   = history.get(code, [])
        paid   = [r for r in recs if r["amount"] > 0]
        amounts = [r["amount"] for r in paid]
        if meta.get("avg_dividend_per_share") is None and amounts:
            avg = round(sum(amounts) / len(amounts), 4)
            meta["avg_dividend_per_share"] = avg
            updated_avg.append(f"  {code} {meta['name']}  avg={avg}（{len(amounts)} 筆）")
        if not meta.get("months") and meta.get("_todo", True) and paid:
            months = sorted(set(int(r["date"][5:7]) for r in paid))
            meta["months"] = months
            updated_months.append(f"  {code} {meta['name']}  months={months}")

    # ── Phase 5: 寫回 ──
    changed = bool(result["new"] or result["updated_freq"] or updated_avg or updated_months)
    if changed:
        with open(DIV_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    # ── 報告 ──
    print(f"\n{'='*50}")
    print(f"[AUTO-SYNC] 新增 ETF：{len(result['new'])} 支")
    for code, name, freq, source, months in result["new"]:
        print(f"  {code} {name}  freq={freq}（{source}）  months={months}")
    print(f"\n[AUTO-SYNC] 頻率補齊／改採官方：{len(result['updated_freq'])} 支")
    for code, name, old, new, source in result["updated_freq"]:
        print(f"  {code} {name}: {old} → {new}（{source}）")
    print(f"\n[AUTO-SYNC] 待確認（官方鏈查不到，不推測）：{len(result['unresolved'])} 支")
    for code, name in result["unresolved"]:
        print(f"  {code} {name}")
    print(f"\n[AUTO-SYNC] 官方來源不一致（保留原值、不覆蓋）：{len(result['conflicts'])} 支")
    for code, old, new, source in result["conflicts"]:
        print(f"  {code}: 保留 {old}，另見 {new}（{source}）")
    print(f"\n[AUTO-SYNC] 首次配息 → 自動填入 avg_dividend_per_share：{len(updated_avg)} 支")
    for s in updated_avg:
        print(s)
    print(f"\n[AUTO-SYNC] 自動填入 months：{len(updated_months)} 支")
    for s in updated_months:
        print(s)
    if not changed:
        print("\n[AUTO-SYNC] 全部資料已是最新，無需修正")
    print(f"{'='*50}")


if __name__ == "__main__":
    main()
