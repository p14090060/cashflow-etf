"""把 collector 產出的「當日」00996A 交接檔發布到 feed/mega（只寫交接分支）。

背景：兆豐 PCF 的資料日是「當天收盤」的那一份（下一交易日申購買回清單），
台北 20:00 才拿得到；14:30 只會拿到前一交易日、看起來成功但資料不會前進。
這支只負責把 20:00 收集到的當日檔推上 feed/mega，不寫 main、不寫 data/。

規則（全部 fail closed）：
  1. 只接受檔名＝台北「今天」的交接檔；跨日延遲的 run 不發布（避免把舊資料當今天）。
  2. 發布前用 mega_feed.validate_record 再驗一次（schema／來源／股數／sha256／資料日）。
  3. feed/mega 已有同日同內容 → 視為已發布（冪等，不重複 commit）。
     同日不同內容 → 拒絕改寫已發布的交接檔（人工確認後再處理）。
  4. 沒有任何可用檔案 → exit 0（這是預期狀況，不讓 20:00 主流程被拖累）。

用法：
  CI   python scripts/mega_publish.py --src-dir "$RUNNER_TEMP/mega" --feed-dir _mega_feed
  本機 python scripts/mega_publish.py --src-dir <dir> --feed-dir <dir> --dry-run
       （本機測試可加 --assume-today YYYY-MM-DD 模擬執行日）
"""
import argparse
import datetime
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mega_feed  # noqa: E402

CODE = "00996A"
BRANCH = "feed/mega"
TPE = datetime.timezone(datetime.timedelta(hours=8))


def taipei_today():
    return datetime.datetime.now(TPE).date().isoformat()


def _load_validated(path, expected_date):
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:                       # 壞檔不發布，只回報型別
        raise ValueError(f"讀取失敗：{type(e).__name__}")
    ok, why = mega_feed.validate_record(rec, CODE)
    if not ok:
        raise ValueError(f"驗證失敗：{why}")
    if rec["official_data_date"] != expected_date:
        raise ValueError(f"資料日 {rec['official_data_date']} ≠ 台北今天 {expected_date}")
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
    src = Path(a.src_dir) / f"mega_{CODE}_{today}.json"
    if not src.is_file():
        print(f"[publish] 沒有 {src.name}（兆豐尚未發布／未通過 PCF×商品頁交叉驗證），本輪不發布")
        return 0
    try:
        rec = _load_validated(src, today)
    except ValueError as e:
        print(f"[publish] {src.name} 不發布：{e}")
        return 2
    print(f"[publish] {src.name} 驗證通過：{rec['row_count']} 檔、sha256 {rec['sha256'][:12]}…")

    feed = Path(a.feed_dir)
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
             f"feed(mega): verified official {CODE} holdings for {today} (20:00 Actions)")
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
