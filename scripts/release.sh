#!/bin/bash
# Builds the installable Decky ZIP: release/Decky-Mango-Limiter-<version>.zip
set -euo pipefail
cd "$(dirname "$0")/.."
VER=$(python3 -c 'import json;print(json.load(open("package.json"))["version"])')
STAGE=$(mktemp -d)/decky-mango-limiter
mkdir -p "$STAGE"
pnpm run build
cp -r dist main.py plugin.json package.json LICENSE licenses README.md "$STAGE/"
rm -f "$STAGE/dist/"*.map
mkdir -p release
rm -f "release/Decky-Mango-Limiter-$VER.zip"
(cd "$(dirname "$STAGE")" && zip -qr9 - decky-mango-limiter) > "release/Decky-Mango-Limiter-$VER.zip"
ls -la "release/Decky-Mango-Limiter-$VER.zip"
