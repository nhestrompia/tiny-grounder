#!/usr/bin/env bash
# Unsigned macOS build for development and demos: .app plus a plain DMG.
#
#   app/scripts/build-macos-dev.sh            # arm64
#   TARGET=x86_64-apple-darwin app/scripts/build-macos-dev.sh
#
# The DMG is not notarized: Gatekeeper will refuse it on other Macs unless the user right-clicks → Open.
source "$(dirname "$0")/_common.sh"
cd "$APP_DIR"
[ -d node_modules ] || npm ci
# CI=true stops Tauri's own DMG step from scripting Finder; we build the DMG ourselves below anyway.
# shellcheck disable=SC2046
CI=true npx tauri build --target "$TARGET" --bundles app $(tauri_config_args)
APP="$BUNDLE_DIR/macos/$PRODUCT.app"
mkdir -p "$BUNDLE_DIR/dmg"
DMG="$BUNDLE_DIR/dmg/${PRODUCT// /-}_${VERSION}_${TARGET%%-*}_unsigned.dmg"
make_dmg "$APP" "$DMG"
echo "app: $APP"
echo "dmg: $DMG"
