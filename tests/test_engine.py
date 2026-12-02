"""Сверка расчётного движка с эталоном (лист 5 дата-пака, допуск ±5%) и проверка импорта."""
import copy
import csv
import io
import os
import sys
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QAZTWIN_DB", str(ROOT / "test_qaztwin.db"))
os.environ["QAZTWIN_AI"] = "off"

from app.engine.core import analyze  # noqa: E402
from app.engine.industries import analyze_any  # noqa: E402
from app.engine.model import as_fraction  # noqa: E402
from app.engine.simulate import simulate  # noqa: E402
from app.enterprise import blank_enterprise, merge_import  # noqa: E402
from app.importers.excel_csv import ImportErrorRu, import_file  # noqa: E402

DATAPACK = ROOT / "data" / "QazTwin_Lite_DataPack.xlsx"
REFERENCE = {"defect": 730_750, "idle": 79_576.2, "night_shift": 203_464.8, "total": 1_013_791}


@pytest.fixture(scope="module")
def ent():
    res = import_file(DATAPACK.name, DATAPACK.read_bytes())
    return merge_import(blank_enterprise(), res, DATAPACK.name)


@pytest.fixture(scope="module")
def result(ent):
    return analyze(ent)


def _losses(result):
    d = {f["id"]: f["loss_kzt"] for f in result["findings"]}
    d["total"] = result["total_loss"]
    return d


@pytest.mark.parametrize("key", list(REFERENCE))
def test_losses_match_reference(result, key):
    ours = _losses(result)[key]
    assert ours == pytest.approx(REFERENCE[key], rel=0.05)
    assert ours == pytest.approx(REFERENCE[key], abs=1)  # фактически совпадает до тенге


def test_wear_risk_is_reference_only(result):
    wear = next(f for f in result["findings"] if f["id"] == "wear")
    assert wear["loss_kzt"] == 1_200_000
    assert wear["in_total"] is False
    assert result["wear"]["remaining_hours"] == 15


def test_three_bottlenecks_found(result):
    ids = {f["id"] for f in result["findings"] if f["in_total"]}
    assert ids == {"defect", "idle", "night_shift"}


def test_reference_check_ok(result):
    assert all(r["ok"] for r in result["reference_check"])


def test_kpis(result):
    k = result["kpis"]
    assert k["output_fact"] == 35_100
    assert k["defect_rate"] == pytest.approx(1097 / 35100)
    assert 0.75 < k["oee"] < 0.85
    assert result["bottleneck"] == "node_2_vibropress"


@pytest.mark.parametrize("raw,expected", [(0.07, 0.07), (7, 0.07), ("7%", 0.07), ("6,6", 0.066), (2.0, 0.02)])
def test_defect_units(raw, expected):
    assert as_fraction(raw) == pytest.approx(expected)


def _sheet_bytes(index: int, fmt: str, formulas_cached: bool = True) -> bytes:
    wb = openpyxl.load_workbook(DATAPACK, data_only=formulas_cached)
    ws = wb.worksheets[index]
    rows = [[c.value for c in r] for r in ws.iter_rows()]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        for r in rows:
            w.writerow(["" if v is None else str(v).replace(".", ",") if isinstance(v, float) else v for v in r])
        return buf.getvalue().encode("utf-8-sig")
    out = openpyxl.Workbook()
    o = out.active
    o.title = ws.title
    for r in rows:
        o.append(r)
    b = io.BytesIO()
    out.save(b)  # сохранено openpyxl: формулы без кэшированных значений
    return b.getvalue()


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_import_single_sheets(fmt):
    """Жюри может загрузить листы отдельными файлами — результат тот же."""
    ent = blank_enterprise()
    for i in (0, 1, 4):
        data = _sheet_bytes(i, fmt, formulas_cached=(fmt == "csv"))
        res = import_file(f"sheet{i}.{fmt}", data)
        ent = merge_import(ent, res, f"sheet{i}.{fmt}")
    r = analyze(ent)
    assert r["total_loss"] == pytest.approx(REFERENCE["total"], rel=0.001)
    assert ent["reference"]["total"] == pytest.approx(REFERENCE["total"])


def test_import_metal_and_mill():
    for idx, industry in ((2, "metal_fabrication"), (3, "flour_mill")):
        res = import_file("t.csv", _sheet_bytes(idx, "csv"))
        ent = merge_import(blank_enterprise(), res, "t.csv")
        assert ent["industry"] == industry
        r = analyze_any(ent)
        assert r["findings"], industry


def test_import_errors():
    with pytest.raises(ImportErrorRu):
        import_file("a.pdf", b"%PDF-1.4")
    with pytest.raises(ImportErrorRu):
        import_file("a.csv", "просто;текст\n1;2".encode())
    with pytest.raises(ImportErrorRu):
        import_file("a.csv", b"")


def test_simulator(ent):
    base = simulate(ent, {})
    assert base["scenario"]["profit"] == pytest.approx(base["baseline"]["profit"])
    night = simulate(ent, {"night_cycles": 1, "idle_hours": 0})
    gain = night["delta_profit"]
    assert gain == pytest.approx(REFERENCE["night_shift"] + REFERENCE["idle"], rel=0.02)
    cheaper = simulate(ent, {"raw_cost": 1700})
    assert cheaper["delta_profit"] > 0
    one_shift = simulate(ent, {"shifts": 1})
    assert one_shift["scenario"]["output"] < base["scenario"]["output"]


def test_reverse_journal_keeps_maintenance_and_weekly_oee(ent):
    original = analyze(ent)
    reversed_result = analyze({**ent, "journal": list(reversed(ent["journal"]))})
    assert reversed_result["wear"] == original["wear"]
    assert reversed_result["wear"]["remaining_hours"] == 15
    assert reversed_result["kpis"]["oee_last_week"] == original["kpis"]["oee_last_week"]


@pytest.mark.parametrize("reading", [0, 810, None])
def test_metered_steam_and_forecast_baseline(ent, reading):
    changed = copy.deepcopy(ent)
    changed["journal"][0]["kwh_steam"] = reading
    a = analyze(changed)
    chamber = next(n for n in a["unit_economics"]["energy_by_node"] if n.get("id") == "node_3_steam_chamber")
    expected_kwh = 17820 - 405 + (405 if reading is None else reading)
    assert chamber["kwh"] == pytest.approx(expected_kwh)
    assert chamber["cost"] == pytest.approx(expected_kwh * 40.19)
    s = simulate(changed, {})
    assert s["baseline"]["profit"] == pytest.approx(a["unit_economics"]["profit"], abs=0.01, rel=0)
    assert s["delta_profit"] == 0


def test_manual_scrap_deducted_once():
    ent = blank_enterprise()
    ent["economics"].update(nominal_output_per_day=1000, defect_norm=0.02, price_per_unit=100)
    result = analyze(ent)["unit_economics"]
    assert (result["fact"], result["good"], result["revenue"]) == (22000, 21560, 2156000)


def test_anomaly_detector_finds_defect_shift_in_wear_zone(result):
    shift = next(x for x in result["anomalies"] if x["id"] == "defect_shift")
    assert shift["since"] == "2026-10-26, Смена 1"
    assert shift["before"] == pytest.approx(0.02) and shift["after"] == pytest.approx(0.07)
    assert shift["shifts_after"] == 10 and shift["in_wear_zone"] is True
    assert shift["motohours_at_start"] == 413
    # Других аномалий в эталонном журнале нет: энергия и прогрев стабильны.
    assert [x["id"] for x in result["anomalies"]] == ["defect_shift"]


def test_anomaly_detector_quiet_on_stable_journal(ent):
    calm = copy.deepcopy(ent)
    calm["journal"] = [r for r in calm["journal"] if r["date"] < "2026-10-26"]
    assert analyze(calm)["anomalies"] == []


def test_anomaly_detector_flags_single_energy_spike(ent):
    spiky = copy.deepcopy(ent)
    spiky["journal"][5]["kwh_steam"] = 900
    ids = [x["id"] for x in analyze(spiky)["anomalies"]]
    assert any(i.startswith("kwh_steam_") for i in ids)


def test_benchmarks_and_bottleneck_insight(result):
    table = {b["id"]: b for b in result["benchmark_table"]}
    assert table["defect"]["status"] == "critical"
    assert table["energy"]["status"] == "warning" and table["energy"]["benchmark"] == 1.2
    assert table["oee"]["status"] == "warning"
    assert table["maintenance"]["status"] == "critical"
    bn = next(i for i in result["insights"] if i["id"] == "bottleneck")
    assert "узел №2" in bn["title"] and bn["node_id"] == "node_2_vibropress"
    # Справочные выводы не меняют итог потерь.
    assert round(result["total_loss"]) == 1_013_791


def test_importer_tolerates_empty_schedule_and_excel_serial_dates():
    from app.importers.excel_csv import to_date
    assert to_date(46296) == to_date("46296") == "2026-10-01"
    text = ("Категория;Параметр;Значение;Ед. изм.;Примечание\n"
            "Режим работы;Количество смен в сутки;;смен;\n"
            "Тарифы ЭЭ;Дневной тариф (07:00 - 23:00);40,19;₸/кВт·ч;\n")
    p = import_file("params.csv", text.encode("utf-8"))["parts"]["params"]
    assert p["schedule"] == {} and p["tariffs"]["day"] == 40.19
