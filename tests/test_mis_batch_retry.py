"""MIS 失敗批次重試一次（2026-12-08：第一批連續 Connection reset，00406A／0050 整早不在排行）。"""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mis_retry_mod", ROOT / "scripts/mis_fetcher.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)


def item(code):
    return {"c": code, "z": "10.5", "y": "10", "v": "123", "t": "09:30:00", "d": "20261208"}


def run(codes, fail_plan):
    """fail_plan: {batch_idx: 連續失敗次數}。回傳 (results, 請求批次序, sleeps)。"""
    seen, sleeps, left = [], [], dict(fail_plan)

    def fetch(url):
        ex = url.split("ex_ch=")[1].split("|")
        idx = codes.index(ex[0][4:-3]) // 20
        seen.append(idx)
        if left.get(idx, 0) > 0:
            left[idx] -= 1
            raise OSError("[Errno 104] Connection reset by peer")
        return {"msgArray": [item(e[4:-3]) for e in ex]}

    with patch.object(M, "_fetch_url", fetch), patch.object(M.time, "sleep", sleeps.append):
        res = M.fetch_mis_etfs(codes, today="20261208")
    return res, seen, sleeps


CODES = [str(10000 + i) for i in range(45)]   # 3 批：20／20／5


class T(unittest.TestCase):
    def test_no_failure_same_requests_as_before(self):
        res, seen, sleeps = run(CODES, {})
        self.assertEqual(seen, [0, 1, 2])
        self.assertEqual(sleeps, [3, 3])
        self.assertEqual(len(res), 45)

    def test_first_batch_transient_failure_recovered(self):
        res, seen, sleeps = run(CODES, {0: 1})
        self.assertEqual(seen, [0, 1, 2, 0])
        self.assertEqual(sleeps, [3, 3, 3])
        self.assertEqual(len(res), 45)
        self.assertEqual(res["10000"]["vol"], 123.0)

    def test_retry_only_once_then_gives_up(self):
        res, seen, _ = run(CODES, {0: 5, 2: 1})
        self.assertEqual(seen, [0, 1, 2, 0, 2])      # 每個失敗批次只多一次
        self.assertEqual(len(res), 25)               # 第 0 批仍缺，其餘齊
        self.assertNotIn("10000", res)


if __name__ == "__main__":
    unittest.main(verbosity=2)
