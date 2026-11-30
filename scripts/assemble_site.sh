#!/usr/bin/env bash
# Assemble the catalog finder and editor site: what
# .github/workflows/pages.yml publishes to GitHub Pages, and what a local
# preview serves. Every file the pages load comes from this checkout, so the
# preview never falls back to the copies on GitHub.
#
# Usage, from anywhere:
#   bash scripts/assemble_site.sh [out-dir]     default: _site in the checkout
#   python -m http.server 8000 --bind 127.0.0.1 -d _site
#   then open http://127.0.0.1:8000/ (finder) or /editor.html
set -euo pipefail

cd "$(dirname "$0")/.."
OUT="${1:-_site}"

mkdir -p "$OUT/catalogs"
cp web/index.html web/index.js web/editor.html web/editor.js web/lookup.js web/setup.js "$OUT/"
cp example/catalogs/resolve.json example/catalogs/probes.json example/vitohome-base.yaml "$OUT/"
cp -r example/catalogs/de example/catalogs/en "$OUT/catalogs/"
echo "site in $OUT"
