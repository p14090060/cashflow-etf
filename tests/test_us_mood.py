"""開盤前美股標語：日期核對、時段、契約、文案與退回（全程離線）。"""
import copy
import datetime as D
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
import json_safe  # noqa: E402
import us_market as us  # noqa: E402
from test_mood import js, mk, now, trading_days  # noqa: E402

TUE = D.datetime(2027, 1, 5, 8, 20)
ROWS = [(D.date(2026, 12, 31), 100.0), (D.date(2027, 1, 4), 102.0)]


def test_expected_date():
    assert us.expected_date(D.date(2027, 1, 4)) == D.date(2027, 1, 1)
    assert us.expected_date(D.date(2027, 1, 5)) == D.date(2027, 1, 4)


@pytest.mark.parametrize("t,kind,hit", [("05:29", "trading", 0), ("05:30", "trading", 1), ("08:59", "trading", 1), ("09:00", "trading", 0),
                                        ("08:20", "holiday", 0), ("08:20", "weekend", 0), ("08:20", "unknown", 0)])
def test_only_requests_before_open(t, kind, hit):
    calls = []
    at = TUE.replace(hour=int(t[:2]), minute=int(t[3:]))
    got = us.fetch(at, kind, None, lambda s: calls.append(s) or ROWS)
    assert bool(got) == bool(hit) and len(calls) == (2 if hit else 0)
    if hit:
        assert got == {"date": "2027-01-04", "ixic": 2.0, "sox": 2.0}


def test_same_date_reused_and_old_prev_not_used():
    prev = {"date": "2027-01-04", "ixic": 1.0, "sox": 1.0}
    def boom(s):
        raise OSError("x")
    assert us.fetch(TUE, "trading", prev, boom) == prev
    assert us.fetch(TUE, "trading", dict(prev, date="2027-01-01"), boom) is None


@pytest.mark.parametrize("rows", [[], ROWS[:1], ROWS[1:], [(D.date(2026, 12, 30), 1.0), ROWS[0]], ROWS + [(D.date(2027, 1, 5), 103.0)],
                                  [ROWS[0], (D.date(2027, 1, 4), float("nan"))], [(D.date(2026, 12, 20), 100.0), ROWS[1]], [(ROWS[0][0], 50.0), ROWS[1]]])
def test_bad_rows_rejected(rows):
    assert us.pick(rows, D.date(2027, 1, 4)) is None


def test_contract():
    m = json.loads((ROOT / "data/market.json").read_text(encoding="utf-8"))
    good = {"date": "2027-01-04", "ixic": 1.2, "sox": -0.5}
    m["us_market"] = good
    json_safe.validate_market(m)
    for bad in ({}, [], dict(good, sox=None), dict(good, sox="1"), dict(good, date="x"), dict(good, ixic=99), dict(good, extra=1)):
        x = copy.copy(m)
        x["us_market"] = bad
        with pytest.raises(json_safe.DataInvalid):
            json_safe.validate_market(x)


def view(a, b, date="2027-01-05", day="2027-01-06", hm="08:30", kind="trading", u=0):
    return js([["moodView", mk(1, "2027-01-04" if day > "2027-01-04" else "2026-12-31", None, close_confirmed=True), now(day, hm), kind, None, {"date": date, "ixic": a, "sox": b} if u == 0 else u]])[0]


def test_views():
    v = view(1.6, 2.4)
    assert v["title"].startswith("美股昨晚") and v["sub"] == "01/05 那斯達克 +1.6%，費半 +2.4%"
    assert view(0.04, -0.04)["sub"] == "01/05 那斯達克 0.0%，費半 0.0%"
    assert view(0.7, -1.1)["title"] in ("美股昨晚意見不合", "美股昨晚有人笑有人悶", "美股昨晚各走各的")
    assert view(1.6, 2.4, date="2027-01-01", day="2027-01-04")["title"].startswith("美股上週五")
    for bad in (view(1, 1, date="2027-01-04"), view(1, None), view(0, 0, u=None), view(1, 1, hm="09:00"), view(1, 1, kind="unknown")):
        assert "美股" not in bad["title"] and "那斯達克" not in bad["sub"]
    assert "美股" not in view(1, 1, kind="holiday")["title"]


def test_rotation_and_words():
    td = [d for d in trading_days() if d > "2027-01-01"]
    for a, b in ((2, 2), (.5, .5), (0, 0), (-.5, -.5), (-2, -2), (1, -1)):
        jobs = [["moodUs", {"date": us.expected_date(D.date.fromisoformat(d)).isoformat(), "ixic": a, "sox": b}, d] for d in td]
        got = js(jobs)
        assert all(got)
        norm = [g["title"].replace("上週五", "昨晚") for g in got]
        near = [(x, y) for x, y, p, q in zip(norm, norm[1:], td, td[1:]) if (D.date.fromisoformat(q) - D.date.fromisoformat(p)).days <= 3]
        if (a, b) == (-.5, -.5):
            assert set(norm) == {"美股昨晚有跌，但不多"}      # 小跌 PO 指定只用這一句
        else:
            assert all(x != y for x, y in near)
        text = "".join(norm)
        assert not [w for w in ("買", "賣", "因為", "所以", "明天", "反彈", "今天", "手搖", "躺平", "建議") if w in text]
    assert "美股昨晚 sugar high" in {g["title"] for g in js([["moodUs", {"date": us.expected_date(D.date.fromisoformat(d)).isoformat(), "ixic": 2, "sox": 2}, d] for d in td])}


FOMC = "聯準會今晚開會，全球一起熬夜"


def test_fomc_days():
    u = {"date": "2027-01-26", "ixic": 2, "sox": 2}
    prev, closed = mk(1, "2027-01-26", None, close_confirmed=True), mk(1, "2027-01-27", None, close_confirmed=True)
    got = js([["moodView", prev, now("2027-01-27", "08:30"), "trading", None, u], ["moodView", closed, now("2027-01-27", "15:30"), "trading", None, None],
              ["moodView", mk(1, "2027-01-27", "10:50"), now("2027-01-27", "11:00"), "trading", None, None],
              ["moodView", closed, now("2027-01-28", "08:30"), "trading", None, None],
              ["moodView", prev, now("2027-01-26", "15:30"), "trading", None, None],
              ["moodView", None, now("2027-01-27", "15:30"), "trading", None, None]])
    assert [g["title"] == FOMC for g in got] == [True, True, False, False, False, False]
    assert got[0]["sub"] == "台灣時間凌晨公布利率決定"


def test_fomc_holiday_and_dropped_meetings():
    p = mk(1, "2027-01-26", None, close_confirmed=True)
    hol = js([["moodView", p, now(d), "holiday", None, None] for d in ("2027-06-09", "2027-09-15")])
    assert "粽子" in hol[0]["title"] and "月圓" in hol[1]["title"]                 # 端午、中秋：節日句優先
    none = js([["moodView", p, now(d, "08:30"), "trading", None, None] for d in ("2027-10-27", "2027-12-08")])
    assert all(g["title"] != FOMC for g in none)                                    # 10 月不決定利率、12 月已改期
