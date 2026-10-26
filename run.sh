#!/usr/bin/env bash
# Start the Vestel TV Web Remote (Linux / macOS).
set -e
cd "$(dirname "$0")"

PY=${PYTHON:-python3}
command -v "$PY" >/dev/null 2>&1 || { echo "Python 3.9+ not found (set PYTHON=...)"; exit 1; }

if ! "$PY" -c "import websockets" >/dev/null 2>&1; then
    echo "Installing the one dependency (websockets)..."
    "$PY" -m pip install --quiet --disable-pip-version-check websockets
fi

exec "$PY" vestel_remote.py "$@"
