#!/usr/bin/env bash
# Unsigned macOS build for development and demos: .app plus a plain DMG.
#
#   app/scripts/build-macos-dev.sh            # arm64
#   TARGET=x86_64-apple-darwin app/scripts/build-macos-dev.sh
#   GROUNDER_VOICE_DEV_TARGET=win-vm app/scripts/build-macos-dev.sh   # developer build: drives the Windows VM and
#       only drives this Mac after "This computer" is picked and confirmed in Settings (see docs/voice-app-try-it.md)
#
# The engine is bundled when scripts/fetch-engine.sh has copied it in.
# The DMG is not notarized: Gatekeeper will refuse it on other Macs unless the user right-clicks → Open.
source "$(dirname "$0")/_common.sh"
cd "$APP_DIR"
[ -d node_modules ] || npm ci
# CI=true stops Tauri's own DMG step from scripting Finder; we build the DMG ourselves below anyway.
# shellcheck disable=SC2046
CI=true npx tauri build --target "$TARGET" --bundles app $(tauri_config_args)
APP="$BUNDLE_DIR/macos/$PRODUCT.app"
mkdir -p "$BUNDLE_DIR/dmg"
SUFFIX="unsigned"
[ -n "${GROUNDER_VOICE_DEV_TARGET:-}" ] && SUFFIX="dev-${GROUNDER_VOICE_DEV_TARGET}"
DMG="$BUNDLE_DIR/dmg/${PRODUCT// /-}_${VERSION}_${TARGET%%-*}_${SUFFIX}.dmg"
make_dmg "$APP" "$DMG"
echo "app: $APP"
echo "dmg: $DMG"
