#!/usr/bin/env python3
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / ".claude" / "skills" / "medical-pdf-translate" / "scripts"


def main():
    names = sorted(p.stem for p in SCRIPTS.glob("*.py") if '__name__ == "__main__"' in p.read_text(encoding="utf-8"))
    if len(sys.argv) < 2 or sys.argv[1] not in names:
        raise SystemExit("usage: .venv/bin/python mpt.py <command> [options]\ncommands: " + " ".join(names))
    env = {**os.environ, "PYTHONUTF8": "1"}
    raise SystemExit(subprocess.call([sys.executable, str(SCRIPTS / f"{sys.argv[1]}.py"), *sys.argv[2:]], cwd=ROOT, env=env))


if __name__ == "__main__":
    main()
