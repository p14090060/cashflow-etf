"""二代健保資料（scripts/nhi_supplement.py、json_safe.validate_nhi_supplement）測試。
fixtures/nhi/ 是 2026-12-15 從公開資訊觀測站、證交所 ETFortune 實際取得的原件（未改動），封網執行。"""
import copy
import datetime
import socket
import sys
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(OSError("network blocked by test"))
import nhi_supplement as ns        # noqa: E402
import json_safe                   # noqa: E402

F = ROOT / "tests" / "fixtures" / "nhi"


def doc(name):
    return next(F.glob(name)).read_text(encoding="utf-8")


@pytest.mark.parametrize("code,amt,div,intr,ex", [
    ("0056", "1.72", "17.97", "0.00", "2026-10-22"),
    ("00919", None, "0.00", "0.00", None),
    ("00981A", "0.16", "100.00", "0.00", None),
    ("00400A", "0.06", "81.67", "0.00", None),
])
def test_parse_actual_real(code, amt, div, intr, ex):
    r = ns.parse_actual(doc("detail_%s_*.html" % code), code)
    assert r["dividend_pct"] == div and r["interest_pct"] == intr
    if amt:
        assert Decimal(r["amount"]) == Decimal(amt)
    if ex:
        assert r["ex_dividend_date"] == ex
    assert r["ex_dividend_date"] <= r["pay_date"]


def test_parse_actual_rejects_wrong_fund():
    with pytest.raises(ValueError, match="代號"):
        ns.parse_actual(doc("detail_0056_*.html"), "00878")


def test_parse_actual_rejects_amount_mismatch():
    d = doc("detail_0056_*.html").replace("1720.00000000", "1730.00000000")
    assert d != doc("detail_0056_*.html")
    with pytest.raises(ValueError, match="不符|唯一"):
        ns.parse_actual(d, "0056")


def test_parse_actual_rejects_missing_composition():
    d = doc("detail_0056_*.html").replace("股利所得占比", "股利X占比")
    with pytest.raises(ValueError, match="占比"):
        ns.parse_actual(d, "0056")


def test_parse_category_real():
    assert ns.parse_category(doc("etfinfo_0056.html"), "0056") == "台股ETF"
    assert ns.parse_category(doc("etfinfo_00972.html"), "00972") == "國外股票ETF"
    with pytest.raises(ValueError):
        ns.parse_category(doc("etfinfo_0056.html"), "0050")


def test_classify():
    assert ns.classify("0056", "元大高股息", "台股ETF", None) == "domestic"
    assert ns.classify("00735", "國泰臺韓科技", "台股ETF", None) == "unknown"          # 名稱跨境
    assert ns.classify("00972", "野村日本動能高息", "國外股票ETF", None) == "overseas"
    assert ns.classify("00882", "中信中國高股息", "國外股票ETF", None) == "unknown"      # 大陸來源視為國內
    assert ns.classify("00981A", "統一台股增長", "主動式ETF", ["2330", "2454"]) == "domestic"
    assert ns.classify("00409A", "主動復華全球50", "主動式ETF", ["2330", "NVDA US"]) == "unknown"
    assert ns.classify("00981A", "統一台股增長", "主動式ETF", ["2330", "NVDA US"]) == "unknown"
    assert ns.classify("00999A", "x", "主動式ETF", []) == "unknown"
    assert ns.classify("00928", "中信上櫃ESG 30", None, None) == "unknown"               # 上櫃類別尚未取得
    # 上櫃（櫃買 etfFilter 資產類別）
    assert ns.classify("00888", "永豐台灣ESG", "國內成分股ETF", None) == "domestic"
    assert ns.classify("00858", "永豐美國500大", "國外成分股ETF", None) == "overseas"
    assert ns.classify("00887", "永豐中國科技50大", "國外成分股ETF", None) == "unknown"  # 大陸來源視為國內
    assert ns.classify("00998A", "主動復華金融股息", "國外成分股ETF", ["JPM US", "BARC LN"]) == "overseas"
    assert ns.classify("00411A", "主動統一前沿科技", "國外成分股ETF", ["NVDA US", "2330"]) == "unknown"  # 混合持股
    assert ns.classify("00999A", "x", "國內成分股ETF", ["2330", "NVDA US"]) == "unknown"
    assert ns.classify("00985D", "主動貝萊德優投等", "債券及固定收益ETF", None) == "unknown"
    assert ns.classify("00980T", "平衡凱基美國TOP", "多資產ETF", None) == "unknown"


def _tpex(key):
    return next(F.glob("tpex_etfFilter_%s_*.json" % key)).read_bytes()


def test_parse_tpex_filter_real():
    assert ns.parse_tpex_filter(_tpex("domestic")) == {"006201", "00888", "00928"}
    fo = ns.parse_tpex_filter(_tpex("foreign"))
    assert {"00858", "00955", "009806", "00998A"} <= fo and "00888" not in fo
    assert "00985D" in ns.parse_tpex_filter(_tpex("bond"))
    # 四類互不重疊（同時在兩類的代號 run_round 會拒分類，這裡確認原件本身沒有）
    sets = [ns.parse_tpex_filter(_tpex(k)) for k in ns.TPEX_ASSET_TYPES]
    assert sum(map(len, sets)) == len(set().union(*sets))
    with pytest.raises(ValueError):
        ns.parse_tpex_filter(b'{"status":"fail","data":[]}')
    with pytest.raises(ValueError):
        ns.parse_tpex_filter(b'{"status":"success","data":[{"stockNo":"<b>"}]}')


def _otc_round(prev, post_tpex):
    """上櫃 3 檔（國內、國外、債券）＋1 檔不在任何類別；清單只回 otc。"""
    seed = sorted(F.glob("detail_*.html"))
    f = seed[0]
    _, d1, sq = f.stem.split("_")[1:]
    codes = ["00888", "00858", "00985D", "00999X"]
    rows = [{"code": c, "announced": "%s-%s-%s" % (d1[:4], d1[4:6], d1[6:]), "subject": "…實際配發金額。",
             "date1": d1, "seq_no": sq, "seq": int(sq), "action": "https://mopsov.twse.com.tw/mops/web/ajax_t108sb19",
             "comp": "A00001", "typek": "pub", "skind": "F"} for c in codes]
    orig_list, orig_actual = ns.md.parse_list, ns.parse_actual
    ns.md.parse_list = lambda doc_, stats=None: rows if "otc" in doc_ else []
    real = ns.parse_actual(f.read_text(encoding="utf-8"), f.stem.split("_")[1])
    ns.parse_actual = lambda doc_, code: dict(real)
    try:
        def post(url, params):
            return params["TYPEK"].encode() if url == ns.md.LIST_AJAX else b"x"
        return ns.run_round(prev, {c: c for c in codes}, {}, datetime.date(2026, 12, 15), post=post,
                            get_page=lambda u: (_ for _ in ()).throw(AssertionError("上櫃不應查 etfInfo")),
                            post_tpex=post_tpex, detail_limit=10)
    finally:
        ns.md.parse_list, ns.parse_actual = orig_list, orig_actual


def test_run_round_otc_category_from_tpex():
    calls = []

    def post_tpex(url, params):
        calls.append(params["assetType"])
        return _tpex(params["assetType"])
    d, log = _otc_round(None, post_tpex)
    assert calls == list(ns.TPEX_ASSET_TYPES)                                  # 每類恰一次
    e = d["etfs"]
    assert (e["00888"]["category"], e["00888"]["class"]) == ("國內成分股ETF", "domestic")
    assert (e["00858"]["category"], e["00858"]["class"]) == ("國外成分股ETF", "overseas")
    assert (e["00985D"]["category"], e["00985D"]["class"]) == ("債券及固定收益ETF", "unknown")
    assert "category" not in e["00999X"] and e["00999X"]["class"] == "unknown"  # 不在任何類別 → 不分類
    assert e["00888"]["category_source"]["url"].endswith("etfFilter?assetType=domestic")
    json_safe.validate_nhi_supplement(d)
    calls.clear()
    d2, _ = _otc_round(d, post_tpex)                                           # 仍有 00999X 沒類別 → 再查一輪
    assert d2["etfs"]["00888"]["category_source"] == e["00888"]["category_source"]   # 已有類別不覆寫


def test_run_round_otc_one_type_fails_adopts_none():
    def post_tpex(url, params):
        if params["assetType"] == "bond":
            raise OSError("offline")
        return _tpex(params["assetType"])
    d, log = _otc_round(None, post_tpex)
    assert all("category" not in v and v["class"] == "unknown" for v in d["etfs"].values())
    assert any("error" in x for x in log["tpex"])


def _good_doc():
    r = ns.parse_actual(doc("detail_0056_*.html"), "0056")
    r.update({"announced_date": "2026-10-20", "date1": 20261020, "seq": 2,
              "url": "https://mopsov.twse.com.tw/mops/web/ajax_t108sb19",
              "request_params": {"step": "2", "firstin": "1", "colorchg": "1", "TYPEK": "pub", "SKIND": "F", "COMP": "A00005", "DATE1": "20261020", "SEQ_NO": "2"},
              "sha256": "a" * 64, "checked_at": "2026-12-15T10:00:00+08:00"})
    return {"schema": 1, "updated": "2026-12-15T10:00:00+08:00",
            "rule": {"threshold_twd": 20000, "rate_pct": "2.11", "basis": "x", "source_note": "y"},
            "etfs": {"0056": {"name": "元大高股息", "class": "domestic", "category": "台股ETF",
                              "category_source": {"url": "https://www.twse.com.tw/zh/ETFortune/etfInfo/0056", "sha256": "b" * 64,
                                                  "checked_at": "2026-12-15T10:00:00+08:00"}, "period": r}}}


def test_validator_accepts_good():
    json_safe.validate_nhi_supplement(_good_doc())


@pytest.mark.parametrize("mut", [
    lambda d: d["etfs"]["0056"]["period"].__setitem__("amount", "-1"),
    lambda d: d["etfs"]["0056"]["period"].__setitem__("dividend_pct", "101"),
    lambda d: d["etfs"]["0056"]["period"].__setitem__("url", "https://example.com/x"),
    lambda d: d["etfs"]["0056"]["period"]["request_params"].__setitem__("DATE1", "20250101"),
    lambda d: d["etfs"]["0056"].__setitem__("class", "maybe"),
    lambda d: d["etfs"]["0056"].__setitem__("safe_lots", 63),                       # 不得存推算結果
    lambda d: d["etfs"]["0056"].pop("category"),                                    # 有結論卻沒類別出處
    lambda d: d["etfs"]["0056"]["category_source"].update(url="https://info.tpex.org.tw/api/etfFilter?assetType=foreign"),  # 類別與櫃買查詢不符
    lambda d: d["etfs"]["0056"]["category_source"].update(url="https://info.tpex.org.tw/api/etfFilter?assetType=x"),
    lambda d: d["rule"].__setitem__("rate_pct", "2.0"),
    lambda d: d["etfs"]["0056"]["period"].__setitem__("pay_date", "2026-01-01"),
])
def test_validator_rejects(mut):
    d = _good_doc()
    mut(d)
    with pytest.raises(json_safe.DataInvalid):
        json_safe.validate_nhi_supplement(d)


def test_run_round_respects_limits_and_skips_seen():
    calls = []
    seed = sorted(F.glob("detail_*.html"))
    # 用真詳頁組一份假清單：列只需要 parse_list 的欄位；直接替換 md.parse_list
    rows = []
    for f in seed:
        code, d1, sq = f.stem.split("_")[1:]
        rows.append({"code": code, "announced": "%s-%s-%s" % (d1[:4], d1[4:6], d1[6:]), "subject": "…實際配發金額。",
                     "date1": d1, "seq_no": sq, "seq": int(sq), "action": "https://mopsov.twse.com.tw/mops/web/ajax_t108sb19",
                     "comp": "A00001", "typek": "pub", "skind": "F"})
    orig = ns.md.parse_list
    ns.md.parse_list = lambda doc_, stats=None: rows if "sii" in doc_ else []
    try:
        def post(url, params):
            calls.append(params.get("TYPEK") if url == ns.md.LIST_AJAX else params["DATE1"] + "_" + params["SEQ_NO"])
            if url == ns.md.LIST_AJAX:
                return params["TYPEK"].encode()
            return next(f for f in seed if f.stem.endswith(params["DATE1"] + "_" + params["SEQ_NO"])).read_bytes()

        def get_page(url):
            calls.append("info")
            raise OSError("offline")
        pool = {r["code"]: r["code"] for r in rows}
        d1, log1 = ns.run_round(None, pool, {}, datetime.date(2026, 12, 15), post=post, get_page=get_page)
        assert len([c for c in calls if "_" in str(c)]) == ns.DETAIL_LIMIT                 # 詳頁 ≤4
        assert len(d1["etfs"]) == ns.DETAIL_LIMIT and all(e["class"] == "unknown" for e in d1["etfs"].values())   # 類別讀不到 → unknown
        calls.clear()
        d2, _ = ns.run_round(d1, pool, {}, datetime.date(2026, 12, 15), post=post, get_page=get_page)
        done = set(d1["etfs"])
        assert len(d2["etfs"]) == len(rows) and done <= set(d2["etfs"])                     # 第二輪只補沒讀過的
        assert d2["etfs"][next(iter(done))]["period"] == d1["etfs"][next(iter(done))]["period"]
    finally:
        ns.md.parse_list = orig
