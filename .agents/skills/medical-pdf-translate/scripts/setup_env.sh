#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
UV_BIN="${UV_BIN:-/Users/nguyennhatanh/.local/bin/uv}"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FONTS_DIR="/Users/nguyennhatanh/.cache/babeldoc/fonts"

cd "$ROOT"

if [[ ! -x ".venv/bin/python" ]]; then
  echo "[setup] Creating .venv (Python 3.12) via uv..."
  "$UV_BIN" venv --python 3.12 .venv
fi

if ! .venv/bin/python -c "import pymupdf, rapidocr_onnxruntime, PIL, numpy, cv2" 2>/dev/null; then
  echo "[setup] Installing pymupdf, rapidocr-onnxruntime, pillow, numpy, opencv-python-headless..."
  "$UV_BIN" pip install --python .venv/bin/python pymupdf rapidocr-onnxruntime pillow numpy opencv-python-headless
fi

for f in NotoSerif-Regular.ttf NotoSerif-Bold.ttf NotoSerif-Italic.ttf NotoSans-Regular.ttf NotoSans-Bold.ttf NotoSans-Italic.ttf; do
  if [[ ! -f "$FONTS_DIR/$f" ]]; then
    echo "[setup] Missing font $FONTS_DIR/$f — attempting warmup via babeldoc..."
    if [[ -x ".venv/bin/babeldoc" ]]; then
      .venv/bin/babeldoc --warmup
    else
      echo "[setup] ERROR: Font $f missing and babeldoc not installed." >&2
      exit 1
    fi
    break
  fi
done

if [[ ! -x "$CHROME" ]]; then
  echo "[setup] ERROR: Google Chrome not found at $CHROME" >&2
  exit 1
fi

echo "READY: python=$(.venv/bin/python --version), chrome=ok, fonts=ok"
