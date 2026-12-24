#!/usr/bin/env python3
"""Merge multiple translated chapter PDFs into a single PDF with chapter bookmarks."""
import argparse
import glob
from pathlib import Path
import pymupdf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", nargs="*", default=[])
    ap.add_argument("--glob", dest="pattern", default=None)
    ap.add_argument("--titles", nargs="*", default=[])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    files = [Path(p) for p in args.inputs]
    if args.pattern:
        files.extend(Path(p) for p in sorted(glob.glob(args.pattern)))
    files = [p for p in files if p.exists()]
    if not files:
        raise SystemExit("No input PDF files found.")

    merged = pymupdf.open()
    toc = []
    cur_page = 1
    for i, fp in enumerate(files):
        sub = pymupdf.open(fp)
        title = args.titles[i] if i < len(args.titles) else fp.parent.name
        toc.append([1, title, cur_page])
        merged.insert_pdf(sub)
        cur_page += len(sub)
        sub.close()

    merged.set_toc(toc)
    out_p = Path(args.out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    merged.save(out_p, garbage=4, deflate=True)
    total = len(merged)
    merged.close()
    print(f"MERGED {len(files)} PDFs -> {out_p} ({total} pages, {out_p.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
