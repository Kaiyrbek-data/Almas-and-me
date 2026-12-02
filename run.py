"""Запуск QazTwin Lite: python run.py  →  http://127.0.0.1:8000 (браузер откроется сам).

Параметры: --no-browser (не открывать браузер), переменные окружения PORT и HOST.
"""
import os
import socket
import sys
import threading
import webbrowser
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


def port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    if not port_is_free(host, port):
        sys.exit(f"\n  Порт {port} занят (возможно, QazTwin Lite уже запущен — откройте http://127.0.0.1:{port}).\n"
                 f"  Другой порт: PORT=8010 python run.py   (PowerShell: $env:PORT=8010; python run.py)\n")
    url = f"http://127.0.0.1:{port}"
    print(f"\n  QazTwin Lite: {url}\n  Webhook для датчиков: {url}/webhook\n"
          f"  Эмулятор организаторов (второй терминал):\n"
          f"    python tools/iot_emulator.py --url {url}/webhook --interval 2\n"
          f"  Остановить сервер: Ctrl+C\n", flush=True)
    if "--no-browser" not in sys.argv and os.environ.get("QAZTWIN_NO_BROWSER") != "1":
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")
