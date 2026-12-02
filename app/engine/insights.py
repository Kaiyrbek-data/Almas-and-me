"""Сравнение с отраслевыми ориентирами, узкое место линии и статистический детектор аномалий журнала.

Всё детерминированное: числа отсюда ИИ-советник только пересказывает.
Детектор аномалий не знает про «последние 5 дней» и про эталон: он сам ищет точку,
где поведение показателя меняется (сдвиг среднего, change-point), и одиночные выбросы
(робастный z-score по медиане и MAD).
"""
from __future__ import annotations

import math
from statistics import mean, median

from .model import fmt_num, safe_div

# Пороги значимости детектора.
CP_MIN_SEGMENT = 3       # минимум смен в каждом отрезке до и после сдвига
CP_MIN_SCORE = 3.0       # скачок не меньше 3 «шумов» (σ внутри отрезков)
CP_MIN_REL_JUMP = 0.25   # и не меньше 25% от исходного уровня
OUTLIER_Z = 3.5          # робастный z-score (Iglewicz & Hoaglin)
OUTLIER_MIN_REL = 0.15   # и отклонение больше 15% от медианы


# ------------------------------------------------------------ статистика ---

def changepoint(values: list[float], min_seg: int = CP_MIN_SEGMENT) -> dict | None:
    """Одна точка сдвига среднего: минимум суммы квадратов отклонений двух отрезков."""
    n = len(values)
    if n < 2 * min_seg:
        return None
    best = None
    for k in range(min_seg, n - min_seg + 1):
        left, right = values[:k], values[k:]
        ml, mr = mean(left), mean(right)
        sse = sum((x - ml) ** 2 for x in left) + sum((x - mr) ** 2 for x in right)
        if best is None or sse < best[0] - 1e-12:
            best = (sse, k, ml, mr)
    sse, k, ml, mr = best
    noise = math.sqrt(sse / max(1, n - 2))
    scale = max(noise, abs(ml) * 0.05, 1e-9)  # пол шума: 5% уровня — иначе на «чистых» данных деление на 0
    jump = mr - ml
    return {"index": k, "before": ml, "after": mr, "jump": jump, "score": abs(jump) / scale,
            "rel_jump": safe_div(abs(jump), abs(ml), math.inf)}


def is_significant(cp: dict | None) -> bool:
    return bool(cp) and cp["score"] >= CP_MIN_SCORE and cp["rel_jump"] >= CP_MIN_REL_JUMP


def robust_outliers(values: list[float]) -> list[tuple[int, float]]:
    """Индексы выбросов и их робастный z-score."""
    if len(values) < 5:
        return []
    med = median(values)
    mad = median(abs(x - med) for x in values)
    out = []
    for i, x in enumerate(values):
        dev = abs(x - med)
        if dev <= OUTLIER_MIN_REL * abs(med):
            continue
        z = 0.6745 * dev / mad if mad > 0 else math.inf
        if z >= OUTLIER_Z:
            out.append((i, z))
    return out


def pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx, my = mean(xs), mean(ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    return sxy / math.sqrt(sxx * syy) if sxx > 0 and syy > 0 else None


# ------------------------------------------------------- аномалии журнала ---

def _label(r: dict) -> str:
    return f"{r.get('date')}, {r.get('shift')}"


def journal_anomalies(rows: list[dict], press: dict | None, norm: float) -> list[dict]:
    """Аномалии в сменном журнале. rows — смены в хронологическом порядке."""
    rows = [r for r in rows if float(r.get("fact") or 0) > 0]
    if len(rows) < 2 * CP_MIN_SEGMENT:
        return []
    out: list[dict] = []
    rates = [safe_div(float(r.get("defect") or 0), float(r["fact"])) for r in rows]

    # 1. Сдвиг уровня брака и его связь с износом пресса.
    cp = changepoint(rates)
    if is_significant(cp) and cp["jump"] > 0 and cp["after"] > norm:
        start = rows[cp["index"]]
        moto = start.get("motohours")
        interval = float(press.get("maintenance_interval") or 0) if press else 0.0
        wear_zone = float(press.get("wear_zone_hours") or 100) if press else 100.0
        in_wear = bool(interval and moto is not None and float(moto) >= interval - wear_zone)
        mh = [(float(r["motohours"]), rate) for r, rate in zip(rows, rates) if r.get("motohours") is not None]
        corr = pearson([m for m, _ in mh], [x for _, x in mh]) if len(mh) == len(rows) else None
        text = (f"С {_label(start)} брак вырос с {fmt_num(cp['before'] * 100, 1)}% до {fmt_num(cp['after'] * 100, 1)}% "
                f"и держится {len(rows) - cp['index']} смен подряд — это устойчивый сдвиг, а не разовый выброс.")
        if in_wear:
            text += (f" Сдвиг начался на {fmt_num(float(moto))} моточасах — пресс вошёл в зону износа "
                     f"(последние {fmt_num(wear_zone)} мч до ТО, по паспорту брак растёт до 7–10%).")
        if corr is not None:
            text += f" Корреляция брака с моточасами r = {fmt_num(corr, 2)}."
        notes = sorted({str(r.get("note")) for r in rows[cp["index"]:] if r.get("note")})
        if notes:
            text += f" Мастер отмечает: «{'; '.join(notes)}»."
        out.append({
            "id": "defect_shift", "metric": "defect_rate", "kind": "changepoint",
            "severity": "critical" if cp["after"] > norm * 1.5 else "warning",
            "title": f"Сдвиг уровня брака: {fmt_num(cp['before'] * 100, 1)}% → {fmt_num(cp['after'] * 100, 1)}%",
            "since": _label(start), "before": cp["before"], "after": cp["after"], "score": cp["score"],
            "shifts_after": len(rows) - cp["index"], "motohours_at_start": moto, "in_wear_zone": in_wear,
            "corr_motohours": corr, "text": text,
            "method": "change-point: минимум суммы квадратов двух отрезков, значимость ≥ 3σ и ≥ 25% уровня",
        })

    # 2. Одиночные выбросы удельных показателей смены.
    series = {
        "kwh_main_per_unit": ("Энергия БСУ + пресс на единицу", "кВт·ч/ед.",
                              [safe_div(float(r["kwh_main"]), float(r["fact"])) if r.get("kwh_main") is not None else None for r in rows]),
        "kwh_steam": ("Энергия камеры за смену", "кВт·ч",
                      [float(r["kwh_steam"]) if r.get("kwh_steam") is not None else None for r in rows]),
        "idle_hours": ("Холостой прогрев за смену", "ч",
                       [float(r["idle_hours"]) if r.get("idle_hours") is not None else None for r in rows]),
    }
    for key, (label, unit, vals) in series.items():
        pairs = [(r, v) for r, v in zip(rows, vals) if v is not None]
        if len(pairs) < 5:
            continue
        med = median(v for _, v in pairs)
        for i, z in robust_outliers([v for _, v in pairs]):
            r, v = pairs[i]
            out.append({
                "id": f"{key}_{r.get('date')}_{r.get('shift')}", "metric": key, "kind": "outlier", "severity": "warning",
                "title": f"{label}: выброс {fmt_num(v, 2)} {unit} при медиане {fmt_num(med, 2)}",
                "since": _label(r), "value": v, "median": med, "score": z if math.isfinite(z) else None,
                "text": f"{_label(r)}: {label.lower()} {fmt_num(v, 2)} {unit} против обычных {fmt_num(med, 2)} {unit}. "
                        "Проверьте показания счётчика и режим работы в эту смену.",
                "method": "робастный z-score по медиане и MAD ≥ 3,5 и отклонение > 15%",
            })
    return out


# ------------------------------------------------- ориентиры и узкое место ---

def benchmark_table(kpis: dict, bench: dict, wear: dict | None, econ: dict, idle_kwh: float | None) -> list[dict]:
    """Показатели двойника рядом с ориентирами benchmarks_kz.json."""
    rows = []

    def row(rid, label, ours, ref, unit, status, comment):
        rows.append({"id": rid, "label": label, "ours": ours, "benchmark": ref, "unit": unit,
                     "delta_pct": safe_div(ours - ref, ref) * 100 if ours is not None and ref else None,
                     "status": status, "comment": comment})

    norm, dr, dr5 = kpis.get("defect_norm"), kpis.get("defect_rate"), kpis.get("defect_rate_last5")
    if norm and dr is not None:
        worst = max(dr, dr5 or 0)
        status = "critical" if worst > norm * 1.5 else "warning" if worst > norm else "ok"
        comment = f"за месяц {fmt_num(dr * 100, 1)}%"
        if dr5 is not None:
            comment += f", последние 5 дней {fmt_num(dr5 * 100, 1)}%"
        row("defect", "Доля брака", worst * 100, norm * 100, "%", status, comment)

    kwh, ref = kpis.get("kwh_per_unit"), bench.get("specific_energy_kwh_per_m2")
    if kwh and ref:
        over = safe_div(kwh - ref, ref)
        status = "critical" if over > 0.10 else "warning" if over > 0.02 else "ok"
        comment = "на уровне ориентира" if status == "ok" else f"на {fmt_num(over * 100, 1)}% выше ориентира"
        if idle_kwh and kpis.get("output_fact") and status != "ok":
            clean = safe_div(kpis["kwh_total"] - idle_kwh, kpis["output_fact"])
            comment += f"; без холостого прогрева было бы {fmt_num(clean, 2)}"
        row("energy", "Энергоёмкость, кВт·ч на единицу", kwh, ref, "кВт·ч", status, comment)

    oee, oee_w, target = kpis.get("oee"), kpis.get("oee_last_week"), kpis.get("oee_target")
    if oee is not None and target:
        worst = min(oee, oee_w if oee_w is not None else oee)
        status = "ok" if worst >= target else "warning" if worst >= target - 0.05 else "critical"
        comment = f"за месяц {fmt_num(oee * 100, 1)}%" + (f", последняя неделя {fmt_num(oee_w * 100, 1)}%" if oee_w is not None else "")
        row("oee", "OEE формовочной линии", worst * 100, target * 100, "%", status, comment)

    interval = bench.get("maintenance_interval_motohours")
    if wear and interval:
        remaining = wear["remaining_hours"]
        status = "critical" if remaining <= wear["motohours_per_day"] * 3 else "warning" if wear["in_wear_zone"] else "ok"
        row("maintenance", "Моточасы пресса до ТО", wear["motohours"], float(interval), "мч", status,
            f"осталось {fmt_num(remaining)} мч ≈ {fmt_num(wear['days_left'], 1)} раб. дня")

    salary, ref_salary = econ.get("avg_salary"), bench.get("avg_monthly_salary_kzt")
    if salary and ref_salary:
        dev = safe_div(float(salary) - ref_salary, ref_salary)
        row("salary", "Средний оклад", float(salary), float(ref_salary), "₸",
            "ok" if abs(dev) <= 0.15 else "warning", "в рынке" if abs(dev) <= 0.15 else "заметно отличается от отрасли")
    return rows


def bottleneck_insight(nodes: list[dict], bottleneck: str | None, unit: str, prod_hours_month: float) -> dict | None:
    if not bottleneck:
        return None
    idx, node = next(((i, n) for i, n in enumerate(nodes, 1) if n["id"] == bottleneck), (None, None))
    if not node or node.get("load_pct") is None:
        return None
    others = [n for n in nodes if n["id"] != bottleneck and n.get("load_pct") is not None and n["kind"] != "steam_chamber"]
    rate, cap = node.get("rate"), node.get("capacity")
    reserve = max(0.0, (cap - rate) * prod_hours_month) if rate is not None and cap else None
    text = f"Узел №{idx} «{node['name']}» загружен на {fmt_num(node['load_pct'], 0)}% и ограничивает выпуск всей линии"
    if others:
        text += "; остальные узлы: " + ", ".join(f"«{n['name']}» {fmt_num(n['load_pct'], 0)}%" for n in others)
    text += "."
    if reserve:
        text += f" Резерв узла — {fmt_num(reserve)} {unit} в месяц, но использовать его можно только после ТО."
    return {
        "id": "bottleneck", "severity": "info", "node_id": bottleneck,
        "title": f"Узкое место: узел №{idx} «{node['name']}», загрузка {fmt_num(node['load_pct'], 0)}%",
        "text": text, "load_pct": node["load_pct"], "reserve_units_month": reserve,
        "action": "Планировать выпуск по темпу этого узла; рост заказа выше резерва — через третью смену (см. симулятор).",
    }
