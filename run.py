"""Запуск QazTwin Lite: python run.py  →  http://localhost:8000"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if sys.version_info < (3, 10):
    sys.exit("Нужен Python 3.10 или новее.")

try:
    import uvicorn
except ImportError:
    sys.exit("Не установлены зависимости. Выполните: pip install -r requirements.txt")

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    print(f"\n  QazTwin Lite: http://localhost:{port}\n  Webhook для датчиков: http://localhost:{port}/webhook\n")
    uvicorn.run("app.main:app", host=host, port=port, log_level="warning")
