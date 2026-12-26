#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd)"
cd "$ROOT"

UV_BIN="${UV_BIN:-$(command -v uv || echo "$HOME/.local/bin/uv")}"
if [[ ! -x ".venv/bin/python" ]]; then
  if [[ -x "$UV_BIN" ]]; then
    "$UV_BIN" venv --python 3.12 .venv
  else
    python3 -m venv .venv
  fi
fi

if ! .venv/bin/python -c "import pymupdf, rapidocr_onnxruntime, PIL, numpy, cv2" 2>/dev/null; then
  echo "[setup] installing python deps..."
  if [[ -x "$UV_BIN" ]]; then
    "$UV_BIN" pip install --python .venv/bin/python pymupdf rapidocr-onnxruntime pillow numpy opencv-python-headless
  else
    .venv/bin/pip install pymupdf rapidocr-onnxruntime pillow numpy opencv-python-headless
  fi
fi

if ! .venv/bin/python -c "import sys; sys.path.insert(0,'.claude/skills/medical-pdf-translate/scripts'); import common; print(common.find_font_dir())" >/dev/null 2>&1; then
  echo "[setup] ERROR: Noto fonts missing. Linux: sudo apt install fonts-noto-core | macOS: brew install --cask font-noto-serif font-noto-sans" >&2
  exit 1
fi
CHROME=$(.venv/bin/python -c "import sys; sys.path.insert(0,'.claude/skills/medical-pdf-translate/scripts'); import common; print(common.find_chrome())" 2>/dev/null || true)
if [[ -z "$CHROME" ]]; then
  echo "[setup] ERROR: Google Chrome / Chromium not found (or set MPT_CHROME)." >&2
  exit 1
fi

AGY="missing (Claude subagents will translate instead)"
command -v agy >/dev/null && AGY="ok"
echo "READY: python=$(.venv/bin/python --version 2>&1), chrome=$CHROME, agy=$AGY"
