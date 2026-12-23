#!/usr/bin/env bash
# Runs a check of the catalogs (scripts/README.md, Checking the catalogs against
# the raw export); on Windows inside WSL.
#
#   bash verify/run.sh write                      no raw data needed
#   VITOSOFT_DATA=<export> bash verify/run.sh all    or one: fields|writes|complete|fresh
#   VITOSOFT_DATA=<export> bash verify/run.sh control    planted errors, all named
#
# PYTHON names a Python with ESPHome and PyYAML (default: the newest venv in
# ~/.cache, else python3).
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${OS:-}" = Windows_NT ]; then
  export MSYS_NO_PATHCONV=1 WSLENV="VITOSOFT_DATA/p:PYTHON"
  exec wsl.exe --cd "$(pwd -W)" -e bash verify/run.sh "$@"
fi

export PYTHONDONTWRITEBYTECODE=1
venv=""
for found in ~/.cache/esphome*-venv/bin/python; do [ -x "$found" ] && venv="$found"; done
py="${PYTHON:-${venv:-python3}}"
if [ "${1:-all}" != write ]; then
  [ "${1:-all}" = control ] && exec "$py" verify/control.py
  exec "$py" verify/raw.py "$@"
fi
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
"$py" verify/shapes.py >"$work/shapes.txt"
"${CXX:-g++}" -std=gnu++20 -O2 -Wall -Wextra -Icomponents/vitohome verify/roundtrip.cpp -o "$work/roundtrip"
"$work/roundtrip" <"$work/shapes.txt"
