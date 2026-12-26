#!/usr/bin/env bash
for b in "$@"; do
  [ -f STOP_TECHBOOK ] && exit 0
  .venv/bin/python scripts/techbook/translate.py "$b" --workers 8 >> "jobs/techbook/$b/translate.log" 2>&1
  .venv/bin/python scripts/techbook/translate.py "$b" --workers 6 --limit 5000 >> "jobs/techbook/$b/translate.log" 2>&1
done
