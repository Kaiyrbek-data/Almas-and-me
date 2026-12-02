"""Сквозной сценарий через HTTP API: демо-вход → анализ → What-If → webhook с аварией."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
DB = ROOT / "test_api.db"
if DB.exists():
    DB.unlink()
os.environ["QAZTWIN_DB"] = str(DB)
os.environ["QAZTWIN_AI"] = "off"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)

NORMAL = {"enterprise_id": "astana-beton-prom", "node_id": "node_2_vibropress", "source_type": "iot_sensor",
          "metrics": {"power_kw": 29.4, "temperature_c": 61.2, "vibration_mm_s": 2.9, "throughput_per_hour": 119.0,
                      "motohours_total": 485.0, "defect_rate_pct": 2.0}}
ALARM = {**NORMAL, "metrics": {"power_kw": 35.2, "temperature_c": 89.7, "vibration_mm_s": 7.35,
                               "throughput_per_hour": 89.0, "motohours_total": 486.5, "defect_rate_pct": 6.6}}


def test_full_flow():
    r = client.post("/api/demo-login")
    assert r.status_code == 200
    a = client.get("/api/analysis").json()
    assert round(a["total_loss"]) == 1_013_791
    adv = client.get("/api/advice").json()
    assert adv["source"] == "template" and adv["recommendations"]
    s = client.post("/api/simulate", json={"params": {"night_cycles": 1}}).json()
    assert s["delta_profit"] > 200_000

    ok = client.post("/webhook", json=NORMAL).json()
    assert ok["accepted"] and ok["status"] in ("ok", "warning")
    bad = client.post("/webhook", json=ALARM).json()
    assert bad["status"] == "critical"
    metrics = {al["metric"] for al in bad["alarms"] if al["severity"] == "critical"}
    assert {"temperature_c", "vibration_mm_s", "throughput_per_hour"} <= metrics
    live = client.get("/api/live").json()
    assert live["modes"]["node_2_vibropress"] == "live"
    assert any(e["level"] == "critical" for e in live["events"])


def test_bad_inputs():
    client.post("/api/demo-login")
    assert client.post("/webhook", content=b"not json").status_code == 400
    assert client.post("/webhook", json={"node_id": "nope", "metrics": {"t": 1}}).status_code == 400
    assert client.post("/webhook", json={"node_id": "node_2_vibropress", "metrics": {"temperature_c": "жарко"}}).status_code == 400
    r = client.post("/api/import", files={"file": ("x.txt", b"hello", "text/plain")})
    assert r.status_code == 400 and "error" in r.json()
    ent = client.get("/api/enterprise").json()["enterprise"]
    r = client.put("/api/enterprise", json={"schedule": {**ent["schedule"], "shifts": 7}})
    assert r.status_code == 422 and "вне допустимого" in r.json()["error"]
    r = client.put("/api/enterprise", json={"economics": {**ent["economics"], "price_per_unit": "абв"}})
    assert r.status_code == 422


def test_passport_offline():
    client.post("/api/demo-login")
    pdf = (ROOT / "data" / "samples" / "Passport_1_Vibropress_VP120.pdf").read_bytes()
    r = client.post("/api/passport", files={"file": ("p.pdf", pdf, "application/pdf")}).json()
    f = r["fields"]
    assert r["source"] == "regex"
    assert f["power_kw"] == 30 and f["max_temp_c"] == 80 and f["max_vib_mm_s"] == 4.5
    assert f["maintenance_interval_motohours"] == 500 and f["node_hint"] == "node_2_vibropress"


def test_unauthorized():
    c = TestClient(app)
    assert c.get("/api/analysis").status_code == 401


def test_empty_tariff_is_rejected_without_changing_profile():
    client.post("/api/demo-login")
    before = client.get("/api/enterprise").json()["enterprise"]["tariffs"]
    response = client.put("/api/enterprise", json={"tariffs": {"day": None}})
    assert response.status_code == 422 and "Дневной тариф" in response.json()["error"]
    assert client.get("/api/enterprise").json()["enterprise"]["tariffs"] == before
    assert client.get("/api/analysis").status_code == 200


def test_emulator_only_targets_its_demo_plant():
    client.post("/api/demo-login")
    demo = client.get("/api/enterprise").json()["enterprise"]
    # Ещё один кабинет импортировал тот же дата-пак.
    other = TestClient(app)
    assert other.post("/api/register", json={"email": "second@example.test", "password": "test-password"}).is_success
    eid = other.post("/api/enterprises", json={"from_datapack": True}).json()["id"]
    assert client.post("/webhook", json=ALARM).json()["status"] == "critical"
    assert client.get(f"/api/live?eid={demo['id']}").json()["nodes"]
    for wrong in (None, "unknown-plant", ""):
        assert client.post("/webhook", json={**NORMAL, "enterprise_id": wrong}).status_code == 400
    assert other.get(f"/api/live?eid={eid}").json()["nodes"] == {}
    # Адреса уникальны: у второго кабинета свой slug, и пакет на него не попадает в демо.
    other_slug = other.get(f"/api/live?eid={eid}").json()["slug"]
    assert other_slug != demo["slug"] and other_slug.startswith("astanabetonprom")
    r = client.post("/webhook", json={**NORMAL, "enterprise_id": other_slug})
    assert r.status_code == 200 and other.get(f"/api/live?eid={eid}").json()["nodes"]


def test_second_datapack_in_demo_keeps_emulator_working():
    client.post("/api/demo-login")
    client.post("/api/enterprises", json={"from_datapack": True})
    assert client.post("/webhook", json=ALARM).status_code == 200


def test_malformed_input_gets_4xx_not_500():
    client.post("/api/demo-login")
    bad_puts = [{"schedule": "abc"}, {"nodes": "abc"}, {"nodes": [1]}, {"industry": "bogus"},
                {"product_unit": "<img src=x onerror=alert(1)>"}]
    for body in bad_puts:
        assert client.put("/api/enterprise", json=body).status_code == 422, body
    assert client.post("/api/simulate", json={"params": [1]}).status_code == 400
    assert client.post("/api/simulate", json={"params": {"raw_cost": "abc"}}).status_code == 400
    assert client.post("/api/live/simulate", json={"interval": "abc"}).status_code == 400
    assert client.post("/api/enterprises", json={"industry": "metal_fabrication", "copy_aux_from": "abc"}).status_code == 400
    assert client.post("/api/passport/apply", json={"node_id": "node_2_vibropress", "patch": [1]}).status_code == 400
    for metrics in ({"<img src=x>": 1}, {"temperature_c": "nan"}, {f"m{i}": 1 for i in range(40)}):
        assert client.post("/webhook", json={**NORMAL, "metrics": metrics}).status_code == 400
    assert client.post("/webhook", content=b'{"enterprise_id":"astana-beton-prom","node_id":"node_2_vibropress",'
                                            b'"metrics":{"temperature_c":Infinity}}',
                       headers={"Content-Type": "application/json"}).status_code == 400
    r = client.post("/webhook", json={**NORMAL, "timestamp": {}})
    assert r.status_code == 200
    assert client.get("/api/live").status_code == 200


def test_import_with_invalid_values_is_not_saved():
    client.post("/api/demo-login")
    before = client.get("/api/enterprise").json()["enterprise"]["tariffs"]
    csv_text = "Категория;Параметр;Значение;Ед. изм.;Примечание\nТарифы ЭЭ;Дневной тариф (07:00 - 23:00);-40,19;₸;\n"
    r = client.post("/api/import", files={"file": ("p.csv", csv_text.encode("utf-8"), "text/csv")})
    assert r.status_code == 422 and "не сохранены" in r.json()["error"]
    assert client.get("/api/enterprise").json()["enterprise"]["tariffs"] == before


def test_new_node_with_repeated_name_gets_free_id():
    client.post("/api/demo-login")
    nodes = client.get("/api/enterprise").json()["enterprise"]["nodes"]
    nodes = nodes + [{"name": "Этап 5", "kind": "generic"}]
    nodes = client.put("/api/enterprise", json={"nodes": nodes}).json()["enterprise"]["nodes"]
    nodes = nodes[1:] + [{"name": "Этап 5", "kind": "generic"}]
    r = client.put("/api/enterprise", json={"nodes": nodes})
    assert r.status_code == 200
    ids = [n["id"] for n in r.json()["enterprise"]["nodes"]]
    assert len(ids) == len(set(ids))


def test_emulator_works_before_anyone_opened_demo():
    from app import storage
    from app.demo import DEMO_EMAIL
    with storage._conn() as c:  # «чистая» база: демо-кабинета ещё нет
        c.execute("DELETE FROM enterprises WHERE user_id IN (SELECT id FROM users WHERE email=?)", (DEMO_EMAIL,))
        c.execute("DELETE FROM users WHERE email=?", (DEMO_EMAIL,))
    r = client.post("/webhook", json=ALARM)
    assert r.status_code == 200 and r.json()["status"] == "critical"
    client.post("/api/demo-login")
    assert client.get("/api/live").json()["modes"]["node_2_vibropress"] == "live"


def test_camera_stream_detects_pace_drop_and_ppe():
    client.post("/api/demo-login")
    cam = {"enterprise_id": "astana-beton-prom", "node_id": "node_2_vibropress", "source_type": "camera",
           "metrics": {"throughput_per_hour": 86.0, "ppe_violations": 1, "downtime_min": 14.0}}
    r = client.post("/webhook", json=cam).json()
    assert r["status"] == "critical"
    metrics = {a["metric"] for a in r["alarms"]}
    assert {"throughput_per_hour", "ppe_violations", "downtime_min"} <= metrics
    assert all(a["message"].startswith("Камера") for a in r["alarms"])
    st = client.post("/api/live/simulate", json={"action": "start", "source": "camera"}).json()
    assert st["ok"] and st["emulator_running"]
    client.post("/api/live/simulate", json={"action": "stop"})


def test_utility_bill_pdf_reconciles_with_twin_and_applies_tariffs():
    client.post("/api/demo-login")
    pdf = (ROOT / "data" / "samples" / "Sample_Electricity_Bill.pdf").read_bytes()
    r = client.post("/api/passport", files={"file": ("bill.pdf", pdf, "application/pdf")}).json()
    assert r["doc_type"] == "utility_bill"
    assert r["bill"]["tariff_day"] == 40.19 and r["bill"]["tariff_night"] == 14.5 and r["bill"]["kwh_total"] == 44_220
    rec = {x["label"]: x for x in r["reconciliation"]}
    assert rec["Потреблено за месяц, кВт·ч"]["ok"] and abs(rec["Потреблено за месяц, кВт·ч"]["deviation_pct"]) < 0.01
    assert r["tariff_patch"] == {"day": 40.19, "night": 14.5, "day_start": 7.0, "day_end": 23.0}
    put = client.put("/api/enterprise", json={"tariffs": r["tariff_patch"]})
    assert put.status_code == 200
    assert round(client.get("/api/analysis").json()["total_loss"]) == 1_013_791
    # Паспорта по-прежнему распознаются как паспорта.
    for name in ("Passport_1_Vibropress_VP120.pdf", "Passport_2_SteamChamber_KP60.pdf"):
        p = (ROOT / "data" / "samples" / name).read_bytes()
        assert client.post("/api/passport", files={"file": (name, p, "application/pdf")}).json()["doc_type"] == "equipment_passport"


def test_any_node_can_be_switched_to_live_and_back():
    client.post("/api/demo-login")
    for mode in ("live", "manual"):
        assert client.post("/api/node-mode", json={"node_id": "node_4_packaging", "mode": mode}).json()["mode"] == mode
        assert client.get("/api/live").json()["modes"]["node_4_packaging"] == mode
    assert client.post("/api/node-mode", json={"node_id": "nope", "mode": "live"}).status_code == 404


def test_early_warning_before_threshold():
    client.post("/api/demo-login")
    near = {**NORMAL, "metrics": {"temperature_c": 76.0, "vibration_mm_s": 4.2, "throughput_per_hour": 118.0}}
    r = client.post("/webhook", json=near).json()
    assert r["status"] == "warning"
    assert {a["metric"] for a in r["alarms"]} == {"temperature_c", "vibration_mm_s"}
    calm = client.post("/webhook", json=NORMAL).json()
    assert not any(a["metric"] in ("temperature_c", "vibration_mm_s", "throughput_per_hour") for a in calm["alarms"])


def test_plan_effect_and_maintenance_date():
    client.post("/api/demo-login")
    a = client.get("/api/analysis").json()
    eff = a["plan_effect"]
    assert round(eff["monthly_kzt"]) == 1_013_791 and round(eff["annual_kzt"]) == 12_165_492
    rows = {r["label"]: r for r in eff["rows"]}
    assert rows["Энергоёмкость, кВт·ч/м²"]["after"] == pytest.approx(1.2034, abs=1e-3)
    assert a["wear"]["due_date"] == "2026-11-02" and a["wear"]["due_shift"] == 2
    assert a["wear"]["free_days"] == ["2026-10-31", "2026-11-01"]


def test_one_click_samples():
    client.post("/api/demo-login")
    listed = {s["id"] for s in client.get("/api/samples").json()}
    assert listed == {"datapack", "passport_press", "passport_steam", "bill"}
    assert client.get("/samples/bill").status_code == 200
    assert client.get("/samples/../app/main.py").status_code == 404
    assert client.get("/samples/unknown").status_code == 404
    r = client.post("/api/passport/sample", json={"name": "passport_press"}).json()
    assert r["doc_type"] == "equipment_passport" and r["fields"]["power_kw"] == 30 and r["filename"].endswith(".pdf")
    assert client.post("/api/passport/sample", json={"name": "bill"}).json()["doc_type"] == "utility_bill"
    assert client.post("/api/passport/sample", json={"name": "datapack"}).status_code == 400
    imp = client.post("/api/import/sample", json={"name": "datapack"}).json()
    assert len(imp["sheets"]) == 5 and round(client.get("/api/analysis").json()["total_loss"]) == 1_013_791
