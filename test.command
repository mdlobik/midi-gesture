#!/bin/bash
# Runs the automated test suite inside the launcher's virtualenv.
set -euo pipefail
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || { echo "Run ./run.command once first."; exit 1; }
.venv/bin/python -m pip install --quiet -r requirements-dev.txt 2>/dev/null \
  || uv pip install --python .venv/bin/python -r requirements-dev.txt
exec .venv/bin/python -m pytest -q "$@"
