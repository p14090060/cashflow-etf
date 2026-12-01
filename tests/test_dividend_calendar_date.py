"""配息行事曆 last_updated 必須是台北日期（與 estimate_round.at 同一時區）。

2026-12-01T16:20Z（台北 12-02 00:20）排程：main() 用 date.today()（UTC）寫
last_updated='2026-12-01'，estimate_round.at 是台北 12-02 → json_safe 驗證失敗、整批不發布。
"""
import datetime
import inspect
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_dividend_calendar as fdc  # noqa: E402
import json_safe  # noqa: E402


def test_today_tw_after_utc_1600(monkeypatch):
    t = datetime.datetime(2026, 12, 1, 16, 20, tzinfo=datetime.timezone.utc)
    monkeypatch.setattr(fdc, "_now", lambda: t.astimezone(fdc.TZ_TW))
    assert fdc._today_tw() == datetime.date(2026, 12, 2)


def test_main_uses_taipei_date():
    src = inspect.getsource(fdc.main)
    assert "date.today()" not in src
    assert "_today_tw()" in src


def test_estimate_round_date_matches_last_updated(monkeypatch):
    t = datetime.datetime(2026, 12, 1, 16, 20, tzinfo=datetime.timezone.utc).astimezone(fdc.TZ_TW)
    monkeypatch.setattr(fdc, "_now", lambda: t)
    rnd = {"at": fdc._iso(t), "finished_at": fdc._iso(t + datetime.timedelta(minutes=3)),
           "sources_enabled": [], "budget": 20, "requests": 0,
           "deferred": [], "official": [], "no_official_event": [], "attempted": []}
    json_safe._check_estimate_round(rnd, fdc._today_tw().isoformat())
