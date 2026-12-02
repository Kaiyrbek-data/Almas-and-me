"""Извлечение параметров станка из PDF/скана техпаспорта.

С ключом: Claude читает PDF напрямую (в т.ч. сканы — OCR делает модель) и возвращает JSON по схеме.
Без ключа: текстовый слой PDF (pypdf) + регулярные выражения.
"""
from __future__ import annotations

import base64
import io
import logging
import re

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


PROMPT = (
    "Это технический паспорт промышленного оборудования. Извлеки параметры для цифрового двойника цеха. "
    "Числа переводи в float без единиц измерения (например, '30 кВт (380 В)' → 30). "
    "Если параметра в документе нет — оставь null, ничего не придумывай. "
    "В notes перечисли пункты регламента ТО и критические пороги короткими фразами."
)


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


def claude_extract(content: bytes) -> PassportFields:
    c = claude.client()
    resp = c.beta.messages.parse(
        model=claude.MODEL,
        max_tokens=16000,
        betas=[claude.FALLBACK_BETA],
        fallbacks="default",
        output_format=PassportFields,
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
    if not content:
        raise ValueError("Файл пустой.")
    if not content.startswith(b"%PDF"):
        raise ValueError("Это не PDF. Загрузите техпаспорт или счёт в формате PDF.")
    text = pdf_text(content)
    warning = None
    if claude.available():
        try:
            fields = claude_extract(content)
            return _result(fields, "claude", text, None)
        except Exception as exc:  # noqa: BLE001
            warning = f"Claude недоступен ({claude.describe_error(exc)}), использован офлайн-разбор."
    if not text.strip():
        raise ValueError("В PDF нет текстового слоя (скан). Для OCR сканов задайте ANTHROPIC_API_KEY — "
                         "Claude распознаёт изображение страницы.")
    return _result(regex_extract(text), "regex", text, warning)


def _result(fields: PassportFields, source: str, text: str, warning: str | None) -> dict:
    data = fields.model_dump()
    found = sum(1 for k, v in data.items() if v not in (None, [], ""))
    return {"source": source, "fields": data, "found": found, "warning": warning,
            "text_preview": text[:600]}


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
