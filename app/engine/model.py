"""Модель предприятия (dict) и общие хелперы: значения по умолчанию, нормализация единиц."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"

# Пороги аварии по умолчанию (совпадают с iot_emulator.py и паспортами).
DEFAULT_THRESHOLDS = {
    "node_1_bsu": {"max_temp_c": 75.0, "max_vib_mm_s": 5.0, "min_throughput": 13.0},
    "node_2_vibropress": {"max_temp_c": 80.0, "max_vib_mm_s": 4.5, "min_throughput": 105.0},
    "node_3_steam_chamber": {"max_temp_c": 95.0, "max_vib_mm_s": 2.0, "min_throughput": 1.0},
    "node_4_packaging": {"max_temp_c": 50.0, "max_vib_mm_s": 3.0, "min_throughput": 110.0},
}

KIND_LABELS = {
    "raw": "Сырьё",
    "mixer": "Смешивание",
    "press": "Формовка",
    "steam_chamber": "Тепловая обработка",
    "packaging": "Упаковка",
    "warehouse": "Склад / отгрузка",
    "generic": "Участок",
}


@lru_cache(maxsize=1)
def benchmarks() -> dict:
    """Отраслевые ориентиры. Поля *_pct переводятся в доли (2.0 → 0.02) в ключах *_frac."""
    raw = json.loads((DATA_DIR / "benchmarks_kz.json").read_text(encoding="utf-8"))
    out = {}
    for key, ind in raw.get("industries", {}).items():
        item = dict(ind)
        for k, v in ind.items():
            if k.endswith("_pct") and isinstance(v, (int, float)):
                item[k[:-4] + "_frac"] = pct_to_frac(v)
        out[key] = item
    return out


def pct_to_frac(v: float) -> float:
    """Проценты → доля (2.0 → 0.02)."""
    return float(v) / 100.0


def as_fraction(v) -> float | None:
    """Доля брака из любого источника: 0.07 (Excel), 7 / 7.0 (проценты), '7%' / '7,0 %' (строка).

    Правило: строка с % — проценты; число > 1 — проценты; иначе — доля.
    """
    if v is None or v == "":
        return None
    if isinstance(v, str):
        s = v.strip().replace(" ", "").replace(" ", "").replace(",", ".")
        if s.endswith("%"):
            return float(s[:-1]) / 100.0
        v = float(s)
    v = float(v)
    return v / 100.0 if v > 1.0 else v


def shift_starts(schedule: dict) -> list[float]:
    first = float(schedule.get("first_shift_start", 8))
    hours = float(schedule.get("shift_hours", 8))
    n = int(schedule.get("shifts", 2))
    return [first + i * hours for i in range(n)]


def production_hours_per_day(schedule: dict) -> float:
    return float(schedule.get("shifts", 2)) * float(schedule.get("shift_hours", 8))


def safe_div(a: float, b: float, default: float = 0.0) -> float:
    return a / b if b else default


def fmt_num(x: float, digits: int = 0) -> str:
    """1013791 → '1 013 791'; 55.3 → '55,3'."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    if digits == 0 and abs(x - round(x)) < 1e-9:
        s = f"{round(x):,}"
    else:
        s = f"{x:,.{digits}f}".rstrip("0").rstrip(".") if digits else f"{x:,.0f}"
    return s.replace(",", " ").replace(".", ",")


def fmt_kzt(x: float) -> str:
    return f"{fmt_num(round(x, 1), 1)} ₸"


def find_node(ent: dict, kind: str) -> dict | None:
    for n in ent.get("nodes", []):
        if n.get("kind") == kind:
            return n
    return None


def node_thresholds(node: dict) -> dict:
    th = dict(DEFAULT_THRESHOLDS.get(node.get("id", ""), {}))
    th.update({k: v for k, v in (node.get("thresholds") or {}).items() if v is not None})
    return th
