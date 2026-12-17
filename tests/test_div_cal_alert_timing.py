"""「配息金額查無」TG 只在除息前最後一個交易日仍查無時發（PO 2026-12-14）。離線，不連網。"""
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import fetch_dividend_calendar as fdc  # noqa: E402

D = datetime.date
# 2026 休市表（節錄格式同 mis_fetcher.fetch_holiday_schedule：{date: 名稱}）；12-25 為假設的國定假日
SCHED = {D(2026, 1, 1): "中華民國開國紀念日", D(2026, 12, 25): "測試休市日", D(2026, 12, 31): "最後交易日"}


def test_2026_12_14_examples_wait():
    """12-14（一）那封：00919 除息 12-16、00929 12-17、00713 12-21 → 今天都還不該發。"""
    today = D(2026, 12, 14)
    for ex in ("2026-12-16", "2026-12-17", "2026-12-21"):
        assert fdc.alert_due(today, ex, SCHED) is False, ex


def test_last_trading_day_before_ex_alerts():
    assert fdc.alert_due(D(2026, 12, 15), "2026-12-16", SCHED) is True      # 二 → 三除息
    assert fdc.alert_due(D(2026, 12, 16), "2026-12-17", SCHED) is True


def test_friday_before_monday_ex_alerts():
    assert fdc.alert_due(D(2026, 12, 18), "2026-12-21", SCHED) is True      # 週末不算交易日
    assert fdc.alert_due(D(2026, 12, 17), "2026-12-21", SCHED) is False     # 中間還有 12-18（五）


def test_holiday_between_is_skipped():
    """12-24（四）→ 12-28（一）除息：中間 12-25 休市、週末 → 12-24 就是最後一個交易日。"""
    assert fdc.alert_due(D(2026, 12, 24), "2026-12-28", SCHED) is True
    assert fdc.alert_due(D(2026, 12, 23), "2026-12-28", SCHED) is False


def test_named_trading_day_in_schedule_counts_as_trading():
    """休市表裡的「最後交易日」是有交易的日子，不能當休市。"""
    assert fdc.alert_due(D(2026, 12, 30), "2027-01-04", {**SCHED, D(2027, 1, 1): "開國紀念日"}) is False


def test_ex_date_today_or_past_alerts():
    assert fdc.alert_due(D(2026, 12, 16), "2026-12-16", SCHED) is True
    assert fdc.alert_due(D(2026, 12, 17), "2026-12-16", SCHED) is True


def test_no_schedule_allows_one_extra_weekday():
    """休市表不可用：無法排除國定假日 → 容許 1 個工作日（寧可早一天推，也不拖過除息日）。"""
    assert fdc.alert_due(D(2026, 12, 14), "2026-12-16", None) is True       # 中間只有 12-15
    assert fdc.alert_due(D(2026, 12, 14), "2026-12-17", None) is False      # 中間 12-15、12-16
    assert fdc.alert_due(D(2026, 12, 24), "2026-12-28", None) is True       # 12-25 不知道是假日 → 算 1 天，仍發


def test_schedule_without_ex_year_treated_as_unknown():
    """休市表沒有除息日那一年 → 當不可用（保守），不當成「全部都是交易日」漏算假日。"""
    only_2026 = {D(2026, 12, 25): "測試休市日"}
    assert fdc.alert_due(D(2026, 12, 31), "2027-01-04", only_2026) is True   # 中間只有 01-01（五）→ ≤1


def test_wired_into_main():
    src = open(os.path.join(os.path.dirname(__file__), "..", "scripts", "fetch_dividend_calendar.py"),
               encoding="utf-8").read()
    assert "not alert_due(today, ex_date, _holiday_schedule())" in src
