"""market.json updated 必須是寫檔當下的時間，不能是 main() 開頭的時間。

2026-12-18 09:20 版：main() 開頭 now=09:20，MIS 抓完時逐檔 mis_time 已到 09:21～09:22，
前端 rankVolState 要求 mis_time ≤ updated，00406A／0050 等 33 檔被當成未確認、從排行消失。
"""
import ast
from pathlib import Path
import unittest

SRC = (Path(__file__).resolve().parents[1] / "scripts" / "mis_fetcher.py").read_text(encoding="utf-8")


def _main_fn():
    for node in ast.parse(SRC).body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            return node
    raise AssertionError("找不到 main()")


class UpdatedTimeTest(unittest.TestCase):
    def test_updated_uses_fresh_clock_after_mis_fetch(self):
        main = _main_fn()
        fetch_lines = [n.lineno for n in ast.walk(main)
                       if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                       and n.func.id in ("fetch_mis_etfs", "fetch_mis_market")]
        self.assertTrue(fetch_lines, "main() 應呼叫 MIS 抓取")
        upd = None
        for n in ast.walk(main):
            if isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if isinstance(k, ast.Constant) and k.value == "updated":
                        upd = v
        self.assertIsNotNone(upd, "output 應有 updated")
        # updated = <name>.strftime(...)，<name> 必須是 MIS 抓取之後才由 tw_now() 取得
        self.assertIsInstance(upd, ast.Call)
        var = upd.func.value.id
        self.assertNotEqual(var, "now", "updated 不可用 main() 開頭的 now")
        assigns = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == var for t in n.targets)]
        self.assertEqual(len(assigns), 1)
        a = assigns[0]
        self.assertIsInstance(a.value, ast.Call)
        self.assertEqual(a.value.func.id, "tw_now")
        self.assertGreater(a.lineno, max(fetch_lines))
        self.assertLess(a.lineno, upd.lineno)


if __name__ == "__main__":
    unittest.main()
