#!/usr/bin/env bash
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
for b in "$@"; do .venv/bin/python scripts/techbook/extract.py "$b" --workers 9 > "jobs/techbook/$b/x.log" 2>&1; done
