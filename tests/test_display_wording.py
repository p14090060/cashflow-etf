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
