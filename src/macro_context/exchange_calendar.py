"""
取引所の休場日を計算し、2つの日付の間に「値があるはずの営業日」が抜けていないかを調べる。

前日比や時系列で、取得元が行ごと落とした日を見つけるために使う（行が無いと欠損に見えず、
数日前との差が前日比として出てしまう）。臨時休場は載らないため、その日は「欠損」と判定する。
誤った前日比を出すより、出さない側に倒すための近似である。
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache

from dateutil.easter import easter

from src.macro_context.market_events import nth_weekday, us_federal_holidays

# 2019〜2021年は改元・五輪で祝日が特例移動したため、計算の対象にしない
_FIRST_SUPPORTED_YEAR = 2022


@lru_cache(maxsize=16)
def _tokyo_holidays(year: int) -> frozenset:
    """東証の平日休場日（国民の祝日・振替休日・国民の休日・年末年始）。"""
    elapsed = year - 1980
    spring = int(20.8431 + 0.242194 * elapsed) - elapsed // 4
    autumn = int(23.2488 + 0.242194 * elapsed) - elapsed // 4
    national = {date(year, m, d) for m, d in (
        (1, 1), (2, 11), (2, 23), (3, spring), (4, 29), (5, 3), (5, 4), (5, 5),
        (8, 11), (9, autumn), (11, 3), (11, 23),
    )}
    national |= {nth_weekday(year, m, 0, n) for m, n in ((1, 2), (7, 3), (9, 3), (10, 2))}

    holidays = set(national)
    for day in sorted(national):
        if day.weekday() == 6:  # 日曜の祝日は、次の祝日でない日へ振り替え
            substitute = day + timedelta(days=1)
            while substitute in national:
                substitute += timedelta(days=1)
            holidays.add(substitute)
        if day + timedelta(days=2) in national:  # 祝日に挟まれた平日は休日
            holidays.add(day + timedelta(days=1))
    return frozenset(holidays | {date(year, 1, 2), date(year, 1, 3), date(year, 12, 31)})


@lru_cache(maxsize=16)
def _us_holidays(year: int) -> frozenset:
    """米国市場の休場日。連邦祝日のうち2つは取引があり、聖金曜日は逆に休場。"""
    open_days = {nth_weekday(year, 10, 0, 2)}
    open_days |= {d for d in us_federal_holidays(year) if d.month == 11 and d.day < 15}
    return (us_federal_holidays(year) - open_days) | {easter(year) - timedelta(days=2)}


# 為替は年末年始・クリスマスにも日足がある（2022〜2026年の実データで確認）
_HOLIDAYS = {"tokyo": _tokyo_holidays, "us": _us_holidays, "fx": lambda year: frozenset()}


def is_session(day: date, market: str) -> bool:
    """取引がある日か。計算の対象にしない年は、平日なら取引ありとみなす。"""
    if day.year < _FIRST_SUPPORTED_YEAR:
        return day.weekday() < 5
    return day.weekday() < 5 and day not in _HOLIDAYS[market](day.year)


def with_expected_sessions(
    bars: list[tuple[str, float | None]], market: str
) -> list[tuple[str, float | None]]:
    """古い順の (日付, 値) を営業日の並びに揃える。

    抜けている営業日は値 None の行として足す。米国では、VIX や先物が休場日にも返す行を外す
    （通常取引の終値ではなく、前日比の相手にならない）。最後の行だけは、最新の値なので残す。
    """
    if market == "us":
        bars = [b for b in bars[:-1] if is_session(date.fromisoformat(b[0]), market)] + bars[-1:]
    if len(bars) < 2:
        return bars
    known = dict(bars)
    out = [bars[0]]
    day, last = date.fromisoformat(bars[0][0]) + timedelta(days=1), date.fromisoformat(bars[-1][0])
    while day < last:
        iso = day.isoformat()
        expected = day.year >= _FIRST_SUPPORTED_YEAR and is_session(day, market)
        if expected or iso in known:
            out.append((iso, known.get(iso)))
        day += timedelta(days=1)
    return out + [bars[-1]]
