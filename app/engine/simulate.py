"""Симулятор «Что если?»: мгновенный пересчёт себестоимости, маржи, прибыли и точки безубыточности.

Те же формулы и тарифные зоны, что и в основном расчёте (core.py).
"""
from __future__ import annotations

import math

from .core import analyze, journal_stats, steam_day_cost, steam_layout
from .model import find_node, safe_div
from .tariffs import Tariff, blended_rate

PARAMS = [
    # key, подпись, ед., шаг
    ("raw_cost", "Цена сырья", "₸/ед.", 10),
    ("order_volume", "Объём заказа", "ед./мес", 100),
    ("shifts", "Число смен", "смен", 1),
    ("downtime_hours", "Простои", "ч/сут", 0.5),
    ("defect_pct", "Доля брака", "%", 0.1),
    ("night_cycles", "Циклов пропарки ночью", "шт/сут", 1),
    ("idle_hours", "Холостой прогрев камеры", "ч/сут", 0.25),
    ("price", "Отпускная цена", "₸/ед.", 50),
]


def _context(ent: dict) -> dict:
    a = analyze(ent)
    sched = ent.get("schedule", {})
    econ = ent.get("economics", {})
    js = journal_stats(ent.get("journal", []))
    days = int(sched.get("days_per_month", 22))
    base_shifts = int(sched.get("shifts", 2))
    shift_hours = float(sched.get("shift_hours", 8))
    nominal_day = float(econ.get("nominal_output_per_day") or 0) or safe_div(a["kpis"]["output_fact"], days)
    nominal_day = max(nominal_day, safe_div(a["unit_economics"]["fact"], days))
    rate = safe_div(nominal_day, base_shifts * shift_hours)  # практический темп линии, ед./ч
    fact = a["unit_economics"]["fact"]
    steam = find_node(ent, "steam_chamber")
    main_kwh_per_unit = None
    if js.get("rows") and js.get("kwh_main") is not None:
        main_kwh_per_unit = safe_div(js["kwh_main"], js["fact"])
    else:
        kw = sum(float(n.get("power_kw") or 0) for n in ent.get("nodes", []) if n.get("kind") in ("mixer", "press"))
        main_kwh_per_unit = safe_div(kw, rate)
    others_kw = sum(float(n.get("power_kw") or 0) for n in ent.get("nodes", [])
                    if n.get("kind") in ("packaging", "generic"))
    units_per_cycle = None
    if steam:
        lay = steam_layout(steam, ent)
        units_per_cycle = safe_div(nominal_day, lay["cycles"]) if lay["cycles"] else None
    return {
        "a": a, "days": days, "base_shifts": base_shifts, "shift_hours": shift_hours, "rate": rate,
        "fact": fact, "steam": steam, "main_kwh_per_unit": main_kwh_per_unit, "others_kw": others_kw,
        "units_per_cycle": units_per_cycle, "indirect": a["unit_economics"]["indirect"],
        "payroll": float(econ.get("payroll_month") or 0), "nominal_day": nominal_day,
    }


def baseline_params(ent: dict, ctx: dict | None = None) -> dict:
    ctx = ctx or _context(ent)
    econ = ent.get("economics", {})
    steam = ctx["steam"]
    tariff = Tariff.from_dict(ent.get("tariffs", {}))
    night_now = 0
    idle = 0.0
    if steam:
        lay = steam_layout(steam, ent)
        night_now = sum(1 for s in lay["starts"] if not (tariff.day_start <= s % 24 < tariff.day_end))
        js = journal_stats(ent.get("journal", []))
        idle = safe_div(js["idle_hours"], js["days"]) if js.get("idle_hours") is not None else float(steam.get("idle_hours_per_day") or 0)
    return {
        "raw_cost": float(econ.get("raw_cost_per_unit") or 0),
        "order_volume": ctx["fact"],
        "shifts": ctx["base_shifts"],
        "downtime_hours": 0.0,
        "defect_pct": ctx["a"]["unit_economics"]["defect_rate"] * 100,
        "night_cycles": night_now,
        "idle_hours": idle,
        "price": float(econ.get("price_per_unit") or 0),
    }


def _around(base: float, share: float, step: float) -> list[float]:
    """Диапазон ползунка, в котором базовое значение попадает ровно на шаг."""
    k = math.floor(base * share / step)
    return [base - k * step, base + k * step]


def limits(ent: dict, ctx: dict, base: dict) -> dict:
    max_cycles = int(steam_layout(ctx["steam"], ent)["cycles"]) if ctx["steam"] else 0
    cap3 = ctx["rate"] * 3 * ctx["shift_hours"] * ctx["days"]
    steps = {k: st for k, _, _, st in PARAMS}
    top = max(cap3 * 1.1, base["order_volume"] * 1.2)
    return {
        "raw_cost": _around(base["raw_cost"], 0.5, steps["raw_cost"]),
        "order_volume": [base["order_volume"] - math.floor(base["order_volume"] / 100) * 100,
                         base["order_volume"] + math.floor((top - base["order_volume"]) / 100) * 100],
        "shifts": [1, 3],
        "downtime_hours": [0, 8],
        "defect_pct": [0, 15],
        "night_cycles": [0, max_cycles],
        "idle_hours": [0, 3],
        "price": _around(base["price"], 0.3, steps["price"]),
    }


def _energy_forecast(modeled: float, calibration: tuple[float, float] | None) -> float:
    if calibration is None:
        return modeled
    observed, baseline = calibration
    # Если в базе модель дала ноль, измеренную нагрузку считаем постоянной.
    return modeled * observed / baseline if baseline > 0 else observed + modeled


def _run(ent: dict, ctx: dict, p: dict, calibration: dict | None = None) -> dict:
    tariff = Tariff.from_dict(ent.get("tariffs", {}))
    days, sh = ctx["days"], ctx["shift_hours"]
    shifts = int(max(1, min(3, round(p["shifts"]))))
    first = float(ent.get("schedule", {}).get("first_shift_start", 8))
    starts = [first + i * sh for i in range(shifts)]
    work_h = max(0.0, shifts * sh - float(p["downtime_hours"]))
    line_cap = ctx["rate"] * work_h * days
    steam = ctx["steam"]
    cap = line_cap
    if steam and ctx["units_per_cycle"]:
        lay = steam_layout(steam, ent)
        max_cycles_day = math.floor(24 / lay["cycle_hours"]) if lay["cycle_hours"] else 0
        cap = min(cap, ctx["units_per_cycle"] * max_cycles_day * days)
    output = max(0.0, min(float(p["order_volume"]), cap))
    d = max(0.0, min(0.99, float(p["defect_pct"]) / 100))
    good = output * (1 - d)
    revenue = good * float(p["price"])
    raw = output * float(p["raw_cost"])

    rate_main = (sum(blended_rate(s, sh, tariff) * sh for s in starts) / (sh * len(starts))) if starts else tariff.day
    e_main = output * ctx["main_kwh_per_unit"] * rate_main
    e_other = ctx["others_kw"] * work_h * days * rate_main
    e_steam = 0.0
    cycles = 0
    if steam and ctx["units_per_cycle"]:
        cycles = math.ceil(safe_div(output / days, ctx["units_per_cycle"]) - 1e-9) if output > 0 else 0
        ent_s = {**ent, "schedule": {**ent.get("schedule", {}), "shifts": shifts}}
        sd = steam_day_cost(steam, ent_s, tariff, night_cycles=int(p["night_cycles"]), cycles=cycles,
                            idle_hours=float(p["idle_hours"]))
        e_steam = sd["total"] * days
    calibration = calibration or {}
    e_steam = _energy_forecast(e_steam, calibration.get("steam"))
    energy = _energy_forecast(e_main + e_other, calibration.get("line")) + e_steam
    payroll = ctx["payroll"] * safe_div(shifts, ctx["base_shifts"], 1.0)
    fixed = payroll + ctx["indirect"]
    total = raw + energy + fixed
    profit = revenue - total
    variable = safe_div(raw + energy, output) if output else float(p["raw_cost"])
    contribution = float(p["price"]) * (1 - d) - variable
    be = safe_div(fixed, contribution) if contribution > 0 else None
    return {
        "output": output,
        "capacity": cap,
        "unmet_order": max(0.0, float(p["order_volume"]) - output),
        "good": good,
        "revenue": revenue,
        "raw": raw,
        "energy": energy,
        "energy_steam": e_steam,
        "steam_cycles_per_day": cycles,
        "payroll": payroll,
        "indirect": ctx["indirect"],
        "total_cost": total,
        "cost_per_unit": safe_div(total, output),
        "profit": profit,
        "margin_pct": safe_div(profit, revenue) * 100,
        "break_even_units": be,
        "variable_per_unit": variable,
        "fixed": fixed,
        "price_net": float(p["price"]) * (1 - d),
    }


def simulate(ent: dict, params: dict | None = None) -> dict:
    ctx = _context(ent)
    base_p = baseline_params(ent, ctx)
    p = {**base_p, **{k: float(v) for k, v in (params or {}).items() if k in base_p and v is not None}}
    # Привязываем прогноз к фактической стоимости из журнала по двум группам.
    # При смене графика модель применяет новые тарифы и меняет число циклов.
    model = _run(ent, ctx, base_p)
    actual = ctx["a"]["unit_economics"]
    steam_id = ctx["steam"]["id"] if ctx["steam"] else None
    chamber = sum(row["cost"] for row in actual["energy_by_node"] if steam_id and row.get("id") == steam_id)
    calibration = {"steam": (chamber, model["energy_steam"]),
                   "line": (actual["energy"] - chamber, model["energy"] - model["energy_steam"])}
    base = _run(ent, ctx, base_p, calibration)
    scen = _run(ent, ctx, p, calibration)
    top = max(scen["capacity"], base["capacity"], float(p["order_volume"])) or 1
    curve = []
    for i in range(11):
        v = top * i / 10
        curve.append({
            "volume": v,
            "revenue": v * scen["price_net"],
            "cost": scen["fixed"] + v * scen["variable_per_unit"],
        })
    return {
        "params": p,
        "baseline_params": base_p,
        "limits": limits(ent, ctx, base_p),
        "labels": {k: {"label": lbl, "unit": u, "step": st} for k, lbl, u, st in PARAMS},
        "unit": ent.get("product_unit", "ед."),
        "baseline": base,
        "scenario": scen,
        "delta_profit": scen["profit"] - base["profit"],
        "curve": curve,
        "has_steam": ctx["steam"] is not None,
    }
