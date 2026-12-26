#!/usr/bin/env python3
import csv
import json
import os
import re
import shutil
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
ROOT = SKILL_DIR.parent.parent.parent
BOOKS_DIR = ROOT / "books"
JOBS_DIR = ROOT / "jobs"
OUTPUT_DIR = ROOT / "output"
RULES_PATH = SKILL_DIR / "references" / "translation_rules.md"
CSS_PATH = SKILL_DIR / "resources" / "print_template.css"
VENV_PY = ROOT / ".venv" / "bin" / "python"

FONT_DIR_CANDIDATES = [
    os.environ.get("MPT_FONT_DIR", ""),
    "/usr/share/fonts/truetype/noto",
    "/usr/share/fonts/noto",
    "/usr/share/fonts/google-noto",
    str(Path.home() / ".cache" / "babeldoc" / "fonts"),
    str(Path.home() / ".local" / "share" / "fonts"),
    str(Path.home() / "Library" / "Fonts"),
    "/Library/Fonts",
]
CHROME_CANDIDATES = [
    os.environ.get("MPT_CHROME", ""),
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

VI_DIACRITICS = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I
)


def find_font_dir() -> Path:
    for d in FONT_DIR_CANDIDATES:
        if d and (Path(d) / "NotoSerif-Regular.ttf").exists() and (Path(d) / "NotoSans-Regular.ttf").exists():
            return Path(d)
    raise FileNotFoundError("Noto Serif/Sans fonts not found. Run setup_env.sh or set MPT_FONT_DIR.")


def font_path(name: str) -> str:
    return str(find_font_dir() / name)


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if not c:
            continue
        p = shutil.which(c) or (c if Path(c).exists() else None)
        if p:
            return p
    raise FileNotFoundError("Chrome/Chromium not found. Install it or set MPT_CHROME.")


def load_book(book_id: str | None) -> dict:
    if not book_id:
        ids = sorted(p.parent.name for p in BOOKS_DIR.glob("*/book.json"))
        if len(ids) != 1:
            raise SystemExit(f"Pass --book <id>. Available: {ids}")
        book_id = ids[0]
    path = BOOKS_DIR / book_id / "book.json"
    if not path.exists():
        raise SystemExit(f"Book config not found: {path}. Create it with init_book.py.")
    book = json.loads(path.read_text(encoding="utf-8"))
    book["id"] = book_id
    book["_path"] = str(path)
    return book


def book_pdf(book: dict) -> Path:
    p = Path(os.path.expanduser(book["pdf"]))
    return p if p.is_absolute() else ROOT / p


def book_glossaries(book: dict) -> list[Path]:
    return [ROOT / g for g in book.get("glossaries", ["glossaries/gastro_vi_glossary.csv"])]


def job_dir(book: dict, job: str) -> Path:
    return JOBS_DIR / book["id"] / job


def load_glossary(paths: list[Path]) -> list[tuple[str, str]]:
    seen, entries = set(), []
    for path in paths:
        if not path.exists():
            continue
        with path.open(encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                src = (row.get("source") or "").strip()
                tgt = (row.get("target") or "").strip()
                lng = (row.get("tgt_lng") or "vi").strip().lower()
                if src and tgt and (not lng or lng.startswith("vi")) and src.lower() not in seen:
                    seen.add(src.lower())
                    entries.append((src, tgt))
    entries.sort(key=lambda x: len(x[0]), reverse=True)
    return entries


def match_glossary(text: str, glossary: list[tuple[str, str]]) -> dict[str, str]:
    plain = re.sub(r"<[^>]+>", " ", text).lower()
    found, matched = {}, []
    for src, tgt in glossary:
        s = src.lower()
        if s in plain and re.search(r"\b" + re.escape(s) + r"\b", plain):
            if any(s in prev for prev in matched):
                continue
            matched.append(s)
            found[src] = tgt
    return found


def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s)


def read_json(p: Path, default=None):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(p: Path, data) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
