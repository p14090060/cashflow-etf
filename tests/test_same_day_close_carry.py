"""同一天已確認的官方收盤，重跑時來源逾時不得退回未確認（全程離線）。

fixture 取自正式資料（只留 4 檔）：market_1528＝f6fcfab（212/212 已確認）、
base_1545＝84cd294（櫃買 12-31／30／29 都逾時，上櫃只拿到 12-28 收盤）。
"""
import copy
import datetime
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import mis_fetcher as mf  # noqa: E402

FIX = ROOT / "tests/fixtures/tpex_timeout_rerun_20261231"
PREV = json.loads((FIX / "market_1528.json").read_text(encoding="utf-8"))
BASE = json.loads((FIX / "base_1545.json").read_text(encoding="utf-8"))
OTC = {"00928", "00411A", "009825"}
TW = datetime.timezone(datetime.timedelta(hours=8))


@pytest.fixture
def run(monkeypatch, tmp_path):
    def _run(prev, base, day=31, hour=15):
        for name, obj in (("BASE", base), ("OUT", prev), ("DIV", {}), ("DIV_CAL", {}), ("MANUAL_CAL", {})):
            p = tmp_path / (name + ".json")
            p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
            monkeypatch.setattr(mf, name, p)
        monkeypatch.setattr(mf, "tw_now", lambda: datetime.datetime(2026, 12, day, hour, 49, tzinfo=TW))
        monkeypatch.setattr(mf, "fetch_holiday_schedule", mf.static_holiday_schedule)

        def _no_net(*a, **k):
            raise AssertionError("測試不得連網")
        monkeypatch.setattr(mf, "_fetch_url", _no_net)
        out = {}
        monkeypatch.setattr(mf, "atomic_write_json", lambda path, obj, validate=None: out.update(obj))
        mf.main()
        return out, {e["code"]: e for e in out["etfs"]}
    return _run


def test_fixture_is_the_incident():
    assert all(e["close_status"] == "traded" for e in PREV["etfs"])
    assert {e["code"] for e in BASE["etfs"] if e["official_close"]["date"] == "2026-12-28"} == OTC


def test_same_day_confirmation_survives_timeout(run):
    out, m = run(PREV, BASE)
    before = {e["code"]: e for e in PREV["etfs"]}
    for c in OTC:
        assert (m[c]["close_status"], m[c]["close_confirmed"]) == ("traded", True)
        for k in ("price", "change_pt", "cur_vol", "quote_date", "quote_src"):
            assert m[c].get(k) == before[c].get(k)
    assert out["market_state"] == "closed" and out["close_confirmed"]["etfs"] == 4


def _mutated(**kw):
    prev = copy.deepcopy(PREV)
    next(e for e in prev["etfs"] if e["code"] == "00928").update(kw)
    return prev


@pytest.mark.parametrize("kw", [
    {"close_status": None, "close_confirmed": False},
    {"close_confirmed": False},
    {"close_status": "no_trade"},
    {"quote_date": "2026-12-30"},
    {"quote_src": "MIS", "mis_time": "13:30"},
])
def test_unproven_previous_is_not_promoted(run, kw):
    out, m = run(_mutated(**kw), BASE)
    assert m["00928"]["close_status"] is None and m["00928"]["close_confirmed"] is False
    assert out["market_state"] == "stale" and out["close_confirmed"]["etfs"] == 3


def test_new_trading_day_does_not_inherit(run):
    """隔一個交易日（12-30 的確認 → 12-31）不沿用。"""
    prev, base = copy.deepcopy(PREV), copy.deepcopy(BASE)
    for e in prev["etfs"]:
        e["quote_date"] = "2026-12-30"
    for e in base["etfs"]:
        e["official_close"]["date"] = e["price_date"] = "2026-12-28"
    out, m = run(prev, base)
    assert out["close_confirmed"]["etfs"] == 0 and out["market_state"] == "stale"


def test_fresh_official_today_wins(run):
    base = copy.deepcopy(BASE)
    b = next(e for e in base["etfs"] if e["code"] == "00928")
    b["official_close"] = dict(b["official_close"], date="2026-12-31", price=22.5, change_pt=0.63, prev_close=21.87)
    _, m = run(PREV, base)
    assert m["00928"]["price"] == 22.5 and m["00928"]["close_status"] == "traded"
