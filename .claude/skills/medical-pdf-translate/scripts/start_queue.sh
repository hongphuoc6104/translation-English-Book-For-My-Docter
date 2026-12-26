#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../../.."
rm -f jobs/queue.stop
systemctl --user reset-failed medbooks 2>/dev/null || true
exec systemd-run --user --unit=medbooks --working-directory="$PWD" --setenv=PATH="$PATH" --setenv=HOME="$HOME" --property=Nice=10 \
  .venv/bin/python .claude/skills/medical-pdf-translate/scripts/queue_books.py \
  --books "${1:-gerd_endo26,acute_pancreatitis24,hepatology_cases22,atlas_eus2,eus4,endosono5,ercp_eus_cases15,ercp4}"
