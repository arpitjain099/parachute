#!/bin/sh
# Freezes mac-cua (Apache-2.0, https://github.com/hyprcat/mac-cua) into one executable, the
# process the server starts to read and use other apps through accessibility.
# Source: the pinned upstream commit below plus third_party/mac-cua/patches, built with
# Python 3.13 in its own venv (mac-cua needs >= 3.13; the server stays on its own Python).
# Output: app/src-tauri/binaries/va-mac-cua-<target triple>
#
# MAC_CUA_SRC    a mac-cua git clone that has the pinned commit (default references/mac-cua,
#                only read); without one the commit is cloned into the build dir
# MAC_CUA_BUILD  build dir (default app/.build/mac-cua)
set -eu
cd "$(dirname "$0")/.."
ROOT="$PWD"

COMMIT=362393e312de500597146b13b6f5a428462f6ce2
UPSTREAM=https://github.com/hyprcat/mac-cua.git
PYINSTALLER=pyinstaller==6.22.3
BUILD="${MAC_CUA_BUILD:-$ROOT/app/.build/mac-cua}"
SRC_REPO="${MAC_CUA_SRC:-$ROOT/references/mac-cua}"
OUT="$ROOT/app/src-tauri/binaries"
TRIPLE="$(rustc -vV | sed -n 's/^host: //p')"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv is needed to build mac-cua (https://docs.astral.sh/uv/)." >&2
  exit 1
fi
mkdir -p "$BUILD" "$OUT"

# 1. Exactly the pinned commit (never the checkout's working tree), then our patches.
if ! git -C "$SRC_REPO" cat-file -e "$COMMIT^{commit}" 2>/dev/null; then
  SRC_REPO="$BUILD/upstream"
  [ -d "$SRC_REPO/.git" ] || git clone --quiet "$UPSTREAM" "$SRC_REPO"
  git -C "$SRC_REPO" cat-file -e "$COMMIT^{commit}" 2>/dev/null || git -C "$SRC_REPO" fetch --quiet origin
fi
rm -rf "$BUILD/src"
mkdir -p "$BUILD/src"
git -C "$SRC_REPO" archive "$COMMIT" | tar -x -C "$BUILD/src"
for p in "$ROOT"/third_party/mac-cua/patches/*.patch; do
  patch -s -p1 -d "$BUILD/src" < "$p"
done

# 2. A Python 3.13 venv with mac-cua's locked dependencies.
VENV="$BUILD/venv"
[ -x "$VENV/bin/python" ] || uv venv --quiet --python 3.13 "$VENV"
uv export --quiet --frozen --no-dev --no-hashes --no-emit-project \
  --project "$BUILD/src" -o "$BUILD/requirements.txt"
uv pip install --quiet --python "$VENV/bin/python" -r "$BUILD/requirements.txt" "$PYINSTALLER"

# 3. One file. app.server imports main, so the source root goes on the path. Run from the
# source root: from this repo's root, our own app/ folder would shadow mac-cua's app package.
cd "$BUILD/src"
"$VENV/bin/python" -m PyInstaller --noconfirm --clean --onefile --log-level WARN \
  --name va-mac-cua \
  --distpath "$BUILD/dist" --workpath "$BUILD/work" --specpath "$BUILD" \
  --paths "$BUILD/src" \
  --collect-submodules app \
  --hidden-import main \
  --add-data "$BUILD/src/app/guidance:app/guidance" \
  "$BUILD/src/main.py"

cp "$BUILD/dist/va-mac-cua" "$OUT/va-mac-cua-$TRIPLE"
echo "Built $OUT/va-mac-cua-$TRIPLE"
