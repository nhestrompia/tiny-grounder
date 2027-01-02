#!/usr/bin/env bash
# Copy the engine sidecar built by the engine branch (planner/packaging/build_engine.py → planner/dist/tauri/)
# into this app, where tauri.engine.conf.json bundles it:
#   src-tauri/binaries/llama-server-<triple>, src-tauri/binaries/tinyasr-helper-<triple>   (externalBin)
#   src-tauri/resources/engine/                                                           (grounder-engine onedir)
#
#   app/scripts/fetch-engine.sh /path/to/checkout/planner/dist/tauri
#
# Both folders are gitignored. The build scripts add the overlay automatically once they exist.
source "$(dirname "$0")/_common.sh"
DIST="${1:?usage: fetch-engine.sh <planner/dist/tauri folder from the engine branch>}"
exe=""
case "$TARGET" in *windows*) exe=".exe" ;; esac
for f in "binaries/llama-server-$TARGET$exe" "binaries/tinyasr-helper-$TARGET$exe" "resources/engine/grounder-engine$exe"; do
  [ -e "$DIST/$f" ] || { echo "missing $DIST/$f (build the engine for $TARGET first)" >&2; exit 1; }
done
mkdir -p "$APP_DIR/src-tauri/binaries" "$APP_DIR/src-tauri/resources"
cp -f "$DIST/binaries/llama-server-$TARGET$exe" "$DIST/binaries/tinyasr-helper-$TARGET$exe" "$APP_DIR/src-tauri/binaries/"
rm -rf "$APP_DIR/src-tauri/resources/engine"
cp -R "$DIST/resources/engine" "$APP_DIR/src-tauri/resources/engine"
[ -f "$DIST/manifest.json" ] && cp -f "$DIST/manifest.json" "$APP_DIR/src-tauri/resources/engine-manifest.json"
echo "engine copied for $TARGET:"
du -sh "$APP_DIR/src-tauri/binaries" "$APP_DIR/src-tauri/resources/engine"
