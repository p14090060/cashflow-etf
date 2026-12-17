"""把 collector 產出的「最新可得」00996A 交接檔發布到 feed/mega（只寫交接分支）。

背景：兆豐 PCF 的資料日是「當天收盤」的那一份（下一交易日申購買回清單），
台北 20:00 才拿得到；14:30 只會拿到前一交易日、看起來成功但資料不會前進。
GitHub Actions 排程可能延遲跨午夜（例如 20:00 的槽位到隔天 01:41 才跑），
所以不能只認「台北今天」的檔名，要接受 src 目錄內最新可得、且仍在合理期間內的資料日。
這支只負責把 20:00 收集到的交接檔推上 feed/mega，不寫 main、不寫 data/。

規則（全部 fail closed）：
  1. 只接受 src 目錄內「最新可得」的交接檔：檔名日期需 ≤ 台北今天，且距今天
     不超過 MAX_AGE_DAYS 個曆日（涵蓋跨午夜與連假；超過視為過期殘留）。
     未來日期與超過上限的檔案一律不採用。
  2. 候選檔的資料日必須比 feed/mega 上現有最新交接檔新；比現有舊 → 不發布。
     與現有同日：內容相同 → 視為已發布（冪等，不重複 commit）；
     同日不同內容 → 拒絕改寫已發布的交接檔（人工確認後再處理）。
  3. 發布前用 mega_feed.validate_record 再驗一次（schema／來源／股數／sha256／資料日），
     並確認檔名日期＝內容日期。
  4. 找不到任何合格檔案 → exit 0（這是預期狀況，不讓 20:00 主流程被拖累），
     並在 log 寫明找不到的原因。

用法：
  CI   python scripts/mega_publish.py --src-dir "$RUNNER_TEMP/mega" --feed-dir _mega_feed
  本機 python scripts/mega_publish.py --src-dir <dir> --feed-dir <dir> --dry-run
       （本機測試可加 --assume-today YYYY-MM-DD 模擬執行日）
"""
import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mega_feed  # noqa: E402

CODE = "00996A"
BRANCH = "feed/mega"
TPE = datetime.timezone(datetime.timedelta(hours=8))
# 容許的檔名日期落後天數：跨午夜延遲通常 1 天；週一 20:00 抓上週五（連假可能到上週四）
# 再跨午夜最多約 5 天。超過這個上限視為過期殘留，不發布。
MAX_AGE_DAYS = 5
FILE_RE = re.compile(rf"mega_{re.escape(CODE)}_(\d{{4}}-\d{{2}}-\d{{2}})\.json")


def taipei_today():
    return datetime.datetime.now(TPE).date().isoformat()


def _dated_files(directory):
    """列出目錄內標準交接檔，回傳 [(date_str, path)]，依日期新到舊。"""
    d = Path(directory)
    if not d.is_dir():
        return []
    out = []
    for p in d.iterdir():
        m = FILE_RE.fullmatch(p.name)
        if not m:
            continue
        try:
            datetime.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        out.append((m.group(1), p))
    return sorted(out, key=lambda x: x[0], reverse=True)


def _latest_feed_date(feed):
    dates = [d for d, _ in _dated_files(feed)]
    return dates[0] if dates else None


def _eligible_candidates(src_dir, today):
    """回傳 (eligible, rejected)。eligible：今天或 MAX_AGE_DAYS 天內（不含未來）。"""
    today_d = datetime.date.fromisoformat(today)
    eligible, rejected = [], []
    for date_s, path in _dated_files(src_dir):
        age = (today_d - datetime.date.fromisoformat(date_s)).days
        if age < 0:
            rejected.append((path.name, f"檔名日期 {date_s} 晚於台北今天 {today}"))
        elif age > MAX_AGE_DAYS:
            rejected.append((path.name,
                             f"檔名日期 {date_s} 距台北今天 {today} 已 {age} 天（上限 {MAX_AGE_DAYS} 天）"))
        else:
            eligible.append((date_s, path))
    return eligible, rejected


def _window_text(today):
    t = datetime.date.fromisoformat(today)
    lo = (t - datetime.timedelta(days=MAX_AGE_DAYS)).isoformat()
    return f"{lo}～{today}（今天往前 {MAX_AGE_DAYS} 天內）"


def _load_validated(path, expected_date):
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:                       # 壞檔不發布，只回報型別
        raise ValueError(f"讀取失敗：{type(e).__name__}")
    ok, why = mega_feed.validate_record(rec, CODE)
    if not ok:
        raise ValueError(f"驗證失敗：{why}")
    if rec["official_data_date"] != expected_date:
        raise ValueError(f"資料日 {rec['official_data_date']} ≠ 檔名日期 {expected_date}")
    if path.name != f"mega_{CODE}_{rec['official_data_date']}.json":
        raise ValueError("檔名與資料日不一致")
    return rec


def _git(feed_dir, *args):
    r = subprocess.run(["git", "-C", str(feed_dir), *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失敗：{(r.stderr or r.stdout).strip()[:500]}")
    return r.stdout


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-dir", required=True)
    ap.add_argument("--feed-dir", required=True)
    ap.add_argument("--assume-today", default=None, help="僅本機測試：模擬台北今天")
    ap.add_argument("--dry-run", action="store_true", help="只檢查，不複製／commit／push")
    a = ap.parse_args(argv)

    today = a.assume_today or taipei_today()
    src_dir, feed = Path(a.src_dir), Path(a.feed_dir)

    eligible, rejected = _eligible_candidates(src_dir, today)
    for name, why in rejected:
        print(f"[publish] 略過 {name}：{why}")
    if not eligible:
        print(f"[publish] 沒有合格的交接檔：{src_dir} 內找不到檔名日期介於 "
              f"{_window_text(today)} 的 mega_{CODE}_YYYY-MM-DD.json"
              f"（兆豐尚未發布／未通過 PCF×商品頁交叉驗證），本輪不發布")
        return 0

    date_s, src = eligible[0]
    try:
        rec = _load_validated(src, date_s)
    except ValueError as e:
        print(f"[publish] {src.name} 不發布：{e}")
        return 2
    print(f"[publish] {src.name} 驗證通過：{rec['row_count']} 檔、sha256 {rec['sha256'][:12]}…")

    feed_latest = _latest_feed_date(feed)
    if feed_latest is not None and date_s < feed_latest:
        print(f"[publish] {src.name}（資料日 {date_s}）不比 {BRANCH} 現有最新 {feed_latest} 新，本輪不發布")
        return 0

    if not (feed / ".git").exists():
        print(f"[publish] {feed} 不是 git checkout，無法發布")
        return 2
    dest = feed / src.name
    if dest.exists():
        if dest.read_bytes() == src.read_bytes():
            print(f"[publish] {BRANCH} 已有一樣的 {src.name}，略過（冪等）")
            return 0
        print(f"[publish] {BRANCH} 已有 {src.name} 但內容不同；不改寫已發布交接檔")
        return 2
    if a.dry_run:
        print(f"[publish] dry-run：會複製到 {dest} 並 commit／push（未執行）")
        return 0

    shutil.copyfile(src, dest)
    try:
        _git(feed, "config", "user.name", "github-actions[bot]")
        _git(feed, "config", "user.email", "github-actions[bot]@users.noreply.github.com")
        _git(feed, "add", src.name)
        _git(feed, "commit", "-m",
             f"feed(mega): verified official {CODE} holdings for {date_s} (20:00 Actions)")
        _git(feed, "push", "origin", f"HEAD:{BRANCH}")
    except RuntimeError as e:
        try:
            dest.unlink()
        except OSError:
            pass
        print(f"[publish] 發布失敗：{e}")
        return 1
    print(f"[publish] 已 push {BRANCH}：{src.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
