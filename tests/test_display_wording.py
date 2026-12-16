"""2026-12-15 外部抽查回饋：日曆「今日除息」、二代健保「依上期組成估算」、推算日落非交易日不顯示日期。"""
import json, pathlib, re, shutil, subprocess
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_calendar_pill_says_ex_dividend():
    s = (ROOT / "js/render.js").read_text(encoding="utf-8")
    assert "今日除息" in s and "今日配息" not in s


def test_nhi_exempt_label_not_absolute():
    s = (ROOT / "js/nhi.js").read_text(encoding="utf-8")
    assert "依上期組成估算：不扣" in s and "完全不扣二代健保" not in s


@pytest.mark.skipif(shutil.which("node") is None, reason="node 未安裝")
def test_non_trading_estimate_hidden():
    cal = (ROOT / "js/trading-calendar.js").read_text(encoding="utf-8")
    det = (ROOT / "js/detail.js").read_text(encoding="utf-8")
    fn = re.search(r"function _dtNonTrading\(iso\) \{.*?\n\}\n", det, re.S).group(0)
    cases = ["2027-01-02", "2027-01-03", "2027-01-04", "2026-12-25", "2026-12-24", "bad"]
    js = cal + fn + "console.log(JSON.stringify(%s.map(_dtNonTrading)));" % json.dumps(cases)
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    # 週六、週日、行憲紀念日 → 非交易日；一般平日與格式錯誤 → 否
    assert json.loads(out) == [True, True, False, True, False, False]
    assert "st: 'E3', label: '待投信公告', date: null" in det


@pytest.mark.skipif(shutil.which("node") is None, reason="node 未安裝")
def test_nhi_exempt_only_domestic():
    """上期股利／利息占比皆 0：只有台股型標「不扣」；海外型改進海外段（lots null）、無法判斷者不列（PO 2026-12-15）。"""
    src = (ROOT / "js/nhi.js").read_text(encoding="utf-8")
    p0 = {"amount": "0.5", "dividend_pct": "0.00", "interest_pct": "0.00", "ex_dividend_date": "2026-11-18"}
    p1 = {"amount": "0.5", "dividend_pct": "80.00", "interest_pct": "0.00", "ex_dividend_date": "2026-11-18"}
    doc = {"schema": 1, "etfs": {
        "D0": {"class": "domestic", "period": p0}, "O0": {"class": "overseas", "period": p0},
        "U0": {"class": "unknown", "period": p0}, "D1": {"class": "domestic", "period": p1}}}
    js = ("var document={getElementById:()=>null};var fetch=()=>Promise.reject(new Error('x'));\n" + src
          + "\nNHI_DOC=%s;const o={};for(const c of ['D0','O0','U0','D1']){const v=nhiView(c);"
            "o[c]=v&&{exempt:v.exempt,lots:v.lots===undefined?'u':v.lots,cls:v.cls};}"
            "console.log(JSON.stringify(o));" % json.dumps(doc))
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out["D0"] == {"exempt": True, "lots": "u", "cls": "domestic"}
    assert out["O0"] == {"exempt": False, "lots": None, "cls": "overseas"}
    assert out["U0"] == {"exempt": False, "lots": None, "cls": "unknown"}
    assert out["D1"]["exempt"] is False and out["D1"]["lots"] == 50   # 0.5×80%＝0.4 元／單位 → 50,000 單位＝50 張起扣（計算未變）


@pytest.mark.skipif(shutil.which("node") is None, reason="node 未安裝")
def test_nhi_search_reasons():
    """二代健保搜尋：搜得到但沒有結果者一律說明原因（PO 2026-12-16）。"""
    src = (ROOT / "js/nhi.js").read_text(encoding="utf-8")
    p = {"amount": "0.5", "dividend_pct": "80.00", "interest_pct": "0.00", "ex_dividend_date": "2026-11-18"}
    doc = {"schema": 1, "etfs": {"U1": {"class": "unknown", "period": p},
                                 "U2": {"class": "unknown", "period": p, "category": "債券及固定收益ETF"}, "D1": {"class": "domestic", "period": p},
                                 "B1": {"class": "domestic", "period": dict(p, amount="x")}}}
    etfs = [
        {"code": "N1", "div_frequency": "不配息", "price": 10},
        {"code": "M1", "div_frequency": "季配", "price": 10},                 # 沒有組成資料
        {"code": "B1", "div_frequency": "季配", "price": 10},                 # 金額格式壞 → 視同沒有
        {"code": "U1", "div_frequency": "季配", "price": 10, "otc": True},
        {"code": "U1", "div_frequency": "季配", "price": 10},
        {"code": "D1", "div_frequency": "季配", "price": 0},
        {"code": "U2", "div_frequency": "月配", "price": 10, "otc": True},
    ]
    js = ("var document={getElementById:()=>null};var fetch=()=>Promise.reject(new Error('x'));\n" + src
          + "\nNHI_DOC=%s;console.log(JSON.stringify({r:%s.map(nhiReason),"
            "m:[_nhiMatch({code:'0056',name:'元大高股息'},'0056'),_nhiMatch({code:'00566',name:'x'},'0056'),"
            "_nhiMatch({code:'0056',name:'元大高股息'},'高股息'),_nhiMatch({code:'0050',name:'元大台灣50'},'高股息'),"
            "_nhiMatch({code:'00981A',name:'主動統一'},'981A')]}));" % (json.dumps(doc), json.dumps(etfs, ensure_ascii=False)))
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    r = out["r"]
    assert r[0].startswith("此檔不配息")
    assert r[1].startswith("尚無配息組成資料") and r[2].startswith("尚無配息組成資料")
    assert r[3] == "無法判斷配息來自國內或海外，暫無法估算（上櫃 ETF 尚未取得分類）"
    assert r[4] == "無法判斷配息來自國內或海外，暫無法估算"
    assert r[5].startswith("目前沒有參考價格")
    assert r[6] == "無法判斷配息來自國內或海外，暫無法估算（櫃買分類：債券及固定收益ETF）"
    assert out["m"] == [3, 2, 1, 0, 1]
