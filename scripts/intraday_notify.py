"""
scripts/intraday_notify.py
便宜訊號 TG 已依 PO 2026-11-18 要求停用。
保留 update-data.yml 的既有呼叫介面，空通知時段讓腳本正常略過；
行情更新與其他資料／故障通知的設定不變。
"""
import json, os, subprocess, sys, urllib.request, datetime
from pathlib import Path

ROOT   = Path(__file__).parent.parent
MARKET = ROOT / "data" / "market.json"

# PO：取消全部便宜訊號推播，沒有任何啟用的通知時段。
NOTIFY_SLOTS = []
WINDOW_MIN = 6  # ±6 分鐘容許誤差（配合每 10 分鐘排程）

LAZY_WATCHLIST = {
    '0050','0056','006208',
    '00878','00919','00929','00940','00939',
    '00936','00930','00932',
    '00713','00701','00850','00757',
    '00646','00662',
    '00679B','00687B','00772B',
    # 00403A：2026-07-21 移除，長期處於 cheap 訊號每天狂發通知，Gavin 要求靜音
}

TG_TOKEN   = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")


def notify(msg: str) -> bool:
    """送出 Telegram；確認送達回傳 True。未設定 secrets、HTTP／連線錯誤、逾時、API 回應 ok 不為 true → False。
    錯誤訊息不含 token 或含 token 的網址。"""
    print(f"[NOTIFY] {msg}")
    if not TG_TOKEN or not TG_CHAT_ID:
        print("[NOTIFY FAILED] 未設定 TELEGRAM_BOT_TOKEN／TELEGRAM_CHAT_ID，訊息未發送", file=sys.stderr)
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
            print(f"[NOTIFY FAILED] Telegram 回應失敗：{body.get('error_code')} {body.get('description')}", file=sys.stderr)
            return False
    except Exception as e:
        print(f"[NOTIFY FAILED] {type(e).__name__}: {str(e).replace(TG_TOKEN, '***')}", file=sys.stderr)
        return False
    return True


# ── 盤中行情斷線告警（PO 2026-12-08 核准）──
# 12-08 09:01～09:30 MIS 第一批連續 4 次 Connection reset，0050／00406A 等 20 檔整早停在前一天的資料、
# 從成交量排行消失，最後是 PO 自己看畫面發現。PR #21 已加「失敗批次重試一次」；這裡補「重試也救不回來時通知 PO」。
# 規則：盤中（09:00～13:30）連續 2 次發布的 market.json，都有 ≥ STALE_MIN 檔不是當日 MIS 報價（停牌期間除外）→ 發一則 TG。
# 只在「第 2 次」那一輪發（再前一次沒達門檻），同一段斷線不會每 10 分鐘重複發。
# 不需要另存狀態：前幾版就是 git 裡已發布的 market.json（Actions checkout 是淺層，先 deepen 再讀）。
STALE_MIN = 10
SESSION = ("09:00", "13:30")


def stale_codes(market):
    """回傳 (交易日, 不是當日 MIS 報價的代碼 list)；不在盤中或格式不對 → (None, [])。"""
    up = str((market or {}).get("updated") or "")
    if len(up) != 16 or market.get("is_holiday") is True:
        return None, []
    day, hm = up[:10], up[11:]
    if not (SESSION[0] <= hm <= SESSION[1]):
        return None, []
    etfs = market.get("etfs") or []
    if not any(isinstance(e, dict) and "quote_src" in e for e in etfs):
        return None, []                                # 2026-10-27 前的舊格式沒有逐檔來源，無法判斷
    out = []
    for e in etfs:
        if not isinstance(e, dict) or not (isinstance(e.get("price"), (int, float)) and e["price"] > 0):
            continue
        h = e.get("trading_halt") or {}
        if isinstance(h, dict) and isinstance(h.get("from"), str) and isinstance(h.get("resume"), str) \
                and h["from"] <= day < h["resume"]:
            continue                                   # 已核官方停牌：本來就沒有當日報價
        if e.get("quote_src") != "MIS" or e.get("quote_date") != day:
            out.append(str(e.get("code")))
    return day, out


def published_history(n=3):
    """最近 n 份已發布的 market.json（新→舊）。讀不到 → 盡量回傳已讀到的。"""
    try:
        subprocess.run(["git", "-C", str(ROOT), "fetch", "-q", "--deepen=30", "origin", "main"],
                       capture_output=True, timeout=60)
        shas = subprocess.run(["git", "-C", str(ROOT), "log", f"-n{n}", "--format=%H", "HEAD", "--", "data/market.json"],
                              capture_output=True, text=True, timeout=30, check=True).stdout.split()
        out = []
        for sha in shas:
            raw = subprocess.run(["git", "-C", str(ROOT), "show", f"{sha}:data/market.json"],
                                 capture_output=True, timeout=30, check=True).stdout
            out.append(json.loads(raw.decode("utf-8")))
        return out
    except Exception as e:
        print(f"::warning::[MIS-STALE] 讀不到已發布歷史（{type(e).__name__}），本輪無法判斷是否連續斷線")
        return []


def mis_stale_alert(history):
    """history：已發布 market.json，新→舊。回傳要發的訊息或 None。"""
    if len(history) < 2:
        return None
    d0, s0 = stale_codes(history[0])
    d1, s1 = stale_codes(history[1])
    if not d0 or d0 != d1 or len(s0) < STALE_MIN or len(s1) < STALE_MIN:
        return None
    if len(history) >= 3:
        d2, s2 = stale_codes(history[2])
        if d2 == d0 and len(s2) >= STALE_MIN:
            return None                                # 同一段斷線已在前一輪通知過
    shown = "、".join(s0[:20]) + ("…" if len(s0) > 20 else "")
    return (f"⚠ 盤中行情連續 2 次缺漏：{len(s0)} 檔不是今天的 MIS 報價（重試後仍失敗）\n"
            f"• 期間：{history[1].get('updated')} 起，最新 {history[0].get('updated')}\n"
            f"• 代號：{shown}\n"
            f"這些 ETF 不會出現在今日成交量排行，網站價格停在前一天。恢復後不另行通知。")


# ── 盤中報價「日期是今天、時間卻停住」（2026-12-24）──
# 上面的規則只比對日期。某批 MIS 失敗時會沿用同一天稍早的報價，日期仍是今天 → 記為 0 檔，
# 但畫面的價格與成交量已停了半小時以上（12-16 最多 120 檔、12-23 最多 200 檔）。
# mis_time 是最後成交時間，冷門 ETF 本來就會落後，所以門檻用「一次停一大片」：
# 回放 2026-10-28～12-24 盤中 1201 版，20 分鐘／40 檔、連續 2 次 → 只在 12-16、12-17、12-23 各發一次。
FROZEN_LAG_MIN = 20
FROZEN_MIN = 40


def _minutes(hm):
    try:
        h, m = str(hm).split(":")[:2]
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def frozen_codes(market):
    """回傳 (交易日, 是當日 MIS 報價但成交時間落後 ≥ FROZEN_LAG_MIN 分鐘的代碼 list)。"""
    day, not_today = stale_codes(market)
    if not day:
        return None, []
    now, skip, out = _minutes(market["updated"][11:]), set(not_today), []
    for e in market["etfs"]:
        if not isinstance(e, dict) or e.get("quote_src") != "MIS" or e.get("quote_date") != day \
                or str(e.get("code")) in skip:
            continue
        t = _minutes(e.get("mis_time"))
        if now is not None and t is not None and now - t >= FROZEN_LAG_MIN:
            out.append(str(e.get("code")))
    return day, out


def mis_frozen_alert(history):
    """history：已發布 market.json，新→舊。連續 2 次才發，同一段只發一次。回傳訊息或 None。"""
    if len(history) < 2:
        return None
    d0, f0 = frozen_codes(history[0])
    d1, f1 = frozen_codes(history[1])
    if not d0 or d0 != d1 or len(f0) < FROZEN_MIN or len(f1) < FROZEN_MIN:
        return None
    if len(history) >= 3:
        d2, f2 = frozen_codes(history[2])
        if d2 == d0 and len(f2) >= FROZEN_MIN:
            return None                                # 同一段已在前一輪通知過
    shown = "、".join(f0[:20]) + ("…" if len(f0) > 20 else "")
    return (f"⚠ 盤中報價連續 2 次停住：{len(f0)} 檔的報價時間落後 {FROZEN_LAG_MIN} 分鐘以上\n"
            f"• 期間：{history[1].get('updated')} 起，最新 {history[0].get('updated')}\n"
            f"• 代號：{shown}\n"
            f"網站上這些 ETF 的價格與成交量是今天稍早的數字。恢復後不另行通知。")


def current_slot():
    now = datetime.datetime.utcnow()
    for h, m, label in NOTIFY_SLOTS:
        target_min = h * 60 + m
        now_min    = now.hour * 60 + now.minute
        if abs(now_min - target_min) <= WINDOW_MIN:
            return label
    return None


def main() -> int:
    """回傳 exit code：0＝已送達或正常略過（非通知時段、沒有便宜訊號）；1＝該送卻沒送成。"""
    rc = 0
    try:
        with open(MARKET, encoding="utf-8") as f:
            cur = json.load(f)
        day, sc = stale_codes(cur)
        if day:
            print(f"[MIS-STALE] {cur.get('updated')} 非當日 MIS 報價 {len(sc)} 檔（門檻 {STALE_MIN}）")
            fz = frozen_codes(cur)[1]
            print(f"[MIS-FROZEN] {cur.get('updated')} 報價時間落後 {FROZEN_LAG_MIN} 分鐘以上 {len(fz)} 檔（門檻 {FROZEN_MIN}）")
            if len(sc) >= STALE_MIN or len(fz) >= FROZEN_MIN:
                hist = published_history(3)
                for msg in (mis_stale_alert(hist), mis_frozen_alert(hist)):
                    if msg and not notify(msg):
                        rc = 1
    except Exception as e:
        print(f"::warning::[MIS-STALE] 檢查失敗：{type(e).__name__}")
    slot = current_slot()
    if not slot:
        print("[SKIP] 非通知時間點")
        return rc

    try:
        with open(MARKET, encoding="utf-8") as f:
            market = json.load(f)
    except Exception:
        print("[ERROR] 無法讀取 market.json，未發送")
        return 1

    etfs = market.get("etfs", [])

    SIG = {"cheap": "便宜", "fair": "合理✓", "hot": "過熱", "dear": "偏貴"}

    cheap = []
    for e in etfs:
        if e.get("code") not in LAZY_WATCHLIST:
            continue
        if e.get("signal") != "cheap":
            continue
        code  = e["code"]
        name  = e.get("name", code)
        price = e.get("price", 0)
        yld   = e.get("yld", 0)
        days  = e.get("days")
        ystr  = f"殖利率 {yld}%" if yld else "殖利率 --"
        dstr  = f"，{days} 天後配息" if days is not None and days <= 30 else ""
        cheap.append(f"• {code} {name}  現價 {price}  {ystr}{dstr}")

    if not cheap:
        print(f"[{slot}] 監控清單無便宜訊號，略過通知")
        return 0

    lines = [f"💚 [{slot}] 監控清單 便宜訊號"] + cheap
    lines.append("⚠ 訊號僅供參考，非買賣建議")
    return 0 if notify("\n".join(lines)) else 1


if __name__ == "__main__":
    sys.exit(main())
