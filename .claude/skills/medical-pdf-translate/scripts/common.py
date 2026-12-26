#!/usr/bin/env python3
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = SKILL_DIR / "scripts"
ROOT = SKILL_DIR.parent.parent.parent
BOOKS_DIR = ROOT / "books"
JOBS_DIR = ROOT / "jobs"
OUTPUT_DIR = ROOT / "output"
RULES_PATH = SKILL_DIR / "references" / "translation_rules.md"
CSS_PATH = SKILL_DIR / "resources" / "print_template.css"

FONTS_DIR = SKILL_DIR / "resources" / "fonts"
WORDS_PATH = SKILL_DIR / "resources" / "words_en.txt"

os.environ.setdefault("PYTHONUTF8", "1")
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

WIN_BROWSERS = [
    str(Path(os.environ[v]) / tail)
    for tail in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe")
    for v in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA") if os.environ.get(v)
]
CHROME_CANDIDATES = [
    os.environ.get("MPT_CHROME", ""),
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    *WIN_BROWSERS,
]

VI_DIACRITICS = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", re.I
)


def find_font_dir() -> Path:
    for d in (os.environ.get("MPT_FONT_DIR", ""), FONTS_DIR):
        if d and (Path(d) / "NotoSerif-Regular.ttf").exists() and (Path(d) / "NotoSans-Regular.ttf").exists():
            return Path(d)
    raise FileNotFoundError(f"Noto Serif/Sans fonts not found in {FONTS_DIR}. Download the project again or set MPT_FONT_DIR.")


def font_path(name: str) -> str:
    return str(find_font_dir() / name)


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if not c:
            continue
        p = shutil.which(c) or (c if Path(c).exists() else None)
        if p:
            return p
    raise FileNotFoundError("Chrome, Edge or Chromium not found. Install one or set MPT_CHROME.")


def print_css() -> str:
    return CSS_PATH.read_text(encoding="utf-8").replace("file://{{FONT_DIR}}", find_font_dir().resolve().as_uri())


def settled(path: Path, seconds: float = 60) -> bool:
    size, end = -1, time.time() + seconds
    while time.time() < end:
        now = path.stat().st_size if path.exists() else 0
        if now and now == size:
            return True
        size = now
        time.sleep(0.3)
    return False


def html_to_pdf(html_path: Path, pdf_path: Path, timeout: int = 900) -> None:
    tmp = pdf_path.with_name(pdf_path.stem + ".print.pdf").resolve()
    tmp.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="mpt_browser_", ignore_cleanup_errors=True) as profile:
        r = subprocess.run(
            [find_chrome(), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--no-default-browser-check",
             "--disable-extensions", f"--user-data-dir={profile}", "--no-pdf-header-footer", "--allow-file-access-from-files",
             f"--print-to-pdf={tmp}", html_path.resolve().as_uri()],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        done = r.returncode == 0 and settled(tmp)
    if not done:
        raise SystemExit(f"BROWSER FAILED rc={r.returncode}: {r.stderr[-1500:]}")
    replace_file(tmp, pdf_path)


def replace_file(tmp: Path, path: Path) -> None:
    for wait in (0.2, 0.5, 1, 2, None):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if wait is None:
                raise SystemExit(f"{path} is open in another program. Close it and run the same command again.")
            time.sleep(wait)


def save_pdf(doc, path: Path, **options) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.stem + ".saving.pdf")
    doc.save(tmp, **options)
    replace_file(tmp, path)


def pool_size(limit: int) -> int:
    return max(1, min(limit, (os.cpu_count() or 2) - 1))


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
    replace_file(tmp, p)
