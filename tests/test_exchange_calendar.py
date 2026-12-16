"""休場日の計算と、営業日の抜けを見つける処理の決定論テスト。期待値は実際の休場日。"""
from datetime import date, timedelta

import pytest

from src.macro_context.exchange_calendar import with_expected_sessions


def _sessions(first: str, last: str, market: str) -> list[str]:
    return [day[5:] for day, _ in with_expected_sessions([(first, 1.0), (last, 1.0)], market)]


@pytest.mark.parametrize("market, first, last, expected", [
    ("tokyo", "2025-12-30", "2026-01-06", ["12-30", "01-05", "01-06"]),        # 年末年始
    ("tokyo", "2026-05-01", "2026-05-08", ["05-01", "05-07", "05-08"]),        # 5/3(日)の振替が5/6
    ("tokyo", "2026-09-18", "2026-09-25", ["09-18", "09-24", "09-25"]),        # 祝日に挟まれた9/22
    ("us", "2026-04-02", "2026-04-07", ["04-02", "04-06", "04-07"]),           # 聖金曜日
    ("us", "2026-11-25", "2026-11-30", ["11-25", "11-27", "11-30"]),           # 感謝祭
    ("us", "2026-11-10", "2026-11-12", ["11-10", "11-11", "11-12"]),           # 退役軍人の日は取引あり
    ("fx", "2025-12-24", "2025-12-26", ["12-24", "12-25", "12-26"]),
])
def test_expected_sessions(market, first, last, expected):
    assert _sessions(first, last, market) == expected


def test_us_holiday_rows_are_not_a_previous_close():
    """VIX は感謝祭にも行を返すが、通常取引の終値ではない。"""
    bars = [("2026-11-25", 28.29), ("2026-11-26", 26.8), ("2026-11-27", 23.81)]
    assert with_expected_sessions(bars, "us") == [bars[0], bars[2]]
    assert with_expected_sessions(bars[1:], "us") == [bars[2]]  # 先頭にあっても比べない


def test_unexpected_tokyo_row_is_kept():
    """祝日法の改正などで暦が外れても、実際にある値は消さない。"""
    bars = [("2026-05-01", 1.0), ("2026-05-06", 2.0), ("2026-05-07", 3.0)]
    assert with_expected_sessions(bars, "tokyo") == bars


def test_years_before_the_supported_range_are_left_alone():
    first = date(2020, 7, 22)
    bars = [(first.isoformat(), 1.0), ((first + timedelta(days=5)).isoformat(), 2.0)]
    assert with_expected_sessions(bars, "tokyo") == bars
