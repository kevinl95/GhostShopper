#!/usr/bin/env bash
# Build the Buyer direct-code zip for AgentCore Runtime (arm64, Python 3.13).
#
#   infra/build_buyer.sh            -> build/buyer.zip
#
# Needs uv (https://docs.astral.sh/uv/). Spike 3 checks that the result stays under the
# 250 MB compressed / 750 MB uncompressed limits; if it does not, switch the stack to a
# container artifact.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="$ROOT/build"
PKG="$OUT/buyer"

command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }
command -v zip >/dev/null || { echo "zip is required" >&2; exit 1; }

rm -rf "$PKG" "$OUT/buyer.zip"
mkdir -p "$PKG"

# Build GhostShopper's own (pure-Python) wheel, then install it and only prebuilt arm64
# wheels for its dependencies.
WHEELS="$OUT/wheels"
rm -rf "$WHEELS"
uv build --wheel --out-dir "$WHEELS" "$ROOT"
WHEEL=$(ls "$WHEELS"/ghostshopper-*.whl | head -n1)

uv pip install \
  --python-platform aarch64-manylinux2014 \
  --python-version 3.13 \
  --only-binary :all: \
  --target "$PKG" \
  "${WHEEL}[buyer]"

# Playwright's bundled Node.js needs libatomic.so.1, which the AgentCore Python runtime lacks
# (runtime log: "error while loading shared libraries: libatomic.so.1"). Ship it from Debian 12
# (GCC runtime library, GPLv3 with the GCC Runtime Library Exception); the Buyer starts Node
# through a wrapper that adds this directory to LD_LIBRARY_PATH for Node only.
LIBATOMIC_URL="http://deb.debian.org/debian/pool/main/g/gcc-12/libatomic1_12.2.0-14+deb12u1_arm64.deb"
LIBATOMIC_SHA256="1693aa13ce2b30d061a519fc28b77b9bab8c8e45804ced5969d99821e1bc2159"
LIBS_TMP="$(mktemp -d)"
curl -fsSL --max-time 120 -o "$LIBS_TMP/libatomic1.deb" "$LIBATOMIC_URL"
echo "$LIBATOMIC_SHA256  $LIBS_TMP/libatomic1.deb" | sha256sum -c --quiet -
(cd "$LIBS_TMP" && ar x libatomic1.deb && tar -xf data.tar.*)
mkdir -p "$PKG/ghostshopper_libs"
cp "$LIBS_TMP/usr/lib/aarch64-linux-gnu/libatomic.so.1.2.0" "$PKG/ghostshopper_libs/libatomic.so.1"
rm -rf "$LIBS_TMP"

# Entry point named in the stack's CodeConfiguration.
cat > "$PKG/main.py" <<'PY'
from ghostshopper.buyer.runtime.app import build_app

app = build_app()

if __name__ == "__main__":
    app.run()
PY

find "$PKG" -name "__pycache__" -type d -prune -exec rm -rf {} +
(cd "$PKG" && zip -qr9 "$OUT/buyer.zip" .)

echo "built $OUT/buyer.zip ($(du -h "$OUT/buyer.zip" | cut -f1) compressed, $(du -sh "$PKG" | cut -f1) unpacked)"
