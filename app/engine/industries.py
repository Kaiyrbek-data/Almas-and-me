"""Аналитика по журналам металлоцеха и мельницы (листы 3 и 4 дата-пака).

Эталона по этим отраслям нет: цены и тарифы вводит пользователь. Если тариф или цена
не заданы, считаем натуральные показатели (кВт·ч/т, выход, доступность), а ₸ — пропускаем.
"""
from __future__ import annotations

from collections import OrderedDict

from .model import benchmarks, fmt_num, safe_div


def analyze_metal(ent: dict) -> dict:
    data = (ent.get("aux") or {}).get("metal") or {}
    rows = data.get("rows") or []
    bench = benchmarks().get("metal_fabrication", {})
    tariff = (ent.get("tariffs") or {}).get("day")
    econ = ent.get("economics") or {}
    areas = OrderedDict()
    for r in rows:
        a = areas.setdefault(r.get("area") or "—", {"area": r.get("area"), "equipment": r.get("equipment"),
                                                     "power_kw": r.get("power_kw"), "work": 0.0, "idle": 0.0,
                                                     "output": 0.0, "waste": 0.0, "kwh": 0.0, "reasons": []})
        work = float(r.get("work_hours") or 0)
        a["work"] += work
        a["idle"] += float(r.get("idle_hours") or 0)
        a["output"] += float(r.get("output_t") or 0)
        a["waste"] += float(r.get("waste_kg") or 0)
        a["kwh"] += float(r.get("power_kw") or 0) * work
        if r.get("reason") and r["reason"].lower() != "штатно":
            a["reasons"].append(f"{r['date']}: {r['reason']} ({fmt_num(float(r.get('idle_hours') or 0), 1)} ч)")
    days = len({r["date"] for r in rows})
    nodes, findings = [], []
    total_kwh = sum(a["kwh"] for a in areas.values())
    final_output = list(areas.values())[-1]["output"] if areas else 0
    for i, a in enumerate(areas.values()):
        avail = safe_div(a["work"], a["work"] + a["idle"], 1.0)
        waste_frac = safe_div(a["waste"], a["output"] * 1000)
        nodes.append({"id": f"node_{i + 1}", "name": f"{a['area']}: {a['equipment']}", "kind": "generic",
                      "load_pct": avail * 100, "load_basis": f"доступность {fmt_num(a['work'], 1)} из "
                      f"{fmt_num(a['work'] + a['idle'], 1)} ч", "status": "ok", "findings": [],
                      "kwh_per_t": safe_div(a["kwh"], a["output"]), "waste_pct": waste_frac * 100,
                      "power_kw": a["power_kw"], "mode": "manual"})
        norm = bench.get("defect_rate_norm_frac", 0.015)
        if waste_frac > norm:
            excess_kg = a["waste"] - norm * a["output"] * 1000
            loss = excess_kg / 1000 * float(econ.get("raw_cost_per_unit") or 0) if econ.get("raw_cost_per_unit") else None
            findings.append({"id": f"waste_{i}", "node_id": nodes[-1]["id"], "severity": "high",
                             "title": f"{a['area']}: отходы {fmt_num(waste_frac * 100, 2)}% при норме {fmt_num(norm * 100, 1)}%",
                             "loss_kzt": loss, "in_total": loss is not None,
                             "formula": f"({fmt_num(a['waste'])} кг − {fmt_num(norm * 100, 1)}% × {fmt_num(a['output'], 1)} т) × цена металла",
                             "details": "; ".join(a["reasons"]) or "", "action": "Разобрать причины брака на участке, проверить режимы."})
        if avail < 0.85:
            loss = a["idle"] * float(a["power_kw"] or 0) * float(tariff) if tariff else None
            findings.append({"id": f"idle_{i}", "node_id": nodes[-1]["id"], "severity": "high" if avail < 0.8 else "medium",
                             "title": f"{a['area']}: доступность {fmt_num(avail * 100, 0)}% — затор в цепочке",
                             "loss_kzt": None, "in_total": False,
                             "formula": f"{fmt_num(a['idle'], 1)} ч простоя из {fmt_num(a['work'] + a['idle'], 1)} ч",
                             "details": "; ".join(a["reasons"]),
                             "action": "Синхронизировать партии между участками, догружать камеру полностью."})
            if loss:
                findings[-1]["details"] += f" Стоимость удержания камеры в простое ≈ {fmt_num(loss)} ₸."
    kwh_per_t = safe_div(total_kwh, final_output)
    bench_kwh = bench.get("specific_energy_kwh_per_ton")
    if bench_kwh and kwh_per_t > bench_kwh:
        excess = (kwh_per_t - bench_kwh) * final_output
        loss = excess * float(tariff) if tariff else None
        findings.append({"id": "energy", "node_id": None, "severity": "medium",
                         "title": f"Энергоёмкость {fmt_num(kwh_per_t)} кВт·ч/т — выше ориентира {fmt_num(bench_kwh)}",
                         "loss_kzt": loss, "in_total": loss is not None,
                         "formula": f"({fmt_num(kwh_per_t)} − {fmt_num(bench_kwh)}) кВт·ч/т × {fmt_num(final_output, 1)} т × тариф",
                         "details": "Ориентир — условный, из benchmarks_kz.json.",
                         "action": "Сократить работу оборудования вхолостую и неполную загрузку сушильной камеры."})
    for f in findings:
        for n in nodes:
            if n["id"] == f.get("node_id"):
                n["findings"].append(f["id"])
                n["status"] = "warning"
    return _wrap(ent, "metal_fabrication", nodes, findings, days, {
        "output_t": final_output, "kwh_total": total_kwh, "kwh_per_unit": kwh_per_t,
        "kwh_per_unit_benchmark": bench_kwh, "needs_prices": not (tariff and econ.get("raw_cost_per_unit")),
    })


def analyze_mill(ent: dict) -> dict:
    data = (ent.get("aux") or {}).get("mill") or {}
    rows = data.get("rows") or []
    bench = benchmarks().get("flour_mill", {})
    tariff = (ent.get("tariffs") or {}).get("day")
    econ = ent.get("economics") or {}
    norm_yield = bench.get("flour_yield_norm_frac", 0.75)
    bench_kwh = bench.get("specific_energy_kwh_per_ton", 82)
    findings, daily = [], []
    grain = flour = kwh = 0.0
    for r in rows:
        g = float(r.get("grain_t") or 0)
        f = float(r.get("flour_top_t") or 0) + float(r.get("flour_first_t") or 0)
        k = float(r.get("kwh") or 0)
        grain += g
        flour += f
        kwh += k
        y = safe_div(f, g)
        spec = safe_div(k, g)
        daily.append({"date": r["date"], "yield_pct": y * 100, "kwh_per_t": spec})
        if y < norm_yield - 0.002 or spec > bench_kwh * 1.05:
            lost_flour = max(0.0, norm_yield * g - f)
            excess_kwh = max(0.0, k - bench_kwh * g)
            money = None
            if tariff or econ.get("price_per_unit"):
                money = excess_kwh * float(tariff or 0) + lost_flour * float(econ.get("price_per_unit") or 0)
            findings.append({"id": f"day_{r['date']}", "node_id": "node_2_milling", "severity": "high",
                             "title": f"{r['date']}: выход {fmt_num(y * 100, 1)}%, {fmt_num(spec, 1)} кВт·ч/т",
                             "loss_kzt": money, "in_total": money is not None,
                             "formula": f"недобор муки {fmt_num(lost_flour, 2)} т; перерасход {fmt_num(excess_kwh)} кВт·ч",
                             "details": f"Норма выхода {fmt_num(norm_yield * 100)}%, ориентир {fmt_num(bench_kwh)} кВт·ч/т.",
                             "action": "Проверить настройку вальцов и влажность зерна в эту смену."})
    nodes = [{"id": "node_1_cleaning", "name": "Очистка и подготовка зерна", "kind": "generic", "load_pct": None,
              "status": "ok", "findings": [], "mode": "manual"},
             {"id": "node_2_milling", "name": (rows[0].get("line") if rows else None) or "Вальцовая линия",
              "kind": "generic", "load_pct": None, "status": "warning" if findings else "ok",
              "findings": [f["id"] for f in findings], "mode": "manual"},
             {"id": "node_3_packing", "name": "Фасовка и склад", "kind": "packaging", "load_pct": None,
              "status": "ok", "findings": [], "mode": "manual"}]
    return _wrap(ent, "flour_mill", nodes, findings, len(rows), {
        "grain_t": grain, "flour_t": flour, "yield_pct": safe_div(flour, grain) * 100,
        "yield_norm_pct": norm_yield * 100, "kwh_total": kwh, "kwh_per_unit": safe_div(kwh, grain),
        "kwh_per_unit_benchmark": bench_kwh, "daily": daily,
        "needs_prices": not (tariff and econ.get("price_per_unit")),
    })


def _wrap(ent, industry, nodes, findings, days, kpis) -> dict:
    total = sum(f["loss_kzt"] for f in findings if f.get("in_total") and f.get("loss_kzt"))
    plan = [{"priority": i + 1, "finding_id": f["id"], "action": f["action"], "effect_kzt": f.get("loss_kzt"),
             "effect_kind": "₸ за период журнала", "severity": f["severity"], "when": "на этой неделе"}
            for i, f in enumerate(findings)]
    return {
        "enterprise": {"name": ent.get("name"), "industry": industry, "unit": "т",
                       "industry_name": benchmarks().get(industry, {}).get("name")},
        "period": {"days": days, "has_journal": days > 0},
        "kpis": {**kpis, "total_loss": total},
        "nodes": nodes, "bottleneck": min(nodes, key=lambda n: n["load_pct"] or 999)["id"] if any(n.get("load_pct") for n in nodes) else None,
        "findings": findings, "total_loss": total, "plan": plan, "reference_check": [],
        "unit_economics": None, "wear": None, "benchmarks": benchmarks().get(industry, {}), "aux_mode": True,
        "benchmark_table": [], "insights": [], "anomalies": [], "plan_effect": None,
    }


def analyze_any(ent: dict) -> dict:
    from .core import analyze
    ind = ent.get("industry")
    if ind == "metal_fabrication" and (ent.get("aux") or {}).get("metal") and not ent.get("journal"):
        return analyze_metal(ent)
    if ind == "flour_mill" and (ent.get("aux") or {}).get("mill") and not ent.get("journal"):
        return analyze_mill(ent)
    return analyze(ent)
