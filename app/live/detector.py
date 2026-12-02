"""Pro-режим: приём телеметрии, детектор аварий по порогам паспорта, встроенный эмулятор потока."""
from __future__ import annotations

import asyncio
import random
import time
from collections import defaultdict, deque
from datetime import datetime, timezone

from .. import storage
from ..engine.model import fmt_num, node_thresholds, safe_div

METRIC_LABELS = {
    "power_kw": ("Мощность", "кВт"),
    "temperature_c": ("Температура", "°C"),
    "vibration_mm_s": ("Вибрация", "мм/с"),
    "throughput_per_hour": ("Производительность", "ед./ч"),
    "motohours_total": ("Моточасы", "мч"),
    "defect_rate_pct": ("Брак", "%"),
}

EVENTS: dict[int, deque] = defaultdict(lambda: deque(maxlen=60))
NODE_STATE: dict[int, dict] = defaultdict(dict)
EMULATORS: dict[int, asyncio.Task] = {}


class TelemetryError(ValueError):
    pass


def validate_payload(p) -> dict:
    if not isinstance(p, dict):
        raise TelemetryError("Ожидается JSON-объект.")
    node_id = p.get("node_id")
    if not node_id or not isinstance(node_id, str):
        raise TelemetryError("Поле node_id обязательно (например, node_2_vibropress).")
    metrics = p.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        raise TelemetryError("Поле metrics должно быть объектом с числовыми показателями.")
    clean = {}
    for k, v in metrics.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            try:
                v = float(str(v).replace(",", "."))
            except ValueError:
                raise TelemetryError(f"Показатель {k} должен быть числом, получено: {v!r}.") from None
        clean[k] = float(v)
    ts = p.get("timestamp") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"node_id": node_id, "enterprise_id": p.get("enterprise_id"), "timestamp": ts,
            "source_type": p.get("source_type", "iot_sensor"), "metrics": clean}


def detect(ent: dict, node: dict, m: dict) -> list[dict]:
    th = node_thresholds(node)
    unit = ent.get("product_unit", "ед.")
    is_press = node.get("kind") == "press"
    alarms = []

    def add(metric, sev, msg, value, limit):
        alarms.append({"metric": metric, "severity": sev, "message": msg, "value": value, "limit": limit})

    t = m.get("temperature_c")
    if t is not None and th.get("max_temp_c") is not None and t > th["max_temp_c"]:
        where = "гидростанции" if is_press else "узла"
        add("temperature_c", "critical", f"Перегрев {where}: {fmt_num(t, 1)} °C > {fmt_num(th['max_temp_c'])} °C — остановить линию",
            t, th["max_temp_c"])
    v = m.get("vibration_mm_s")
    if v is not None and th.get("max_vib_mm_s") is not None and v > th["max_vib_mm_s"]:
        add("vibration_mm_s", "critical", f"Вибрация станины {fmt_num(v, 2)} мм/с > {fmt_num(th['max_vib_mm_s'], 1)} мм/с — аварийный порог",
            v, th["max_vib_mm_s"])
    q = m.get("throughput_per_hour")
    if q is not None and th.get("min_throughput") is not None and q < th["min_throughput"]:
        econ = ent.get("economics", {})
        margin = float(econ.get("price_per_unit") or 0) - float(econ.get("raw_cost_per_unit") or 0)
        nominal = float(node.get("capacity_per_hour") or th["min_throughput"])
        loss_h = max(0.0, nominal - q) * margin
        msg = f"Падение темпа: {fmt_num(q, 1)} {unit}/ч < {fmt_num(th['min_throughput'])} {unit}/ч"
        if loss_h > 0:
            msg += f" (недовыпуск ≈ {fmt_num(loss_h)} ₸/ч маржи)"
        add("throughput_per_hour", "critical", msg, q, th["min_throughput"])
        alarms[-1]["loss_per_hour_kzt"] = loss_h
    d = m.get("defect_rate_pct")
    norm = float(ent.get("economics", {}).get("defect_norm") or 0.02) * 100
    if d is not None and d > norm * 1.5:
        add("defect_rate_pct", "warning", f"Брак {fmt_num(d, 1)}% при норме {fmt_num(norm, 1)}%", d, norm)
    mh = m.get("motohours_total")
    interval = node.get("maintenance_interval")
    if mh is not None and interval:
        diag = float(node.get("diagnostics_at") or float(interval) - 20)
        if mh >= float(interval):
            add("motohours_total", "critical", f"Моточасы {fmt_num(mh, 1)} ≥ {fmt_num(float(interval))} — ТО просрочено", mh, interval)
        elif mh >= diag:
            add("motohours_total", "warning", f"Моточасы {fmt_num(mh, 1)}: до ТО {fmt_num(float(interval) - mh, 1)} ч, нужна диагностика",
                mh, interval)
    return alarms


def resolve_enterprise(payload: dict) -> dict | None:
    slug = payload.get("enterprise_id")
    if not isinstance(slug, str) or not slug.strip():
        raise TelemetryError("Укажите enterprise_id предприятия.")
    if slug == "astana-beton-prom":
        # Постоянный адрес демо из эмулятора организаторов, включая старые базы.
        return storage.enterprise_by_slug("astanabetonprom", owner_email="demo@qaztwin.kz")
    return storage.enterprise_by_slug(slug)


def ingest(payload: dict, ent: dict | None = None) -> dict:
    p = validate_payload(payload)
    ent = ent or resolve_enterprise(p)
    if not ent:
        raise TelemetryError("По enterprise_id не найдено однозначное предприятие. Проверьте адрес подключения.")
    node = next((n for n in ent.get("nodes", []) if n.get("id") == p["node_id"]), None)
    if node is None:
        ids = ", ".join(n.get("id", "?") for n in ent.get("nodes", []))
        raise TelemetryError(f"Узел {p['node_id']} не найден в цепочке «{ent.get('name')}». Доступны: {ids}.")
    eid = ent["id"]
    if node.get("mode") != "live":  # первый пакет переводит узел в Live Stream
        node["mode"] = "live"
        storage.update_enterprise_raw(eid, ent)
        push_event(eid, "info", f"Узел «{node.get('name')}» переключён в Live Stream ({p['source_type']}).", p["node_id"])
    alarms = detect(ent, node, p["metrics"])
    storage.add_telemetry(eid, p["node_id"], p["timestamp"], p["metrics"], alarms)
    prev = NODE_STATE[eid].get(p["node_id"], {})
    status = "critical" if any(a["severity"] == "critical" for a in alarms) else ("warning" if alarms else "ok")
    NODE_STATE[eid][p["node_id"]] = {"status": status, "metrics": p["metrics"], "alarms": alarms,
                                     "ts": p["timestamp"], "received": time.time()}
    if status != prev.get("status"):
        if status == "critical":
            push_event(eid, "critical", "; ".join(a["message"] for a in alarms if a["severity"] == "critical"), p["node_id"])
        elif status == "warning":
            push_event(eid, "warning", "; ".join(a["message"] for a in alarms), p["node_id"])
        elif prev:
            push_event(eid, "ok", f"Узел «{node.get('name')}» вернулся в норму.", p["node_id"])
    return {"accepted": True, "enterprise": ent.get("name"), "node_id": p["node_id"], "status": status, "alarms": alarms}


def push_event(eid: int, level: str, text: str, node_id: str | None = None):
    EVENTS[eid].append({"t": time.time(), "level": level, "text": text, "node_id": node_id})


def live_state(eid: int) -> dict:
    return {
        "nodes": NODE_STATE.get(eid, {}),
        "events": list(EVENTS.get(eid, []))[::-1],
        "telemetry": storage.recent_telemetry(eid, 90),
        "emulator_running": eid in EMULATORS and not EMULATORS[eid].done(),
        "labels": {k: {"label": v[0], "unit": v[1]} for k, v in METRIC_LABELS.items()},
    }


# ------------------------------------------------- встроенный эмулятор ---

def emulated_payload(ent: dict, node_id: str, anomaly: bool, tick: int) -> dict:
    """Тот же формат, что у iot_emulator.py организаторов."""
    r = random.uniform
    base_mh = 485.0
    if anomaly:
        m = {"power_kw": round(r(33.5, 36.0), 1), "temperature_c": round(r(84.0, 91.5), 1),
             "vibration_mm_s": round(r(5.8, 7.4), 2), "throughput_per_hour": round(r(82.0, 94.0), 1),
             "motohours_total": round(base_mh + tick * 0.05, 2), "defect_rate_pct": round(r(6.5, 7.8), 1)}
    else:
        m = {"power_kw": round(r(28.5, 30.5), 1), "temperature_c": round(r(58.0, 66.0), 1),
             "vibration_mm_s": round(r(2.4, 3.4), 2), "throughput_per_hour": round(r(116.0, 122.0), 1),
             "motohours_total": round(base_mh + tick * 0.05, 2), "defect_rate_pct": round(r(1.8, 2.2), 1)}
    return {"timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "enterprise_id": ent.get("slug"), "node_id": node_id, "source_type": "iot_sensor", "metrics": m}


async def _emulate(eid: int, node_id: str, interval: float, anomaly_after: int, ticks: int):
    push_event(eid, "info", f"Подключён симулятор датчика на узле {node_id}: штатный режим, затем авария с {anomaly_after}-го тика.", node_id)
    try:
        for tick in range(1, ticks + 1):
            ent = storage.get_enterprise(eid)
            if not ent:
                return
            ingest(emulated_payload(ent, node_id, tick >= anomaly_after, tick), ent)
            await asyncio.sleep(interval)
    except asyncio.CancelledError:
        pass
    finally:
        push_event(eid, "info", "Симуляция потока остановлена.", node_id)


def start_emulator(eid: int, node_id: str, interval: float = 2.0, anomaly_after: int = 3, ticks: int = 60):
    stop_emulator(eid)
    EMULATORS[eid] = asyncio.get_event_loop().create_task(_emulate(eid, node_id, interval, anomaly_after, ticks))


def stop_emulator(eid: int):
    t = EMULATORS.pop(eid, None)
    if t and not t.done():
        t.cancel()


def reset_live(eid: int, ent: dict) -> dict:
    stop_emulator(eid)
    NODE_STATE.pop(eid, None)
    EVENTS.pop(eid, None)
    storage.clear_telemetry(eid)
    for n in ent.get("nodes", []):
        n["mode"] = "manual"
    storage.update_enterprise_raw(eid, ent)
    return ent


def node_margin(ent: dict) -> float:
    econ = ent.get("economics", {})
    return safe_div(float(econ.get("price_per_unit") or 0) - float(econ.get("raw_cost_per_unit") or 0), 1)
