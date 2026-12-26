#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1. Python syntax =="
python3 -m compileall -q core rag monitor tests

echo "== 2. pytest regression =="
python3 -m pytest -q tests/test_workbench.py

echo "== 3. Alembic migration check =="
if command -v alembic >/dev/null 2>&1; then
  alembic upgrade head
fi

echo "== 4. Dataset evaluation =="
python3 -m core.evals_cli --cases datasets/cases
