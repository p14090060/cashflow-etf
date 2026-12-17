"""00996A mega_publish 日期判斷：跨午夜、舊檔、無檔與驗證邊界（全離線）。

執行：python -m pytest tests/test_mega_publish.py -q -p no:cacheprovider
"""
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import mega_feed as M       # noqa: E402
import mega_publish as P    # noqa: E402

CODE = "00996A"
URL = "https://www.megafunds.com.tw/"


def holdings(n=52):
    return {str(1101 + i): {"name": f"股{i}", "shares": 1000 + i} for i in range(n)}


def rec(date, n=52):
    return M.build_record(CODE, "主動兆豐台灣豐收", "兆豐", date, holdings(n),
                          "mega_trade_pcf", URL,
                          fetched_at=f"{date}T20:00:00+08:00")


def put(path, r):
    M.write_atomic(os.fspath(path), r)


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失敗：{(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def rev_count(repo):
    return int(git(repo, "rev-list", "--count", "HEAD"))


def run_main(src, feed, today, dry_run=False):
    args = ["--src-dir", str(src), "--feed-dir", str(feed), "--assume-today", today]
    if dry_run:
        args.append("--dry-run")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = P.main(args)
    return rc, buf.getvalue()


class PublishDateLogic(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.src = self.root / "src"
        self.src.mkdir()

    def tearDown(self):
        self._td.cleanup()

    def put_src(self, date, n=52):
        path = self.src / f"mega_{CODE}_{date}.json"
        put(path, rec(date, n=n))
        return path

    def make_feed(self, existing=()):
        """建立本機 feed checkout + bare origin（branch feed/mega）。"""
        feed = self.root / "feed"
        remote = self.root / "feed-remote.git"
        subprocess.run(["git", "init", str(feed)], check=True,
                       capture_output=True, text=True)
        git(feed, "symbolic-ref", "HEAD", "refs/heads/feed/mega")
        git(feed, "config", "user.name", "test")
        git(feed, "config", "user.email", "test@example.com")
        git(feed, "config", "commit.gpgsign", "false")
        (feed / "README.md").write_text("feed/mega test repo\n", encoding="utf-8")
        for d in existing:
            put(feed / f"mega_{CODE}_{d}.json", rec(d))
        git(feed, "add", "-A")
        git(feed, "commit", "-m", "init feed/mega")
        subprocess.run(["git", "init", "--bare", str(remote)], check=True,
                       capture_output=True, text=True)
        git(feed, "remote", "add", "origin", str(remote))
        git(feed, "push", "-u", "origin", "HEAD:feed/mega")
        return feed, remote

    # ── 任務要求的三個核心案例 ─────────────────────────────────────────
    def test_cross_midnight_previous_day_file_publishes(self):
        """今天 12-18、只有 12-17 檔 → 仍發布（排程延遲跨午夜）。"""
        self.put_src("2026-12-17")
        feed, remote = self.make_feed(["2026-10-14"])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        dest = feed / f"mega_{CODE}_2026-12-17.json"
        self.assertTrue(dest.is_file(), out)
        self.assertEqual(dest.read_bytes(),
                         (self.src / dest.name).read_bytes())
        self.assertEqual(rev_count(feed), before + 1, out)
        # commit 訊息要用資料日 12-17，不是執行日 12-18
        self.assertIn("for 2026-12-17", git(feed, "log", "-1", "--pretty=%s"))
        # 也真的 push 到 remote 的 feed/mega
        self.assertEqual(git(remote, "rev-parse", "feed/mega"),
                         git(feed, "rev-parse", "HEAD"))
        self.assertIn(dest.name,
                      git(remote, "ls-tree", "--name-only", "feed/mega").splitlines())

    def test_older_than_existing_feed_not_published(self):
        """只有比 feed/mega 現有最新還舊的檔 → 不發布。"""
        self.put_src("2026-12-16")
        feed, _ = self.make_feed(["2026-12-17"])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("不發布", out)
        self.assertIn("2026-12-17", out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-16.json").exists())
        self.assertEqual(rev_count(feed), before)

    def test_no_files_not_published(self):
        """完全沒檔 → 不發布並寫明原因。"""
        feed, _ = self.make_feed([])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("沒有合格的交接檔", out)
        self.assertIn("本輪不發布", out)
        self.assertEqual(rev_count(feed), before)
        self.assertEqual([p.name for p in feed.glob(f"mega_{CODE}_*.json")], [])

    # ── 其他邊界 ──────────────────────────────────────────────────────
    def test_today_file_still_publishes(self):
        self.put_src("2026-12-18")
        feed, _ = self.make_feed(["2026-12-17"])
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertTrue((feed / f"mega_{CODE}_2026-12-18.json").is_file(), out)

    def test_picks_newest_available_candidate(self):
        self.put_src("2026-12-16")
        self.put_src("2026-12-17")
        feed, _ = self.make_feed(["2026-10-14"])
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertTrue((feed / f"mega_{CODE}_2026-12-17.json").is_file(), out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-16.json").exists())

    def test_future_dated_file_skipped(self):
        self.put_src("2026-12-19")
        feed, _ = self.make_feed([])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("晚於台北今天", out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-19.json").exists())
        self.assertEqual(rev_count(feed), before)

    def test_too_old_file_beyond_limit_skipped(self):
        # 2026-12-11 距 12-18 已 7 天 > MAX_AGE_DAYS(5)
        self.put_src("2026-12-11")
        feed, _ = self.make_feed([])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("上限 5 天", out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-11.json").exists())
        self.assertEqual(rev_count(feed), before)

    def test_dry_run_does_not_copy_or_commit(self):
        self.put_src("2026-12-17")
        feed, _ = self.make_feed(["2026-10-14"])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18", dry_run=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("dry-run", out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-17.json").exists())
        self.assertEqual(rev_count(feed), before)

    def test_same_date_same_content_idempotent(self):
        self.put_src("2026-12-17")
        feed, _ = self.make_feed(["2026-12-17"])
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 0, out)
        self.assertIn("冪等", out)
        self.assertEqual(rev_count(feed), before)

    def test_same_date_different_content_refused(self):
        self.put_src("2026-12-17", n=52)
        feed, _ = self.make_feed(["2026-12-17"])
        # 把 feed 內同日檔換成不同內容（53 檔），再驗證拒絕改寫
        put(feed / f"mega_{CODE}_2026-12-17.json", rec("2026-12-17", n=53))
        git(feed, "add", "-A")
        git(feed, "commit", "-m", "different content")
        before = rev_count(feed)
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 2, out)
        self.assertIn("內容不同", out)
        self.assertEqual(rev_count(feed), before)

    def test_invalid_record_returns_2(self):
        r = rec("2026-12-17")
        r["holdings"][0]["shares"] += 1          # 破壞 sha256
        put(self.src / f"mega_{CODE}_2026-12-17.json", r)
        feed, _ = self.make_feed([])
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 2, out)
        self.assertIn("驗證失敗", out)
        self.assertFalse((feed / f"mega_{CODE}_2026-12-17.json").exists())

    def test_feed_dir_not_git_checkout_returns_2(self):
        self.put_src("2026-12-17")
        feed = self.root / "plain"
        feed.mkdir()
        rc, out = run_main(self.src, feed, "2026-12-18")
        self.assertEqual(rc, 2, out)
        self.assertIn("不是 git checkout", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
