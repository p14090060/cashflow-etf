"""0053 分割停牌：trading_halt 標記（price_unit.halt_on／json_safe）與前端 rankVolState 不因停牌整榜標「暫」。"""
import copy
import json
import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import price_unit  # noqa: E402
import json_safe  # noqa: E402

HALT = {"from": "2026-12-02", "resume": "2026-12-08"}


class HaltOn(unittest.TestCase):
    def test_window(self):
        self.assertIsNone(price_unit.halt_on("0053", "2026-12-01"))     # 最後交易日
        self.assertEqual(price_unit.halt_on("0053", "2026-12-02"), HALT)
        self.assertEqual(price_unit.halt_on("0053", "2026-12-07"), HALT)
        self.assertIsNone(price_unit.halt_on("0053", "2026-12-08"))     # 復牌日起不標
        self.assertIsNone(price_unit.halt_on("0050", "2026-12-04"))     # 非事件代號
        self.assertIsNone(price_unit.halt_on("00662", "2026-12-04"))    # 事件已過


def _market():
    with open(os.path.join(ROOT, "data", "market.json"), encoding="utf-8") as f:
        return json.load(f)


def _market_1204():
    """前端測試固定用 2026-12-04 15:19 正式 market.json 的快照（只留 rankVolState 用到的欄位）。
    原本讀當下的 data/market.json，盤中每 10 分鐘就換一版 → 12-08 起 0053 不再是 12-02 報價，測試必紅。"""
    with open(os.path.join(ROOT, "tests", "fixtures", "market_20261204_1519_rankvol.json"), encoding="utf-8") as f:
        return json.load(f)


class JsonSafe(unittest.TestCase):
    def _row(self, m, code):
        return next(e for e in m["etfs"] if e["code"] == code)

    def test_valid_halt_accepted(self):
        m = _market()
        self._row(m, "0053")["trading_halt"] = dict(HALT)
        json_safe.validate_market(m)

    def test_bad_halt_rejected(self):
        for code, th in (("0053", {"from": "2026-12-02", "resume": "2026-12-09"}),   # 與已核事件不符
                         ("0053", {"from": "2026-12-02"}),                           # 缺欄
                         ("0053", True),
                         ("0050", dict(HALT))):                                       # 非事件代號
            m = _market()
            self._row(m, code)["trading_halt"] = th
            with self.assertRaises(json_safe.DataInvalid, msg=(code, th)):
                json_safe.validate_market(m)


NODE_JS = r"""
const fs = require('fs'), vm = require('vm');
// rank.js 載入時會掛 DOM 事件；這裡只測純函式，DOM 一律給可呼叫的空殼
const stub = new Proxy(function () {}, {get: (t, k) => k === Symbol.toPrimitive ? () => '' : stub, apply: () => stub});
const ctx = {console, document: stub, window: stub, localStorage: stub}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8') + '\n;this.rankVolState=rankVolState;', ctx);
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = cases.map(c => { const s = ctx.rankVolState(c.etfs, c.args); return {pending: s.pending, halted: s.halted, ready: s.ready.size, has0053: s.ready.has('0053')}; });
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "需要 node")
class FrontRankVolState(unittest.TestCase):
    def _run(self, cases):
        p = subprocess.run(["node", "-e", NODE_JS, os.path.join(ROOT, "js", "rank.js")],
                           input=json.dumps(cases), capture_output=True, text=True, check=True)
        return json.loads(p.stdout)

    def test_halt_not_pending(self):
        # 2026-12-04 15:19 的正式 market.json：205 檔官方收盤、0053 停牌（yfinance 12-02、0 量）
        m = _market_1204()
        args = {"updatedAt": "2026-12-04 15:19", "isHoliday": False}
        assert self._row0053(m).get("quote_date") == "2026-12-02"
        no_flag = copy.deepcopy(m["etfs"])
        for e in no_flag:
            e.pop("trading_halt", None)
        flagged = copy.deepcopy(no_flag)
        next(e for e in flagged if e["code"] == "0053")["trading_halt"] = dict(HALT)
        # 反向：停牌期間已過（復牌後）仍帶舊標記 → 照樣算未確認
        stale = copy.deepcopy(flagged)
        a2 = {"updatedAt": "2026-12-08 15:19", "isHoliday": False}
        for e in stale:
            if e.get("quote_date") == "2026-12-04":
                e["quote_date"] = "2026-12-08"
        r = self._run([{"etfs": no_flag, "args": args}, {"etfs": flagged, "args": args}, {"etfs": stale, "args": a2}])
        self.assertEqual(r[0]["pending"], 1)                      # 修前：一檔停牌 → 整榜「暫」
        self.assertEqual((r[1]["pending"], r[1]["halted"]), (0, 1))
        self.assertFalse(r[1]["has0053"])                         # 停牌檔仍不給名次
        self.assertEqual(r[1]["ready"], r[0]["ready"])
        self.assertEqual((r[2]["pending"], r[2]["halted"]), (1, 0))

    def test_other_pending_still_counts(self):
        m = _market_1204()
        args = {"updatedAt": "2026-12-04 15:19", "isHoliday": False}
        etfs = copy.deepcopy(m["etfs"])
        next(e for e in etfs if e["code"] == "0053")["trading_halt"] = dict(HALT)
        other = next(e for e in etfs if e["code"] == "0050")
        other["quote_date"] = "2026-12-03"                         # 另一檔資料真的還沒到
        r = self._run([{"etfs": etfs, "args": args}])
        self.assertEqual((r[0]["pending"], r[0]["halted"]), (1, 1))

    @staticmethod
    def _row0053(m):
        return next(e for e in m["etfs"] if e["code"] == "0053")


if __name__ == "__main__":
    unittest.main()
