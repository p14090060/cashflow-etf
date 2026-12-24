"""js/risk.js：含息報酬與「跌幅較大」（PO 2026-12-23）。以 node 直接跑正式檔案。"""
import json, shutil, subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = """
const fs=require('fs');
global.yieldView=e=>e.yv?{basis:{events:e.yv}}:null;
const f=new Function(fs.readFileSync(process.argv[1],'utf8')+';return e=>({t:totalReturnView(e),d:deepDrop(e),s:sigView(e)})')();
console.log(JSON.stringify(JSON.parse(process.argv[2]).map(f)));
"""


def run(*etfs):
    r = subprocess.run(["node", "-e", JS, str(ROOT / "js/risk.js"), json.dumps(etfs)],
                       capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which("node"), "需要 node")
class RiskView(unittest.TestCase):
    def test_new_listing_adds_paid_cash_only(self):
        ev = [{"amount": "0.4", "future": False}, {"amount": "0.28", "future": False}, {"amount": "9", "future": True}]
        r, = run({"signal": "cheap", "new_listing": True, "ret1y": -41.4, "yv": ev})
        self.assertEqual(r["t"], {"v": -34.6, "span": "上市以來", "incl": True})
        self.assertEqual(r["s"]["label"], "跌幅較大")

    def test_dividends_can_lift_above_threshold(self):
        r, = run({"signal": "cheap", "new_listing": True, "ret1y": -31, "yv": [{"amount": "0.2", "future": False}]})
        self.assertFalse(r["d"])
        self.assertEqual(r["s"]["label"], "便宜")

    def test_full_year_not_double_counted(self):
        r, = run({"signal": "fair", "new_listing": False, "ret1y": 10.0, "yv": [{"amount": "5", "future": False}]})
        self.assertEqual(r["t"]["v"], 10.0)

    def test_unknown_dividends_labelled(self):
        a, b = run({"signal": "hot", "new_listing": True, "ret1y": -7.4, "yld": 4.0},
                   {"signal": "cheap", "new_listing": True, "ret1y": -5, "yld": 0})
        self.assertFalse(a["t"]["incl"])
        self.assertTrue(b["t"]["incl"])

    def test_boundary_and_other_signals(self):
        eq, over, hot, bond, none, bad = run(
            {"signal": "cheap", "ret1y": -30}, {"signal": "fair", "ret1y": -30.1}, {"signal": "hot", "ret1y": -50},
            {"signal": "bond", "ret1y": -50}, {"signal": "cheap", "ret1y": None}, {"signal": None, "ret1y": -50})
        self.assertEqual([x["d"] for x in (eq, over, hot, bond, none, bad)], [False, True, False, False, False, False])
        self.assertIsNone(none["t"])
        self.assertIsNone(bad["s"])

    def test_rank_cell_shows_not_included_visibly(self):
        src = (ROOT / "js/rank.js").read_text(encoding="utf-8")
        self.assertRegex(src, r"!tr\.incl \? '<div class=\"rank-noinc\">未含息</div>'")

    def test_render_survives_missing_risk_js(self):
        src = (ROOT / "js/render.js").read_text(encoding="utf-8")
        i = src.index("if (typeof sigView !== 'function')")
        block = src[i:src.index("\n}\n", i) + 3]
        js = "global.window=global;const HOME_SIG_LABEL={cheap:'便宜'};" + block + \
             "console.log(JSON.stringify([totalReturnView({}),deepDrop({}),sigView({signal:'cheap'}),sigView({signal:null})]))"
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8", check=True)
        self.assertEqual(json.loads(r.stdout), [None, False, {"label": "便宜", "cls": "sig-cheap"}, None])


if __name__ == "__main__":
    unittest.main()
