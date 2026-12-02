"""Детерминированный расчётный движок цифрового двойника.

Себестоимость, кВт·ч на единицу, OEE, загрузка узлов, моточасы и потери в ₸ считаются
строгими формулами. LLM получает уже готовые числа и только объясняет их.
"""
from __future__ import annotations

import math
from collections import OrderedDict

from .model import (
    as_fraction, benchmarks, find_node, fmt_kzt, fmt_num, production_hours_per_day,
    safe_div, shift_starts,
)
from .insights import benchmark_table, bottleneck_insight, journal_anomalies
from .tariffs import Tariff, blended_rate, fmt_hour, interval_cost

SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "info": 3}


# ---------------------------------------------------------------- журнал ---

def shift_index(label) -> int:
    """'Смена 2' → 2; 2 → 2; иначе 1."""
    if isinstance(label, (int, float)):
        return max(1, int(label))
    digits = "".join(ch for ch in str(label or "") if ch.isdigit())
    return max(1, int(digits)) if digits else 1


def journal_stats(journal: list[dict]) -> dict:
    rows = [r for r in journal if r.get("fact") is not None]
    if not rows:
        return {"rows": 0}
    rows.sort(key=lambda r: (str(r.get("date")), shift_index(r.get("shift"))))
    days = OrderedDict()
    for r in rows:
        days.setdefault(str(r.get("date")), []).append(r)
    fact = sum(float(r.get("fact") or 0) for r in rows)
    plan = sum(float(r.get("plan") or 0) for r in rows)
    defect = sum(float(r.get("defect") or 0) for r in rows)
    has = lambda key: any(r.get(key) is not None for r in rows)  # noqa: E731
    moto = [float(r["motohours"]) for r in rows if r.get("motohours") is not None]
    moto_per_shift = safe_div(moto[-1] - moto[0], len(moto) - 1) if len(moto) > 1 else None
    return {
        "rows": len(rows),
        "days": len(days),
        "date_from": str(rows[0].get("date")),
        "date_to": str(rows[-1].get("date")),
        "plan": plan,
        "fact": fact,
        "defect": defect,
        "good": fact - defect,
        "defect_rate": safe_div(defect, fact),
        "kwh_main": sum(float(r.get("kwh_main") or 0) for r in rows) if has("kwh_main") else None,
        "kwh_steam": sum(float(r.get("kwh_steam") or 0) for r in rows) if has("kwh_steam") else None,
        "idle_hours": sum(float(r.get("idle_hours") or 0) for r in rows) if has("idle_hours") else None,
        "motohours_last": moto[-1] if moto else None,
        "motohours_per_shift": moto_per_shift,
        "per_day": days,
    }


# ------------------------------------------------------- камера пропаривания ---

def steam_layout(node: dict, ent: dict) -> dict:
    """Текущее расписание циклов и холостого прогрева камеры."""
    sched = ent.get("schedule", {})
    starts = node.get("cycle_starts") or shift_starts(sched)[: int(node.get("cycles_per_day") or 0)]
    cycles = int(node.get("cycles_per_day") or len(starts))
    starts = list(starts)[:cycles]
    while len(starts) < cycles:  # циклов больше, чем указано начал — ставим подряд
        starts.append((starts[-1] + float(node.get("cycle_hours") or 6)) if starts else 8.0)
    return {"cycles": cycles, "starts": starts, "cycle_hours": float(node.get("cycle_hours") or 6)}


def steam_cycle_kw(node: dict) -> float:
    hours = float(node.get("cycle_hours") or 6)
    kwh = node.get("cycle_kwh")
    return float(kwh) / hours if kwh else float(node.get("power_kw") or 0)


def steam_day_cost(node: dict, ent: dict, tariff: Tariff, night_cycles: int | None = None,
                   cycles: int | None = None, idle_hours: float | None = None) -> dict:
    """Стоимость камеры за сутки. night_cycles — сколько циклов поставить с начала ночной зоны."""
    lay = steam_layout(node, ent)
    n = lay["cycles"] if cycles is None else int(cycles)
    ch = lay["cycle_hours"]
    kw = steam_cycle_kw(node)
    starts = list(lay["starts"])
    if night_cycles is not None:
        k = max(0, min(int(night_cycles), n))
        day_starts = [s for s in starts][: n - k]
        while len(day_starts) < n - k:
            day_starts.append(day_starts[-1] + ch if day_starts else 8.0)
        night_starts = [tariff.day_end + i * ch for i in range(k)]
        starts = day_starts + night_starts
    else:
        starts = starts[:n]
        while len(starts) < n:
            starts.append(starts[-1] + ch if starts else 8.0)
    cycles_cost = sum(interval_cost(kw, s, ch, tariff) for s in starts)
    idle = float(node.get("idle_hours_per_day") or 0) if idle_hours is None else float(idle_hours)
    idle_cost = idle_window_cost(float(node.get("power_kw") or 0), idle, ent, tariff)
    return {
        "starts": starts,
        "cycles_cost": cycles_cost,
        "cycles_kwh": kw * ch * len(starts),
        "idle_cost": idle_cost,
        "idle_kwh": float(node.get("power_kw") or 0) * idle,
        "total": cycles_cost + idle_cost,
    }


def idle_window_cost(kw: float, idle_hours_per_day: float, ent: dict, tariff: Tariff) -> float:
    """Холостой прогрев делится поровну и стоит перед началом каждой смены."""
    starts = shift_starts(ent.get("schedule", {}))
    if not starts or idle_hours_per_day <= 0:
        return 0.0
    per = idle_hours_per_day / len(starts)
    return sum(interval_cost(kw, s - per, per, tariff) for s in starts)


# ------------------------------------------------------------- энергия ---

def energy_month(ent: dict, js: dict, tariff: Tariff) -> dict:
    """Энергия и её стоимость за месяц по узлам. Берём журнал, где он есть, иначе паспорт × график."""
    sched = ent.get("schedule", {})
    days = int(sched.get("days_per_month", 22))
    hours = float(sched.get("shift_hours", 8))
    starts = shift_starts(sched)
    prod_rate = sum(blended_rate(s, hours, tariff) * hours for s in starts) / max(1e-9, hours * len(starts))
    by_node, kwh_total, cost_total = [], 0.0, 0.0
    journal_main_done = False
    journal_steam = find_node(ent, "steam_chamber")
    for node in ent.get("nodes", []):
        kind = node.get("kind")
        kw = float(node.get("power_kw") or 0)
        if kind in ("raw", "warehouse"):
            continue
        if kind in ("mixer", "press") and js.get("kwh_main") is not None:
            if journal_main_done:
                continue  # колонка журнала уже покрывает БСУ + пресс вместе
            journal_main_done = True
            cost = 0.0
            for rows in js["per_day"].values():
                for r in rows:
                    i = shift_index(r.get("shift")) - 1
                    s = starts[i] if i < len(starts) else starts[-1]
                    cost += float(r.get("kwh_main") or 0) * blended_rate(s, hours, tariff)
            names = [n.get("name") for n in ent["nodes"] if n.get("kind") in ("mixer", "press")]
            kwh = js["kwh_main"]
            by_node.append({"kind": "main", "node": " + ".join(names), "kwh": kwh, "cost": cost, "source": "журнал"})
        elif kind == "steam_chamber":
            d = steam_day_cost(node, ent, tariff)
            kwh = (d["cycles_kwh"] + d["idle_kwh"]) * days
            cost = d["total"] * days
            source = "паспорт × график"
            if node is journal_steam and js.get("kwh_steam") is not None:
                # Показание смены включает циклы и прогрев. Подменяем только
                # измеренные смены; для пропусков сохраняем паспортную оценку.
                layout = steam_layout(node, ent)
                shift_kwh = [d["idle_kwh"] / len(starts) for _ in starts]
                idle_h = float(node.get("idle_hours_per_day") or 0) / len(starts)
                shift_cost = [interval_cost(kw, s - idle_h, idle_h, tariff) for s in starts]
                for s in layout["starts"]:
                    i = min(int(((s - starts[0]) % 24) / hours), len(starts) - 1)
                    power = steam_cycle_kw(node)
                    shift_kwh[i] += power * layout["cycle_hours"]
                    shift_cost[i] += interval_cost(power, s, layout["cycle_hours"], tariff)
                measured = [0] * len(starts)
                kwh = cost = 0.0
                for rows in js["per_day"].values():
                    for r in rows:
                        reading = r.get("kwh_steam")
                        if reading is None:
                            continue
                        i = min(shift_index(r["shift"]) - 1, len(starts) - 1)
                        rate = safe_div(shift_cost[i], shift_kwh[i], blended_rate(starts[i], hours, tariff))
                        kwh += reading
                        cost += reading * rate
                        measured[i] += 1
                missing = [max(0, days - count) for count in measured]
                kwh += sum(count * amount for count, amount in zip(missing, shift_kwh))
                cost += sum(count * amount for count, amount in zip(missing, shift_cost))
                source = "журнал + паспорт" if any(missing) else "журнал"
            by_node.append({"id": node["id"], "node": node.get("name"), "kwh": kwh, "cost": cost, "source": source})
        else:
            kwh = kw * hours * len(starts) * days
            cost = kwh * prod_rate
            by_node.append({"node": node.get("name"), "kwh": kwh, "cost": cost, "source": "паспорт × график"})
        kwh_total += kwh
        cost_total += cost
    return {"kwh": kwh_total, "cost": cost_total, "by_node": by_node}


# --------------------------------------------------------- прогноз ТО ---

def maintenance_due(js: dict, remaining: float, per_shift: float, shifts: int, days_per_month: int) -> dict:
    """Календарная дата, когда пресс дойдёт до интервала ТО, если работать по графику после конца журнала.

    Выходные пропускаем, если по графику ≤ 23 рабочих дней в месяц (пятидневка).
    """
    from datetime import date, timedelta

    try:
        cur = date.fromisoformat(str(js["date_to"]))
    except (TypeError, ValueError):
        return {}
    if remaining <= 0 or per_shift <= 0 or shifts <= 0:
        return {}
    last_rows = list(js["per_day"].values())[-1]
    shift = max(shift_index(r.get("shift")) for r in last_rows)
    five_day = days_per_month <= 23
    free_days, left = [], remaining
    while True:
        shift += 1
        if shift > shifts:
            shift, cur = 1, cur + timedelta(days=1)
            while five_day and cur.weekday() >= 5:
                free_days.append(cur)
                cur += timedelta(days=1)
        left -= per_shift
        if left <= 1e-9:
            break
    shifts_left = remaining / per_shift
    text = (f"По графику {fmt_num(remaining)} мч закончатся в {shift}-й смене {cur.isoformat()} "
            f"(через {fmt_num(shifts_left, 1)} смены после конца журнала).")
    if free_days:
        window = f"в выходные {free_days[0].strftime('%d.%m')}–{free_days[-1].strftime('%d.%m')} или до {shift}-й смены {cur.strftime('%d.%m')}"
    else:
        window = f"не позднее {shift}-й смены {cur.strftime('%d.%m.%Y')}"
    return {"due_date": cur.isoformat(), "due_shift": shift, "shifts_left": shifts_left,
            "free_days": [d.isoformat() for d in free_days], "due_text": text, "due_window": window}


# ------------------------------------------------------------- анализ ---

def analyze(ent: dict) -> dict:
    """Полный расчёт двойника для производственной цепочки (ЖБИ и аналогичные линии)."""
    industry = ent.get("industry", "concrete_jbi")
    bench = benchmarks().get(industry, {})
    sched = ent.get("schedule", {})
    econ = ent.get("economics", {})
    tariff = Tariff.from_dict(ent.get("tariffs", {}))
    days = int(sched.get("days_per_month", 22))
    shifts = int(sched.get("shifts", 2))
    shift_hours = float(sched.get("shift_hours", 8))
    unit = ent.get("product_unit", "м²")
    js = journal_stats(ent.get("journal", []))
    has_journal = js.get("rows", 0) > 0

    norm = as_fraction(econ.get("defect_norm"))
    if norm is None:
        norm = bench.get("defect_rate_norm_frac", 0.02)
    raw_cost = float(econ.get("raw_cost_per_unit") or 0)
    price = float(econ.get("price_per_unit") or 0)
    payroll = float(econ.get("payroll_month") or 0)
    nominal_day = float(econ.get("nominal_output_per_day") or 0)
    nominal_month = nominal_day * days

    press = find_node(ent, "press")
    steam = find_node(ent, "steam_chamber")
    findings: list[dict] = []

    # 1. Сверхнормативный брак -------------------------------------------------
    if has_journal:
        bad_rows = []
        excess_units = 0.0
        for rows in js["per_day"].values():
            for r in rows:
                fact = float(r.get("fact") or 0)
                ex = float(r.get("defect") or 0) - norm * fact
                if ex > 1e-6:
                    excess_units += ex
                    bad_rows.append(r)
        if bad_rows:
            loss = excess_units * raw_cost
            last_rate = safe_div(sum(float(r["defect"]) for r in bad_rows), sum(float(r["fact"]) for r in bad_rows))
            same = len({(r.get("defect"), r.get("fact")) for r in bad_rows}) == 1
            if same:
                r0 = bad_rows[0]
                formula = (f"{len(bad_rows)} смен × ({fmt_num(float(r0['defect']), 1)} − {fmt_num(norm * 100, 1)}% × "
                           f"{fmt_num(float(r0['fact']))}) {unit} = {fmt_num(excess_units, 1)} {unit} × "
                           f"{fmt_num(raw_cost)} ₸/{unit}")
            else:
                formula = (f"Σ по {len(bad_rows)} сменам (брак − {fmt_num(norm * 100, 1)}% × выпуск) = "
                           f"{fmt_num(excess_units, 1)} {unit} × {fmt_num(raw_cost)} ₸/{unit}")
            projection = max(0.0, last_rate - norm) * (nominal_month or js["fact"]) * raw_cost
            notes = sorted({str(r.get("note")) for r in bad_rows if r.get("note")})
            findings.append({
                "id": "defect",
                "title": f"Сверхнормативный брак: {fmt_num(last_rate * 100, 1)}% вместо {fmt_num(norm * 100, 1)}%",
                "node_id": press.get("id") if press else None,
                "severity": "critical",
                "loss_kzt": loss,
                "in_total": True,
                "formula": formula,
                "period": f"{bad_rows[0].get('date')} — {bad_rows[-1].get('date')}",
                "details": (f"Сырьё в браке теряется на 100%. Если брак {fmt_num(last_rate * 100, 1)}% сохранится "
                            f"весь месяц, потери вырастут до {fmt_kzt(projection)}."
                            + (f" Замечания мастера: «{'; '.join(notes)}»." if notes else "")),
                "action": "Срочное ТО вибропресса: диагностика матрицы и пуансона, замена уплотнителей.",
                "projection_kzt": projection,
            })

    # 2. Холостой прогрев камеры -------------------------------------------------
    if steam and float(steam.get("power_kw") or 0) > 0:
        kw = float(steam["power_kw"])
        idle_total = js.get("idle_hours") if has_journal else None
        idle_per_day = safe_div(idle_total, js["days"]) if idle_total is not None else float(steam.get("idle_hours_per_day") or 0)
        if idle_per_day > 0:
            rate = safe_div(idle_window_cost(kw, idle_per_day, ent, tariff), kw * idle_per_day, tariff.day)
            loss = idle_per_day * days * kw * rate
            findings.append({
                "id": "idle",
                "title": f"Холостой прогрев камеры: {fmt_num(idle_per_day, 2)} ч/сут без продукции",
                "node_id": steam.get("id"),
                "severity": "high",
                "loss_kzt": loss,
                "in_total": True,
                "formula": f"{fmt_num(idle_per_day, 2)} ч/сут × {days} дн × {fmt_num(kw)} кВт × {fmt_num(rate, 2)} ₸/кВт·ч",
                "details": "По паспорту КП-60 при непрерывном графике предварительный разогрев не требуется; "
                           "любой прогрев без загрузки — непроизводительная потеря энергии.",
                "action": "Ввести регламент: загрузка камеры сразу после формовки, без прогрева вхолостую.",
            })

    # 3. Перенос цикла пропаривания в ночную зону ----------------------------------
    if steam and tariff.day > tariff.night:
        lay = steam_layout(steam, ent)
        fit = int(tariff.night_window_hours // lay["cycle_hours"]) if lay["cycle_hours"] else 0
        cur = steam_day_cost(steam, ent, tariff, idle_hours=0)
        best = steam_day_cost(steam, ent, tariff, night_cycles=min(fit, lay["cycles"]), idle_hours=0)
        saving_day = cur["cycles_cost"] - best["cycles_cost"]
        if saving_day > 1:
            moved = min(fit, lay["cycles"])
            kw = steam_cycle_kw(steam)
            findings.append({
                "id": "night_shift",
                "title": f"{moved} цикл(а) пропаривания можно перенести на ночной тариф",
                "node_id": steam.get("id"),
                "severity": "high",
                "loss_kzt": saving_day * days,
                "in_total": True,
                "formula": (f"{fmt_num(lay['cycle_hours'] * moved, 1)} ч/сут × {days} дн × {fmt_num(kw)} кВт × "
                            f"({fmt_num(tariff.day, 2)} − {fmt_num(tariff.night, 2)}) ₸/кВт·ч"),
                "details": (f"Сейчас циклы стартуют в {', '.join(fmt_hour(s) for s in lay['starts'])} — в дневной зоне "
                            f"{fmt_hour(tariff.day_start)}–{fmt_hour(tariff.day_end)}. Ночное окно "
                            f"{fmt_num(tariff.night_window_hours)} ч вмещает {fit} цикл(а) по {fmt_num(lay['cycle_hours'])} ч."),
                "action": (f"Запускать {moved} цикл(а) в {fmt_hour(tariff.day_end)} (ночная зона), "
                           "формовку под него завершать во 2-й смене."),
            })

    # 4. Износ вибропресса (справочно, не входит в итог) ----------------------------
    wear = None
    if press:
        interval = float(press.get("maintenance_interval") or 0)
        moto = js.get("motohours_last") if has_journal and js.get("motohours_last") is not None else press.get("motohours")
        moto = float(moto) if moto is not None else None
        if interval and moto is not None:
            per_shift = js.get("motohours_per_shift") or shift_hours
            per_day = per_shift * shifts
            remaining = interval - moto
            diag_at = float(press.get("diagnostics_at") or (interval - 20))
            wear_zone = float(press.get("wear_zone_hours") or 100)
            wear = {
                "node_id": press.get("id"),
                "motohours": moto,
                "interval": interval,
                "remaining_hours": remaining,
                "motohours_per_day": per_day,
                "days_left": safe_div(remaining, per_day),
                "diagnostics_at": diag_at,
                "in_wear_zone": moto >= interval - wear_zone,
                "load_pct": safe_div(moto, interval) * 100,
            }
            if has_journal:
                wear.update(maintenance_due(js, remaining, per_shift, shifts, days))
            if moto >= diag_at or remaining <= per_day * 3:
                repair = float(econ.get("unplanned_repair_cost") or 0)
                down_days = float(econ.get("repair_downtime_days") or 2)
                findings.append({
                    "id": "wear",
                    "title": f"Вибропресс: {fmt_num(moto)} из {fmt_num(interval)} моточасов до ТО",
                    "node_id": press.get("id"),
                    "severity": "critical",
                    "loss_kzt": repair,
                    "in_total": False,
                    "formula": f"Разовый ущерб от внепланового ремонта при пропуске ТО (+{fmt_num(down_days)} дн простоя)",
                    "details": (f"Осталось {fmt_num(remaining)} моточасов ≈ {fmt_num(safe_div(remaining, per_day), 1)} "
                                f"рабочего дня при {fmt_num(per_day)} мч/сут. Диагностика обязательна с "
                                f"{fmt_num(diag_at)} мч; последние {fmt_num(wear_zone)} мч до ТО — зона роста брака до 7–10%."
                                + (f" {wear['due_text']}" if wear.get("due_text") else "")),
                    "action": (f"Провести ТО-1 до {fmt_num(interval)} мч: {wear['due_window']}." if wear.get("due_window")
                               else f"Остановить пресс на ТО-1 до достижения {fmt_num(interval)} мч (в ближайшую смену)."),
                })

    findings.sort(key=lambda f: (SEVERITY_ORDER.get(f["severity"], 9), -(f.get("loss_kzt") or 0)))
    total_loss = sum(f["loss_kzt"] for f in findings if f.get("in_total"))

    # Энергия, OEE, загрузка, юнит-экономика ----------------------------------------
    energy = energy_month(ent, js, tariff)
    fact = js["fact"] if has_journal else nominal_month
    defect_units = js["defect"] if has_journal else fact * norm
    good = fact - defect_units
    raw_total = fact * raw_cost
    prod_hours_month = production_hours_per_day(sched) * days
    nominal_cap_total = 0.0
    if press and press.get("capacity_per_hour"):
        nominal_cap_total = float(press["capacity_per_hour"]) * (js["rows"] * shift_hours if has_journal else prod_hours_month)
    downtime = float(econ.get("downtime_hours_month") or 0)
    planned_time = js["rows"] * shift_hours if has_journal else prod_hours_month
    availability = safe_div(planned_time - downtime, planned_time, 1.0)
    performance = safe_div(fact, nominal_cap_total * availability) if nominal_cap_total else None
    quality = safe_div(good, fact, 1.0)
    oee = availability * performance * quality if performance is not None else None

    oee_last = None
    if has_journal and press and press.get("capacity_per_hour"):
        last_days = list(js["per_day"].values())[-5:]
        lr = [r for rows in last_days for r in rows]
        lf = sum(float(r["fact"]) for r in lr)
        ld = sum(float(r.get("defect") or 0) for r in lr)
        oee_last = safe_div(lf, float(press["capacity_per_hour"]) * shift_hours * len(lr)) * safe_div(lf - ld, lf, 1.0)

    planned_cost = float(econ.get("planned_cost_per_unit") or 0)
    if planned_cost and nominal_month:
        energy_nominal = energy_month(ent, {}, tariff)["cost"]
        indirect = max(0.0, planned_cost * nominal_month - raw_cost * nominal_month - energy_nominal - payroll)
    else:
        indirect = float(econ.get("indirect_month") or 0)
    total_cost = raw_total + energy["cost"] + payroll + indirect
    revenue = good * price
    profit = revenue - total_cost
    variable_per_unit = raw_cost + safe_div(energy["cost"], fact)
    defect_rate = safe_div(defect_units, fact)
    contribution = price * (1 - defect_rate) - variable_per_unit
    break_even = safe_div(payroll + indirect, contribution) if contribution > 0 else None

    unit_econ = {
        "unit": unit,
        "fact": fact,
        "good": good,
        "defect_units": defect_units,
        "defect_rate": defect_rate,
        "revenue": revenue,
        "raw": raw_total,
        "energy": energy["cost"],
        "payroll": payroll,
        "indirect": indirect,
        "total_cost": total_cost,
        "cost_per_unit": safe_div(total_cost, fact),
        "cost_per_good_unit": safe_div(total_cost, good),
        "planned_cost_per_unit": planned_cost or None,
        "price": price,
        "profit": profit,
        "margin_pct": safe_div(profit, revenue) * 100,
        "break_even_units": break_even,
        "energy_by_node": energy["by_node"],
    }

    kwh_per_unit = safe_div(energy["kwh"], fact)
    bench_kwh = bench.get("specific_energy_kwh_per_m2")
    actual_rate = safe_div(fact, js["rows"] * shift_hours) if has_journal else safe_div(nominal_day, production_hours_per_day(sched))

    # Загрузка узлов ---------------------------------------------------------------
    nodes_out = []
    for node in ent.get("nodes", []):
        kind = node.get("kind")
        load, basis, rate = None, None, None
        cap = node.get("capacity_per_hour")
        if kind == "steam_chamber":
            lay = steam_layout(node, ent)
            load = safe_div(lay["cycles"] * lay["cycle_hours"] + float(node.get("idle_hours_per_day") or 0), 24) * 100
            basis = f"{lay['cycles']} цикла × {fmt_num(lay['cycle_hours'])} ч + прогрев из 24 ч"
        elif cap and kind not in ("raw", "warehouse"):
            load = safe_div(actual_rate, float(cap)) * 100
            basis = f"{fmt_num(actual_rate, 1)} из {fmt_num(float(cap), 1)} {unit}/ч"
            rate = actual_rate
        node_findings = [f for f in findings if f.get("node_id") == node.get("id")]
        status = "ok"
        if any(f["severity"] == "critical" for f in node_findings):
            status = "critical"
        elif node_findings:
            status = "warning"
        nodes_out.append({
            "id": node.get("id"),
            "name": node.get("name"),
            "kind": kind,
            "mode": node.get("mode", "manual"),
            "power_kw": node.get("power_kw"),
            "load_pct": load,
            "load_basis": basis,
            "rate": rate,
            "capacity": float(cap) if cap else None,
            "status": status,
            "findings": [f["id"] for f in node_findings],
        })
    loads = [n for n in nodes_out if n["load_pct"] is not None and n["kind"] not in ("steam_chamber",)]
    bottleneck = max(loads, key=lambda n: n["load_pct"])["id"] if loads else None

    defect_last5 = None
    if has_journal:
        lr = [r for rows in list(js["per_day"].values())[-5:] for r in rows]
        defect_last5 = safe_div(sum(float(r.get("defect") or 0) for r in lr), sum(float(r["fact"]) for r in lr))

    kpis = {
        "defect_rate_last5": defect_last5,
        "output_fact": fact,
        "output_plan": js.get("plan") if has_journal else nominal_month,
        "good": good,
        "defect_rate": defect_rate,
        "defect_norm": norm,
        "kwh_total": energy["kwh"],
        "kwh_per_unit": kwh_per_unit,
        "kwh_per_unit_benchmark": bench_kwh,
        "energy_cost": energy["cost"],
        "oee": oee,
        "oee_last_week": oee_last,
        "oee_target": bench.get("target_oee_frac"),
        "availability": availability,
        "performance": performance,
        "quality": quality,
        "cost_per_unit": unit_econ["cost_per_unit"],
        "planned_cost_per_unit": planned_cost or None,
        "profit": profit,
        "total_loss": total_loss,
    }

    # Аномалии журнала, ориентиры, узкое место (информация, в итог потерь не входит) ------
    journal_rows = [r for rows in js["per_day"].values() for r in rows] if has_journal else []
    anomalies = journal_anomalies(journal_rows, press, norm)
    shift_cp = next((x for x in anomalies if x["id"] == "defect_shift"), None)
    defect_f = next((f for f in findings if f["id"] == "defect"), None)
    if shift_cp and defect_f:
        defect_f["details"] += (f" Детектор аномалий независимо нашёл сдвиг уровня брака с {shift_cp['since']}"
                                + (" — в зоне износа пресса." if shift_cp["in_wear_zone"] else "."))
    idle_kwh = None
    if steam:
        steam_kw = float(steam.get("power_kw") or 0)
        idle_kwh = (js["idle_hours"] * steam_kw if has_journal and js.get("idle_hours") is not None
                    else float(steam.get("idle_hours_per_day") or 0) * days * steam_kw)
    bench_rows = benchmark_table(kpis, bench, wear, econ, idle_kwh)
    insights = [i for i in [bottleneck_insight(nodes_out, bottleneck, unit, prod_hours_month)] if i]
    for b in bench_rows:
        if b["status"] == "ok" or b["id"] not in ("energy", "oee"):
            continue  # брак и ТО уже разобраны в находках выше
        if b["id"] == "energy":
            insights.append({
                "id": "energy", "severity": "medium", "node_id": None,
                "title": f"Энергоёмкость {fmt_num(b['ours'], 2)} кВт·ч/{unit} выше ориентира {fmt_num(b['benchmark'], 2)}",
                "text": f"Факт {fmt_num(b['ours'], 2)} против ориентира {fmt_num(b['benchmark'], 2)} кВт·ч/{unit}: {b['comment']}.",
                "action": "Убрать холостой прогрев камеры и контролировать кВт·ч на единицу по сменам.",
            })
        else:
            insights.append({
                "id": "oee", "severity": "medium", "node_id": press.get("id") if press else None,
                "title": f"OEE ниже цели {fmt_num(b['benchmark'], 0)}%: {b['comment']}",
                "text": "Доступность и темп в норме, OEE тянет вниз качество: брак вырос, пока пресс изнашивается.",
                "action": "После ТО пресса вернуть брак к норме — OEE вернётся к уровню начала месяца.",
            })

    # Эффект плана двойника: показатели «сейчас → после плана» (только строгие формулы) ----------
    plan_effect = None
    if has_journal and total_loss > 0:
        loss_of = {f["id"]: f["loss_kzt"] for f in findings}
        energy_saving = loss_of.get("idle", 0.0) + loss_of.get("night_shift", 0.0)
        good_after = fact * (1 - norm)
        rows = [{"label": "Брак, последние 5 дней", "before": (defect_last5 or defect_rate) * 100, "after": norm * 100,
                 "unit": "%", "lower_is_better": True}]
        if fact and idle_kwh is not None:
            rows.append({"label": f"Энергоёмкость, кВт·ч/{unit}", "before": kwh_per_unit,
                         "after": safe_div(energy["kwh"] - idle_kwh, fact), "unit": "кВт·ч", "lower_is_better": True})
        rows.append({"label": "Электроэнергия в месяц", "before": energy["cost"], "after": energy["cost"] - energy_saving,
                     "unit": "₸", "lower_is_better": True})
        if oee_last is not None and press and press.get("capacity_per_hour"):
            lr = [r for rows_ in list(js["per_day"].values())[-5:] for r in rows_]
            perf_last = safe_div(sum(float(r["fact"]) for r in lr), float(press["capacity_per_hour"]) * shift_hours * len(lr))
            rows.append({"label": "OEE, последняя неделя", "before": oee_last * 100, "after": perf_last * (1 - norm) * 100,
                         "unit": "%", "lower_is_better": False})
        rows.append({"label": f"Себестоимость 1 {unit} годной", "before": safe_div(total_cost, good),
                     "after": safe_div(total_cost - energy_saving, good_after), "unit": "₸", "lower_is_better": True})
        one_off = next((f["loss_kzt"] for f in findings if f["id"] == "wear"), None)
        plan_effect = {"monthly_kzt": total_loss, "annual_kzt": total_loss * 12, "one_off_kzt": one_off, "rows": rows,
                       "note": "Экономия считается теми же формулами, что и потери; разовый ущерб от аварии — отдельно."}

    plan = [{
        "priority": i + 1,
        "finding_id": f["id"],
        "action": f["action"],
        "effect_kzt": f["loss_kzt"],
        "effect_kind": "предотвращение разового ущерба" if not f.get("in_total") else "₸ в месяц",
        "severity": f["severity"],
        "when": {"critical": "сегодня", "high": "на этой неделе"}.get(f["severity"], "в течение месяца"),
    } for i, f in enumerate(findings)]

    return {
        "enterprise": {"name": ent.get("name"), "industry": industry, "unit": unit,
                       "industry_name": bench.get("name")},
        "period": {"days": js.get("days") or days, "from": js.get("date_from"), "to": js.get("date_to"),
                   "shifts": js.get("rows", 0), "has_journal": has_journal},
        "kpis": kpis,
        "nodes": nodes_out,
        "bottleneck": bottleneck,
        "findings": findings,
        "total_loss": total_loss,
        "unit_economics": unit_econ,
        "wear": wear,
        "plan": plan,
        "reference_check": reference_check(ent.get("reference"), findings, total_loss),
        "benchmarks": bench,
        "benchmark_table": bench_rows,
        "insights": insights,
        "anomalies": anomalies,
        "plan_effect": plan_effect,
        "tariff": {"day": tariff.day, "night": tariff.night, "day_start": tariff.day_start, "day_end": tariff.day_end},
    }


def reference_check(reference: dict | None, findings: list[dict], total: float) -> list[dict]:
    """Сверка с эталоном (лист 5 дата-пака), допуск ±5%."""
    if not reference:
        return []
    ours = {f["id"]: f["loss_kzt"] for f in findings}
    ours["total"] = total
    labels = {"defect": "Сверхнормативный брак", "idle": "Холостой прогрев камеры",
              "night_shift": "Перенос цикла на ночной тариф", "total": "Итого измеримые потери в месяц",
              "wear": "Справочно: авария вибропресса"}
    out = []
    for key in ("defect", "idle", "night_shift", "total", "wear"):
        if key not in reference or reference[key] is None:
            continue
        ref = float(reference[key])
        val = ours.get(key)
        dev = safe_div((val - ref), ref) * 100 if val is not None else None
        out.append({"id": key, "label": labels[key], "reference": ref, "ours": val,
                    "deviation_pct": dev, "ok": dev is not None and abs(dev) <= 5.0})
    return out


def round_floats(obj, nd: int = 4):
    if isinstance(obj, float):
        return None if math.isnan(obj) or math.isinf(obj) else round(obj, nd)
    if isinstance(obj, dict):
        return {k: round_floats(v, nd) for k, v in obj.items() if k != "per_day"}
    if isinstance(obj, list):
        return [round_floats(v, nd) for v in obj]
    return obj
