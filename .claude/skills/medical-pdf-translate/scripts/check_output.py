import argparse
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from book_runner import select
from common import OUTPUT_DIR, job_dir, load_book, read_json


def flat(s):
    return re.sub(r"\W+", "", s.lower())


def check_chapter(job):
    n, jd = job
    pdf, qa = jd / "output.vi.pdf", read_json(jd / "qa_report.json", {})
    if not pdf.exists():
        return n, 0, ["no output.vi.pdf"]
    bad = [] if qa.get("status") == "OK" else [f"qa status {qa.get('status')}"]
    with pymupdf.open(pdf) as d:
        for i, p in enumerate(d):
            right, bottom = p.rect.width, p.rect.height
            for b in p.get_text("dict")["blocks"]:
                for ln in b.get("lines", []):
                    for s in ln["spans"]:
                        t, box = s["text"].strip(), s["bbox"]
                        if t and not (t.isdigit() and box[1] > bottom - 52) and (box[2] > right - 46 or box[3] > bottom - 20):
                            bad.append(f"p{i + 1} text out of margin: {t[:40]}")
            for im in p.get_image_info():
                if im["bbox"][2] > right - 40 or im["bbox"][3] > bottom - 30:
                    bad.append(f"p{i + 1} picture out of margin")
        return n, len(d), bad


def page_texts(job):
    path, k, step = job
    with pymupdf.open(path) as d:
        return {i: d[i].get_text() for i in range(k, len(d), step)}


def check_book(path, chapter_pages, workers):
    with ProcessPoolExecutor(workers) as ex:
        texts = {i: t for r in ex.map(page_texts, [(path, k, workers) for k in range(workers)]) for i, t in r.items()}
    bad = []
    with pymupdf.open(path) as d:
        labels = d.get_page_labels()
        front = labels[1]["startpage"] if len(labels) > 1 else 0
        if len(d) < front + chapter_pages:
            bad.append(f"{len(d)} pages, but the chapters alone have {chapter_pages}: merge again")
        for i in range(front, len(d)):
            words = [w[4] for w in d[i].get_text("words") if w[1] > d[i].rect.height - 50]
            if words and str(i - front + 1) not in words:
                bad.append(f"page {i + 1}: footer {words[-1]} instead of {i - front + 1}")
        for lv, title, page in d.get_toc():
            if lv == 2 and len(title) > 1 and flat(re.sub(r'^Chương \d+\. ', '', title))[:25] not in flat(texts[page - 1]):
                bad.append(f"bookmark on wrong page {page}: {title[:50]}")
        n = 0
        for i in range(front):
            for ln in d[i].get_links():
                m = re.match(r"(Bảng|Hình) \d+\.\d+", re.sub(r"\s+", " ", d[i].get_textbox(ln["from"])).strip())
                if m and ln.get("page", -1) >= 0:
                    n += 1
                    if flat(m[0]) not in flat(texts[ln["page"]]):
                        bad.append(f"{m[0]} link goes to page {ln['page'] + 1}")
        print(f"book: {len(d)} pages, {front} front, {len(d.get_toc())} bookmarks, {n} table/figure links")
    return bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book")
    ap.add_argument("--chapters")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    book = load_book(a.book)
    jobs = [(n, job_dir(book, f"ch_{n:02d}")) for n in select(book, a.chapters)]
    with ProcessPoolExecutor(a.workers) as ex:
        res = list(ex.map(check_chapter, jobs))
    problems = Counter()
    for n, _, bad in res:
        problems["chapters"] += bool(bad)
        for b in bad[:8]:
            print(f"ch{n:02d} {b}")
    pages = sum(r[1] for r in res)
    print(f"chapters: {len(res)}, pages {pages}, with problems {problems['chapters']}")
    merged = OUTPUT_DIR / book["id"] / f"{book['id']}.vi.pdf"
    if not a.chapters and merged.exists():
        bad = check_book(merged, pages, a.workers)
        problems["book"] = len(bad)
        print("\n".join(bad[:20]))
    print("RESULT:", "PROBLEMS" if any(problems.values()) else "OK")
    raise SystemExit(1 if any(problems.values()) else 0)


if __name__ == "__main__":
    main()
