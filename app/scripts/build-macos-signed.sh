#!/usr/bin/env bash
# Signed + notarized macOS DMG. Run this yourself on a Mac with your Developer ID; nothing here stores secrets.
#
# One-time setup (credentials go to your keychain, never to this repo):
#   xcrun notarytool store-credentials grounder-notary \
#       --apple-id you@example.com --team-id TEAMID1234   # prompts for an app-specific password
#   (or: --key AuthKey_XXXX.p8 --key-id XXXX --issuer <uuid> for an App Store Connect API key)
#
# Each release:
#   export APPLE_SIGNING_IDENTITY="Developer ID Application: Your Name (TEAMID1234)"
#   export NOTARY_PROFILE=grounder-notary
#   app/scripts/build-macos-signed.sh
#
# Output: src-tauri/target/<target>/release/bundle/dmg/Grounder-Voice_<version>_<arch>.dmg, signed, notarized
# and stapled, with the stapled app inside.
source "$(dirname "$0")/_common.sh"
: "${APPLE_SIGNING_IDENTITY:?set APPLE_SIGNING_IDENTITY to your Developer ID Application identity}"
: "${NOTARY_PROFILE:?set NOTARY_PROFILE to a notarytool keychain profile (xcrun notarytool store-credentials)}"

if ! security find-identity -v -p codesigning | grep -qF "$APPLE_SIGNING_IDENTITY"; then
  echo "error: signing identity not found in the keychain (security find-identity -v -p codesigning)" >&2
  exit 1
fi
# Tauri would try to notarize on its own if these are set; this script notarizes with the keychain profile.
unset APPLE_ID APPLE_PASSWORD APPLE_TEAM_ID APPLE_API_KEY APPLE_API_ISSUER APPLE_API_KEY_PATH || true

cd "$APP_DIR"
[ -d node_modules ] || npm ci
export APPLE_SIGNING_IDENTITY
# The engine's onedir (Python, onnxruntime, ...) is copied into Contents/Resources as is; Tauri signs only the main
# binary and externalBin. Sign every Mach-O in it first, with the hardened runtime, so the app
# signature and notarization accept it.
ENGINE_RES="$APP_DIR/src-tauri/resources/engine"
if [ -d "$ENGINE_RES" ]; then
  echo "signing the engine's binaries in $ENGINE_RES"
  find "$ENGINE_RES" -type f \( -perm -u+x -o -name '*.dylib' -o -name '*.so' \) -print0 |
    while IFS= read -r -d '' f; do
      if file -b "$f" | grep -q "Mach-O"; then
        codesign --force --options runtime --timestamp --entitlements "$APP_DIR/src-tauri/Entitlements.plist" \
          --sign "$APPLE_SIGNING_IDENTITY" "$f" >/dev/null
      fi
    done
fi
# Tauri signs the app, llama-server and tinyasr-helper with the hardened runtime and src-tauri/Entitlements.plist.
# shellcheck disable=SC2046
CI=true npx tauri build --target "$TARGET" --bundles app $(tauri_config_args)
APP="$BUNDLE_DIR/macos/$PRODUCT.app"

echo "verifying signature"
codesign --verify --deep --strict "$APP"
codesign -dv "$APP" 2>&1 | grep -E "^(Authority|TeamIdentifier|Runtime)" | head -3 || true

notarize() {
  # The keychain profile keeps credentials out of argv and logs; only the id and status are printed.
  local out id status
  out="$(xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait --timeout 30m --output-format json)"
  id="$(printf '%s' "$out" | node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>console.log(JSON.parse(s).id||""))')"
  status="$(printf '%s' "$out" | node -e 'let s="";process.stdin.on("data",d=>s+=d).on("end",()=>console.log(JSON.parse(s).status||"unknown"))')"
  echo "  submission $id: $status"
  if [ "$status" != "Accepted" ]; then
    echo "error: notarization $status; see: xcrun notarytool log $id --keychain-profile \"\$NOTARY_PROFILE\"" >&2
    exit 1
  fi
}

echo "notarizing the app"
ZIP="$(mktemp -d)/app.zip"
ditto -c -k --keepParent "$APP" "$ZIP"
notarize "$ZIP"
xcrun stapler staple -q "$APP"

echo "building and notarizing the DMG"
mkdir -p "$BUNDLE_DIR/dmg"
DMG="$BUNDLE_DIR/dmg/${PRODUCT// /-}_${VERSION}_${TARGET%%-*}.dmg"
make_dmg "$APP" "$DMG"
codesign --sign "$APPLE_SIGNING_IDENTITY" --timestamp "$DMG"
notarize "$DMG"
xcrun stapler staple -q "$DMG"

spctl --assess --type open --context context:primary-signature -v "$DMG" 2>&1 | head -2
spctl --assess --type execute -v "$APP" 2>&1 | head -2
echo "dmg: $DMG"
