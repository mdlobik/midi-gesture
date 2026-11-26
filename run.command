#!/bin/bash
# HandFX launcher. Double-click in Finder, or run ./run.command in Terminal.
# First run creates .venv with pinned dependencies and downloads the
# (checksum-verified) MediaPipe hand model; later runs start immediately.
set -euo pipefail
cd "$(dirname "$0")"
VENV=".venv"
STAMP="$VENV/.installed"

if [ ! -x "$VENV/bin/python" ] || [ requirements.txt -nt "$STAMP" ]; then
  echo "==> Setting up HandFX (first run, or dependencies changed)…"
  if command -v uv >/dev/null 2>&1; then
    [ -x "$VENV/bin/python" ] || uv venv --python 3.12 "$VENV"
    uv pip install --python "$VENV/bin/python" --require-hashes -r requirements.txt
  else
    PY="$(command -v python3.12 || true)"
    if [ -z "$PY" ]; then
      echo "HandFX needs Python 3.12. Install one of:"
      echo "  brew install python@3.12"
      echo "  or uv (it fetches Python for you): https://docs.astral.sh/uv/"
      read -r -p "Press Return to close." _ || true
      exit 1
    fi
    [ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
    "$VENV/bin/python" -m pip install --quiet --upgrade pip
    "$VENV/bin/python" -m pip install --require-hashes -r requirements.txt
  fi
  touch "$STAMP"
fi

"$VENV/bin/python" -m handfx.model >/dev/null
# phone app runtime (MediaPipe for the browser); optional - webcam mode works without it
"$VENV/bin/python" -m handfx.phone.assets >/dev/null || echo "(phone app assets not downloaded; phone mode unavailable until next run)"
exec "$VENV/bin/python" -m handfx "$@"
