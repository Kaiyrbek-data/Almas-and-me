"""QazTwin Lite — веб-портал лёгкого цифрового двойника предприятия."""
from __future__ import annotations

import copy
import math
import re
from pathlib import Path

from fastapi import FastAPI, File, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import storage
from .ai import advisor, claude, extract
from .demo import DEMO_EMAIL, DEMO_SLUG, EMULATOR_ID, create_from_datapack, ensure_demo
from .engine.core import round_floats
from .engine.industries import analyze_any
from .engine.model import benchmarks
from .engine.simulate import simulate
from .enterprise import TEMPLATES, blank_enterprise, merge_import, slugify
from .importers.excel_csv import ImportErrorRu, import_file
from .live import detector

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
MAX_UPLOAD = 15 * 1024 * 1024
DATA = ROOT / "data"
# Файлы-примеры, которые можно скачать или разобрать в один клик (белый список, без путей от пользователя).
SAMPLES = {
    "datapack": (DATA / "QazTwin_Lite_DataPack.xlsx", "Дата-пак организаторов (5 листов)"),
    "passport_press": (DATA / "samples" / "Passport_1_Vibropress_VP120.pdf", "Паспорт вибропресса VP-120KZ"),
    "passport_steam": (DATA / "samples" / "Passport_2_SteamChamber_KP60.pdf", "Паспорт камеры КП-60"),
    "bill": (DATA / "samples" / "Sample_Electricity_Bill.pdf", "Счёт за электроэнергию (образец)"),
}
COOKIE = "qt_session"

app = FastAPI(title="QazTwin Lite", version="1.0")
storage.init_db()


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError):
    return JSONResponse({"error": exc.message}, status_code=exc.status)


@app.exception_handler(Exception)
async def _any_error(_: Request, exc: Exception):
    return JSONResponse({"error": f"Внутренняя ошибка: {type(exc).__name__}: {exc}"}, status_code=500)


# ---------------------------------------------------------------- auth ---

def current_user(request: Request) -> int:
    uid = storage.session_user(request.cookies.get(COOKIE))
    if not uid:
        raise ApiError(401, "Нужно войти в кабинет.")
    return uid


def current_enterprise(request: Request, eid: int | None) -> dict:
    uid = current_user(request)
    if eid is None:
        lst = storage.list_enterprises(uid)
        if not lst:
            raise ApiError(404, "У вас ещё нет предприятия — создайте его или загрузите эталонный кейс.")
        eid = lst[0]["id"]
    ent = storage.get_enterprise(eid, uid)
    if not ent:
        raise ApiError(404, "Предприятие не найдено.")
    return ent


def _login_response(uid: int) -> JSONResponse:
    tok = storage.new_session(uid)
    resp = JSONResponse({"ok": True, "user": storage.get_user(uid), "enterprises": storage.list_enterprises(uid)})
    resp.set_cookie(COOKIE, tok, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return resp


@app.post("/api/register")
async def register(body: dict):
    email = str(body.get("email") or "").strip()
    pw = str(body.get("password") or "")
    if "@" not in email or len(email) < 5:
        raise ApiError(400, "Введите корректный e-mail.")
    if len(pw) < 6:
        raise ApiError(400, "Пароль — минимум 6 символов.")
    if storage.user_by_email(email):
        raise ApiError(409, "Такой e-mail уже зарегистрирован — войдите.")
    uid = storage.create_user(email, pw, str(body.get("name") or ""))
    return _login_response(uid)


@app.post("/api/login")
async def login(body: dict):
    uid = storage.check_user(str(body.get("email") or ""), str(body.get("password") or ""))
    if not uid:
        raise ApiError(401, "Неверный e-mail или пароль.")
    return _login_response(uid)


@app.post("/api/demo-login")
async def demo_login():
    """Вход в демо-кабинет с уже загруженным эталонным кейсом «АстанаБетонПром»."""
    return _login_response(ensure_demo())


@app.post("/api/logout")
async def logout(request: Request):
    tok = request.cookies.get(COOKIE)
    if tok:
        storage.drop_session(tok)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE)
    return resp


@app.get("/api/me")
async def me(request: Request):
    uid = storage.session_user(request.cookies.get(COOKIE))
    if not uid:
        return {"user": None, "ai": claude.status()}
    return {"user": storage.get_user(uid), "enterprises": storage.list_enterprises(uid), "ai": claude.status()}


# ---------------------------------------------------------- предприятия ---

@app.post("/api/enterprises")
async def create_enterprise(request: Request, body: dict):
    uid = current_user(request)
    if body.get("from_datapack"):
        eid = create_from_datapack(uid)
    else:
        industry = body.get("industry") or "concrete_jbi"
        if industry not in TEMPLATES:
            raise ApiError(400, "Неизвестная отрасль.")
        name = str(body.get("name") or "").strip() or "Моё предприятие"
        ent = blank_enterprise(industry, name)
        # Шаблоны листов 3–4 дата-пака: сразу подставляем журнал выбранной отрасли.
        src = body.get("copy_aux_from")
        if src:
            try:
                other = storage.get_enterprise(int(src), uid)
            except (TypeError, ValueError):
                raise ApiError(400, "copy_aux_from — номер предприятия.") from None
            key = {"metal_fabrication": "metal", "flour_mill": "mill"}.get(industry)
            if other and key and (other.get("aux") or {}).get(key):
                ent["aux"] = {key: other["aux"][key]}
                ent = merge_import(ent, {"parts": {key: other["aux"][key]["rows"],
                                                   f"{key}_name": other["aux"][key].get("name")},
                                         "sheets": []}, "шаблон из дата-пака")
                ent["sources"] = []
        eid = storage.save_enterprise(uid, ent)
    return {"id": eid, "enterprises": storage.list_enterprises(uid)}


@app.delete("/api/enterprises/{eid}")
async def remove_enterprise(request: Request, eid: int):
    uid = current_user(request)
    if storage.get_enterprise(eid, uid):
        detector.forget_enterprise(eid)
    storage.delete_enterprise(eid, uid)
    return {"enterprises": storage.list_enterprises(uid)}


@app.get("/api/enterprise")
async def get_ent(request: Request, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    return {"enterprise": ent, "templates": {k: v["nodes"] for k, v in TEMPLATES.items()},
            "industries": {k: v.get("name") for k, v in benchmarks().items()}}


NUM_FIELDS = {
    "schedule": {"shifts": (1, 3), "shift_hours": (1, 12), "days_per_month": (1, 31), "first_shift_start": (0, 23.99)},
    "tariffs": {"day": (0, 1000), "night": (0, 1000), "day_start": (0, 23), "day_end": (1, 24)},
    "economics": {"price_per_unit": (0, 1e9), "raw_cost_per_unit": (0, 1e9), "payroll_month": (0, 1e12),
                  "headcount": (0, 100000), "avg_salary": (0, 1e9), "planned_cost_per_unit": (0, 1e9),
                  "nominal_output_per_day": (0, 1e9), "defect_norm": (0, 0.99), "unplanned_repair_cost": (0, 1e12),
                  "repair_downtime_days": (0, 365), "downtime_hours_month": (0, 744)},
}
NODE_NUM = {"power_kw": (0, 100000), "capacity_per_hour": (0, 1e7), "motohours": (0, 1e7),
            "maintenance_interval": (0, 1e7), "diagnostics_at": (0, 1e7), "cycles_per_day": (0, 4),
            "cycle_hours": (0, 24), "cycle_kwh": (0, 1e7), "idle_hours_per_day": (0, 24)}
SECTION_RU = {"schedule": "График", "tariffs": "Тарифы", "economics": "Экономика"}


def _coerce(v, lo, hi, label, errors):
    if v is None or v == "":
        return None
    try:
        x = float(str(v).replace(",", ".").replace(" ", "").replace(" ", ""))
    except ValueError:
        errors.append(f"{label}: «{v}» — не число.")
        return None
    if not lo <= x <= hi:
        errors.append(f"{label}: {x:g} вне допустимого диапазона {lo:g}…{hi:g}.")
    return x


def _bad(message: str):
    raise ApiError(422, message)


def validate_enterprise(data: dict) -> dict:
    errors = []
    if not isinstance(data.get("name"), str):
        data["name"] = str(data.get("name") or "")
    name = data["name"].strip()
    if not name:
        errors.append("Укажите название предприятия.")
    elif len(name) > 120:
        errors.append("Название предприятия — не длиннее 120 символов.")
    if data.get("industry") not in TEMPLATES:
        errors.append("Неизвестная отрасль.")
    unit = str(data.get("product_unit") or "ед.").strip()
    if len(unit) > 12 or re.search(r"[<>&\"'`]", unit):
        errors.append("Единица продукции — коротко и без спецсимволов, например «м²» или «т».")
    data["product_unit"] = unit
    for sec in NUM_FIELDS:
        if data.get(sec) is not None and not isinstance(data.get(sec), dict):
            _bad(f"Раздел «{SECTION_RU[sec]}» должен быть объектом.")
    nodes = data.get("nodes")
    if nodes is not None and (not isinstance(nodes, list) or not all(isinstance(n, dict) for n in nodes)):
        _bad("Цепочка (nodes) должна быть списком узлов-объектов.")
    for n in nodes or []:
        if n.get("thresholds") is not None and not isinstance(n["thresholds"], dict):
            _bad("Пороги узла (thresholds) должны быть объектом.")
        if n.get("cycle_starts") is not None and not isinstance(n["cycle_starts"], list):
            _bad("Начала циклов (cycle_starts) должны быть списком часов.")
        if not isinstance(n.get("name"), str):
            n["name"] = str(n.get("name") or "")
    for sec, fields in NUM_FIELDS.items():
        part = data.get(sec) or {}
        for f, (lo, hi) in fields.items():
            if f in part:
                part[f] = _coerce(part[f], lo, hi, f"{SECTION_RU[sec]} → {f}", errors)
        data[sec] = part
    aux_only = (data.get("industry") in ("metal_fabrication", "flour_mill")
                and data.get("aux") and not data.get("journal"))
    for key, label in {"shifts": "Смен в сутки", "shift_hours": "Длительность смены",
                       "first_shift_start": "Начало смены", "days_per_month": "Рабочих дней"}.items():
        if data["schedule"].get(key) is None:
            errors.append(f"Заполните поле «{label}».")
    for key, label in {"day": "Дневной тариф", "night": "Ночной тариф",
                       "day_start": "Начало дневной зоны", "day_end": "Конец дневной зоны"}.items():
        if data["tariffs"].get(key) is None and not (aux_only and key in ("day", "night")):
            errors.append(f"Заполните поле «{label}».")
    start, end = (data["tariffs"].get(k) for k in ("day_start", "day_end"))
    if start is not None and end is not None and start >= end:
        errors.append("Конец дневной зоны должен быть позже её начала.")
    if "defect_norm" in data["economics"] and data["economics"]["defect_norm"] is not None \
            and data["economics"]["defect_norm"] > 0.99:
        errors.append("Норма брака указывается долей (0,02 = 2%).")
    nodes = data.get("nodes") or []
    if not 1 <= len(nodes) <= 15:
        errors.append("В цепочке должно быть от 1 до 15 узлов.")
    ids = {str(n["id"]) for n in nodes if n.get("id")}
    seen = set()
    for i, n in enumerate(nodes, 1):
        if not str(n.get("name") or "").strip():
            errors.append(f"Узел {i}: укажите название.")
        if not n.get("id") or str(n["id"]) in seen:  # новый узел или копия: даём свободный id
            base, k = f"node_{i}_{slugify(n.get('name') or 'unit')}", 2
            new_id = base
            while new_id in ids or new_id in seen:
                new_id, k = f"{base}_{k}", k + 1
            n["id"] = new_id
        n["id"] = str(n["id"])
        if not re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", n["id"]):
            errors.append(f"Узел {i}: идентификатор — латиница, цифры, _ и -.")
        seen.add(n["id"])
        for f, (lo, hi) in NODE_NUM.items():
            if f in n:
                n[f] = _coerce(n[f], lo, hi, f"Узел «{n.get('name')}» → {f}", errors)
        th = n.get("thresholds") or {}
        for f in list(th):
            th[f] = _coerce(th[f], -1e6, 1e6, f"Узел «{n.get('name')}» → порог {f}", errors)
        if n.get("cycle_starts"):
            starts = [_coerce(x, 0, 48, f"Узел «{n.get('name')}» → начало цикла", errors) for x in n["cycle_starts"]]
            n["cycle_starts"] = [x for x in starts if x is not None]
    if errors:
        raise ApiError(422, " ".join(errors))
    if data["schedule"].get("shifts") is not None:
        data["schedule"]["shifts"] = int(data["schedule"]["shifts"])
    if data["schedule"].get("days_per_month") is not None:
        data["schedule"]["days_per_month"] = int(data["schedule"]["days_per_month"])
    return data


@app.put("/api/enterprise")
async def put_ent(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    uid = current_user(request)
    merged = copy.deepcopy(ent)
    for k in ("name", "industry", "product_unit", "schedule", "tariffs", "economics", "nodes"):
        if k in body:
            merged[k] = ({**ent[k], **body[k]} if k in NUM_FIELDS and isinstance(body[k], dict) else body[k])
    merged = validate_enterprise(merged)
    modes = {n["id"]: n.get("mode", "manual") for n in ent.get("nodes", [])}
    for n in merged["nodes"]:  # режим Live переключают датчики, а не форма профиля
        n["mode"] = modes.get(n["id"], "manual")
    merged["slug"] = merged.get("slug") or slugify(merged["name"])
    storage.save_enterprise(uid, merged, ent["id"])
    return {"enterprise": storage.get_enterprise(ent["id"], uid)}


async def _read_upload(file: UploadFile) -> bytes:
    content = await file.read()
    if len(content) > MAX_UPLOAD:
        raise ApiError(413, "Файл больше 15 МБ.")
    if not content:
        raise ApiError(400, "Файл пустой.")
    return content


def _sample(name: str) -> tuple[Path, str]:
    if name not in SAMPLES or not SAMPLES[name][0].exists():
        raise ApiError(404, "Такого примера нет.")
    return SAMPLES[name]


@app.get("/api/samples")
async def samples():
    return [{"id": k, "title": t, "file": f.name, "url": f"/samples/{k}"} for k, (f, t) in SAMPLES.items() if f.exists()]


@app.get("/samples/{name}")
async def sample_file(name: str):
    path, _ = _sample(name)
    return FileResponse(path, filename=path.name)


@app.post("/api/import")
async def import_data(request: Request, file: UploadFile = File(...), eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    uid = current_user(request)
    return _import_bytes(ent, uid, file.filename or "file", await _read_upload(file))


@app.post("/api/import/sample")
async def import_sample(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    uid = current_user(request)
    path, _ = _sample(str(body.get("name") or "datapack"))
    if path.suffix not in (".xlsx", ".csv"):
        raise ApiError(400, "Это не таблица — используйте разбор документов.")
    return _import_bytes(ent, uid, path.name, path.read_bytes())


def _import_bytes(ent: dict, uid: int, filename: str, content: bytes) -> dict:
    try:
        res = import_file(filename, content)
    except ImportErrorRu as exc:
        raise ApiError(400, str(exc)) from exc
    merged = merge_import(ent, res, filename)
    try:
        validate_enterprise(copy.deepcopy(merged))
    except ApiError as exc:
        raise ApiError(422, f"Файл прочитан, но данные не сохранены: {exc.message}") from exc
    storage.save_enterprise(uid, merged, ent["id"])
    return {"sheets": res["sheets"], "enterprise": storage.get_enterprise(ent["id"], uid)}


@app.post("/api/passport")
async def passport(request: Request, file: UploadFile = File(...), eid: int | None = Query(None)):
    """PDF техпаспорта или счёта за электроэнергию. Тип документа определяется автоматически."""
    uid = current_user(request)
    return _parse_document(uid, eid, await _read_upload(file), file.filename or "")


@app.post("/api/passport/sample")
async def passport_sample(request: Request, body: dict, eid: int | None = Query(None)):
    """Разбор файла-примера из data/samples в один клик (без поиска файла на диске)."""
    uid = current_user(request)
    path, _ = _sample(str(body.get("name") or ""))
    if path.suffix != ".pdf":
        raise ApiError(400, "Это не PDF — используйте импорт таблиц.")
    res = _parse_document(uid, eid, path.read_bytes(), path.name)
    res["filename"] = path.name
    return res


def _parse_document(uid: int, eid: int | None, content: bytes, filename: str) -> dict:
    try:
        res = extract.extract_passport(content, filename)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from exc
    res["node_patch"] = extract.fields_to_node_patch(res["fields"])
    if res["doc_type"] == "utility_bill":
        res["tariff_patch"] = extract.bill_to_tariffs(res["bill"])
        lst = storage.list_enterprises(uid)
        ent = storage.get_enterprise(eid if eid is not None else (lst[0]["id"] if lst else -1), uid)
        try:
            res["reconciliation"] = extract.reconcile_bill(res["bill"], analyze_any(validate_enterprise(copy.deepcopy(ent)))) if ent else []
        except ApiError:
            res["reconciliation"] = []
    return res


@app.post("/api/passport/apply")
async def passport_apply(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    uid = current_user(request)
    node_id, patch = body.get("node_id"), body.get("patch") or {}
    if not isinstance(patch, dict) or not isinstance(patch.get("thresholds") or {}, dict):
        raise ApiError(400, "patch — объект с полями узла.")
    node = next((n for n in ent["nodes"] if n["id"] == node_id), None)
    if not node:
        raise ApiError(404, "Выберите узел цепочки, к которому относится паспорт.")
    th = {**(node.get("thresholds") or {}), **(patch.pop("thresholds", None) or {})}
    node.update(patch)
    node["thresholds"] = th
    storage.save_enterprise(uid, validate_enterprise(ent), ent["id"])
    return {"enterprise": storage.get_enterprise(ent["id"], uid)}


# ------------------------------------------------------------- расчёты ---

@app.get("/api/analysis")
async def analysis(request: Request, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    return round_floats(analyze_any(validate_enterprise(ent)))


@app.get("/api/advice")
async def advice(request: Request, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    return round_floats(advisor.advise(analyze_any(validate_enterprise(ent))))


@app.post("/api/simulate")
async def simulate_api(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    if ent.get("industry") != "concrete_jbi" and not ent.get("journal"):
        raise ApiError(400, "Симулятор работает для производственной линии с журналом выпуска (кейс ЖБИ).")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "params — объект вида {\"raw_cost\": 2000}.")
    for k, val in params.items():
        try:
            if val is not None and not math.isfinite(float(val)):
                raise ValueError
        except (TypeError, ValueError):
            raise ApiError(400, f"Параметр {k}: «{val}» — не число.") from None
    return round_floats(simulate(validate_enterprise(ent), params))


@app.get("/api/benchmarks")
async def get_benchmarks():
    return benchmarks()


# ------------------------------------------------------------ Pro / Live ---

@app.post("/webhook")
async def webhook(request: Request):
    """Приём телеметрии (формат iot_emulator.py). Узел автоматически переходит в Live Stream."""
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"accepted": False, "error": "Тело запроса — не JSON."}, status_code=400)
    try:
        return detector.ingest(payload)
    except detector.TelemetryError as exc:
        return JSONResponse({"accepted": False, "error": str(exc)}, status_code=400)


@app.get("/api/live")
async def live(request: Request, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    st = detector.live_state(ent["id"])
    st["modes"] = {n["id"]: n.get("mode", "manual") for n in ent["nodes"]}
    st["slug"] = (EMULATOR_ID if ent.get("slug") == DEMO_SLUG
                  and storage.get_user(current_user(request))["email"] == DEMO_EMAIL else ent.get("slug"))
    return st


@app.post("/api/live/simulate")
async def live_simulate(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    action = body.get("action", "start")
    if action == "stop":
        detector.stop_emulator(ent["id"])
    elif action == "reset":
        detector.reset_live(ent["id"], ent)
    else:
        node_id = body.get("node_id") or "node_2_vibropress"
        if not any(n["id"] == node_id for n in ent["nodes"]):
            raise ApiError(400, f"Узла {node_id} нет в цепочке.")
        source = "camera" if body.get("source") == "camera" else "iot_sensor"
        try:
            interval, after = float(body.get("interval") or 2.0), int(body.get("anomaly_after") or 3)
        except (TypeError, ValueError):
            raise ApiError(400, "interval и anomaly_after — числа.") from None
        detector.start_emulator(ent["id"], node_id, interval, after, source=source)
    return detector.live_state(ent["id"]) | {"ok": True}


@app.post("/api/node-mode")
async def node_mode(request: Request, body: dict, eid: int | None = Query(None)):
    ent = current_enterprise(request, eid)
    uid = current_user(request)
    node = next((n for n in ent["nodes"] if n["id"] == body.get("node_id")), None)
    if node is None:
        raise ApiError(404, "Узел не найден в цепочке.")
    node["mode"] = "live" if body.get("mode") == "live" else "manual"
    storage.save_enterprise(uid, ent, ent["id"])
    detector.push_event(ent["id"], "info", f"Узел «{node.get('name')}» вручную переведён в "
                        + ("Live Stream: ждёт телеметрию на POST /webhook." if node["mode"] == "live" else "Manual Input."),
                        node["id"])
    return {"ok": True, "mode": node["mode"]}


@app.get("/api/health")
async def health():
    return {"ok": True, "ai": claude.status()}


# ---------------------------------------------------------------- UI ---

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/favicon.ico")
async def favicon():
    return Response(status_code=204)
