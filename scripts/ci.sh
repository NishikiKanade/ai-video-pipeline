#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-$( [ -x .venv/bin/python ] && echo .venv/bin/python || echo python3 )}"

echo "== 1. Python syntax =="
"$PY" -m compileall -q core rag monitor tests

echo "== 2. pytest regression =="
"$PY" -m pytest -q tests/test_workbench.py

echo "== 3. Alembic migration check =="
if "$PY" -m alembic --version >/dev/null 2>&1; then
  "$PY" -m alembic upgrade head
fi

echo "== 4. Dataset evaluation =="
"$PY" -m core.evals_cli --cases datasets/cases
