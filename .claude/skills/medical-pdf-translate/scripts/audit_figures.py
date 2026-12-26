#!/usr/bin/env python3
import argparse
import html
import re
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import job_dir, load_book, read_json  # noqa: E402


def tokens(texts) -> Counter:
    text = " ".join(html.unescape(t) for t in texts).replace(",", ".").replace("–", "-")
    return Counter(re.findall(r"\d+(?:\.\d+)*", text))


def check(jd: Path):
    import cv2
    from rapidocr_onnxruntime import RapidOCR
    cv2.setNumThreads(1)
    ocr, out = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1), []
    cache = read_json(jd / "ocr_cache.json", {})
    for b in read_json(jd / "structure.json")["blocks"]:
        if b["type"] != "image" or not b.get("labels") or b["file"] not in cache:
            continue
        want = tokens(t for _, t, s in cache[b["file"]] if s >= 0.8)
        if not want:
            continue
        got = tokens(t for _, t, _ in ocr(str(jd / "images_vi" / b["file"]))[0] or [])
        flat = " ".join(got.elements())
        miss = {w: n for w, n in (want - got).items() if w not in flat}
        if miss:
            out.append((jd.name, b["file"], miss))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book")
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()
    book = load_book(a.book)
    jobs = [job_dir(book, f"ch_{c['chapter']:02d}") for c in book["chapters"]]
    with ProcessPoolExecutor(a.workers) as ex:
        found = [r for rs in ex.map(check, [j for j in jobs if (j / "structure.json").exists()]) for r in rs]
    for job, name, miss in found:
        print(job, name, "numbers not found in translated figure:", miss)
    print("figures to look at:", len(found))


if __name__ == "__main__":
    main()
