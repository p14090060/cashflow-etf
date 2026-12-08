"""「配息金額查無」同一檔＋同一除息日，同一台北日只推一次（PO 2026-12-08 同意）。

起因：2026-12-08 00936（除息 12-15）在 09:37、15:21、19:03 各推一次同一則。
執行：python -m pytest tests/test_div_cal_alert_dedupe.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_dividend_calendar as fdc  # noqa: E402

A936 = ("00936", "台新永續高息中小", "2026-12-15", 7)
A940 = ("00940", "元大台灣價值高息", "2026-12-10", 2)


def meta(date, keys):
    return {"no_amount_alerted": {"date": date, "keys": keys}}


def test_first_run_of_day_sends_all():
    send, skip, sent = fdc.split_no_amount_alerts([A936, A940], {}, "2026-12-08")
    assert send == [A936, A940] and skip == [] and sent == set()


def test_same_day_repeat_skipped():
    send, skip, sent = fdc.split_no_amount_alerts([A936], meta("2026-12-08", ["00936|2026-12-15"]), "2026-12-08")
    assert send == [] and skip == [A936]
    assert sent == {"00936|2026-12-15"}


def test_new_etf_same_day_still_sent():
    send, skip, _ = fdc.split_no_amount_alerts([A936, A940], meta("2026-12-08", ["00936|2026-12-15"]), "2026-12-08")
    assert send == [A940] and skip == [A936]


def test_next_day_sends_again():
    send, skip, sent = fdc.split_no_amount_alerts([A936], meta("2026-12-08", ["00936|2026-12-15"]), "2026-12-09")
    assert send == [A936] and skip == [] and sent == set()


def test_other_ex_date_not_skipped():
    a = ("00936", "台新永續高息中小", "2027-01-15", 30)
    send, skip, _ = fdc.split_no_amount_alerts([a], meta("2026-12-08", ["00936|2026-12-15"]), "2026-12-08")
    assert send == [a] and skip == []


def test_malformed_record_means_not_sent():
    for m in ({"no_amount_alerted": "x"}, {"no_amount_alerted": {"date": "2026-12-08", "keys": "00936|2026-12-15"}},
              {"no_amount_alerted": {"date": "2026-12-08", "keys": [1, None]}}, None):
        send, skip, _ = fdc.split_no_amount_alerts([A936], m, "2026-12-08")
        assert send == [A936] and skip == []


def test_notify_tg_without_token_returns_false(monkeypatch):
    monkeypatch.setattr(fdc, "TG_TOKEN", "")
    assert fdc.notify_tg("x") is False
