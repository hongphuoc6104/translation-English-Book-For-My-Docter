#!/usr/bin/env python3
import argparse
import os
import re
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BOOKS_DIR, ROOT, read_json, write_json


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True)
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--title-vi", default=None)
    ap.add_argument("--glossary", action="append", default=None,
                    help="glossary CSV(s), repeatable; first wins on duplicates")
    ap.add_argument("--toc-level", type=int, default=1)
    ap.add_argument("--force", action="store_true", help="overwrite an existing book.json")
    args = ap.parse_args()

    out = BOOKS_DIR / args.id / "book.json"
    old = read_json(out, {}) if out.exists() else {}
    if old and not args.force:
        raise SystemExit(f"{out} exists (pass --force to regenerate chapters; profile/glossaries are kept)")

    pdf = Path(os.path.expanduser(args.pdf)).resolve()
    doc = pymupdf.open(pdf)
    toc = [t for t in doc.get_toc() if t[0] == args.toc_level]
    chapters = []
    for i, (_, title, page) in enumerate(toc):
        m = re.match(r"^(?:Chapter\s+)?(\d{1,3})[\.\s]+(.+)$", title.strip())
        end = (toc[i + 1][2] - 1) if i + 1 < len(toc) else len(doc)
        if m:
            chapters.append({"chapter": int(m.group(1)), "title": m.group(2).strip().rstrip(":*"),
                             "start_page": page, "end_page": end, "pages": end - page + 1})
    if not chapters:
        raise SystemExit("No numbered chapters found in the PDF outline; write chapters by hand.")

    try:
        pdf_ref = str(pdf.relative_to(ROOT))
    except ValueError:
        pdf_ref = str(pdf).replace(str(Path.home()), "~", 1)
    book = {
        "title": doc.metadata.get("title") or pdf.stem,
        "title_vi": args.title_vi or old.get("title_vi") or doc.metadata.get("title") or pdf.stem,
        "pdf": pdf_ref,
        "total_pages": len(doc),
        "glossaries": args.glossary or old.get("glossaries") or ["glossaries/gastro_vi_glossary.csv"],
        "profile": old.get("profile", {}),
        "chapters": chapters,
    }
    write_json(out, book)
    total = sum(c["pages"] for c in chapters)
    print(f"WROTE {out}: {len(chapters)} chapters, {total} pages (of {len(doc)})")


if __name__ == "__main__":
    main()
