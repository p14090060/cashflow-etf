"""TWSE OpenAPI 休市表年底換成隔年時，當年休市日仍要判得出來（2026-12-25 行憲紀念日誤報）。全程離線。"""
import datetime
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import mis_fetcher as mf  # noqa: E402

D = datetime.date
# 2026-12-25 實際回應：只有 116（2027）年
ROWS = json.loads((ROOT / "tests/fixtures/twse_openapi_holidaySchedule_20261225.json").read_text(encoding="utf-8"))


def _down(url):
    raise OSError("down")


@pytest.fixture
def official(monkeypatch):
    monkeypatch.setattr(mf, "_fetch_url", lambda url: ROWS)


def test_fixture_has_only_next_year():
    assert {r["Date"][:3] for r in ROWS} == {"116"}


def test_current_year_holiday_after_switch(official):
    s = mf.fetch_holiday_schedule()
    assert mf.classify_day(D(2026, 12, 25), s) == "holiday"
    for d in (D(2026, 12, 24), D(2026, 12, 28), D(2026, 12, 31)):
        assert mf.classify_day(d, s) == "trading"
    assert mf.classify_day(D(2027, 1, 1), s) == "holiday"
    assert mf.classify_day(D(2027, 1, 4), s) == "trading"
    assert mf.classify_day(D(2028, 1, 3), s) == "unknown"      # 兩份都沒有的年度不猜


def test_official_wins_for_covered_year(monkeypatch):
    # 官方有的年度整年以官方為準：靜態表多列的日子不得把交易日判成休市
    monkeypatch.setattr(mf, "_fetch_url", lambda url: [{"Date": "1150101", "Name": "開國紀念日"}])
    s = mf.fetch_holiday_schedule()
    assert mf.classify_day(D(2026, 12, 25), s) == "trading"
    assert mf.classify_day(D(2027, 1, 1), s) == "holiday"


@pytest.mark.parametrize("rows", [[], {}, [{"Date": "1161301", "Name": "x"}], [{"Date": "1160101", "Name": ""}]])
def test_bad_official_falls_back_to_static(monkeypatch, rows):
    monkeypatch.setattr(mf, "_fetch_url", lambda url: rows)
    assert mf.fetch_holiday_schedule() == mf.static_holiday_schedule()


@pytest.mark.parametrize("text", [
    "", "years: [2026],\n", 'years: [2026],\n  days: {"2026-13-01": "x"}\n',
    'years: [2026, 2027],\n  days: {"2026-01-01": "x"}\n', 'years: [2026],\n  days: {"2026-01-01": ""}\n'])
def test_broken_static_is_unknown_not_holiday(monkeypatch, tmp_path, text):
    p = tmp_path / "cal.js"
    p.write_text(text, encoding="utf-8")
    monkeypatch.setattr(mf, "_STATIC_CAL", p)
    assert mf.static_holiday_schedule() == {}
    monkeypatch.setattr(mf, "_fetch_url", _down)
    assert mf.fetch_holiday_schedule() is None
    assert mf.classify_day(D(2026, 12, 25), None) == "unknown"


def test_static_2027_matches_official():
    off = {D(int(r["Date"][:3]) + 1911, int(r["Date"][3:5]), int(r["Date"][5:])): r["Name"] for r in ROWS}
    cal = mf.static_holiday_schedule()
    for i in range(365):
        d = D(2027, 1, 1) + datetime.timedelta(days=i)
        assert mf.classify_day(d, off) == mf.classify_day(d, cal), d
