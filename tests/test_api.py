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
    for wrong in (None, "unknown-plant", demo["slug"]):
        assert client.post("/webhook", json={**NORMAL, "enterprise_id": wrong}).status_code == 400
    assert other.get(f"/api/live?eid={eid}").json()["nodes"] == {}
