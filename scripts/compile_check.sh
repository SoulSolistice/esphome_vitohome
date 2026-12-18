#!/usr/bin/env bash
# Compile one ESPHome config and fail on any compiler warning in this
# component. ESPHome builds with -Wall -Wextra but also -Wno-error, so
# `esphome compile` alone succeeds with warnings.
#
# The build has to be a fresh one: a cached object file prints no warnings.
#
# Usage:
#   bash scripts/compile_check.sh tests/test.esp32c3-idf-quiet.yaml
#   ESPHOME=/path/to/esphome bash scripts/compile_check.sh <config>
set -euo pipefail

LOG="$(mktemp)"
trap 'rm -f "$LOG"' EXIT

"${ESPHOME:-esphome}" compile "$1" 2>&1 | tee "$LOG"

if WARNINGS="$(grep -E 'components[/\\]vitohome[/\\].*warning:' "$LOG" | sort -u)"; then
  echo
  echo "Compiler warnings in components/vitohome:"
  echo "$WARNINGS"
  exit 1
fi
echo "no compiler warnings in components/vitohome"
