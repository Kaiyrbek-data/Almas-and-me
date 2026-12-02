"""Запуск QazTwin Lite: python run.py  →  http://localhost:8000"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

for _stream in (sys.stdout, sys.stderr):
    # Вывод в файл/IDE на Windows идёт в cp1252 — кириллица роняла запуск (UnicodeEncodeError).
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

if sys.version_info < (3, 10):
    sys.exit("Нужен Python 3.10 или новее.")

try:
    import uvicorn
except ImportError:
    sys.exit("Не установлены зависимости. Выполните: pip install -r requirements.txt")

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    print(f"\n  QazTwin Lite: http://127.0.0.1:{port}\n  Webhook для датчиков: http://127.0.0.1:{port}/webhook\n"
          f"  Эмулятор организаторов (второй терминал):\n"
          f"    python tools/iot_emulator.py --url http://127.0.0.1:{port}/webhook --interval 2\n", flush=True)
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")
