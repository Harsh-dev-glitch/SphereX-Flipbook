#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
if [[ ! -x .venv/bin/python ]]; then
  printf 'Set up the isolated environment first: python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-web.txt\n' >&2
  exit 1
fi
export PYTHONPATH="$ROOT/backend/src${PYTHONPATH:+:$PYTHONPATH}"
exec .venv/bin/python -m uvicorn spherex_web.app:app --host 127.0.0.1 --port "${PORT:-8080}" --log-level info
