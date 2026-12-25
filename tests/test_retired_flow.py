"""00400A 改人工下載更新（PO 2026-12-25）與下架機制（RETIRED，目前空）：
不連線國泰；沒新檔不告警、檔案不合格要告警；其他檔與沿用機制不變。"""
import datetime
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import active_holdings_coverage as C  # noqa: E402
import daily_check as D  # noqa: E402
import fetch_active_etf as F  # noqa: E402
import maintenance_audit as M  # noqa: E402


def _h(n):
    return {"2330": {"name": "台積電", "shares": n}}


def _row(name, **kw):
    return dict({"name": name, "issuer": "X", "holdings": 1, "data_date": "2026-12-21", "advanced": False,
                 "reason": "not_updated", "fetched": True, "first_seen": "2026-12-01", "anomaly": None,
                 "buy": 0, "sell": 0, "changed": 0, "flow": [], "no_price": [],
                 "last_change_date": "2026-12-21"}, **kw)


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def retired(monkeypatch):
    monkeypatch.setitem(C.RETIRED, "00400A", "測試")


def test_scope_is_only_00400A():
    assert C.RETIRED == {} and set(C.MANUAL) == {"00400A"}
    assert C.out_of_scope("00400A") and C.out_of_scope("00986D")
    assert not C.out_of_scope("00981A") and not C.is_active_bond("00400A")
    assert F.fetch_cathay_manual in F.ADAPTERS


def test_main_drops_retired_keeps_others(tmp_path, monkeypatch, retired):
    out, snap = tmp_path / "active_flow.json", tmp_path / "_active_snapshot.json"
    out.write_text(json.dumps({"etfs": {"00400A": _row("國泰"), "00405A": _row("甲"), "00982A": _row("乙")}}))
    snap.write_text(json.dumps({"fetched": "x", "etfs": {
        c: {"name": c, "issuer": "X", "data_date": "2026-12-21", "holdings": _h(1000)}
        for c in ("00400A", "00405A", "00982A")}}))
    monkeypatch.setattr(F, "OUT", out)
    monkeypatch.setattr(F, "SNAPSHOT", snap)
    monkeypatch.setattr(F, "closes_on", lambda d, max_lookback=6: ("20261222", {"2330": 1000.0}))

    # 只有 00405A 抓到，00982A 沒抓到（須沿用）
    monkeypatch.setattr(F, "ADAPTERS", [lambda d, specific=False: {
        "00405A": {"name": "甲", "issuer": "X", "data_date": "2026-12-22", "holdings": _h(2000)}}])
    assert F.main() == 0
    etfs = json.loads(out.read_text(encoding="utf-8"))["etfs"]
    assert set(etfs) == {"00405A", "00982A"}
    assert etfs["00405A"]["changed"] == 1 and etfs["00982A"]["fetched"] is False
    assert "00400A" in json.loads(snap.read_text(encoding="utf-8"))["etfs"]      # 快照保留備查


def _alerts(monkeypatch, tmp_path, code):
    p = tmp_path / (code + ".json")
    etfs = {"0098%dA" % i: _row("ok") for i in range(1, 10)}
    etfs[code] = _row("停更", fetched=False, data_date="2026-12-01")
    p.write_text(json.dumps({"updated": "2026-12-21 15:00", "etfs": etfs}))
    m = tmp_path / "market.json"
    m.write_text(json.dumps({"twse_price_check_date": "20261221", "etfs": []}))
    monkeypatch.setattr(D, "ACTIVE_FLOW", p)
    monkeypatch.setattr(D, "MARKET", m)
    monkeypatch.setattr(D, "_trading_lag", lambda a, b: 0)
    return [x for x in D.check_active_flow(datetime.date(2026, 12, 21)) if code in x]


def test_alert_only_silenced_for_manual(tmp_path, monkeypatch):
    assert _alerts(monkeypatch, tmp_path, "00400A") == []
    assert _alerts(monkeypatch, tmp_path, "00401A")          # 反向：別檔停更照樣告警


def test_bad_upload_and_anomaly_alert(tmp_path, monkeypatch):
    d = tmp_path / "pcf"
    d.mkdir()
    (d / "壞檔.xlsx").write_bytes(b"x")
    monkeypatch.setattr(D, "MANUAL_PCF", d)
    got = _alerts(monkeypatch, tmp_path, "00400A")
    assert len(got) == 1 and "壞檔.xlsx" in got[0]


def test_uploaded_file_flows_end_to_end(tmp_path, monkeypatch):
    """12-15 快照＋上傳 12-21 原件 → 自動算出異動；下一輪沒有新檔 → 沿用、不重算。"""
    out, snap, d = tmp_path / "f.json", tmp_path / "s.json", tmp_path / "pcf"
    d.mkdir()
    old = F.cathay_xlsx.parse((ROOT / "data/manual_pcf/00400A_2026-12-15.xlsx").read_bytes(), "00400A")
    snap.write_text(json.dumps({"fetched": "x", "etfs": {"00400A": {
        "name": "主動國泰動能高息", "issuer": "國泰", "data_date": old["data_date"], "holdings": old["holdings"]}}}))
    shutil.copy(ROOT / "data/manual_pcf/00400A_2026-12-21.xlsx", d / "下載.xlsx")
    for k, v in (("OUT", out), ("SNAPSHOT", snap), ("CATHAY_MANUAL_DIR", d)):
        monkeypatch.setattr(F, k, v)
    monkeypatch.setattr(F, "closes_on", lambda day, max_lookback=6: (day.strftime("%Y%m%d"), {"2330": 1000.0}))
    other = lambda day, specific=False: {"00405A": {"name": "甲", "issuer": "X", "data_date": "2026-12-21", "holdings": _h(1)}}
    monkeypatch.setattr(F, "ADAPTERS", [other, F.fetch_cathay_manual])
    assert F.main() == 0
    e = json.loads(out.read_text(encoding="utf-8"))["etfs"]["00400A"]
    assert (e["flow_from"], e["flow_to"], e["data_date"]) == ("2026-12-15", "2026-12-21", "2026-12-21")
    assert e["manual"] is True and e["fetched"] is True and len(e["flow"]) + len(e["no_price"]) == 20
    assert F.main() == 0
    e2 = json.loads(out.read_text(encoding="utf-8"))["etfs"]["00400A"]
    assert e2["fetched"] is False and e2["manual"] is True and e2["flow"] == e["flow"]


def _evaluate(codes, flow_codes, state):
    now = datetime.datetime(2026, 12, 22, 15, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=8))).timestamp()
    rows = {c: {"code": c, "name": "主動" + c, "listing_date": "2026-01-02", "cfi": "CEOJEU"} for c in codes}
    inv = {"format": C.FORMAT, "run": "r", "started_at": now - 100,
           "markets": {"2": {"checked_at": now, "rows": rows}, "4": {"checked_at": now, "rows": {}}}}
    flow = {"updated": "2026-12-22 15:05", "etfs": {c: _row(c) for c in flow_codes}}
    src = (Path(F.__file__)).read_text(encoding="utf-8")
    return C.evaluate(inv, flow, src, state, key="r", now=now + 30, today=datetime.date(2026, 12, 22))


def test_coverage_no_gap_for_retired_but_gap_for_others():
    state = {"active_coverage_status": {"00400A": 5, "00981A": 11}}
    r = _evaluate(("00400A", "00981A", "00403A"), ("00981A",), state)
    assert r["complete"] and set(r["rows"]) == {"00981A", "00403A"}
    assert r["rows"]["00403A"]["status"] == "missing_output"
    assert "00400A" not in state["active_coverage_status"]


def test_coverage_still_detects_shrunk_official_list():
    r = _evaluate(("00981A",), ("00981A",), {"active_coverage_status": {"00403A": 11, "00981A": 11}})
    assert not r["complete"]


def test_coverage_ignores_retired_missing_from_official_list():
    # 下架代號即使曾留在狀態裡、且不在官方名單，也不能讓完整性監控誤報名單縮水
    state = {"active_coverage_status": {"00400A": 5, "00981A": 11}}
    r = _evaluate(("00981A",), ("00981A",), state)
    assert r["complete"] and set(r["rows"]) == {"00981A"}
    assert "00400A" not in state["active_coverage_status"]


def test_discovery_skips_retired(tmp_path, monkeypatch):
    rows = {
        "00400A": {"code": "00400A", "name": "主動國泰動能高息", "listing_date": "2026-01-02", "cfi": "CEOJEU"},
        "00999A": {"code": "00999A", "name": "主動安聯測試", "listing_date": "2026-01-02", "cfi": "CEOJEU"},
    }
    monkeypatch.setattr(C, "current_rows", lambda *a, **k: rows)
    out = C.discovery_candidates(tmp_path, "主動安聯", set())
    assert [r["code"] for r in out] == ["00999A"]


def test_audit_skips_retired_only(tmp_path):
    (tmp_path / "data").mkdir()
    base = {"etfs": [{"code": c, "name": "主動" + c, "price": 10} for c in ("00400A", "00403A")]}
    for n, d in (("_base.json", base), ("market.json", base), ("active_flow.json", {"etfs": {"00981A": _row("x")}}),
                 ("dividend_calendar.json", {"etfs": {}})):
        (tmp_path / "data" / n).write_text(json.dumps(d))
    got = {f["code"] for f in M.audit(tmp_path)["findings"] if f["kind"] == "active_coverage_needs_check"}
    assert got == {"00403A"}
