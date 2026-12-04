"""首頁「主動 ETF 資金流向」卡：homeFlowCount 只計最新一份 PCF 真的有異動的檔數，沿用舊紀錄／未抓到／債券型不算。"""
import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
NODE_JS = r"""
const fs = require('fs'), vm = require('vm');
const stub = new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive ? () => '' : stub, apply: () => stub});
const ctx = {console, document: stub, window: stub, localStorage: stub}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8') + '\n;this.homeFlowCount=homeFlowCount;', ctx);
process.stdout.write(JSON.stringify(ctx.homeFlowCount(JSON.parse(fs.readFileSync(0, 'utf8')))));
"""


def row(**kw):
    base = {"fetched": True, "advanced": True, "reason": "ok", "data_date": "2026-12-03",
            "flow_to": "2026-12-03", "flow": [{"code": "2330"}], "no_price": []}
    base.update(kw)
    return base


@unittest.skipUnless(shutil.which("node"), "需要 node")
class HomeFlowCount(unittest.TestCase):
    def run_js(self, d):
        p = subprocess.run(["node", "-e", NODE_JS, os.path.join(ROOT, "js", "flow.js")],
                           input=json.dumps(d), capture_output=True, text=True, check=True)
        return json.loads(p.stdout)

    def test_rules(self):
        d = {"etfs": {
            "00001A": row(),                                                   # 算
            "00002A": row(data_date="2026-12-04", flow_to="2026-12-04", flow=[], no_price=[{"code": "NVDA US"}]),  # 全海外異動：算
            "00003A": row(flow_to="2026-12-02"),                               # PCF 前進但持股沒動，沿用舊異動：不算
            "00004A": row(advanced=False, reason="not_updated"),               # PCF 未更新：不算
            "00005A": row(fetched=False),                                      # 本次未抓到：不算
            "00006A": row(flow=[], no_price=[]),                               # 無異動：不算
            "00986D": row(),                                                   # 債券型不在範圍：不計入分母
            "00007A": row(reason="not_applicable"),                            # 非股票：不計入分母
        }}
        self.assertEqual(self.run_js(d), {"total": 6, "changed": 2, "from": "2026-12-03", "to": "2026-12-04"})

    def test_real_file(self):
        with open(os.path.join(ROOT, "data", "active_flow.json"), encoding="utf-8") as f:
            r = self.run_js(json.load(f))
        self.assertGreater(r["total"], 0)
        self.assertLessEqual(r["changed"], r["total"])


if __name__ == "__main__":
    unittest.main()
