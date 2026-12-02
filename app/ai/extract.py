"""Извлечение параметров из PDF/скана: техпаспорт станка или счёт за электроэнергию.

С ключом: Claude читает PDF напрямую (в т.ч. сканы — OCR делает модель), сам определяет тип документа
и возвращает JSON по схеме.
Без ключа: текстовый слой PDF (pypdf), тип по ключевым словам и регулярные выражения.
"""
from __future__ import annotations

import base64
import io
import logging
import re

from typing import Literal

from pydantic import BaseModel, Field

from . import claude

logging.getLogger("pypdf").setLevel(logging.ERROR)


class PassportFields(BaseModel):
    model: str | None = Field(None, description="Модель станка, например VP-120KZ")
    equipment_name: str | None = Field(None, description="Название оборудования")
    manufacturer: str | None = None
    node_hint: str | None = Field(None, description="Идентификатор узла из паспорта, например node_2_vibropress")
    power_kw: float | None = Field(None, description="Номинальная/установленная мощность, кВт")
    capacity_per_hour: float | None = Field(None, description="Номинальная производительность в час")
    capacity_unit: str | None = Field(None, description="Единица производительности, например м²/ч")
    maintenance_interval_motohours: float | None = Field(None, description="Межсервисный интервал ТО, моточасов")
    diagnostics_at_motohours: float | None = Field(None, description="Порог обязательной диагностики, моточасов")
    max_temp_c: float | None = Field(None, description="Критический/аварийный порог температуры, °C")
    max_vib_mm_s: float | None = Field(None, description="Аварийный порог виброскорости, мм/с")
    cycle_hours: float | None = Field(None, description="Длительность цикла, ч (для камер)")
    cycle_kwh: float | None = Field(None, description="Потребление за цикл, кВт·ч")
    energy_kwh_per_unit: float | None = Field(None, description="Удельный расход ЭЭ на единицу продукции")
    recommended_mode: str | None = Field(None, description="Рекомендуемый режим эксплуатации")
    notes: list[str] = Field(default_factory=list, description="Пункты регламента ТО и пороги дословно, кратко")


class BillFields(BaseModel):
    supplier: str | None = Field(None, description="Поставщик электроэнергии")
    account: str | None = Field(None, description="Лицевой счёт / договор")
    period: str | None = Field(None, description="Расчётный период, например 'октябрь 2026'")
    tariff_day: float | None = Field(None, description="Тариф дневной зоны, ₸/кВт·ч без НДС")
    tariff_night: float | None = Field(None, description="Тариф ночной зоны, ₸/кВт·ч без НДС")
    day_zone_start: float | None = Field(None, description="Начало дневной зоны, час (7 для 07:00)")
    day_zone_end: float | None = Field(None, description="Конец дневной зоны, час (23 для 23:00)")
    kwh_day: float | None = Field(None, description="Потребление в дневной зоне, кВт·ч")
    kwh_night: float | None = Field(None, description="Потребление в ночной зоне, кВт·ч")
    kwh_total: float | None = Field(None, description="Всего потреблено за период, кВт·ч")
    amount_kzt: float | None = Field(None, description="Итого к оплате за электроэнергию, ₸ без НДС")


class DocumentFields(BaseModel):
    doc_type: Literal["equipment_passport", "utility_bill", "other"] = Field(
        description="equipment_passport — техпаспорт станка; utility_bill — счёт за электроэнергию; other — другое")
    passport: PassportFields | None = Field(None, description="Заполняется для техпаспорта")
    bill: BillFields | None = Field(None, description="Заполняется для счёта за электроэнергию")


PROMPT = (
    "Это документ малого завода: технический паспорт промышленного оборудования или счёт за электроэнергию. "
    "Определи тип документа и извлеки параметры для цифрового двойника цеха в соответствующий блок. "
    "Числа переводи в float без единиц измерения (например, '30 кВт (380 В)' → 30, '1 682 353,40 ₸' → 1682353.4). "
    "Если параметра в документе нет — оставь null, ничего не придумывай. "
    "Для паспорта в notes перечисли пункты регламента ТО и критические пороги короткими фразами."
)

BILL_WORDS = re.compile(r"к\s*оплате|лицев\w*\s*сч[её]т|сч[её]т\w*\s*(?:на\s*оплату\s*)?за\s*электроэнерг", re.I)


def looks_like_bill(text: str) -> bool:
    return bool(BILL_WORDS.search(text)) and "паспорт" not in text.lower()


def pdf_text(content: bytes) -> str:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(content))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:  # noqa: BLE001
        return ""


def _num(s: str | None) -> float | None:
    if s is None:
        return None
    try:
        return float(s.replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def regex_extract(text: str) -> PassportFields:
    t = re.sub(r"[ \t]+", " ", text)
    f = PassportFields()
    m = re.search(r"Модель:\s*([A-ZА-Я0-9\-]+)", t)
    f.model = m.group(1) if m else None
    m = re.search(r"\((?:Узел\s*\d+:\s*)?(node_\d+_[a-z_]+)\)", t)
    f.node_hint = m.group(1) if m else None
    m = re.search(r"Производитель:\s*([^\n|]+)", t)
    f.manufacturer = m.group(1).strip() if m else None
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    for ln in lines:
        if "ПАСПОРТ" not in ln.upper() and not ln.startswith(("Модель", "1.", "2.", "•", "Документ")) and len(ln) > 25:
            f.equipment_name = ln
            break
    m = re.search(r"мощност\w*[^\d\n]{0,40}?([\d.,]+)\s*кВт", t, re.I)
    f.power_kw = _num(m.group(1)) if m else None
    m = re.search(r"производительность\s*([\d.,]+)\s*(м²/час|м²/ч|м2/ч|м³/ч|т/ч|шт/ч)", t, re.I)
    if m:
        f.capacity_per_hour, f.capacity_unit = _num(m.group(1)), m.group(2).replace("час", "ч")
    m = re.search(r"Каждые\s*(\d+)\s*моточас", t, re.I)
    f.maintenance_interval_motohours = _num(m.group(1)) if m else None
    m = re.search(r"достижении\s*(\d+)\s*моточас\w*\s*требуется\s*обязательная\s*диагностика", t, re.I)
    f.diagnostics_at_motohours = _num(m.group(1)) if m else None
    m = re.search(r"(?:критическ\w*\s*(?:порог|перегрев)\w*:?\s*>\s*)([\d.,]+)\s*°C", t, re.I)
    f.max_temp_c = _num(m.group(1)) if m else None
    m = re.search(r"аварийный\s*порог:?\s*>\s*([\d.,]+)\s*мм/с", t, re.I)
    f.max_vib_mm_s = _num(m.group(1)) if m else None
    m = re.search(r"цикла[^\n\d]{0,30}?([\d.,]+)\s*час", t, re.I)
    f.cycle_hours = _num(m.group(1)) if m else None
    m = re.search(r"цикл\w*\s*([\d.,]+)\s*кВт·?ч", t, re.I)
    f.cycle_kwh = _num(m.group(1)) if m else None
    m = re.search(r"([\d.,]+)\s*кВт·?ч/м²", t)
    f.energy_kwh_per_unit = _num(m.group(1)) if m else None
    m = re.search(r"Рекомендуемый режим эксплуатации\s*([^\n]+)", t)
    f.recommended_mode = m.group(1).strip() if m else None
    f.notes = [ln.lstrip("• ").strip() for ln in lines if ln.startswith("•")]
    return f


def _money(s: str | None) -> float | None:
    return _num(re.sub(r"[\s\u00a0\u202f]", "", s)) if s else None


def regex_bill(text: str) -> BillFields:
    t = re.sub(r"[ \t\u00a0\u202f]+", " ", text)
    b = BillFields()
    m = re.search(r"Поставщик:?\s*([^\n]+)", t)
    b.supplier = m.group(1).strip() if m else None
    m = re.search(r"Лицев\w*\s*сч[её]т:?\s*№?\s*([\w\-/]+)", t, re.I)
    b.account = m.group(1) if m else None
    m = re.search(r"(?:Расч[её]тный\s*)?период:?\s*([^\n]+)", t, re.I)
    b.period = m.group(1).strip() if m else None
    num = r"(\d[\d ]*(?:[.,]\d+)?)"
    for zone, attr in (("Дневн", "day"), ("Ночн", "night")):
        m = re.search(zone + r"\w*\s*зон\w*\s*\((\d{1,2}):\d{2}\s*[–—-]\s*(\d{1,2}):\d{2}\)\s*:?\s*" + num +
                      r"\s*кВт·?ч\s*[×x*]\s*" + num + r"\s*(?:₸|тг|тенге)", t, re.I)
        if m:
            setattr(b, f"kwh_{attr}", _money(m.group(3)))
            setattr(b, f"tariff_{attr}", _money(m.group(4)))
            if attr == "day":
                b.day_zone_start, b.day_zone_end = float(m.group(1)), float(m.group(2))
        else:
            m = re.search(zone + r"\w*[^\n\d]{0,40}?тариф\w*[^\n\d]{0,20}?" + num + r"\s*(?:₸|тг|тенге)", t, re.I) or \
                re.search(r"тариф\w*\s*" + zone + r"\w*[^\n\d]{0,30}?" + num + r"\s*(?:₸|тг|тенге)", t, re.I)
            if m:
                setattr(b, f"tariff_{attr}", _money(m.group(1)))
    m = re.search(r"(?:Итого|Всего)\s*потреблен\w*:?\s*" + num + r"\s*кВт", t, re.I)
    b.kwh_total = _money(m.group(1)) if m else (
        (b.kwh_day or 0) + (b.kwh_night or 0) if b.kwh_day is not None or b.kwh_night is not None else None)
    m = re.search(r"(?:Итого|Всего)\s*к\s*оплате[^\d\n]{0,30}" + num + r"\s*(?:₸|тг|тенге)", t, re.I)
    b.amount_kzt = _money(m.group(1)) if m else None
    return b


def claude_extract(content: bytes) -> DocumentFields:
    c = claude.client()
    resp = c.beta.messages.parse(
        model=claude.MODEL,
        max_tokens=16000,
        betas=[claude.FALLBACK_BETA],
        fallbacks="default",
        output_format=DocumentFields,
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                            "data": base64.standard_b64encode(content).decode()}},
            {"type": "text", "text": PROMPT},
        ]}],
    )
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        raise RuntimeError("Claude не вернул структурированный ответ")
    return resp.parsed_output


def extract_passport(content: bytes, filename: str = "") -> dict:
    """Техпаспорт или счёт за электроэнергию → поля. Тип документа определяется автоматически."""
    if not content:
        raise ValueError("Файл пустой.")
    if not content.startswith(b"%PDF"):
        raise ValueError("Это не PDF. Загрузите техпаспорт или счёт в формате PDF.")
    text = pdf_text(content)
    warning = None
    if claude.available():
        try:
            doc = claude_extract(content)
            return _result(doc, "claude", text, None)
        except Exception as exc:  # noqa: BLE001
            warning = f"Claude недоступен ({claude.describe_error(exc)}), использован офлайн-разбор."
    if not text.strip():
        raise ValueError("В PDF нет текстового слоя (скан). Для OCR сканов задайте ANTHROPIC_API_KEY — "
                         "Claude распознаёт изображение страницы.")
    if looks_like_bill(text):
        doc = DocumentFields(doc_type="utility_bill", bill=regex_bill(text))
    else:
        doc = DocumentFields(doc_type="equipment_passport", passport=regex_extract(text))
    return _result(doc, "regex", text, warning)


def _result(doc: DocumentFields, source: str, text: str, warning: str | None) -> dict:
    fields = (doc.passport or PassportFields()).model_dump()
    bill = doc.bill.model_dump() if doc.bill else None
    data = bill if doc.doc_type == "utility_bill" and bill else fields
    found = sum(1 for v in data.values() if v not in (None, [], ""))
    return {"source": source, "doc_type": doc.doc_type, "fields": fields, "bill": bill, "found": found,
            "warning": warning, "text_preview": text[:600]}


def bill_to_tariffs(b: dict | None) -> dict:
    """Поля счёта → изменения тарифов предприятия."""
    if not b:
        return {}
    out = {"day": b.get("tariff_day"), "night": b.get("tariff_night"),
           "day_start": b.get("day_zone_start"), "day_end": b.get("day_zone_end")}
    return {k: v for k, v in out.items() if v is not None}


def fields_to_node_patch(f: dict) -> dict:
    """Поля паспорта → изменения узла цепочки."""
    patch, th = {}, {}
    if f.get("power_kw") is not None:
        patch["power_kw"] = f["power_kw"]
    if f.get("capacity_per_hour") is not None and "м³" not in (f.get("capacity_unit") or ""):
        patch["capacity_per_hour"] = f["capacity_per_hour"]
    if f.get("maintenance_interval_motohours") is not None:
        patch["maintenance_interval"] = f["maintenance_interval_motohours"]
    if f.get("diagnostics_at_motohours") is not None:
        patch["diagnostics_at"] = f["diagnostics_at_motohours"]
    if f.get("cycle_hours") is not None:
        patch["cycle_hours"] = f["cycle_hours"]
    if f.get("cycle_kwh") is not None:
        patch["cycle_kwh"] = f["cycle_kwh"]
    if f.get("max_temp_c") is not None:
        th["max_temp_c"] = f["max_temp_c"]
    if f.get("max_vib_mm_s") is not None:
        th["max_vib_mm_s"] = f["max_vib_mm_s"]
    if th:
        patch["thresholds"] = th
    patch["passport"] = {k: f.get(k) for k in ("model", "manufacturer", "recommended_mode", "notes", "energy_kwh_per_unit")}
    return patch


def reconcile_bill(bill: dict | None, analysis: dict) -> list[dict]:
    """Сверка счёта с двойником: кВт·ч и сумма за месяц, тарифы. Допуск ±5%."""
    if not bill or not analysis:
        return []
    k, t = analysis.get("kpis") or {}, analysis.get("tariff") or {}
    pairs = [("Потреблено за месяц, кВт·ч", bill.get("kwh_total"), k.get("kwh_total")),
             ("Сумма за электроэнергию, ₸", bill.get("amount_kzt"), k.get("energy_cost")),
             ("Дневной тариф, ₸/кВт·ч", bill.get("tariff_day"), t.get("day")),
             ("Ночной тариф, ₸/кВт·ч", bill.get("tariff_night"), t.get("night"))]
    out = []
    for label, b, ours in pairs:
        if b is None or ours is None:
            continue
        dev = (float(ours) - float(b)) / float(b) * 100 if b else None
        out.append({"label": label, "bill": b, "twin": ours, "deviation_pct": dev,
                    "ok": dev is not None and abs(dev) <= 5.0})
    return out
