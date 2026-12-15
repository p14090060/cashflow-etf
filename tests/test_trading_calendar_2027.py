"""2027（民國 116）休市表：js/trading-calendar.js 與 PO 2026-12-15 貼上的 TWSE 原文逐列一致，且分類正確。"""
import hashlib, json, pathlib, re, shutil, subprocess
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
FIX = ROOT / "tests/fixtures/twse_holiday_schedule_116_po_paste_20261215.json"
SHA = "5e534be7086049d6cfaa8ea949f32265cc8c58d4745571569d734059c7d038c8"
JS = (ROOT / "js/trading-calendar.js").read_text(encoding="utf-8")


def _cal():
    m = re.search(r"days: (\{.*?\})\n", JS)
    return json.loads(m.group(1))


def test_fixture_sha_and_rows():
    raw = FIX.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SHA
    d = json.loads(raw)
    assert d["stat"] == "ok" and d["queryYear"] == 2027 and d["total"] == len(d["data"]) == 29
    assert SHA in JS


def test_js_days_match_fixture_exactly():
    d = json.loads(FIX.read_bytes())
    days = _cal()
    js2027 = {k: v for k, v in days.items() if k.startswith("2027-")}
    assert js2027 == {r[0]: r[1] for r in d["data"]}
    assert "years: [2026, 2027]," in JS
    assert len([k for k in days if k.startswith("2026-")]) == 27   # 2026 不動


@pytest.mark.skipif(shutil.which("node") is None, reason="node 未安裝")
def test_day_kinds_2027():
    cases = {
        "2027-01-01": "holiday", "2027-01-02": "weekend", "2027-01-04": "trading",   # 開始交易日
        "2027-02-01": "trading",                                                     # 春節前最後交易日
        "2027-02-02": "holiday", "2027-02-03": "holiday",                            # 只交割、無交易
        "2027-02-04": "holiday", "2027-02-10": "holiday", "2027-02-11": "trading",
        "2027-03-01": "holiday", "2027-04-30": "holiday", "2027-12-24": "holiday",
        "2027-12-31": "holiday", "2027-01-05": "trading", "2027-12-30": "trading",
        "2026-12-25": "holiday", "2026-12-28": "trading", "2028-01-03": "unknown",
    }
    js = JS + "\nconsole.log(JSON.stringify(%s.map(twDayKind)));" % json.dumps(list(cases))
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert dict(zip(cases, out)) == cases
