# Shared by the build scripts. Sourced, not run.
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="${TARGET:-aarch64-apple-darwin}"
PRODUCT="Grounder Voice"
VERSION="$(node -p "require('$APP_DIR/src-tauri/tauri.conf.json').version")"
BUNDLE_DIR="$APP_DIR/src-tauri/target/$TARGET/release/bundle"

# Bundle the engine only when scripts/fetch-engine.sh has copied it in (see app/README.md, "Engine").
tauri_config_args() {
  local exe=""
  case "$TARGET" in *windows*) exe=".exe" ;; esac
  if [ -e "$APP_DIR/src-tauri/binaries/llama-server-$TARGET$exe" ] && [ -e "$APP_DIR/src-tauri/resources/engine/grounder-engine$exe" ]; then
    echo "--config src-tauri/tauri.engine.conf.json"
  else
    echo "note: no engine in src-tauri/binaries + src-tauri/resources/engine (scripts/fetch-engine.sh); building the app without it" >&2
  fi
}

# DMG from an .app with hdiutil only (no Finder scripting): the app plus an Applications link.
make_dmg() {
  local app="$1" out="$2" stage
  stage="$(mktemp -d)"
  cp -R "$app" "$stage/"
  ln -s /Applications "$stage/Applications"
  rm -f "$out"
  hdiutil create -quiet -volname "$PRODUCT" -srcfolder "$stage" -fs HFS+ -format UDZO -ov "$out"
  rm -rf "$stage"
}
