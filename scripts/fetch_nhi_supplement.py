# -*- coding: utf-8 -*-
"""每日更新 data/nhi_supplement.json（二代健保：最近一次實際配發的股利／利息所得占比）。

用法：
  python scripts/fetch_nhi_supplement.py                 # 正式：讀一輪（清單 2 次、詳頁 ≤4、商品頁 ≤4、櫃買類別 0 或 4 次），失敗不重試
  python scripts/fetch_nhi_supplement.py --seed <目錄>   # 離線初始化：只用目錄內已存的 MOPS／etfInfo／櫃買原件，不發任何請求

資料池＝data/_base.json 的代號與名稱；主動式持股＝data/_active_snapshot.json。
寫入用 json_safe.atomic_write_json＋validate_nhi_supplement；失敗原檔保留、exit 1。
"""
import datetime
import json
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nhi_supplement as ns            # noqa: E402
import mops_distribution as md         # noqa: E402
from json_safe import atomic_write_json, validate_nhi_supplement   # noqa: E402

ROOT = HERE.parent
OUT = ROOT / "data" / "nhi_supplement.json"
TZ = datetime.timezone(datetime.timedelta(hours=8))


def _load(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def seed_getters(d):
    """離線原件：list_<typek>_1y.html、detail_<code>_<date1>_<seq>.html、etfinfo_<code>.html、
    tpex_etfFilter_<assetType>_*.json（櫃買資產類別，每類恰一份）。缺件 → 拋錯（該檔不採用）。"""
    d = Path(d)

    def post(url, params):
        if url == md.LIST_AJAX:
            return (d / ("list_%s_1y.html" % params["TYPEK"])).read_bytes()
        hits = [f for f in d.glob("detail_*_%s_%s.html" % (params["DATE1"], params["SEQ_NO"]))
                if params["COMP"].encode() in f.read_bytes()]          # 同日同序號可能是不同投信：再用公司代號核對
        if len(hits) != 1:
            raise FileNotFoundError("沒有唯一對應的已存詳頁原件")
        return hits[0].read_bytes()

    def get_page(url):
        return (d / ("etfinfo_%s.html" % url.rsplit("/", 1)[-1])).read_bytes()

    def post_tpex(url, params):
        hits = sorted(d.glob("tpex_etfFilter_%s_*.json" % params["assetType"]))
        if len(hits) != 1:
            raise FileNotFoundError("沒有唯一對應的已存櫃買原件")
        return hits[0].read_bytes()
    return post, get_page, post_tpex


def main(argv):
    base = _load(ROOT / "data" / "_base.json") or {}
    pool = {e["code"]: e.get("name", "") for e in base.get("etfs", []) if isinstance(e, dict) and e.get("code")}
    snap = (_load(ROOT / "data" / "_active_snapshot.json") or {}).get("etfs") or {}
    holdings = {c: list((v or {}).get("holdings") or {}) for c, v in snap.items() if isinstance(v, dict)}
    prev = _load(OUT)
    now = datetime.datetime.now(TZ)
    kw = {}
    if len(argv) >= 2 and argv[0] == "--seed":
        post, get_page, post_tpex = seed_getters(argv[1])
        kw = {"post": post, "get_page": get_page, "post_tpex": post_tpex, "detail_limit": 10 ** 6, "info_limit": 10 ** 6}
    doc, log = ns.run_round(prev, pool, holdings, now.date(), now=now, **kw)
    for k, v in log.items():
        bad = [x for x in v if "error" in x]
        print("[NHI] %s：%d 筆，失敗 %d%s" % (k, len(v), len(bad), ("（%s）" % bad[:5]) if bad else ""))
    try:
        atomic_write_json(OUT, doc, validate=validate_nhi_supplement)
    except Exception as ex:
        print("::error::[NHI] data/nhi_supplement.json 未更新（原檔保留）：%s：%s" % (type(ex).__name__, str(ex)[:200]))
        return 1
    from collections import Counter
    print("[NHI] 寫出 %d 檔：%s" % (len(doc["etfs"]), dict(Counter(e["class"] for e in doc["etfs"].values()))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
