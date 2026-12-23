#!/bin/sh
# Builds the bundle for a Snapmaker U1 on the computer: ./pack.sh [output.tar.gz]
# Unpack it on the U1 and run install.sh (see docs/installation.md, "On a Snapmaker U1").
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
OUT="${1:-$ROOT/ams-bridge-u1.tar.gz}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/ams-bridge-u1/app"
cp -r "$ROOT/ams_bridge" "$STAGE/ams-bridge-u1/app/ams_bridge"
find "$STAGE" -name __pycache__ -type d -prune -exec rm -rf {} +
cp "$ROOT/config.example.json" "$HERE/ctl.sh" "$HERE/run.sh" "$HERE/ams-bridge-hook.sh" "$HERE/install.sh" "$STAGE/ams-bridge-u1/"
# no macOS extended attributes in the archive
COPYFILE_DISABLE=1 tar -czf "$OUT" -C "$STAGE" ams-bridge-u1
echo "$OUT"
