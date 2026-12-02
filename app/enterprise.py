"""Создание предприятия, шаблоны цепочек по отраслям и слияние импортированных данных."""
from __future__ import annotations

import copy
import re

from .engine.model import DEFAULT_THRESHOLDS

TEMPLATES = {
    "concrete_jbi": {
        "product_unit": "м²",
        "nodes": [
            {"id": "node_1_bsu", "name": "Бетоносмесительный узел", "kind": "mixer", "power_kw": 45,
             "capacity_native": 15, "capacity_native_unit": "м³/ч", "units_per_native": 16.6667, "capacity_per_hour": 250},
            {"id": "node_2_vibropress", "name": "Вибропресс формовки", "kind": "press", "power_kw": 30,
             "capacity_per_hour": 120, "maintenance_interval": 500, "motohours": 0},
            {"id": "node_3_steam_chamber", "name": "Камера пропаривания", "kind": "steam_chamber", "power_kw": 60,
             "cycles_per_day": 2, "cycle_hours": 6, "cycle_kwh": 360, "idle_hours_per_day": 0},
            {"id": "node_4_packaging", "name": "Линия упаковки", "kind": "packaging", "power_kw": 5},
        ],
    },
    "metal_fabrication": {
        "product_unit": "т",
        "nodes": [
            {"id": "node_1_cutting", "name": "Резка", "kind": "generic", "power_kw": 35},
            {"id": "node_2_welding", "name": "Сварка", "kind": "generic", "power_kw": 48},
            {"id": "node_3_painting", "name": "Покраска", "kind": "generic", "power_kw": 55},
        ],
    },
    "flour_mill": {
        "product_unit": "т",
        "nodes": [
            {"id": "node_1_cleaning", "name": "Очистка и подготовка зерна", "kind": "generic", "power_kw": 0},
            {"id": "node_2_milling", "name": "Вальцовая линия помола", "kind": "generic", "power_kw": 0},
            {"id": "node_3_packing", "name": "Фасовка и склад", "kind": "packaging", "power_kw": 0},
        ],
    },
}


def slugify(name: str) -> str:
    table = str.maketrans({
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
        "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
        "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "",
        "э": "e", "ю": "yu", "я": "ya", "қ": "k", "ғ": "g", "ү": "u", "ұ": "u", "ө": "o", "ә": "a", "і": "i",
        "ң": "n", "һ": "h",
    })
    s = re.sub(r"(тоо|ао|ип)\s*", "", (name or "").lower())
    s = s.translate(table)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "enterprise"


def blank_enterprise(industry: str = "concrete_jbi", name: str = "Моё предприятие") -> dict:
    tpl = TEMPLATES.get(industry, TEMPLATES["concrete_jbi"])
    nodes = copy.deepcopy(tpl["nodes"])
    for n in nodes:
        n.setdefault("mode", "manual")
        if n["id"] in DEFAULT_THRESHOLDS:
            n.setdefault("thresholds", dict(DEFAULT_THRESHOLDS[n["id"]]))
    return {
        "name": name,
        "slug": slugify(name),
        "industry": industry,
        "product_unit": tpl["product_unit"],
        "schedule": {"shifts": 2, "shift_hours": 8, "days_per_month": 22, "first_shift_start": 8},
        "tariffs": {"day": 40.19, "night": 14.5, "day_start": 7, "day_end": 23},
        "economics": {},
        "nodes": nodes,
        "journal": [],
        "aux": {},
        "reference": None,
        "sources": [],
    }


def merge_import(ent: dict, result: dict, filename: str) -> dict:
    """Вливает распознанные части файла в предприятие. Возвращает обновлённую копию."""
    ent = copy.deepcopy(ent)
    parts = result["parts"]
    has_line_data = "params" in parts or "journal" in parts
    if "params" in parts:
        p = parts["params"]
        ent["industry"] = "concrete_jbi" if ent.get("industry") not in TEMPLATES else ent["industry"]
        ent.setdefault("schedule", {}).update({k: v for k, v in p["schedule"].items() if v is not None})
        ent.setdefault("tariffs", {}).update({k: v for k, v in p["tariffs"].items() if v is not None})
        ent.setdefault("economics", {}).update({k: v for k, v in p["economics"].items() if v is not None})
        if p.get("product_unit"):
            ent["product_unit"] = p["product_unit"]
        if p["nodes"]:
            old = {n["id"]: n for n in ent.get("nodes", [])}
            nodes = []
            for n in p["nodes"]:
                prev = old.get(n["id"], {})
                merged = {**prev, **{k: v for k, v in n.items() if v is not None}}
                merged["mode"] = prev.get("mode", "manual")
                nodes.append(merged)
            ent["nodes"] = nodes
    if parts.get("name") and has_line_data:
        ent["name"] = parts["name"]
        ent["slug"] = slugify(parts["name"])
    if "journal" in parts:
        ent["journal"] = parts["journal"]
    if "reference" in parts:
        ent["reference"] = parts["reference"]
    aux = ent.setdefault("aux", {})
    for key in ("metal", "mill"):
        if key in parts:
            aux[key] = {"name": parts.get(f"{key}_name"), "rows": parts[key]}
    # Файл только с журналом металлоцеха или мельницы — переключаем отрасль пустого предприятия.
    if not has_line_data and not ent.get("journal"):
        if "metal" in parts and "mill" not in parts:
            _switch_aux(ent, "metal_fabrication", parts.get("metal_name"))
        elif "mill" in parts and "metal" not in parts:
            _switch_aux(ent, "flour_mill", parts.get("mill_name"))
    ent.setdefault("sources", []).append({"file": filename, "sheets": result["sheets"]})
    for n in ent.get("nodes", []):
        if n.get("kind") == "steam_chamber" and not n.get("cycle_starts"):
            first = float(ent["schedule"].get("first_shift_start", 8))
            hours = float(ent["schedule"].get("shift_hours", 8))
            n["cycle_starts"] = [first + i * hours for i in range(int(n.get("cycles_per_day") or 2))]
        if n.get("kind") == "press" and n.get("maintenance_interval") and not n.get("diagnostics_at"):
            n["diagnostics_at"] = float(n["maintenance_interval"]) - 20
    return ent


def _switch_aux(ent: dict, industry: str, name: str | None):
    tpl = blank_enterprise(industry, name or ent.get("name"))
    ent["industry"] = industry
    ent["product_unit"] = tpl["product_unit"]
    ent["nodes"] = tpl["nodes"]
    if name:
        ent["name"], ent["slug"] = name, slugify(name)
    if industry == "metal_fabrication":
        rows = ent["aux"]["metal"]["rows"]
        seen, nodes = {}, []
        for r in rows:
            area = r.get("area") or "Участок"
            if area not in seen:
                seen[area] = True
                nodes.append({"id": f"node_{len(nodes) + 1}_{slugify(area)}", "name": f"{area}: {r.get('equipment') or ''}".strip(": "),
                              "kind": "generic", "power_kw": r.get("power_kw"), "mode": "manual", "area": area})
        if nodes:
            ent["nodes"] = nodes
    ent["tariffs"] = {"day": None, "night": None, "day_start": 7, "day_end": 23}
