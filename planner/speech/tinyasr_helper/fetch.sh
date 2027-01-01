#!/bin/bash
# Fetch the pinned TinyASR crate and model files, verify them by sha256, and build the helper.
#
#   planner/speech/tinyasr_helper/fetch.sh            # crate + en-ru-uk pack + VAD, then cargo build --release
#   EXTRA_PACK=1 planner/speech/tinyasr_helper/fetch.sh   # also the en-es-it-pt pack (measurement only, never shipped)
#
# Crate:   github.com/dkaraush/tinyasr @ $CRATE_REV (Apache-2.0), sparse + blobless fetch of Cargo.toml/src/include only,
#          into vendor/tinyasr (gitignored). Its sha256 is over "sha256  path" lines of those files, sorted.
#          confidence.patch (ours) is then applied and the result checked against crate.patched.sha256.
# Weights: huggingface.co/TelegramMessenger/TinyASR @ $HF_REV (Apache-2.0), gzipped files checked before and after
#          gunzip, into $TINYASR_HOME (default ~/.cache/grounder-voice/tinyasr/$HF_REV). Nothing lands in the repo.
set -euo pipefail
cd "$(dirname "$0")"
CRATE_REV=c2e03f26442ab2e4b9e14c3919a85eede2f86d84
HF_REV=0b8ad96c026b90e3d47e20fa2b3d7b0c87a68239
HOME_DIR=${TINYASR_HOME:-$HOME/.cache/grounder-voice/tinyasr/$HF_REV}
# name  gz-sha256  file-sha256
FILES=(
  "en-ru-uk.tzf 5215d4e6c90b9c119f1267862d83833ba5b6ea9c28c5df4ebefe4265e26f2f53 78ab8bfdf294829dcc804ec9403283bb9ce4e69483ea59812c49ea5934b7ee69"
  "silero_vad.onnx 4f4fd094f7d05a852d037c5c190c91fd2c0b87047f4f788da63ad7322e7fbc13 f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
)
[ -n "${EXTRA_PACK:-}" ] && FILES+=("en-es-it-pt.tzf 7f2dcfcf16abd076769291aff538afa48ae08697c1ec69b90c7b9896f28b2e20 93d31b5893148bc52012611ad0075fd84d1b51eee5b32bac8fca39fa1c8afdf3")

# shasum (macOS) or sha256sum (Linux, Git Bash on Windows): the same "hash  path" lines
if command -v shasum >/dev/null 2>&1; then SHA256=(shasum -a 256); else SHA256=(sha256sum); fi
sha() { "${SHA256[@]}" "$1" | cut -d' ' -f1; }
# (sha256sum on Git Bash marks binary mode as "hash *path": normalize to "hash  path" before the outer hash)
crate_sha() { (cd vendor/tinyasr && find Cargo.toml src include -type f | LC_ALL=C sort | xargs "${SHA256[@]}" | sed 's/ [*]/  /' | "${SHA256[@]}" | cut -d' ' -f1); }

# -- crate
if [ ! -d vendor/tinyasr/.git ] || [ "$(git -C vendor/tinyasr rev-parse HEAD 2>/dev/null)" != "$CRATE_REV" ]; then
  rm -rf vendor/tinyasr && mkdir -p vendor/tinyasr
  git -C vendor/tinyasr init -q
  git -C vendor/tinyasr remote add origin https://github.com/dkaraush/tinyasr
  git -C vendor/tinyasr sparse-checkout set --no-cone /Cargo.toml /LICENSE /README.md '/src/' '/include/'
  git -C vendor/tinyasr fetch -q --depth 1 --filter=blob:none origin "$CRATE_REV"
  git -C vendor/tinyasr checkout -q FETCH_HEAD
fi
[ "$(git -C vendor/tinyasr rev-parse HEAD)" = "$CRATE_REV" ] || { echo "crate is not at $CRATE_REV" >&2; exit 1; }
git -C vendor/tinyasr checkout -q -- .   # the pristine files first (a rerun finds them patched)
got=$(crate_sha)
want=$(cat crate.sha256)
[ "$got" = "$want" ] || { echo "crate sha256 $got != $want (crate.sha256)" >&2; exit 1; }
echo "crate ok: $CRATE_REV sha256 $got"
# our one patch: each beam search records its n-best on the calling thread (Models::take_nbest), for word
# confidences and short turns; Models::decode_span decodes a span with no VAD (the short-turn fallback)
git -C vendor/tinyasr apply "$(pwd -W 2>/dev/null || pwd)/confidence.patch"   # pwd -W: a Windows path under Git Bash
got=$(crate_sha)
want=$(cat crate.patched.sha256)
[ "$got" = "$want" ] || { echo "patched crate sha256 $got != $want (crate.patched.sha256)" >&2; exit 1; }
echo "patched ok: confidence.patch sha256 $got"

# -- weights (SKIP_WEIGHTS=1: build only, e.g. the packaging job; the engine downloads them on first run)
[ -n "${SKIP_WEIGHTS:-}" ] && FILES=()
mkdir -p "$HOME_DIR"
for row in ${FILES[@]+"${FILES[@]}"}; do
  read -r name gzsha filesha <<<"$row"
  out="$HOME_DIR/$name"
  if [ -f "$out" ] && [ "$(sha "$out")" = "$filesha" ]; then echo "ok   $name"; continue; fi
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/$name.gz" "https://huggingface.co/TelegramMessenger/TinyASR/resolve/$HF_REV/models/$name.gz"
  [ "$(sha "$tmp/$name.gz")" = "$gzsha" ] || { echo "$name.gz: sha256 mismatch" >&2; rm -rf "$tmp"; exit 1; }
  gunzip -c "$tmp/$name.gz" > "$tmp/$name"
  [ "$(sha "$tmp/$name")" = "$filesha" ] || { echo "$name: sha256 mismatch after gunzip" >&2; rm -rf "$tmp"; exit 1; }
  mv "$tmp/$name" "$out"; rm -rf "$tmp"
  echo "got  $name"
done

# -- build (our code + the pinned crate; no other dependencies)
cargo build --release --locked -q 2>/dev/null || cargo build --release -q
echo "helper: $(pwd)/target/release/tinyasr-helper"
echo "models: $HOME_DIR"
