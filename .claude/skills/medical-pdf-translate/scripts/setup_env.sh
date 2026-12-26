#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../../.."
UV_BIN="${UV_BIN:-$(command -v uv || echo "$HOME/.local/bin/uv")}"
if [[ -x "$UV_BIN" ]]; then
  [[ -x .venv/bin/python ]] || "$UV_BIN" venv --python 3.12 .venv
  "$UV_BIN" pip install --python .venv/bin/python -r requirements.txt
else
  [[ -x .venv/bin/python ]] || python3.12 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
fi
mkdir -p source_books
.venv/bin/python mpt.py doctor
