"""Двухзонный тариф на электроэнергию: точное разнесение часов работы по зонам.

Все функции детерминированные: никакой LLM в расчёте денег.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Tariff:
    day: float          # ₸/кВт·ч в дневной зоне
    night: float        # ₸/кВт·ч в ночной зоне
    day_start: float = 7.0   # начало дневной зоны, ч
    day_end: float = 23.0    # конец дневной зоны, ч

    @classmethod
    def from_dict(cls, d: dict) -> "Tariff":
        return cls(
            day=float(d.get("day", 0)),
            night=float(d.get("night", d.get("day", 0))),
            day_start=float(d.get("day_start", 7)),
            day_end=float(d.get("day_end", 23)),
        )

    @property
    def night_window_hours(self) -> float:
        return 24.0 - (self.day_end - self.day_start)


def zone_hours(start: float, duration: float, t: Tariff) -> tuple[float, float]:
    """Сколько часов интервала [start, start+duration) приходится на день и на ночь.

    start — час суток (может быть > 24, например 23 + 6 = 29 → 05:00 следующих суток).
    """
    if duration <= 0:
        return 0.0, 0.0
    cur, end = float(start), float(start) + float(duration)
    day = night = 0.0
    while cur < end - 1e-9:
        base = cur - (cur % 24)
        h = cur % 24
        if t.day_start <= h < t.day_end:
            boundary, is_day = base + t.day_end, True
        elif h < t.day_start:
            boundary, is_day = base + t.day_start, False
        else:
            boundary, is_day = base + 24 + t.day_start, False
        seg = min(end, boundary) - cur
        if is_day:
            day += seg
        else:
            night += seg
        cur += seg
    return day, night


def interval_cost(kw: float, start: float, duration: float, t: Tariff) -> float:
    """Стоимость работы нагрузки kw на интервале, ₸."""
    d, n = zone_hours(start, duration, t)
    return kw * (d * t.day + n * t.night)


def blended_rate(start: float, duration: float, t: Tariff) -> float:
    """Средневзвешенный тариф на интервале, ₸/кВт·ч."""
    d, n = zone_hours(start, duration, t)
    total = d + n
    return (d * t.day + n * t.night) / total if total else t.day


def fmt_hour(h: float) -> str:
    h = h % 24
    hh = int(h)
    mm = int(round((h - hh) * 60))
    if mm == 60:
        hh, mm = (hh + 1) % 24, 0
    return f"{hh:02d}:{mm:02d}"
