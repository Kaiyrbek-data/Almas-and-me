"""ИИ-советник: превращает находки расчётного движка в управленческие рекомендации.

Числа в рекомендациях берутся только из движка. Ответ Claude проверяется: если в тексте
появилось число, которого нет во входных данных, рекомендация заменяется шаблонной.
"""
from __future__ import annotations

import hashlib
import json
import re

from pydantic import BaseModel, Field

from ..engine.model import fmt_num
from . import claude

_CACHE: dict[str, dict] = {}


class Recommendation(BaseModel):
    finding_id: str = Field(description="id находки из входных данных")
    title: str = Field(description="Короткий заголовок действия, до 8 слов")
    text: str = Field(description="2–3 предложения для директора: что происходит, почему, что сделать")


class Advice(BaseModel):
    summary: str = Field(description="Одна-две фразы: главное для руководителя")
    recommendations: list[Recommendation]


SYSTEM = (
    "Ты — инженер-технолог и экономист, советник директора малого завода в Казахстане. "
    "Тебе дают результаты точного расчёта цифрового двойника (JSON). Пиши по-русски, просто и конкретно, "
    "без воды. Используй ТОЛЬКО числа из входных данных, ничего не пересчитывай и не придумывай новых сумм. "
    "Суммы пиши в тенге с пробелами между разрядами, как во входных данных."
)


def _payload(analysis: dict) -> dict:
    k = analysis.get("kpis", {})
    return {
        "enterprise": analysis.get("enterprise"),
        "total_loss_kzt": fmt_num(analysis.get("total_loss") or 0),
        "findings": [{
            "id": f["id"], "title": f["title"], "severity": f["severity"],
            "loss_kzt": fmt_num(f["loss_kzt"]) if f.get("loss_kzt") is not None else None,
            "in_monthly_total": f.get("in_total"), "formula": f.get("formula"),
            "details": f.get("details"), "engine_action": f.get("action"),
        } for f in analysis.get("findings", [])],
        "kpis": {key: (fmt_num(v * 100, 1) + "%" if isinstance(v, float) and key in ("oee", "oee_target", "defect_rate", "oee_last_week") and v is not None
                       else (fmt_num(v, 2) if isinstance(v, float) else v))
                 for key, v in k.items() if key in ("oee", "oee_last_week", "oee_target", "defect_rate",
                                                     "kwh_per_unit", "kwh_per_unit_benchmark")},
        "bottleneck": analysis.get("bottleneck"),
        "benchmarks": [{
            "label": b["label"], "ours": fmt_num(b["ours"], 2), "benchmark": fmt_num(b["benchmark"], 2),
            "unit": b["unit"], "status": b["status"], "comment": b["comment"],
        } for b in analysis.get("benchmark_table") or []],
        "insights": [{"id": i["id"], "title": i["title"], "text": i["text"], "engine_action": i.get("action")}
                     for i in analysis.get("insights") or []],
        "anomalies": [{"title": x["title"], "text": x["text"]} for x in analysis.get("anomalies") or []],
    }


def _norm_num(m: str) -> str:
    s = re.sub(r"[\s ]", "", m).replace(",", ".")
    try:
        return f"{float(s):.2f}".rstrip("0").rstrip(".")
    except ValueError:
        return s


def _numbers(s: str) -> set[str]:
    return {_norm_num(m) for m in re.findall(r"\d[\d\s ]*(?:[.,]\d+)?", s)}


def _allowed(payload: dict) -> set[str]:
    return _numbers(json.dumps(payload, ensure_ascii=False))


def template_advice(analysis: dict) -> dict:
    recs = []
    for f in analysis.get("findings", []):
        loss = f.get("loss_kzt")
        money = f"{fmt_num(loss)} ₸" if loss is not None else None
        if f["id"] == "wear":
            text = (f"{f['details']} Пропуск ТО грозит внеплановым ремонтом на {money} и простоем. "
                    f"{f['action']}")
        elif f["id"] == "defect":
            text = (f"{f['details']} За период потеряно {money} сырья. Причина совпадает с износом пресса — "
                    f"{f['action'][0].lower() + f['action'][1:]}")
        elif f["id"] == "night_shift":
            text = f"{f['details']} Экономия ≈ {money} в месяц. {f['action']}"
        elif f["id"] == "idle":
            text = f"{f['details']} Это {money} в месяц впустую. {f['action']}"
        else:
            text = f"{f.get('details') or ''} {('Эффект: ' + money + '. ') if money else ''}{f['action']}".strip()
        recs.append({"finding_id": f["id"], "title": f["title"], "text": text, "effect_kzt": loss,
                     "in_total": f.get("in_total"), "severity": f["severity"]})
    for i in analysis.get("insights") or []:
        recs.append({"finding_id": i["id"], "title": i["title"], "text": f"{i['text']} {i.get('action') or ''}".strip(),
                     "effect_kzt": None, "in_total": False, "severity": i.get("severity", "info")})
    total = analysis.get("total_loss") or 0
    summary = (f"Двойник нашёл {sum(1 for f in analysis.get('findings', []) if f.get('in_total'))} узких места "
               f"на {fmt_num(total)} ₸ в месяц." if total else "Существенных измеримых потерь не найдено.")
    if any(f["id"] == "wear" for f in analysis.get("findings", [])):
        summary += " Первое действие — ТО вибропресса, иначе риск аварии."
    bn = next((i for i in analysis.get("insights") or [] if i["id"] == "bottleneck"), None)
    if bn:
        summary += f" {bn['title']}."
    return {"source": "template", "summary": summary, "recommendations": recs}


def advise(analysis: dict) -> dict:
    payload = _payload(analysis)
    key = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if key in _CACHE:
        return _CACHE[key]
    base = template_advice(analysis)
    if not claude.available() or not analysis.get("findings"):
        base["note"] = claude.status()["mode"]
        return base
    try:
        c = claude.client()
        resp = c.beta.messages.parse(
            model=claude.MODEL,
            max_tokens=16000,
            betas=[claude.FALLBACK_BETA],
            fallbacks="default",
            system=SYSTEM,
            output_format=Advice,
            messages=[{"role": "user", "content":
                       "Результаты расчёта:\n" + json.dumps(payload, ensure_ascii=False, indent=1) +
                       "\n\nДай по одной рекомендации на каждую находку из findings и на каждый пункт insights "
                       "(finding_id — id из списка), в порядке приоритета. Сравни показатели с отраслевыми "
                       "ориентирами из benchmarks и объясни найденные аномалии."}],
        )
        if resp.stop_reason == "refusal" or resp.parsed_output is None:
            raise RuntimeError("пустой ответ")
        adv: Advice = resp.parsed_output
    except Exception as exc:  # noqa: BLE001
        base["note"] = f"Claude недоступен ({claude.describe_error(exc)}) — показаны шаблонные рекомендации."
        return base
    allowed = _allowed(payload)
    by_id = {r["finding_id"]: r for r in base["recommendations"]}
    out, replaced = [], 0
    for r in adv.recommendations:
        tpl = by_id.get(r.finding_id)
        if not tpl:
            continue
        extra = {n for n in _numbers(r.text + " " + r.title) if n not in allowed and len(n.replace(".", "")) > 1}
        if extra:  # модель «придумала» число — берём шаблон
            replaced += 1
            out.append(tpl)
            continue
        out.append({**tpl, "title": r.title, "text": r.text})
    for fid, tpl in by_id.items():
        if fid not in {r["finding_id"] for r in out}:
            out.append(tpl)
    summary = adv.summary
    if {n for n in _numbers(summary) if n not in allowed and len(n.replace(".", "")) > 1}:
        summary, replaced = base["summary"], replaced + 1
    result = {"source": "claude", "model": claude.MODEL, "summary": summary, "recommendations": out,
              "checked": f"Числа сверены с расчётом движка; заменено шаблоном: {replaced}."}
    _CACHE[key] = result
    return result
