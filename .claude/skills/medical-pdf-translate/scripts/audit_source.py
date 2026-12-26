#!/usr/bin/env python3
import argparse
import html
import re
import sys
from collections import Counter
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import book_pdf, job_dir, load_book, read_json
from prepare_job import parse_pages_spec


def words(t: str) -> Counter:
    return Counter(re.findall(r"\w+", re.sub(r"[\u00ad\u200b]", "", t)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book")
    ap.add_argument("--chapters", default="1-999")
    a = ap.parse_args()
    book = load_book(a.book)
    doc = pymupdf.open(book_pdf(book))
    want, bad = set(parse_pages_spec(a.chapters, 999)), 0
    for c in book["chapters"]:
        st = read_json(job_dir(book, f"ch_{c['chapter']:02d}") / "structure.json")
        if c["chapter"] not in want or not st:
            continue
        pages = [doc[p - 1] for p in range(c["start_page"], c["end_page"] + 1)]
        raw = words("\n".join(p.get_text() for p in pages))
        src_img = sum(1 for p in pages for i in p.get_image_info() if i["height"] > 3 and i["width"] > 3)
        got, img, head = Counter(), 0, set()
        for b in st["blocks"]:
            img += b["type"] == "image"
            for cell in b.get("cells", [{"parts": [b], "r": 9}]):
                for q in cell["parts"]:
                    img += "img" in q
                    w = words(html.unescape(re.sub(r"</?(?:sup|sub|em|strong)>", "", q.get("text", "") + " " + q.get("term", ""))))
                    got.update(w)
                    if b["type"] == "table" and cell["r"] < max(1, b.get("nhead", 0)):
                        head |= set(w)
        miss = {w: n for w, n in (raw - got).items() if w not in head}
        extra = sum((got - raw).values())
        ok = img == src_img and sum(miss.values()) <= 6 and extra <= 6
        bad += not ok
        clipped = [b["page"] for b in st["blocks"] if b.get("clipped_right")]
        print(f"ch{c['chapter']:02d} {'OK ' if ok else 'BAD'} pictures {img}/{src_img} words {sum(raw.values())} missing {miss or 0} extra {extra}"
              + (f" | source PDF cut off at right edge, p.{clipped}" if clipped else ""))
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
