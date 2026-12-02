#!/usr/bin/env sh
# QazTwin Lite: one-command start for macOS / Linux (creates .venv on first run).
set -e
cd "$(dirname "$0")"
PY=python3
command -v "$PY" >/dev/null 2>&1 || PY=python
if [ ! -x .venv/bin/python ]; then
  echo "First run: creating .venv and installing dependencies..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install -q -r requirements.txt
fi
exec .venv/bin/python run.py "$@"
