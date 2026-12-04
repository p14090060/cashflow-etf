"""00940 誤報：已核投信預估存在、實際金額尚未到公布日 → 不推「查無配息金額」。

fixture 取自 main 19993a3 的 data/dividend_info.json（00940 distribution_result 原文，TWSE 2026-11-25 公告）。
"""
import copy
import datetime
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_dividend_calendar as fdc  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "div_info_00940_20261204.json")


@pytest.fixture
def root(tmp_path, monkeypatch):
    meta = json.load(open(FIX, encoding="utf-8"))
    (tmp_path / "data").mkdir()

    def write(m):
        json.dump({"etfs": {"00940": m}}, open(tmp_path / "data" / "dividend_info.json", "w", encoding="utf-8"), ensure_ascii=False)
    json.dump({"etfs": [{"code": "00940", "name": "元大台灣價值高息"}]},
              open(tmp_path / "data" / "_base.json", "w", encoding="utf-8"), ensure_ascii=False)
    write(meta)
    monkeypatch.setattr(fdc, "ROOT", tmp_path)
    monkeypatch.setattr(fdc, "BASE", tmp_path / "data" / "_base.json")
    return write, meta


def test_estimate_before_publish_suppresses(root):
    r = fdc.official_estimate_pending("00940", "2026-12-10", datetime.date(2026, 12, 4))
    assert r == {"amount": 0.06, "announced_date": "2026-11-25", "cash_publish_date": "2026-12-08"}


def test_on_publish_date_alerts_again(root):
    assert fdc.official_estimate_pending("00940", "2026-12-10", datetime.date(2026, 12, 8)) is None
    assert fdc.official_estimate_pending("00940", "2026-12-10", datetime.date(2026, 12, 9)) is None


def test_other_ex_date_not_suppressed(root):
    assert fdc.official_estimate_pending("00940", "2026-12-11", datetime.date(2026, 12, 4)) is None


def test_tampered_notice_not_suppressed(root):
    write, meta = root
    m = copy.deepcopy(meta)
    p = m["distribution_result"]["periods"][0]
    p["estimate"]["description"] = p["estimate"]["description"].replace("115/12/10", "115/12/11")
    write(m)
    assert fdc.official_estimate_pending("00940", "2026-12-10", datetime.date(2026, 12, 4)) is None


def test_missing_files_not_suppressed(tmp_path, monkeypatch):
    monkeypatch.setattr(fdc, "ROOT", tmp_path)
    monkeypatch.setattr(fdc, "BASE", tmp_path / "nope.json")
    assert fdc.official_estimate_pending("00940", "2026-12-10", datetime.date(2026, 12, 4)) is None
