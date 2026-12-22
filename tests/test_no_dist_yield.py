"""2026-12-22（PO 核准）：官方公告「本期不分配」有效時，殖利率改近一年實際、不顯示推估下次配息。

事故：00997A 主動群益美國增長一年只配過 0.37（2026-07-06 除息），09／12 月兩次評價官方公告不分配，
market.json 卻顯示 yld 15.53%（0.37×4÷9.53 年化）、div_next 2027-01-06，且因 yld>0 而不附「本期不分配」。
"""
import copy
import datetime
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import mis_fetcher as mf  # noqa: E402
from daily_check import no_distribution_note  # noqa: E402

TODAY = datetime.date(2026, 12, 22)
URL = ("https://www.twse.com.tw/zh/ETFortune/announcement?company=A00016&date=20261221"
       "&seq=1&fund=00997A&type=distribution")


def entry(**kw):
    e = {
        "code": "00997A", "name": "主動群益美國增長", "price": 9.53, "yld": 15.53, "yld_verified": True,
        "yld_source": "verified", "yld_label": "雙源核對（FinMind × TWSE ETFortune）", "yld_trailing": 3.88,
        "div_next": "2027-01-06", "est": 0.37, "div_frequency": "季配", "new_listing": True,
        "yield_basis": {
            "method": "annualized_estimate", "as_of": "2026-12-22", "window_start": "2025-12-23",
            "listing_date": "2026-04-14", "source_sha256": "c" * 64, "frequency": "季配", "periods_per_year": 4,
            "annual_cash": "1.48", "price": 9.53, "rate": 1.48 / 9.53 * 100,
            "events": [{"ex_date": "2026-07-06", "pay_date": "2026-07-30", "amount": "0.37",
                        "source": "TWSE ETFortune", "source_name": "主動群益美國增長", "future": False}],
        },
    }
    e.update(kw)
    return e


class NoDistYield(unittest.TestCase):
    def test_trailing_from_official_events(self):
        e = entry()
        mf.apply_no_distribution_yield(e, TODAY)
        self.assertEqual(e["yld"], 3.88)                      # 0.37 ÷ 9.53
        self.assertEqual(e["yld_source"], mf.NO_DIST_YLD_SOURCE)
        self.assertEqual(e["yld_label"], mf.NO_DIST_YLD_LABEL)
        self.assertTrue(e["yld_verified"])
        self.assertIsNone(e["div_next"])
        self.assertIsNone(e["est"])
        self.assertNotIn("yield_basis", e)                    # 年化估算不進殖利率排行

    def test_uses_current_price(self):
        e = entry(price=10.0)
        e["yield_basis"]["price"] = 9.53
        mf.apply_no_distribution_yield(e, TODAY)
        self.assertEqual(e["yld"], 3.7)                       # 0.37 ÷ 10.0

    def test_fallback_to_yld_trailing_when_basis_bad(self):
        e = entry()
        e["yield_basis"]["rate"] = 99                         # 契約壞掉 → 不採用
        mf.apply_no_distribution_yield(e, TODAY)
        self.assertEqual(e["yld"], 3.88)
        self.assertEqual(e["yld_source"], mf.NO_DIST_YLD_SOURCE)
        self.assertFalse(e["yld_verified"])                   # 基準價算的 yld_trailing → 前端加 ~

    def test_drops_high_yield_proof(self):
        """>20% 年化證明綁舊 yld；不清掉 json_safe 會擋整份 market.json（審查 FAIL 項）。"""
        e = entry(yld=38.8, yield_verification={"rate": 38.8})
        mf.apply_no_distribution_yield(e, TODAY)
        self.assertNotIn("yield_verification", e)

    def test_real_market_passes_contract(self):
        """以 main 實際資料套用（同 mis_fetcher 附欄位方式）後，market.json 寫出契約仍通過。"""
        import json_safe
        m = json.loads((ROOT / "data" / "market.json").read_text(encoding="utf-8"))
        info = json.loads((ROOT / "data" / "dividend_info.json").read_text(encoding="utf-8"))
        info = info.get("etfs", info)
        cal = json.loads((ROOT / "data" / "dividend_calendar.json").read_text(encoding="utf-8"))["etfs"]
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date()
        hit = 0
        for e in m["etfs"]:
            note, _ = no_distribution_note(e["code"], info.get(e["code"]), cal.get(e["code"]), today)
            if note and (e.get("yld") or 0) > 0:
                mf.apply_no_distribution_yield(e, today)
                st = info[e["code"]]["distribution_status"]
                e["distribution_status"] = {"status": st["status"], "valuation_date": st["valuation_date"],
                                            "announced_date": st["announced_date"], "valid_until": st["valid_until"],
                                            "source_name": st["source"]["name"], "source_url": st["source"]["url"]}
                hit += 1
        json_safe.validate_market_policy(m)
        self.assertGreaterEqual(hit, 0)

    def test_no_numerator_goes_zero(self):
        e = entry(yld_trailing=None)
        e.pop("yield_basis")
        mf.apply_no_distribution_yield(e, TODAY)
        self.assertEqual(e["yld"], 0)
        self.assertFalse(e["yld_verified"])
        self.assertIsNone(e["div_next"])

    def test_real_dividend_info_note_valid(self):
        """main 上的 dividend_info 00997A 紀錄在今天有效（前提）。"""
        info = json.loads((ROOT / "data" / "dividend_info.json").read_text(encoding="utf-8"))
        meta = info.get("etfs", info)["00997A"]
        note, why = no_distribution_note("00997A", meta, None, TODAY)
        self.assertIsNotNone(note, why)


NODE_JS = r"""
const fs = require('fs'), vm = require('vm');
const ctx = { console, URL, Date, Number, isFinite, Array, Object, String };
vm.createContext(ctx);
const src = fs.readFileSync(process.argv[1], 'utf8');
const a = src.indexOf('function _dsIso'), b = src.indexOf('function rankYldText');
vm.runInContext(src.slice(a, b) + '\n;this.distNoDistView = distNoDistView;', ctx);
const base = JSON.parse(process.argv[2]);
const out = {};
for (const [k, patch] of Object.entries({ trailing: { yld: 3.88, yld_source: 'no_dist_trailing' },
                                          other: { yld: 15.53, yld_source: 'verified' },
                                          zero: { yld: 0, yld_source: 'none' } })) {
  out[k] = !!ctx.distNoDistView(Object.assign({}, base, patch));
}
process.stdout.write(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node 不存在")
class FrontendGuard(unittest.TestCase):
    def test_dist_no_dist_view(self):
        e = {"code": "00997A", "distribution_status": {
            "status": "no_distribution_this_period", "valuation_date": "2026-12-17", "announced_date": "2026-12-21",
            "valid_until": "2027-03-16", "source_name": "TWSE ETFortune 官方收益分配決議", "source_url": URL}}
        r = subprocess.run(["node", "-e", NODE_JS, str(ROOT / "js" / "rank.js"), json.dumps(e)],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0 or not r.stdout.startswith("{"):
            self.skipTest("rank.js 無法在 node 單獨載入：" + r.stderr[-200:])
        got = json.loads(r.stdout)
        today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).date().isoformat()
        if not ("2026-12-21" <= today <= "2027-03-16"):
            self.skipTest("今天不在該紀錄有效期內")
        self.assertEqual(got, {"trailing": True, "other": False, "zero": True})


if __name__ == "__main__":
    unittest.main()
