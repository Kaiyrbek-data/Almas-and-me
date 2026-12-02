"""Импорт дата-пака: .xlsx (все листы или один) и .csv. Тип листа определяется по заголовкам,
а не по имени листа, поэтому жюри может загрузить листы как отдельные файлы.

Производные колонки (доля брака, итоги) пересчитываются заново: после пересохранения в CSV
кэша формул Excel нет.
"""
from __future__ import annotations

import ast
import csv
import io
import operator
import re
from datetime import date, datetime, timedelta

from ..engine.model import DEFAULT_THRESHOLDS, as_fraction


class ImportErrorRu(ValueError):
    """Понятная пользователю ошибка импорта."""


# ------------------------------------------------------------- чтение ---

def read_tables(filename: str, content: bytes) -> list[tuple[str, list[list]]]:
    name = (filename or "").lower()
    if not content:
        raise ImportErrorRu("Файл пустой.")
    if name.endswith((".xlsx", ".xlsm")):
        return _read_xlsx(content)
    if name.endswith((".csv", ".txt")):
        return [(filename, _read_csv(content))]
    if name.endswith(".xls"):
        raise ImportErrorRu("Старый формат .xls не поддерживается — сохраните файл как .xlsx или .csv.")
    raise ImportErrorRu("Поддерживаются файлы .xlsx и .csv. Для PDF-паспортов используйте раздел «Паспорт станка».")


def _read_xlsx(content: bytes) -> list[tuple[str, list[list]]]:
    import openpyxl
    try:
        wb_vals = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
        wb_form = openpyxl.load_workbook(io.BytesIO(content), data_only=False, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise ImportErrorRu(f"Не удалось открыть Excel-файл: {exc}") from exc
    out = []
    for ws_v, ws_f in zip(wb_vals.worksheets, wb_form.worksheets):
        rows = []
        for rv, rf in zip(ws_v.iter_rows(values_only=True), ws_f.iter_rows(values_only=True)):
            row = []
            for v, f in zip(rv, rf):
                if v is None and isinstance(f, str) and f.startswith("="):
                    v = safe_eval_formula(f)  # нет кэша формулы — считаем арифметику сами
                row.append(v)
            rows.append(row)
        out.append((ws_v.title, rows))
    return out


def _read_csv(content: bytes) -> list[list]:
    text = None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ImportErrorRu("Не удалось определить кодировку CSV (ожидается UTF-8 или Windows-1251).")
    sample = text[:5000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        delim = dialect.delimiter
    except csv.Error:
        delim = ";" if sample.count(";") > sample.count(",") else ","
    return [row for row in csv.reader(io.StringIO(text), delimiter=delim)]


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def safe_eval_formula(formula: str):
    """Считает только чистую арифметику ('=10*(55.3-0.02*790)*1850'). Ссылки на ячейки → None."""
    expr = formula.lstrip("=").replace(",", ".")
    try:
        node = ast.parse(expr, mode="eval").body
    except SyntaxError:
        return None

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError
    try:
        return float(ev(node))
    except (ValueError, ZeroDivisionError, TypeError):
        return None


def to_num(v):
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return float(v)
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(" ", "").replace(" ", "").replace(" ", "")
    s = re.sub(r"[₸%a-zA-Zа-яА-Я/²³·]+$", "", s)
    if s.startswith("="):
        return safe_eval_formula(s)
    s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def to_date(v) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 < v < 80000:
        return (date(1899, 12, 30) + timedelta(days=int(v))).isoformat()  # серийный номер даты Excel
    s = str(v).strip()
    if re.fullmatch(r"\d{5}(\.0+)?", s) and 20000 < float(s) < 80000:
        return (date(1899, 12, 30) + timedelta(days=int(float(s)))).isoformat()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _cell(row, i):
    return row[i] if i is not None and i < len(row) else None


def _norm(s) -> str:
    return str(s or "").strip().lower().replace("ё", "е")


# --------------------------------------------------------- распознавание ---

KINDS = {
    "params": lambda h: "параметр" in h and "значение" in h,
    "journal": lambda h: "факт" in h and "брак" in h,
    "metal": lambda h: "участок" in h and "простой" in h,
    "mill": lambda h: "зерно" in h,
    "reference": lambda h: "статья потерь" in h,
}

KIND_TITLES = {
    "params": "Параметры и экономика",
    "journal": "Сменный журнал производства",
    "metal": "Журнал цеха металлоконструкций",
    "mill": "Журнал мельничного комплекса",
    "reference": "Эталонный расчёт потерь",
}


def classify(rows: list[list]) -> tuple[str | None, int | None]:
    for i, row in enumerate(rows[:8]):
        h = " | ".join(_norm(c) for c in row if c is not None)
        for kind, test in KINDS.items():
            if test(h):
                return kind, i
    return None, None


def find_title(rows: list[list]) -> str | None:
    for row in rows[:3]:
        for c in row:
            m = re.search(r"(ТОО|АО|ИП)\s*«[^»]+»", str(c or ""))
            if m:
                return m.group(0)
    return None


# ------------------------------------------------------------ парсеры ---

def parse_params(rows: list[list], hdr: int) -> dict:
    sched, tariffs, econ, nodes = {}, {}, {}, []
    extra = {}
    unit = None
    for row in rows[hdr + 1:]:
        name = str(_cell(row, 1) or "").strip()
        if not name:
            continue
        val = _cell(row, 2)
        num = to_num(val)
        uom = _norm(_cell(row, 3))
        note = str(_cell(row, 4) or "")
        n = _norm(name)
        if num is None and any(k in n for k in ("количество смен", "продолжительность смены", "рабочих дней")):
            continue  # пустое значение: оставляем график по умолчанию, пользователь заполнит в профиле
        if "количество смен" in n:
            sched["shifts"] = int(num)
            m = re.search(r"(\d{1,2}):(\d{2})\s*-", note)
            if m:
                sched["first_shift_start"] = int(m.group(1)) + int(m.group(2)) / 60
        elif "продолжительность смены" in n:
            sched["shift_hours"] = num
        elif "рабочих дней" in n:
            sched["days_per_month"] = int(num)
        elif "дневной тариф" in n:
            tariffs["day"] = num
            m = re.search(r"(\d{1,2}):\d{2}\s*-\s*(\d{1,2}):\d{2}", name)
            if m:
                tariffs["day_start"], tariffs["day_end"] = int(m.group(1)), int(m.group(2))
        elif "ночной тариф" in n:
            tariffs["night"] = num
        elif "номинальный выпуск" in n:
            econ["nominal_output_per_day"] = num
            unit = (uom.split("/")[0] or None) if uom else None
        elif "отпускная цена" in n or n.startswith("цена"):
            econ["price_per_unit"] = num
        elif "сырье" in n:
            econ["raw_cost_per_unit"] = num
        elif "цеховой персонал" in n or "численность" in n:
            econ["headcount"] = int(num) if num is not None else None
        elif "средний оклад" in n:
            econ["avg_salary"] = num
        elif "фот" in n:
            econ["payroll_month"] = num
        elif "плановая" in n and "себестоимость" in n:
            econ["planned_cost_per_unit"] = num
        elif n.startswith("узел") or "оборудование" in _norm(_cell(row, 0)):
            nodes.append(_parse_node_row(name, num, note, len(nodes) + 1))
        elif "нормативный брак" in n:
            econ["defect_norm"] = as_fraction(val)
        elif "фактический брак" in n:
            econ["actual_defect"] = as_fraction(val)
        elif "моточас" in n:
            extra["press_motohours"] = num
        elif "внепланового ремонта" in n:
            econ["unplanned_repair_cost"] = num
            m = re.search(r"(\d+)\s*дн", note)
            if m:
                econ["repair_downtime_days"] = int(m.group(1))
    for node in nodes:
        if node["kind"] == "press" and extra.get("press_motohours") is not None:
            node["motohours"] = extra["press_motohours"]
    out = {"schedule": sched, "tariffs": tariffs, "economics": econ, "nodes": nodes}
    if unit:
        out["product_unit"] = unit
    return out


NODE_KINDS = [
    (("бетоносмес", "смесит", "бсу"), "mixer", "bsu"),
    (("пресс",), "press", "vibropress"),
    (("пропар", "камера", "тво"), "steam_chamber", "steam_chamber"),
    (("упаков", "паллет"), "packaging", "packaging"),
]


def guess_kind(name: str) -> tuple[str, str]:
    n = _norm(name)
    for keys, kind, suffix in NODE_KINDS:
        if any(k in n for k in keys):
            return kind, suffix
    return "generic", "unit"


def _parse_node_row(name: str, power, note: str, idx: int) -> dict:
    m = re.match(r"\s*Узел\s*(\d+)\s*:\s*(.+)", name, re.I)
    number = int(m.group(1)) if m else idx
    title = (m.group(2) if m else name).strip()
    title = re.sub(r"\s*\((электрическая|электрический)\)", "", title).strip()
    kind, suffix = guess_kind(title)
    node = {"id": f"node_{number}_{suffix}", "name": title, "kind": kind, "power_kw": power, "mode": "manual"}
    cap = re.search(r"Производительность\s*([\d.,]+)\s*(м³/ч|м2/ч|м²/ч|т/ч|шт/ч)", note)
    if cap:
        val, cu = float(cap.group(1).replace(",", ".")), cap.group(2)
        node["capacity_native"], node["capacity_native_unit"] = val, cu
        if cu == "м³/ч":  # бетон → плитка 60 мм: 1 м³ = 16,67 м²
            node["units_per_native"] = round(1 / 0.06, 4)
            node["capacity_per_hour"] = round(val / 0.06, 2)
        else:
            node["capacity_per_hour"] = val
    to = re.search(r"ТО каждые\s*(\d+)\s*моточас", note)
    if to:
        node["maintenance_interval"] = float(to.group(1))
    cyc = re.search(r"(\d+)\s*цикл\w*\s*по\s*([\d.,]+)\s*ч", note)
    if cyc:
        node["cycles_per_day"] = int(cyc.group(1))
        node["cycle_hours"] = float(cyc.group(2).replace(",", "."))
    kwh = re.search(r"([\d.,]+)\s*кВт·?ч/цикл", note)
    if kwh:
        node["cycle_kwh"] = float(kwh.group(1).replace(",", "."))
    idle = re.search(r"([\d.,]+)\s*ч\s*холост", note)
    if idle:
        node["idle_hours_per_day"] = float(idle.group(1).replace(",", "."))
    if node["id"] in DEFAULT_THRESHOLDS:
        node["thresholds"] = dict(DEFAULT_THRESHOLDS[node["id"]])
    return node


def _colmap(header: list, spec: dict) -> dict:
    cols = {}
    hs = [_norm(c) for c in header]
    for key, test in spec.items():
        for i, h in enumerate(hs):
            if h and test(h) and i not in cols.values():
                cols[key] = i
                break
    return cols


JOURNAL_SPEC = {
    "date": lambda h: h.startswith("дата"),
    "shift": lambda h: h.startswith("смена"),
    "plan": lambda h: "план" in h,
    "fact": lambda h: "факт" in h,
    "defect": lambda h: h.startswith("брак") and "доля" not in h,
    "defect_rate": lambda h: "доля брака" in h,
    "kwh_main": lambda h: "бсу" in h or ("ээ" in h and "пресс" in h)
                          or (("ээ" in h or "электроэнерг" in h or "квт·ч" in h or "квт*ч" in h)
                              and not any(w in h for w in ("пропар", "камер", "тво", "удельн"))),
    "kwh_steam": lambda h: "пропар" in h or ("камер" in h and ("ээ" in h or "квт" in h)),
    "idle_hours": lambda h: "холост" in h,
    "motohours": lambda h: "моточас" in h,
    "note": lambda h: "замечан" in h or "статус" in h or "комментар" in h,
}


def parse_journal(rows: list[list], hdr: int) -> list[dict]:
    cols = _colmap(rows[hdr], JOURNAL_SPEC)
    if "fact" not in cols:
        raise ImportErrorRu("В журнале не найдена колонка «Выпуск факт».")
    out = []
    for row in rows[hdr + 1:]:
        d = to_date(_cell(row, cols.get("date")))
        if not d:
            continue  # пустые строки, «ИТОГО ЗА МЕСЯЦ»
        fact = to_num(_cell(row, cols["fact"]))
        if fact is None:
            continue
        if fact < 0:
            raise ImportErrorRu(f"Отрицательный выпуск в строке за {d}.")
        defect = to_num(_cell(row, cols.get("defect")))
        if defect is None and cols.get("defect_rate") is not None:
            rate = as_fraction(_cell(row, cols["defect_rate"]))
            defect = rate * fact if rate is not None else None
        rec = {
            "date": d,
            "shift": str(_cell(row, cols.get("shift")) or "Смена 1"),
            "plan": to_num(_cell(row, cols.get("plan"))),
            "fact": fact,
            "defect": defect or 0.0,
            "kwh_main": to_num(_cell(row, cols.get("kwh_main"))),
            "kwh_steam": to_num(_cell(row, cols.get("kwh_steam"))),
            "idle_hours": to_num(_cell(row, cols.get("idle_hours"))),
            "motohours": to_num(_cell(row, cols.get("motohours"))),
            "note": (str(_cell(row, cols.get("note"))).strip() if _cell(row, cols.get("note")) else None),
        }
        out.append(rec)
    if not out:
        raise ImportErrorRu("В журнале нет строк с датой и выпуском.")
    return out


METAL_SPEC = {
    "date": lambda h: h.startswith("дата"),
    "area": lambda h: "участок" in h,
    "equipment": lambda h: "оборудован" in h,
    "power_kw": lambda h: "мощность" in h,
    "work_hours": lambda h: "время работы" in h,
    "idle_hours": lambda h: "простой" in h and "причина" not in h,
    "output_t": lambda h: "выпуск" in h,
    "waste_kg": lambda h: "брак" in h or "отход" in h,
    "reason": lambda h: "причина" in h,
}

MILL_SPEC = {
    "date": lambda h: h.startswith("дата"),
    "line": lambda h: "линия" in h,
    "grain_t": lambda h: "зерно" in h,
    "flour_top_t": lambda h: "в/с" in h,
    "flour_first_t": lambda h: "1/с" in h,
    "bran_t": lambda h: "отруб" in h,
    "kwh": lambda h: "расход ээ" in h or ("ээ" in h and "удельн" not in h),
}


def parse_generic(rows: list[list], hdr: int, spec: dict, text_keys: tuple) -> list[dict]:
    cols = _colmap(rows[hdr], spec)
    out = []
    for row in rows[hdr + 1:]:
        d = to_date(_cell(row, cols.get("date")))
        if not d:
            continue
        rec = {"date": d}
        for key, idx in cols.items():
            if key == "date":
                continue
            v = _cell(row, idx)
            rec[key] = (str(v).strip() if v is not None else None) if key in text_keys else to_num(v)
        out.append(rec)
    return out


def parse_reference(rows: list[list], hdr: int) -> dict:
    ref = {}
    rows_v = rows[hdr + 1:]
    for row in rows_v:
        label = _norm(_cell(row, 0))
        val = to_num(_cell(row, 2))
        if not label:
            continue
        if "итого" in label:
            key = "total"
        elif "авари" in label or "справочно" in label:
            key = "wear"
        elif "брак" in label:
            key = "defect"
        elif "холост" in label:
            key = "idle"
        elif "ночн" in label:
            key = "night_shift"
        else:
            continue
        ref[key] = val
    if ref.get("total") is None and all(ref.get(k) is not None for k in ("defect", "idle", "night_shift")):
        ref["total"] = ref["defect"] + ref["idle"] + ref["night_shift"]
    return ref


# --------------------------------------------------------- точка входа ---

def import_file(filename: str, content: bytes) -> dict:
    """Возвращает {'parts': {...}, 'sheets': [...]} — что найдено в файле."""
    tables = read_tables(filename, content)
    parts: dict = {}
    sheets = []
    for sheet_name, rows in tables:
        kind, hdr = classify(rows)
        info = {"sheet": sheet_name, "kind": kind, "title": KIND_TITLES.get(kind, "не распознан")}
        if kind is None:
            info["rows"] = 0
            sheets.append(info)
            continue
        title = find_title(rows)
        if kind == "params":
            p = parse_params(rows, hdr)
            parts["params"] = p
            if title:
                parts["name"] = title
            info["rows"] = len(p["nodes"])
            info["summary"] = f"{len(p['nodes'])} узлов, тарифы, экономика"
        elif kind == "journal":
            j = parse_journal(rows, hdr)
            parts["journal"] = j
            info["rows"] = len(j)
            info["summary"] = f"{len(j)} смен, {j[0]['date']} — {j[-1]['date']}"
            if title and "name" not in parts:
                parts["name"] = title
        elif kind == "metal":
            m = parse_generic(rows, hdr, METAL_SPEC, ("area", "equipment", "reason"))
            parts["metal"] = m
            parts["metal_name"] = title
            info["rows"] = len(m)
            info["summary"] = f"{len(m)} записей по участкам"
        elif kind == "mill":
            m = parse_generic(rows, hdr, MILL_SPEC, ("line",))
            parts["mill"] = m
            parts["mill_name"] = title
            info["rows"] = len(m)
            info["summary"] = f"{len(m)} суток помола"
        elif kind == "reference":
            r = parse_reference(rows, hdr)
            parts["reference"] = r
            info["rows"] = len(r)
            info["summary"] = "эталон для сверки потерь"
        sheets.append(info)
    if not parts:
        raise ImportErrorRu("Не нашли знакомых таблиц: ожидаются листы дата-пака (параметры, сменный журнал, "
                            "журналы металлоцеха или мельницы, эталон потерь).")
    return {"parts": parts, "sheets": sheets}
