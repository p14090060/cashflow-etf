"""成交量排行「有量卻被藏起來」偵測。

fixture：2026-12-18 09:20 正式發布的 market.json（updated 早於逐檔 mis_time，
前端把 00406A 等 33 檔排出排行，PO 人工發現）。
"""
import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rank_visibility as rv  # noqa: E402

FIX = json.loads((ROOT / "tests" / "fixtures" / "market_rank_hidden_20261218T0920.json").read_text(encoding="utf-8"))


class HiddenWithVolume(unittest.TestCase):
    def test_incident_detected(self):
        h = rv.hidden_with_volume(FIX)
        self.assertEqual(len(h), 33)
        self.assertIn("00406A", [x["code"] for x in h])
        self.assertEqual(h[0]["code"], "00406A")           # 依成交量排序，最嚴重的在前

    def test_correct_updated_is_clean(self):
        m = copy.deepcopy(FIX)
        m["updated"] = "2026-12-18 09:22"
        self.assertEqual(rv.hidden_with_volume(m), [])

    def test_zero_volume_and_previous_day_not_flagged(self):
        m = copy.deepcopy(FIX)
        for e in m["etfs"]:
            if e["code"] == "00406A":
                e["cur_vol"] = 0
            if e["code"] == "0050":
                e["quote_date"] = "2026-12-17"
        codes = [x["code"] for x in rv.hidden_with_volume(m)]
        self.assertNotIn("00406A", codes)
        self.assertNotIn("0050", codes)

    def test_official_close_not_flagged(self):
        m = copy.deepcopy(FIX)
        for e in m["etfs"]:
            e["quote_src"] = "TWSE_MI_INDEX"
        self.assertEqual(rv.hidden_with_volume(m), [])

    def test_bad_updated_returns_empty(self):
        self.assertEqual(rv.hidden_with_volume({"updated": "x", "etfs": FIX["etfs"]}), [])


@unittest.skipUnless(shutil.which("node"), "node 不在，略過前後端規則一致性比對")
class FrontendParity(unittest.TestCase):
    """Python 版必須與 js/rank.js rankVolState 判定一致（改前端規則時這裡會紅）。"""

    def _js_not_ready(self, market):
        src = (ROOT / "js" / "rank.js").read_text(encoding="utf-8")
        ds = src.index("function _dsIso")
        ds_end = src.index("\n}\n", ds) + 3
        start = src.index("const _RK_HM")
        end = src.index("function _rankStateLine")
        script = (
            "const fs=require('fs');\n"
            + src[ds:ds_end] + "\n"
            + src[start:end]
            + "\nconst m=JSON.parse(fs.readFileSync(0,'utf8'));"
            + "const st=rankVolState(m.etfs,{updatedAt:m.updated,isHoliday:m.is_holiday===true});"
            + "process.stdout.write(JSON.stringify(m.etfs.filter(e=>e.price>0&&e.cur_vol>0&&!st.ready.has(e.code)).map(e=>e.code)));"
        )
        out = subprocess.run(["node", "-e", script], input=json.dumps(market), capture_output=True, text=True, check=True)
        return set(json.loads(out.stdout))

    def test_same_hidden_set_as_frontend(self):
        for upd in ("2026-12-18 09:20", "2026-12-18 09:22", "2026-12-18 09:14"):
            m = copy.deepcopy(FIX)
            m["updated"] = upd
            day = m["updated"][:10]
            js = {c for c in self._js_not_ready(m)
                  if next(e for e in m["etfs"] if e["code"] == c).get("quote_date") == day}
            py = {x["code"] for x in rv.hidden_with_volume(m)}
            self.assertEqual(py, js, upd)


if __name__ == "__main__":
    unittest.main()
