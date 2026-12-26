#!/usr/bin/env python3
import argparse
import html
import re
import sys
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import book_pdf, job_dir, load_book, read_json, strip_tags, write_json


def split_spans(spans, slanted):
    for s in spans:
        cur = None
        for c in s["chars"]:
            it = (round(c["origin"][0]), round(c["origin"][1])) in slanted if c["c"].strip() else (cur["it"] if cur else False)
            if cur and cur["it"] == it:
                cur["text"] += c["c"]
                cur["bbox"][2] = c["bbox"][2]
            else:
                if cur:
                    yield cur
                cur = {"text": c["c"], "it": it, "bbox": list(c["bbox"]), "flags": s["flags"], "size": s["size"]}
        if cur:
            yield cur


def rows(page):
    links = [(pymupdf.Rect(l["from"]), l["page"] + 1, l["to"].y) for l in page.get_links()
             if l["kind"] == pymupdf.LINK_GOTO]
    slanted = set()
    for t in page.get_texttrace():
        for c in t["chars"]:
            if c[3][3] - c[3][1] > t["size"] * 1.015:
                slanted.add((round(c[2][0]), round(c[2][1])))
    out = []
    for bl in page.get_text("rawdict")["blocks"]:
        for ln in bl.get("lines", []):
            spans = []
            for s in split_spans(ln["spans"], slanted):
                cx, cy = (s["bbox"][0] + s["bbox"][2]) / 2, (s["bbox"][1] + s["bbox"][3]) / 2
                dest = next(([p, y] for r, p, y in links if r.contains(pymupdf.Point(cx, cy))), None)
                spans.append({"t": s["text"], "i": s["it"], "b": bool(s["flags"] & 16),
                              "sup": bool(s["flags"] & 1), "d": dest, "size": s["size"]})
            if not any(s["t"].strip() for s in spans):
                continue
            x, y = ln["bbox"][0], ln["bbox"][1]
            if out and abs(out[-1]["y"] - y) < 4 and x > out[-1]["x"]:
                out[-1]["spans"] += spans
            else:
                out.append({"x": x, "y": y, "spans": spans, "page": page.number + 1})
    return out


def plain(r):
    return "".join(s["t"] for s in r["spans"])


def join(a, b):
    if a and b:
        last = a[-1]["t"]
        if last.endswith("‐") or last.endswith("–") or last.endswith("/"):
            return a + b
        if not last.endswith((" ", "\u2003")) and not b[0]["t"].startswith(" "):
            return a + [{**b[0], "t": " ", "d": None}] + b
    return a + b


def merge_rows(rs, gap):
    out = []
    for r in rs:
        p = out[-1] if out else None
        same = p and r["page"] == p["page"] and r["y"] - p["y1"] < gap and abs(r["x"] - p["x"]) < 3
        if same:
            p["spans"] = join(p["spans"], r["spans"])
            p["y1"] = r["y"]
        else:
            out.append({**r, "y1": r["y"]})
    return out


def markup(spans):
    s = ""
    for sp in spans:
        t = html.escape(sp["t"], quote=False)
        if sp["t"].strip():
            if sp["sup"]:
                t = f"<sup>{t}</sup>"
            if sp["i"]:
                t = f"<em>{t}</em>"
            if sp["b"]:
                t = f"<strong>{t}</strong>"
        s += t
    for tag in ("em", "strong", "sup"):
        s = re.sub(rf"</{tag}>(\s*)<{tag}>", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def norm(s):
    return re.sub(r"[^a-z0-9]+", "", strip_tags(html.unescape(s)).lower())


def contents(doc, rng):
    es = []
    for p in range(rng[0], rng[1] + 1):
        for r in merge_rows(rows(doc[p - 1]), 20):
            d = next((s["d"] for s in r["spans"] if s["d"]), None)
            es.append({"x": round(r["x"]), "text": plain(r).strip(), "dest": d, "page": p, "bold": r["spans"][0]["size"] > 17})
    return es


def index(doc, rng):
    out, letters = [], []
    for p in range(rng[0], rng[1] + 1):
        for r in merge_rows(rows(doc[p - 1]), 20):
            t = plain(r).strip()
            if r["spans"][0]["size"] > 17:
                if len(t) == 1:
                    out.append({"letter": t.upper()})
                continue
            if p == rng[0] and t.startswith("Page numbers"):
                continue
            if out and "spans" in out[-1] and re.fullmatch(r"[\d–\-, \u2003]+", t):
                out[-1]["spans"] = join(out[-1]["spans"], r["spans"])
                continue
            out.append({"x": round(r["x"]), "spans": r["spans"], "page": p})
    entries = []
    xs = sorted({e["x"] for e in out if "x" in e})
    n = 0
    for e in out:
        if "letter" in e:
            entries.append(e)
            continue
        head, refs, see = [], [], []
        mode = "term"
        for s in e["spans"]:
            t = s["t"]
            if mode == "term" and s["i"] and re.match(r"\s*see\b", t):
                mode = "see"
            if mode == "term" and s["d"] and re.fullmatch(r"[\s\d–\-,]+", t):
                mode = "refs"
            if mode == "refs" and s["i"] and re.search(r"see\b", t):
                mode = "see"
            {"term": head, "refs": refs, "see": see}[mode].append(s)
        n += 1
        term = re.sub(r"\s+", " ", "".join(s["t"] for s in head)).strip()
        entries.append({"id": f"x{n:05d}", "x": e["x"], "page": e["page"], "term": term,
                        "refs": [{k: s[k] for k in ("t", "i", "b", "d")} for s in refs],
                        "see": re.sub(r"\s+", " ", "".join(s["t"] for s in see)).strip()})
    return entries, xs


def paragraphs(doc, rng, gap=20, carry=True):
    ps = []
    for p in range(rng[0], rng[1] + 1):
        for r in merge_rows(rows(doc[p - 1]), gap):
            m = markup(r["spans"])
            if carry and ps and ps[-1]["page"] != p and not ps[-1]["head"] and not re.search(r"[.:!?”\"](</\w+>)*$", ps[-1]["text"]) \
                    and r["y"] < 90 and r["spans"][0]["size"] < 17:
                ps[-1]["text"] += " " + m
                ps[-1]["page"] = p
                continue
            ps.append({"text": m, "page": p, "x": round(r["x"]), "y": round(r["y"]), "head": r["spans"][0]["size"] > 17,
                       "size": round(r["spans"][0]["size"], 1)})
    return ps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default=None)
    a = ap.parse_args()
    book = load_book(a.book)
    ex = book["extras"]
    jd = job_dir(book, "extras")
    (jd / "tasks").mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(book_pdf(book))
    data = {"contents": contents(doc, ex["contents"]), "title": paragraphs(doc, ex["title"], 15),
            "copyright": paragraphs(doc, ex["copyright"], 15), "contributors": paragraphs(doc, ex["contributors"], 1, False),
            "prefaces": [paragraphs(doc, r) for r in ex["prefaces"]], "end": paragraphs(doc, ex["end"])}
    data["index"], xs = index(doc, ex["index"])
    pics = []
    for p in (ex["cover"], *range(ex["title"][0], ex["title"][1] + 1)):
        for k, im in enumerate(doc[p - 1].get_images()):
            raw = doc.extract_image(im[0])
            f = jd / f"img_{p}_{k}.{raw['ext']}"
            f.write_bytes(raw["image"])
            pics.append({"page": p, "file": f.name})
    data["images"] = pics
    write_json(jd / "extras.json", data)
    ents = [e for e in data["index"] if "id" in e]
    print("contents", len(data["contents"]), "index", len(ents), "indents", xs, "no refs/see", sum(1 for e in ents if not e["refs"] and not e["see"]),
          "refs", sum(1 for e in ents for r in e["refs"] if r["d"]))


if __name__ == "__main__":
    main()
