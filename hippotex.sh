#!/usr/bin/env bash
# Launch hippotex from a checkout (uses ./.venv if present).
here="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
py="$here/.venv/bin/python"
[ -x "$py" ] || py=python3
PYTHONPATH="$here${PYTHONPATH:+:$PYTHONPATH}" exec "$py" -m hippotex "$@"
