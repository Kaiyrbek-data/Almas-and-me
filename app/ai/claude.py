"""Подключение к Claude API. Если ключа нет — модули ИИ работают в офлайн-режиме (правила + шаблоны)."""
from __future__ import annotations

import os

MODEL = os.environ.get("QAZTWIN_MODEL", "claude-opus-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def available() -> bool:
    if os.environ.get("QAZTWIN_AI", "").lower() in ("off", "0", "false"):
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def client():
    import anthropic
    return anthropic.Anthropic(timeout=90.0, max_retries=1)


def describe_error(exc: Exception) -> str:
    import anthropic
    if isinstance(exc, anthropic.AuthenticationError):
        return "неверный ANTHROPIC_API_KEY"
    if isinstance(exc, anthropic.RateLimitError):
        return "превышен лимит запросов Claude API"
    if isinstance(exc, anthropic.APIStatusError):
        return f"ошибка Claude API {exc.status_code}"
    if isinstance(exc, anthropic.APIConnectionError):
        return "нет соединения с Claude API"
    return f"{type(exc).__name__}: {exc}"


def status() -> dict:
    return {"enabled": available(), "model": MODEL if available() else None,
            "mode": "Claude API" if available() else "офлайн: правила и шаблоны (ANTHROPIC_API_KEY не задан)"}
