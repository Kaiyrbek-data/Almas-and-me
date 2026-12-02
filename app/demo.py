"""Демо-кабинет «АстанаБетонПром» из дата-пака организаторов.

Создаётся по кнопке «Демо-вход» или по первому пакету эмулятора с enterprise_id
astana-beton-prom — поэтому iot_emulator.py работает сразу после `python run.py`,
даже если в браузер ещё никто не заходил.
"""
from __future__ import annotations

import threading
from pathlib import Path

from . import storage
from .enterprise import blank_enterprise, merge_import
from .importers.excel_csv import import_file

DATAPACK = Path(__file__).resolve().parents[1] / "data" / "QazTwin_Lite_DataPack.xlsx"
DEMO_EMAIL = "demo@qaztwin.kz"
DEMO_PASSWORD = "demo12345"
DEMO_SLUG = "astanabetonprom"       # slug, который двойник выводит из названия предприятия
EMULATOR_ID = "astana-beton-prom"   # enterprise_id в пакетах iot_emulator.py
_lock = threading.Lock()


def create_from_datapack(uid: int) -> int:
    res = import_file(DATAPACK.name, DATAPACK.read_bytes())
    ent = merge_import(blank_enterprise("concrete_jbi"), res, DATAPACK.name)
    return storage.save_enterprise(uid, ent)


def ensure_demo() -> int:
    """Возвращает id демо-пользователя; при первом вызове создаёт его и предприятие."""
    with _lock:
        u = storage.user_by_email(DEMO_EMAIL)
        uid = u["id"] if u else storage.create_user(DEMO_EMAIL, DEMO_PASSWORD, "Демо-технолог")
        if not storage.list_enterprises(uid):
            create_from_datapack(uid)
        return uid


def demo_enterprise() -> dict | None:
    """Предприятие, которому адресованы пакеты эмулятора организаторов."""
    ent = storage.enterprise_by_slug(DEMO_SLUG, owner_email=DEMO_EMAIL)
    if ent is None:
        ensure_demo()
        ent = storage.enterprise_by_slug(DEMO_SLUG, owner_email=DEMO_EMAIL)
    return ent
