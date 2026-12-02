#!/usr/bin/env python3
"""
QazTwin Lite — Эмулятор IoT-потока для проверки Pro-режима.
Запуск: python iot_emulator.py --url http://localhost:8000/webhook --interval 2
Без --url сообщения только печатаются в консоль.

Поток идёт от узла node_2_vibropress (вибропресс VP-120KZ). Первые тики —
штатный режим, затем (по умолчанию с 3-го тика) — аномалия: перегрев,
повышенная вибрация и падение темпа. Решение должно само обнаружить
аномалию по порогам ниже (они совпадают с паспортом вибропресса).

Формат сообщения (POST, Content-Type: application/json):
{
  "timestamp": "2026-12-01T11:06:18Z",      # UTC, ISO 8601
  "enterprise_id": "astana-beton-prom",
  "node_id": "node_2_vibropress",
  "source_type": "iot_sensor",
  "metrics": {
    "power_kw": 35.2,                   # текущая мощность, кВт
    "temperature_c": 89.7,              # температура гидростанции, °C
    "vibration_mm_s": 7.35,             # виброскорость станины, мм/с
    "throughput_per_hour": 89.0,        # производительность, м²/ч
    "motohours_total": 486.5,           # накопленные моточасы
    "defect_rate_pct": 6.6              # доля брака, % (6.6 = 6,6%)
  }
}

Пороги аварии для вибропресса: temperature_c > 80, vibration_mm_s > 4.5,
throughput_per_hour < 105 (см. THRESHOLDS).
"""
import json
import time
import random
import argparse
from datetime import datetime, timezone
import urllib.request

THRESHOLDS = {
    "node_1_bsu": {"max_temp_c": 75.0, "max_vib_mm_s": 5.0, "min_throughput": 13.0},
    "node_2_vibropress": {"max_temp_c": 80.0, "max_vib_mm_s": 4.5, "min_throughput": 105.0},
    "node_3_steam_chamber": {"max_temp_c": 95.0, "max_vib_mm_s": 2.0, "min_throughput": 1.0},
    "node_4_packaging": {"max_temp_c": 50.0, "max_vib_mm_s": 3.0, "min_throughput": 110.0}
}

def generate_payload(node_id: str, anomaly: bool = False) -> dict:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if node_id == "node_2_vibropress":
        if anomaly:
            metrics = {
                "power_kw": round(random.uniform(33.5, 36.0), 1),
                "temperature_c": round(random.uniform(84.0, 91.5), 1),
                "vibration_mm_s": round(random.uniform(5.8, 7.4), 2),
                "throughput_per_hour": round(random.uniform(82.0, 94.0), 1),
                "motohours_total": 486.5,
                "defect_rate_pct": round(random.uniform(6.5, 7.8), 1)
            }
        else:
            metrics = {
                "power_kw": round(random.uniform(28.5, 30.5), 1),
                "temperature_c": round(random.uniform(58.0, 66.0), 1),
                "vibration_mm_s": round(random.uniform(2.4, 3.4), 2),
                "throughput_per_hour": round(random.uniform(116.0, 122.0), 1),
                "motohours_total": 485.0,
                "defect_rate_pct": round(random.uniform(1.8, 2.2), 1)
            }
    else:
        metrics = {
            "power_kw": 59.2 if not anomaly else 64.5,
            "temperature_c": 82.0 if not anomaly else 98.5,
            "vibration_mm_s": 1.1,
            "throughput_per_hour": 120.0 if not anomaly else 90.0,
            "motohours_total": 310.0,
            "defect_rate_pct": 1.5
        }

    return {
        "timestamp": ts,
        "enterprise_id": "astana-beton-prom",
        "node_id": node_id,
        "source_type": "iot_sensor",
        "metrics": metrics
    }

def main():
    parser = argparse.ArgumentParser(description="QazTwin Lite IoT Stream Emulator")
    parser.add_argument("--url", type=str, default="", help="Webhook URL (если пусто — вывод в консоль)")
    parser.add_argument("--interval", type=float, default=2.0, help="Частота отправки в секундах")
    parser.add_argument("--anomaly-after", type=int, default=3, help="Через сколько тиков включить аномалию")
    args = parser.parse_args()

    tick = 0
    while True:
        tick += 1
        payload = generate_payload("node_2_vibropress", anomaly=(tick >= args.anomaly_after))
        body = json.dumps(payload, ensure_ascii=False)
        print(f"[{tick}] {body}", flush=True)
        if args.url:
            try:
                req = urllib.request.Request(
                    args.url,
                    data=body.encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST"
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    print(f"   -> HTTP {resp.status}")
            except Exception as e:
                print(f"   -> Ошибка отправки: {e}")
        time.sleep(args.interval)

if __name__ == "__main__":
    main()
