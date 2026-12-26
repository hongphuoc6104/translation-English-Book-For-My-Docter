#!/usr/bin/env python3
import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from itertools import count
from pathlib import Path

import pymupdf
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, book_glossaries, book_pdf, job_dir as get_job_dir, load_book, load_glossary, match_glossary, read_json, strip_tags, write_json
from italics import page_text
from prepare_article import LIG, Joiner, tidy
from prepare_job import find_new_terms, line_html, ocr_labels, should_skip

pymupdf.TOOLS.mupdf_display_errors(False)
SCALE = 220 / 72
FLAGS = pymupdf.TEXTFLAGS_RAWDICT | pymupdf.TEXT_IGNORE_ACTUALTEXT
DEFAULTS = {
    "columns": 2,
    "content_y": [50, 740],
    "fig_re": r"^[•\s]*(?:Fig\.?|FIG\.|Figure|FIGURE)\s*\d+[.\-–]\d+",
    "tab_re": r"^\s*(?:Table|TABLE)\s*\d+[.\-–]\d+",
    "box_re": r"^\s*(?:Box|BOX)\s*\d+[.\-–]\d+",
    "refs_re": r"^(?:\d+\s+)?(?:References?|Bibliography|Further [Rr]eading|Suggested [Rr]eading|REFERENCES|Selected references)\s*$",
    "ref_start_re": r"^\[?\d{1,3}[.\]]?(?:\s|$)",
    "ignore": [r"^ALGrawany$", r"^RC$", r"^\(?[Cc]ontinued\)?$", r"^This page intentionally left blank$"],
    "styles": [],
    "chunk_chars": 7000,
}
BUL = re.compile(r"^(?:[•●■▪◦○□❑➢➤✓\uf0b7\u2022]|[–—-](?=\s))\s*")
NUM = re.compile(r"^(?:\d{1,2}[.)]|\(?[A-Za-z][.)]|\((?:\d{1,2}|[ivx]{1,4})\)|[ivx]{1,4}[.)]|[①-⑳])(?=\s|$)")
END = re.compile(r"[.?!:;…”\"')\]]$")
GARBLED = re.compile(r"[\x00-\x06\x0b\x0c\x0e-\x1f\ufffd\ue000-\uf0b6\uf0b8-\uf8ff]")


def norm_font(f: str) -> str:
    return re.sub(r"(?<=[A-Za-z])\d+$", "", f.split("+")[-1])


def clean(t: str) -> str:
    for a, b in LIG.items():
        t = t.replace(a, b)
    t = re.sub(r"[\u2160-\u217f]", lambda m: unicodedata.normalize("NFKC", m[0]), t)
    return re.sub(r"[\x00-\x08\x0b-\x1f\u200b\ufeff]", "", t).replace("\u00a0", " ").replace("\u2002", " ").replace("\u2003", " ").replace("\t", " ").replace("\u2010", "-").replace("\u2011", "-")


def overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0)


def inside(q, r, tol=2.0):
    cx, cy = (q["x0"] + q["x1"]) / 2, (q["y0"] + q["y1"]) / 2
    return r[0] - tol <= cx <= r[2] + tol and r[1] - tol <= cy <= r[3] + tol


def union(rs):
    return [min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs)]


def near(a, b, d):
    return a[0] - d <= b[2] and b[0] - d <= a[2] and a[1] - d <= b[3] and b[1] - d <= a[3]


class Columns:
    def __init__(self, doc, pages, cfg, imgs, joiner, starts, table_cache):
        self.doc, self.pages, self.cfg, self.imgs, self.join, self.starts = doc, pages, cfg, imgs, joiner, starts
        self.styles = [(re.compile(a), r) for a, r in cfg["styles"]]
        self.fig, self.tab, self.box = (re.compile(cfg[k]) for k in ("fig_re", "tab_re", "box_re"))
        self.refs_re, self.ref_start = re.compile(cfg["refs_re"]), re.compile(cfg["ref_start_re"])
        self.ignore = [re.compile(z) for z in cfg["ignore"]]
        self.blocks, self.nid, self.nfig, self.cache = [], 1, 0, {}
        self.cur, self.pending, self.mode, self.boxid = None, [], None, None
        self.report = defaultdict(list)
        self.tables, self.table_cache, self.debug = [], table_cache, {}
        self.unknown = Counter()
        self.has_title = False
        self.turned = getattr(doc, "turned", set())

    def role(self, font, size, color):
        key = f"{norm_font(font)}|{size:.1f}|{color:06x}"
        for rx, r in self.styles:
            if rx.search(key):
                return r
        return "label"

    def spans(self, page):
        out, rot = [], []
        for b in page_text(page, FLAGS)["blocks"]:
            for ln in b.get("lines", []):
                for s in ln["spans"]:
                    for g in self.cfg.get("glyphs", []):
                        if re.search(g["font"], s["font"]) and page.number + 1 in g.get("pages", [page.number + 1]):
                            s["text"] = "".join(g["map"].get(c, c) for c in s["text"])
                            for c in s["chars"]:
                                c["c"] = g["map"].get(c["c"], c["c"])
                            break
                    s["raw"] = s["text"]
                    s["text"] = clean(s["text"])
                    if not s["text"].strip():
                        continue
                    if abs(ln["dir"][0]) < 0.95:
                        rot.append((ln, s))
                        continue
                    if re.search("Math|Symbol|ESSTIX", s["font"]):
                        s["flags"] &= ~2
                    chars = [c["bbox"] for c in s["chars"] if clean(c["c"]).strip()]
                    if chars:
                        s["bbox"] = (min(c[0] for c in chars), s["bbox"][1], max(c[2] for c in chars), s["bbox"][3])
                    parts = [[]]
                    prev = None
                    for c in s["chars"]:
                        if not clean(c["c"]).strip():
                            parts[-1].append(c)
                            continue
                        if prev and c["bbox"][0] - prev > 1.4 * s["size"]:
                            parts.append([])
                        parts[-1].append(c)
                        prev = c["bbox"][2]
                    if len(parts) > 1 and s["text"] == s["raw"]:
                        for p in parts:
                            vis = [c["bbox"] for c in p if c["c"].strip()]
                            if vis:
                                out.append({**s, "text": clean("".join(c["c"] for c in p)), "origin": p[0]["origin"], "bbox": (vis[0][0], s["bbox"][1], vis[-1][2], s["bbox"][3])})
                    else:
                        out.append(s)
        seen, uniq = set(), []
        for s in out:
            k = (s["text"], round(s["bbox"][0]), round(s["origin"][1]))
            if k not in seen or not s["text"].strip():
                seen.add(k)
                uniq.append(s)
        return uniq, rot

    def make(self, spans):
        spans = sorted(spans, key=lambda s: s["bbox"][0])
        big = max(s["size"] for s in spans)
        w = Counter()
        for s in spans:
            if s["size"] > 0.75 * big:
                w[(norm_font(s["font"]), round(s["size"], 1), s["color"])] += len(s["text"].strip())
        (font, size, color), _ = w.most_common(1)[0]
        base = next(s for s in spans if norm_font(s["font"]) == font and round(s["size"], 1) == size)
        parts = []
        soft = spans[-1]["text"].rstrip().endswith("\xad")
        spans = [{**s, "text": s["text"].replace("\xad", "")} for s in spans]
        if soft and not spans[-1]["text"].rstrip().endswith("-"):
            spans[-1]["text"] = spans[-1]["text"].rstrip() + "-"
        for s in spans:
            if parts and s["bbox"][0] - parts[-1]["bbox"][2] > 0.12 * s["size"] and not parts[-1]["text"].endswith(" ") and not s["text"].startswith(" "):
                parts.append({**s, "text": " " + s["text"]})
            else:
                parts.append(s)
        k = len(parts)
        while k > 1 and (parts[k - 1]["size"] < 0.8 * size or not parts[k - 1]["text"].strip()):
            k -= 1
        core = re.sub(r"\s+", " ", "".join(s["text"] for s in parts[:k])).strip()
        role = self.role(font, size, color)
        if role in ("small", "label") and sum(len(re.sub(r"[^A-Za-z]", "", s["text"])) for s in spans if self.role(s["font"], s["size"], s["color"]) == "body") > 4:
            role = "body"
        return {"x0": spans[0]["bbox"][0], "x1": max(s["bbox"][2] for s in spans), "y0": base["origin"][1] - 0.78 * size, "y1": base["origin"][1] + 0.24 * size, "base": base["origin"][1],
                "spans": parts, "font": font, "size": size, "color": color, "role": role,
                "bold": all(re.search("Bold|Black|Semibold|Md|Bd|Medium", s["font"]) or s["flags"] & 16 for s in spans if re.search(r"\w", s["text"])) and any(re.search(r"\w", s["text"]) for s in spans),
                "core": core, "text": re.sub(r"\s+", " ", "".join(s["text"] for s in parts)).strip()}

    def rows(self, spans, gap):
        rows = []
        for s in sorted(spans, key=lambda s: (-round(s["size"]), s["origin"][1])):
            h = s["bbox"][3] - s["bbox"][1]
            best = None
            for r in rows:
                if s["size"] > 0.8 * r["size"]:
                    ok = abs(r["base"] - s["origin"][1]) < 0.16 * r["size"] + 0.4
                else:
                    ok = -0.72 * r["size"] <= s["origin"][1] - r["base"] <= 0.38 * r["size"] and any(
                        q["bbox"][0] - 6 < s["bbox"][2] and s["bbox"][0] < q["bbox"][2] + 6 for q in r["s"])
                rank = (s["size"] > 0.8 * r["size"], abs(r["base"] - s["origin"][1]))
                if ok and (best is None or rank < best[0]):
                    best = (rank, r)
            if best:
                best[1]["s"].append(s)
            else:
                rows.append({"base": s["origin"][1], "y0": s["bbox"][1], "y1": s["bbox"][3], "size": s["size"], "s": [s]})
        out = []
        for r in rows:
            cur = []
            for s in sorted(r["s"], key=lambda s: s["bbox"][0]):
                if cur and s["bbox"][0] - max(q["bbox"][2] for q in cur) > gap * max(s["size"], cur[-1]["size"]):
                    out.append(self.make(cur))
                    cur = []
                cur.append(s)
            out.append(self.make(cur))
        return sorted(out, key=lambda q: (q["base"], q["x0"]))

    def rec(self, role, text, **kw):
        r = {"type": role, "id": f"t{self.nid:04d}", "text": text, **kw}
        self.nid += 1
        if should_skip(text):
            r["skip_translate"] = True
        return r

    def rich(self, ln):
        return tidy(line_html({"spans": ln["spans"]})[0])

    def text(self, lines):
        return self.join([self.rich(q) for q in lines])

    def block_below(self, first, lines, limit=1.7, stops=()):
        got = [first]
        for q in sorted((q for q in lines if q is not first and abs(q["base"] - first["base"]) < 2 and abs(q["size"] - first["size"]) < 1.9 and q["role"] in ("small", "caption", first["role"])), key=lambda q: q["x0"]):
            if 0 < q["x0"] - got[-1]["x1"] < 3 * first["size"] and self.same_col(q, first):
                got.append(q)
        for q in sorted((q for q in lines if q["base"] > first["base"] + 1), key=lambda q: q["base"]):
            last = got[-1]
            if q["base"] - last["base"] > limit * first["size"] + 2 or any(last["base"] < y < q["base"] - 1 and x0 < q["x1"] and x1 > q["x0"] for x0, y, x1 in stops):
                break
            if abs(q["size"] - last["size"]) > 0.8 or q["role"] not in ("small", "caption", last["role"]) or self.fig.match(q["text"]) or self.tab.match(q["text"]):
                if overlap(q["x0"], q["x1"], first["x0"], first["x1"]) > 5:
                    break
                continue
            x1 = max(g["x1"] for g in got)
            if overlap(q["x0"], q["x1"], first["x0"], x1) > 0.5 * (q["x1"] - q["x0"]) and q["x0"] > first["x0"] - 14 and self.same_col(q, first):
                got.append(q)
        return got

    def same_col(self, a, b):
        if self.cfg["columns"] == 1:
            return True
        return self.colof(a) == self.colof(b) or "f" in (self.colof(a), self.colof(b))

    def colof(self, q):
        if self.cfg["columns"] == 1:
            return "l"
        g = self.gutter
        return "l" if q["x1"] < g + 7 else "r" if q["x0"] > g - 7 else "f"

    def geometry(self):
        ext = defaultdict(list)
        self.data, self.trim = {}, {}
        for p in self.pages:
            sp, rot = self.spans(self.doc[p - 1])
            lo, hi = self.cfg["content_y"]
            if p in self.starts:
                lo, hi = self.cfg.get("first_y", [lo, hi])
            if p in self.turned:
                lo, hi = 20, self.doc[p - 1].rect.height - 20
            keep = [s for s in sp if lo < s["origin"][1] < hi]
            lines = [q for q in self.rows(keep, 0.9) if q["role"] != "drop"]
            lines = [q for q in lines if not any(z.search(q["text"]) for z in self.ignore) or "ontinued" in q["text"] and any(z is not q and abs(z["base"] - q["base"]) < 2 and 0 < q["x0"] - z["x1"] < 40 for z in lines)]
            if p in self.turned:
                self.trim[p] = self.edges(self.doc[p - 1], rot)
            rot = [(ln, s) for ln, s in rot if lo < (s["bbox"][1] + s["bbox"][3]) / 2 < hi]
            self.data[p] = (keep, lines, rot)
            body = [q for q in lines if q["role"] in ("body", "small")]
            if len(body) > 25:
                xs0, xs1 = sorted(q["x0"] for q in body), sorted(q["x1"] for q in body)
                ext[p % 2].append((xs0[len(xs0) // 20], xs1[-1 - len(xs1) // 20]))
        self.ext = {}
        for k in (0, 1):
            v = ext[k] or ext[1 - k] or [(50, self.doc[self.pages[0] - 1].rect.width - 50)]
            self.ext[k] = (sorted(a for a, _ in v)[len(v) // 2], sorted(b for _, b in v)[len(v) // 2])

    def edges(self, page, rot):
        w, h = page.rect.width, page.rect.height
        left, right = 0, w
        for ln, s in rot:
            x0, x1 = s["bbox"][0], s["bbox"][2]
            if x1 < 0.12 * w:
                left = max(left, x1 + 1)
            elif x0 > 0.88 * w:
                right = min(right, x0 - 1)
        for d in page.get_drawings():
            r = d["rect"]
            if r.width < 2 and r.height > 0.5 * h:
                if left and left - 2 < r.x1 < left + 16:
                    left = r.x1 + 1
                elif right < w and right - 16 < r.x0 < right + 2:
                    right = r.x0 - 1
        return left, right

    def table_region(self, cap, lines, draws, caps):
        r = self.find_region(cap, lines, draws, caps)
        if r:
            for c in caps:
                o = c["bbox"]
                if c is not cap and o[1] > cap["bbox"][3] + 8 and r[1] < o[1] < r[3] and overlap(o[0], o[2], r[0], r[2]) > 5:
                    r[3] = min(r[3], o[1] - 5)
        return r

    def find_region(self, cap, lines, draws, caps):
        lines = [q for q in lines if not (q["role"] == "body" and re.fullmatch(r"[\[\]\d,;.–\-\s]{3,12}", q["text"]) and "[" in q["text"])]
        x0, y0, x1, y1 = cap["bbox"]
        page_mid = self.gutter
        rules = []
        for r in draws:
            if r[3] < y0 - 14:
                continue
            if overlap(r[0], r[2], x0, x1) < 8 and not (r[0] - 6 <= x0 <= r[2] + 6):
                continue
            rules.append(r)
        rules.sort(key=lambda r: r[1])
        start = next((r for r in rules if r[1] <= y1 + 45 and r[3] >= y0 - 14), None)
        if not start or not any(r[1] > y1 + 8 or r[3] > y1 + 15 for r in rules if r[1] <= y1 + 500 and not any(q["role"] == "body" and y1 < q["base"] < r[1] and overlap(q["x0"], q["x1"], x0, x1) > 5 for q in lines)):
            side = [r for r in draws if abs(r[1] - y0) < 16 and r[0] > x1 - 4]
            if not side:
                return self.loose_region(cap, lines, caps)
            X0, X1, bottom = min(r[0] for r in side), max(r[2] for r in side), max(r[3] for r in side)
            for r in sorted((r for r in draws if r[1] > bottom and overlap(r[0], r[2], X0, X1) > 20), key=lambda r: r[1]):
                if r[1] - bottom > 160 or any(q["role"] in ("body", "h2", "h3") and bottom < q["base"] < r[1] and overlap(q["x0"], q["x1"], X0, X1) > 5 for q in lines):
                    break
                bottom = max(bottom, r[3])
            return [X0 - 3, y0 - 4, X1 + 3, bottom + 1] if bottom > y0 + 15 else None
        fills = [r for r in rules if r[3] - r[1] > 25 and r[1] < y1 + 20 and r[3] > y1 + 10]
        others = [c["bbox"] for c in caps if c is not cap]
        near_r = [r for r in rules if r[1] <= y1 + 45]
        X0, X1 = min(r[0] for r in near_r), max(r[2] for r in near_r)
        grown = True
        while grown:
            grown = False
            for r in draws:
                if r[3] < y0 - 14 or r[1] > y1 + 45 or not (X0 - 8 <= r[2] and r[0] <= X1 + 8):
                    continue
                if r[0] < X0 - 0.5 or r[2] > X1 + 0.5:
                    X0, X1, grown = min(X0, r[0]), max(X1, r[2]), True
        if self.cfg["columns"] == 2 and x1 < page_mid + 7 and any(q["role"] == "body" and q["x0"] > page_mid and overlap(q["y0"], q["y1"], y1, y1 + 60) > 0 for q in lines):
            X1 = min(X1, page_mid + 4)
        if self.cfg["columns"] == 2 and x0 > page_mid - 7:
            X0 = max(X0, page_mid - 4)
        for o in others:
            if abs(o[1] - y0) < 34:
                if o[0] > x1 - 4:
                    X1 = min(X1, o[0] - 5)
                elif o[2] < x0 + 4:
                    X0 = max(X0, o[2] + 5)
        bottom = max([r[3] for r in near_r])
        body_fill = [r for r in fills if r[1] < y1 + 6 and r[3] - r[1] > 40 and r[2] - r[0] > 0.6 * (X1 - X0) and overlap(r[0], r[2], x0, x1) > 20 and not any(r[0] < (o[0] + o[2]) / 2 < r[2] and r[1] < (o[1] + o[3]) / 2 < r[3] for o in others)]
        if body_fill:
            f = list(max(body_fill, key=lambda r: r[3]))
            for r in rules:
                if r[3] - r[1] > 12 and f[3] - 4 <= r[1] <= f[3] + 3 and r[3] > f[3] and abs(r[0] - f[0]) < 6 and abs(r[2] - f[2]) < 6:
                    f[3] = r[3]
            return [f[0] - 3, y1 + 0.5, f[2] + 3, f[3] + 1]
        for r in rules:
            if r[1] <= bottom:
                bottom = max(bottom, r[3])
                continue
            between = [q for q in lines if bottom - 1 < q["base"] < r[1] + 1 and overlap(q["x0"], q["x1"], X0, X1) > 5]
            if any(q["role"] in ("body", "h2", "h3", "h4") for q in between) or any(bottom - 2 <= o[1] < r[1] and overlap(o[0], o[2], X0, X1) > 5 for o in others):
                break
            if any(r[0] < (o[0] + o[2]) / 2 < r[2] and r[1] - 2 < (o[1] + o[3]) / 2 < r[3] for o in others):
                break
            if r[1] - bottom > 60 and not between:
                break
            bottom = max(bottom, r[3])
        if fills and max(r[3] for r in fills) > bottom:
            bottom = max(r[3] for r in fills)
        if bottom < y1 + 8:
            return None
        return [X0 - 3, y1 + 0.5, X1 + 3, bottom + 1]

    def loose_region(self, cap, lines, caps):
        x0, y0, x1, y1 = cap["bbox"]
        take, last = [], y1
        for q in sorted((q for q in lines if q["base"] > y1 and q["role"] in ("small", "label")), key=lambda q: q["base"]):
            if q["base"] - last > 24 or any(z["role"] in ("body", "h2", "h3") and last < z["base"] < q["base"] and overlap(z["x0"], z["x1"], x0, x1) > 5 for z in lines):
                break
            if not self.same_col(q, cap["lines"][0]) and self.colof(cap["lines"][0]) != "f" and x1 - x0 < 260:
                continue
            take.append(q)
            last = q["base"]
        if len(take) < 3:
            return None
        u = union([[q["x0"], q["y0"], q["x1"], q["y1"]] for q in take])
        return [u[0] - 3, y1 + 0.5, u[2] + 3, u[3] + 2]

    def figures(self, p, page, lines, caps, taken, rot):
        rects, noise = [], self.cfg.get("skip_images", [])
        lo, hi = self.cfg["content_y"] if p not in self.turned else (20, page.rect.height - 20)
        if p in self.starts:
            lo = self.cfg.get("title_bottom", lo)
        for im in page.get_image_info(xrefs=True):
            r = pymupdf.Rect(im["bbox"]) & page.rect
            if r.width < 12 or r.height < 12 or im["xref"] in self.deco or (r.y1 < lo or r.y0 > hi) or [round(r.width), round(r.height)] in noise:
                continue
            b = [r.x0, max(r.y0, lo - 10), r.x1, min(r.y1, hi + 10)]
            for c in caps:
                o = c["bbox"]
                if c["kind"] == "fig" and overlap(o[0], o[2], b[0], b[2]) > 0.5 * (o[2] - o[0]) and b[1] + 25 < o[1] < b[3]:
                    b[3] = o[1] - 1
            if self.cfg["columns"] == 2 and p not in self.turned:
                hit = [q for q in lines if q["role"] == "body" and b[1] + 2 < q["base"] - 2 < b[3] - 2 and overlap(q["x0"], q["x1"], b[0], b[2]) > 3]
                if len(hit) > 1 and all(self.colof(q) == "l" for q in hit) and b[2] > self.gutter + 40:
                    b[0] = max(b[0], max(q["x1"] for q in hit) + 2)
                elif len(hit) > 1 and all(self.colof(q) == "r" for q in hit) and b[0] < self.gutter - 40:
                    b[2] = min(b[2], min(q["x0"] for q in hit) - 2)
                elif len(hit) > 1 and b[3] - max(q["base"] for q in hit) > 60:
                    b[1] = max(q["base"] for q in hit) + 5
            rects.append((b, "img"))
        for dr in page.get_drawings():
            r = dr["rect"]
            if r.y1 < lo - 4 or r.y0 > hi or r.width > page.rect.width * 0.95 or r.height > page.rect.height * 0.9:
                continue
            if max(r.width, r.height) < 1.5 and not dr.get("fill"):
                continue
            b = [r.x0, r.y0, max(r.x1, r.x0 + 0.5), max(r.y1, r.y0 + 0.5)]
            if any(near(b, t, -1) and overlap(b[1], b[3], t[1], t[3]) > 0.5 * (b[3] - b[1]) for t in taken):
                continue
            if dr.get("fill") and min(dr["fill"]) > 0.985 and not dr.get("color"):
                continue
            if r.height < 1.6 and r.width > 60 and self.heading_rule(b, lines):
                continue
            rects.append((b, "rule" if r.height < 1.6 and r.width > 60 else "draw"))
        for r in self.cfg.get("force_art", {}).get(str(p), []):
            rects.append((r, "img"))
            for q in lines:
                if inside(q, r):
                    q["role"] = "label"
        labs = [q for q in lines if q["role"] == "label" and not any(inside(q, t) for t in taken) and not any(q in c["lines"] for c in caps)]
        for q in labs:
            rects.append(([q["x0"], q["y0"], q["x1"], q["y1"]], "text"))
        for _, s in rot:
            if not any(t[0] <= s["bbox"][0] <= t[2] and t[1] <= s["bbox"][1] <= t[3] for t in taken):
                rects.append((list(s["bbox"]), "text"))
        blockers = [c["bbox"] for c in caps]
        clusters = []
        for r, k in rects:
            hit = [c for c in clusters if near(c["r"], r, 9) and not self.blocked(union([c["r"], r]), blockers)]
            new = {"r": r, "k": Counter([k])}
            for c in hit:
                new = {"r": union([new["r"], c["r"]]), "k": new["k"] + c["k"]}
                clusters.remove(c)
            clusters.append(new)
        merged = True
        while merged:
            merged = False
            for i in range(len(clusters)):
                for j in range(i + 1, len(clusters)):
                    u = union([clusters[i]["r"], clusters[j]["r"]])
                    if near(clusters[i]["r"], clusters[j]["r"], 9) and not self.blocked(u, blockers):
                        clusters[i] = {"r": u, "k": clusters[i]["k"] + clusters[j]["k"]}
                        clusters.pop(j)
                        merged = True
                        break
                if merged:
                    break
        good = []
        for c in clusters:
            w, h = c["r"][2] - c["r"][0], c["r"][3] - c["r"][1]
            if c["k"]["img"] or (c["k"]["draw"] >= 2 and w > 30 and h > 20) or (c["k"]["draw"] and c["k"]["text"] and w * h > 900):
                good.append(c)
        figs = [c for c in caps if c["kind"] == "fig"]
        for c in figs:
            c["art"] = []
            o = c["bbox"]
            for g in good:
                r = g["r"]
                if r[1] + 25 < o[1] < r[3] and overlap(o[0], o[2], r[0], r[2]) > 0.6 * (r[2] - r[0]):
                    g["r"] = [r[0], r[1], r[2], o[1] - 1]
        orphans = []
        for c in good:
            r, best = c["r"], None
            for cap in figs:
                b = cap["bbox"]
                if self.blocked(r, [b]) and not self.blocked(r, [z for z in blockers if z is not b]):
                    best = (0, cap)
                    break
                ho, vo = overlap(r[0], r[2], b[0], b[2]), overlap(r[1], r[3], b[1], b[3])
                if b[1] >= r[3] - 8 and ho > -30:
                    d = min(150, max(0, b[1] - r[3])) + (0 if ho > 10 else 40)
                elif vo > 0.3 * min(r[3] - r[1], b[3] - b[1]) and ho <= 6:
                    d = 20 + max(0, -ho)
                    if abs(r[1] - b[1]) > 12 and any(z is not cap and z["bbox"][1] >= r[3] - 8 and overlap(z["bbox"][0], z["bbox"][2], r[0], r[2]) > 0.5 * (r[2] - r[0]) for z in figs):
                        d += 160
                elif r[1] >= b[3] - 6 and ho > 10:
                    d = 170 + r[1] - b[3]
                else:
                    continue
                gap = [min(r[0], b[0]), min(r[3], b[3]), max(r[2], b[2]), max(r[1], b[1])]
                if gap[3] > gap[1]:
                    if any(o is not cap and overlap(o["bbox"][1], o["bbox"][3], gap[1], gap[3]) > 0 and overlap(o["bbox"][0], o["bbox"][2], r[0], r[2]) > 10 for o in caps):
                        d += 300
                    d += 60 * min(4, sum(q["role"] == "body" and gap[1] < q["base"] < gap[3] and overlap(q["x0"], q["x1"], max(r[0], b[0]), min(r[2], b[2])) > 10 for q in lines))
                if best is None or d < best[0]:
                    best = (d, cap)
            if best and best[0] < 330:
                best[1]["art"].append(c)
            else:
                orphans.append(c)
        used = []
        for cap in figs:
            cap["art"] = [c["r"] for c in cap["art"]]
            if not cap["art"]:
                b = cap["bbox"]
                top = max([q["y1"] for q in lines if q["role"] in ("body", "h2", "h3", "h4") and q["y1"] < b[1] and overlap(q["x0"], q["x1"], b[0], b[2]) > 5] + [c["bbox"][3] for c in caps if c is not cap and c["bbox"][3] < b[1] and overlap(c["bbox"][0], c["bbox"][2], b[0], b[2]) > 5] + [lo - 10])
                above = [q for q in labs if top < q["base"] < b[1]]
                if len(above) > 2:
                    cap["regions"] = [union([[q["x0"], q["y0"], q["x1"], q["y1"]] for q in above])]
                    used += cap["regions"]
                    continue
                self.report["caption_without_art"].append([p, cap["lines"][0]["text"][:60]])
                continue
            u = union(cap["art"])
            extra = [q for q in labs if near(u, [q["x0"], q["y0"], q["x1"], q["y1"]], 14) and not self.blocked(union([u, [q["x0"], q["y0"], q["x1"], q["y1"]]]), blockers)]
            u2 = union([u] + [[q["x0"], q["y0"], q["x1"], q["y1"]] for q in extra])
            if self.dirty(u2, lines, blockers, p):
                u2 = u
            b = cap["bbox"]
            if b[1] > u2[1] + 25 and b[1] < u2[3] and overlap(b[0], b[2], u2[0], u2[2]) > 0.6 * (u2[2] - u2[0]):
                u2 = [u2[0], u2[1], u2[2], b[1] - 1]
            crossed = any(near(x, y, -8) for i, x in enumerate(cap["art"]) for y in cap["art"][i + 1:])
            free_of = [o for o in blockers if o is not cap["bbox"]]
            if self.dirty(u2, lines, blockers, p) and not self.dirty(u2, lines, free_of, p):
                cap["mask"] = cap["bbox"]
                cap["regions"] = [u2]
            elif len(cap["art"]) > 1 and not crossed and self.dirty(u2, lines, blockers, p):
                cap["regions"] = sorted(cap["art"], key=lambda r: (round(r[1] / 40), r[0]))
            else:
                b = cap["bbox"]
                if 0 < b[1] - u2[3] < 45 and overlap(u2[0], u2[2], b[0], b[2]) > 20 and not any(u2[3] - 1 < q["base"] < b[1] and overlap(q["x0"], q["x1"], u2[0], u2[2]) > 3 for q in lines):
                    u2 = [u2[0], u2[1], u2[2], b[1] - 2]
                if b[1] > u2[1] + 25 and b[1] < u2[3] and overlap(b[0], b[2], u2[0], u2[2]) > 0.6 * (u2[2] - u2[0]):
                    u2 = [u2[0], u2[1], u2[2], b[1] - 1]
                cap["regions"] = [u2]
            if len(cap["regions"]) > 1:
                clean_regs = [r for r in cap["regions"] if not self.is_text(r, lines)]
                if clean_regs and len(clean_regs) < len(cap["regions"]):
                    self.report["art_dropped"].append([p, "text piece of " + cap["lines"][0]["text"][:20]])
                    cap["regions"] = clean_regs
            used += cap["regions"]
        for c in orphans:
            w, h = c["r"][2] - c["r"][0], c["r"][3] - c["r"][1]
            inner = [q for q in lines if inside(q, c["r"], 0) and q["role"] in ("small", "label")]
            if not c["k"]["img"] and (c["k"]["draw"] or c["k"]["rule"]) and len(inner) > 11 and w > 0.35 * (page.rect.width - 100) and not self.dirty(c["r"], lines, blockers, p):
                self.report["table_without_caption"].append([p, [round(v) for v in c["r"]]])
                r = c["r"]
                caps.append({"kind": "tab", "lines": [], "bbox": [r[0], r[1], r[2], r[1]], "regions": [[r[0] - 3, r[1] - 1, r[2] + 3, r[3] + 1]]})
                used.append(r)
                continue
            if not c["k"]["img"] and self.dirty(c["r"], lines, blockers, p):
                self.report["art_dropped"].append([p, [round(v) for v in c["r"]]])
                continue
            if (c["k"]["img"] or c["k"]["draw"] > 6) and w > 45 and h > 30:
                self.report["art_without_caption"].append([p, [round(v) for v in c["r"]]])
                caps.append({"kind": "art", "lines": [], "bbox": c["r"], "regions": [c["r"]]})
                used.append(c["r"])
        return used

    def is_text(self, r, lines):
        hit = [q for q in lines if q["role"] == "body" and r[1] < (q["y0"] + q["y1"]) / 2 < r[3] and overlap(q["x0"], q["x1"], r[0], r[2]) > 12 and len(q["text"]) > 20]
        return len(hit) >= 2 and sum(q["y1"] - q["y0"] for q in hit) > 0.45 * (r[3] - r[1])

    def lead_bold(self, q):
        s = next(s for s in q["spans"] if re.search(r"\w", s["text"]))
        return bool(re.search("Bold|Black|Semibold|Heavy|Bd", s["font"]) or s["flags"] & 16)

    def heading_rule(self, r, lines):
        return any(q["role"] in ("h2", "h3", "h4", "title", "body") and abs(r[1] - q["base"]) < 26 for q in lines)

    def blocked(self, u, blockers):
        return any(u[0] < (b[0] + b[2]) / 2 < u[2] and u[1] < (b[1] + b[3]) / 2 < u[3] for b in blockers)

    def dirty(self, u, lines, blockers, p):
        return self.blocked(u, blockers) or sum(q["role"] in ("body", "h2", "h3") and u[1] + 1 < (q["y0"] + q["y1"]) / 2 < u[3] - 1 and overlap(q["x0"], q["x1"], u[0], u[2]) > 12 for q in lines) > 1

    def art(self, p, r, spans, rot, eq=False, mask=None):
        page = self.doc[p - 1]
        clip = pymupdf.Rect(r[0] - 2, r[1] - 2, r[2] + 2, r[3] + 2) & page.rect
        if p in self.trim:
            clip.x0, clip.x1 = max(clip.x0, self.trim[p][0]), min(clip.x1, self.trim[p][1])
        self.nfig += 1
        name = f"fig_{p:04d}_{self.nfig:03d}.png"
        ims = [im for im in page.get_image_info() if pymupdf.Rect(im["bbox"]).intersects(clip) and im["width"] > 30]
        native = max([im["width"] / max(1, im["bbox"][2] - im["bbox"][0]) for im in ims], default=0)
        sc = min(max(SCALE, min(native, 4.2)), 2600 / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(sc, sc), clip=clip)
        pix.save(self.imgs / name)
        if mask:
            im = Image.open(self.imgs / name).convert("RGB")
            im.paste((255, 255, 255), [int((mask[0] - clip.x0 - 6) * sc), int((mask[1] - clip.y0 - 2) * sc), int((mask[2] - clip.x0 + 6) * sc), int((mask[3] - clip.y0 + 3) * sc)])
            im.save(self.imgs / name)
            spans = [s for s in spans if not (mask[0] - 6 <= (s["bbox"][0] + s["bbox"][2]) / 2 <= mask[2] + 6 and mask[1] - 2 <= (s["bbox"][1] + s["bbox"][3]) / 2 <= mask[3] + 3)]
        rows, bad = [], False
        inner = [s for s in spans if clip.x0 <= (s["bbox"][0] + s["bbox"][2]) / 2 <= clip.x1 and clip.y0 <= (s["bbox"][1] + s["bbox"][3]) / 2 <= clip.y1]
        if any(GARBLED.search(s["raw"].replace("\t", "").replace("\n", "")) for s in inner):
            bad, inner = True, []
        for q in self.rows(inner, 0.9) if inner else []:
            X0, Y0, X1, Y1 = [(q["x0"] - clip.x0) * sc, (q["base"] - 0.8 * q["size"] - clip.y0) * sc, (q["x1"] - clip.x0) * sc, (q["base"] + 0.22 * q["size"] - clip.y0) * sc]
            rows.append([[[X0, Y0], [X1, Y0], [X1, Y1], [X0, Y1]], q["text"], 1.0])
        if not bad:
            byline = defaultdict(list)
            for ln, s in rot:
                if clip.contains(pymupdf.Point((s["bbox"][0] + s["bbox"][2]) / 2, (s["bbox"][1] + s["bbox"][3]) / 2)):
                    byline[tuple(round(v) for v in ln["bbox"])].append(s)
            for bb, ss in byline.items():
                X0, Y0, X1, Y1 = (bb[0] - clip.x0) * sc, (bb[1] - clip.y0) * sc, (bb[2] - clip.x0) * sc, (bb[3] - clip.y0) * sc
                rows.append([[[X0, Y0], [X1, Y0], [X1, Y1], [X0, Y1]], re.sub(r"\s+", " ", " ".join(s["text"] for s in ss)).strip(), 1.0])
        if eq:
            self.cache[name] = {"rows": [], "ocr": False}
            return {"type": "image", "page": p, "file": name, "width": pix.width, "height": pix.height, "disp_w": round(clip.width * 1.15, 1), "disp_h": 60, "eq": True}
        self.cache[name] = {"rows": rows, "ocr": bool(ims) or bad}
        return {"type": "image", "page": p, "file": name, "width": pix.width, "height": pix.height, "disp_w": round(clip.width, 1), "disp_h": round(max(clip.height, 76), 1), **({"turned": True} if p in self.turned else {})}

    def table(self, p, cap, spans, rot):
        r = cap["regions"][0]
        page = self.doc[p - 1]
        mine = [s for s in spans if r[0] <= (s["bbox"][0] + s["bbox"][2]) / 2 <= r[2] and r[1] <= s["origin"][1] <= r[3] and not any(s in ln["spans"] for ln in cap["lines"])]
        segs = self.rows(mine, 0.4) if mine else []
        segs = [q for q in segs if not any(abs(q["base"] - c["base"]) < 1 and q["text"] in c["text"] for c in cap["lines"])]
        if sum(len(q["text"]) for q in segs) < 20:
            return [self.art(p, r, spans, rot)]
        rules = sorted({round(d["rect"].y0) for d in page.get_drawings() if d["rect"].height < 1.6 and d["rect"].width > 20 and r[1] - 2 <= d["rect"].y0 <= r[3] + 2 and d["rect"].x0 < r[2] and d["rect"].x1 > r[0]})
        listing = [{"i": i, "x0": round(q["x0"] - r[0]), "x1": round(q["x1"] - r[0]), "y": round(q["base"] - r[1], 1), "b": int(q["bold"]), "t": q["text"]} for i, q in enumerate(segs)]
        key = hashlib.sha1(json.dumps(listing, ensure_ascii=False).encode()).hexdigest()[:16]
        t = {"type": "table", "orphan": not cap["lines"], "page": p, "end_page": p, "key": key, "segs": segs, "clipped_right": False, "caption": " ".join(q["text"] for q in cap["lines"])}
        self.tables.append({"key": key, "page": p, "caption": t["caption"], "rules": [round(y - r[1]) for y in rules], "segments": listing})
        return [t]

    def cut_segment(self, q, x):
        left, right = [], []
        for s in q["spans"]:
            if s["bbox"][2] <= x + 1:
                left.append(s)
            elif s["bbox"][0] >= x - 2.5:
                right.append(s)
            else:
                cs = [c for c in s["chars"] if s["bbox"][0] - 0.5 <= c["bbox"][0] and c["bbox"][2] <= s["bbox"][2] + 0.5]
                k = next((i for i, c in enumerate(cs) if i and abs(c["bbox"][0] - x) < 2.5 and c["c"].strip() and not cs[i - 1]["c"].strip()), None)
                if k is None:
                    return None
                for side, part in ((left, cs[:k]), (right, cs[k:])):
                    vis = [c["bbox"] for c in part if c["c"].strip()]
                    if not vis:
                        return None
                    side.append({**s, "chars": part, "text": clean("".join(c["c"] for c in part)).strip(), "origin": part[0]["origin"], "bbox": (vis[0][0], s["bbox"][1], vis[-1][2], s["bbox"][3])})
        return (self.make(left), self.make(right)) if left and right else None

    def unglue(self, rows, ncols, segs, page):
        starts = {}
        for c in range(ncols):
            xs = sorted(segs[i]["x0"] for row in rows for z in row if z["c"] == c and z.get("cs", 1) == 1 for q in z["parts"] for i in q["ids"])
            if len(xs) >= 3:
                m = xs[len(xs) // 2]
                if sum(abs(x - m) < 2.5 for x in xs) >= 0.6 * len(xs):
                    starts[c] = m
        for row in rows:
            by = {z["c"]: z for z in row}
            for z in list(row):
                n = z["c"] + 1
                if z.get("cs", 1) != 1 or n not in starts or any(q["ids"] for q in by.get(n, {}).get("parts", [])):
                    continue
                moved = []
                for q in z["parts"]:
                    for k, i in enumerate(q["ids"]):
                        if segs[i]["x1"] > starts[n] + 5 and segs[i]["x0"] < starts[n] - 5:
                            two = self.cut_segment(segs[i], starts[n])
                            if two:
                                segs += two
                                q["ids"][k] = len(segs) - 2
                                moved.append(len(segs) - 1)
                                self.report["unglued"].append([page, two[0]["text"][-30:], two[1]["text"][:30]])
                if moved:
                    if n in by:
                        by[n]["parts"] = [{"ids": moved, "bullet": 0}]
                    else:
                        row.append({"c": n, "rs": 1, "cs": 1, "parts": [{"ids": moved, "bullet": 0}]})
                        row.sort(key=lambda z: z["c"])

    def grid(self, t):
        g = self.table_cache.get(t["key"])
        segs = t.pop("segs")
        if g:
            rows, nhead, ncols = json.loads(json.dumps(g["rows"])), g["header_rows"], g["ncols"]
            self.unglue(rows, ncols, segs, t["page"])
        else:
            rows, nhead, ncols = simple_grid(segs)
            self.report["table_fallback"].append([t["page"], t["caption"][:50], t["key"]])
        cells = []
        notes = [self.rec("table_note", self.text([segs[i] for i in n]), page=t["page"]) for n in (g or {}).get("notes", []) if n]
        for r, row in enumerate(rows):
            for c in row:
                parts = []
                for q in c["parts"]:
                    ls = [segs[i] for i in q["ids"]]
                    if not ls:
                        continue
                    txt = self.text(ls)
                    b = q.get("bullet", 0)
                    if BUL.match(strip_tags(txt)):
                        txt, b = re.sub(r"^((?:<\w+>)*)" + BUL.pattern[1:], r"\1", txt), b or 1
                    rec = self.rec("table_cell", txt)
                    rec["bullet"] = min(2, b)
                    parts.append(rec)
                flat = [segs[i] for q in c["parts"] for i in q["ids"]]
                cells.append({"r": r, "c": c["c"], "rs": c.get("rs", 1), "cs": c.get("cs", 1), "bold": bool(flat) and all(q["bold"] for q in flat), "parts": parts})
        x = [[] for _ in range(ncols)]
        for r, row in enumerate(rows):
            for c in row:
                if c.get("cs", 1) == 1:
                    x[c["c"]] += [len(segs[i]["text"]) for q in c["parts"] for i in q["ids"]]
        w = [max(6, min(30, sorted(v)[int(len(v) * 0.85)] if v else 6)) for v in x]
        t.update(ncols=ncols, nrows=len(rows), nhead=nhead, cells=cells, colw=[round(100 * v / sum(w), 1) for v in w])
        extra = self.cfg.get("table_notes", {}).get(str(t["page"]))
        if extra and t["caption"].startswith(extra[0]):
            notes.append({"type": "table_note", "text": extra[1], "skip_translate": True, "page": t["page"]})
        t.pop("caption")
        t.pop("key")
        return [t] + notes

    def close(self):
        c, self.cur = self.cur, None
        if not c:
            return
        kw = {"page": c["page"]}
        if c.get("box"):
            kw["box"] = c["box"]
        if c["role"] == "reference":
            self.blocks.append({"type": "reference", "text": self.text(c["ls"]), "skip_translate": True, "page": c["page"]})
        elif c["role"] == "author":
            self.blocks.append({"type": "author", "text": self.text(c["ls"]), "skip_translate": True, "page": c["page"]})
        else:
            txt = self.text(c["ls"])
            if c["role"].startswith("list") and not c.get("num"):
                txt = re.sub(r"^((?:<\w+>)*)" + BUL.pattern[1:], r"\1", txt)
                txt = re.sub(r"^<(\w+)>\s*</\1>\s*", "", txt)
            if c["role"] == "abbr":
                kw["term"] = c["term"]
            if c.get("num"):
                kw["numbered"] = True
            if txt.strip():
                self.blocks.append(self.rec(c["role"], txt, **kw))
        if c["role"][0] != "h" and not c.get("box"):
            self.flush()

    def flush(self, force=False):
        while self.pending and (force or self.pending[0][0]):
            self.blocks += self.pending.pop(0)[1]

    def start(self, role, ln, p, **kw):
        self.close()
        self.cur = {"role": role, "ls": [ln], "page": p, "box": self.boxid, **kw}

    def flow(self, col, p, floats):
        base = Counter(round(q["x0"]) for q in col if q["role"] in ("body", "small"))
        body = [q for q in col if q["role"] == "body"]
        x0s = Counter(round(q["x0"]) for q in body)
        cx = min((x for x, n in x0s.items() if n >= 0.15 * len(body)), default=min((q["x0"] for q in col), default=0)) if body else min(base, default=0)
        right = max((q["x1"] for q in col), default=0)
        col = self.whole_rows(col)
        prev = None
        for ln in col:
            for f in floats:
                if not f["done"] and f["y"] <= ln["y0"]:
                    f["done"] = True
                    self.pending.append([True, f["blocks"]])
            if self.pending and not self.cur and (not self.blocks or self.blocks[-1]["type"][0] != "h"):
                self.flush()
            self.line(ln, prev, cx, right, p, prev is None)
            prev = ln
        for f in floats:
            if not f["done"]:
                f["done"] = True
                self.pending.append([True, f["blocks"]])

    def whole_rows(self, col):
        out = []
        for q in sorted(col, key=lambda q: (q["base"], q["x0"])):
            p = next((z for z in reversed(out[-4:]) if abs(z["base"] - q["base"]) < 1.6 and (z["x1"] <= q["x0"] + 1 or q["x1"] <= z["x0"] + 1)), None)
            if p is None:
                out.append(q)
                continue
            a, b = (p, q) if p["x0"] <= q["x0"] else (q, p)
            m = self.make(a["spans"] + b["spans"])
            m["segs"] = a.get("segs", [a]) + b.get("segs", [b])
            if a["role"] in ("h2", "h3", "h4", "body"):
                m["role"] = a["role"]
            out[out.index(p)] = m
        return out

    def abbr(self, ln, cx, p):
        segs = ln.get("segs", [ln])
        c = self.cur
        if len(segs) > 1 and segs[0]["x0"] < cx + 6 and segs[1]["x0"] - segs[0]["x1"] > 4 and len(segs[0]["text"]) < 28:
            self.start("abbr", self.make([s for g in segs[1:] for s in g["spans"]]), p, term=self.rich(segs[0]), dx=segs[1]["x0"] - cx)
            return True
        if c and c["role"] == "abbr" and ln["x0"] >= cx + c["dx"] - 4:
            c["ls"].append(ln)
            return True
        return False

    def line(self, ln, prev, cx, right, p, top):
        role, t, c = ln["role"], ln["text"], self.cur
        if role in ("h2", "h3", "h4"):
            if c and c["role"] == role and prev is not None and c["ls"][-1] is prev and ln["base"] - prev["base"] < 2.1 * ln["size"] and not self.refs_re.match(self.plain(c)):
                c["ls"].append(ln)
                return
            self.start(role, ln, p)
            if self.refs_re.match(t):
                self.mode = "refs"
            elif re.match(r"(?i)^(?:list of )?abbreviations$", t):
                self.mode = "abbr"
            elif role == "h2" or self.mode == "abbr" or self.mode == "refs" and not self.cfg.get("refs_sub"):
                self.mode = None
            return
        if c and c["role"][0] == "h":
            self.close()
            c = None
        if self.refs_re.match(t) and ln["bold"]:
            self.start("h2", ln, p)
            self.mode = "refs"
            return
        if self.mode == "refs" and role in ("small", "body", "label"):
            hang = self.ref_start.match(t) and (not c or c["role"] != "reference" or ln["x0"] <= c["ls"][0]["x0"] + 14)
            if self.cfg.get("ref_hanging") and c and c["role"] == "reference":
                hang = ln["x0"] < c["ls"][0]["x0"] + 3 if not top else ln["x0"] <= cx + 3
            if not c or c["role"] != "reference" or hang:
                self.start("reference", ln, p)
            else:
                c["ls"].append(ln)
            return
        if self.mode == "abbr":
            if self.abbr(ln, cx, p):
                return
            if c and c["role"] == "abbr":
                self.mode = None
        m, n = BUL.match(t), NUM.match(t)
        if role == "body" and ln["bold"] and len(t) < 70 and not m and not self.boxid and (not c or END.search(c["ls"][-1]["core"]) or top or prev is None or ln["base"] - prev["base"] > 1.4 * ln["size"]):
            self.start("h4", ln, p)
            return
        style = "paragraph" if role in ("body", "label") else "table_note"
        if n and not m:
            follow = c and c["role"].startswith("list") or prev is None or ln["base"] - (prev["base"] if prev else 0) > 1.5 * ln["size"] or END.search(prev["core"]) or prev["x1"] < right - 25
            seq = re.match(r"^\(?(\d+|[①-⑳]|[A-Za-z])", t)
            if not follow or (c and c["role"] == "paragraph" and not top and prev["x1"] > right - 14 and not END.search(prev["core"])):
                n = None
            elif seq and c and c["role"] == "paragraph" and top and not END.search(prev_text(c)):
                n = None
        if m or n:
            sub = bool(m) and c and c["role"].startswith("list") and not c.get("num") and ln["x0"] - cx > c.get("mx", ln["x0"] - cx) + 7 or bool(m) and t[0] in "–—◦○" and c and c["role"].startswith("list")
            mx = c.get("mx", ln["x0"] - cx) if sub and c else ln["x0"] - cx
            self.start("list_item_sub" if sub else "list_item", ln, p, num=bool(n and not m), mx=mx, hang=self.hang_x(ln))
            return
        if not c:
            self.start(style, ln, p)
            return
        if c.get("box") != self.boxid or (c["role"] in ("paragraph", "table_note")) and c["role"] != style and not c["role"].startswith("list"):
            self.start(style, ln, p)
            return
        last = c["ls"][-1]
        gap = ln["base"] - last["base"] if not top else 0
        ended = bool(END.search(last["core"]))
        if gap > 1.75 * ln["size"] + 1:
            self.start(style, ln, p)
        elif c["role"].startswith("list"):
            if top:
                (c["ls"].append(ln) if not ended or ln["x0"] > cx + 5 else self.start(style, ln, p))
            elif ln["x0"] >= min(c["hang"] - 3, c["ls"][0]["x0"] + 5) or not ended and ln["x0"] >= c["ls"][0]["x0"] - 2 and last["x1"] > right - 30:
                c["ls"].append(ln)
            else:
                self.start(style, ln, p)
        elif top:
            (self.start(style, ln, p) if ln["x0"] > cx + 5 and ended else c["ls"].append(ln))
        elif ln["x0"] > cx + 5 and ln["x0"] > last["x0"] + 5 and (ended or last["x1"] < right - 25):
            self.start(style, ln, p)
        elif ended and last["x1"] < right - 0.25 * (right - cx) and re.match(r"[A-Z<“\"(]", ln["text"]) and self.cfg.get("short_line_break"):
            self.start(style, ln, p)
        else:
            c["ls"].append(ln)

    def plain(self, c):
        return " ".join(q["text"] for q in c["ls"])

    def hang_x(self, ln):
        seen = ""
        for s in ln["spans"]:
            seen += s["text"]
            if (m := re.match(r"^\s*(\S+)\s+\S", seen)):
                for ch in s["chars"][::-1]:
                    pass
                vis = [ch for ch in s["chars"] if ch["c"].strip()]
                k = len(re.sub(r"\s", "", s["text"])) - len(re.sub(r"\s", "", seen[m.end(1):]))
                return vis[max(0, min(k, len(vis) - 1))]["bbox"][0] if vis else ln["x0"] + 10
        return ln["x0"] + 10

    def recentre(self, lines):
        body = [q for q in lines if q["role"] == "body" and q["x1"] - q["x0"] > 60]

        def cross(g):
            return sum(q["x0"] < g - 7 and q["x1"] > g + 7 for q in body)
        now = cross(self.gutter)
        if now < 3:
            return 0
        best = min(range(-45, 46), key=lambda o: (cross(self.gutter + o), abs(o)))
        g = self.gutter + best
        sides = min(sum(q["x1"] < g + 7 for q in body), sum(q["x0"] > g - 7 for q in body))
        if cross(g) > now / 3 or sides < 3:
            return 0
        clear = [o for o in range(-45, 46) if cross(self.gutter + o) == cross(g) and abs(o - best) < 20]
        return sum(clear) / len(clear)

    def page(self, p):
        page = self.doc[p - 1]
        spans, lines, rot = self.data[p]
        L, R = self.ext[p % 2]
        self.gutter = (L + R) / 2 if self.cfg["columns"] == 2 and p not in self.turned else 1e9
        if self.gutter < 1e9:
            off = self.recentre(lines)
            self.gutter, L, R = self.gutter + off, L + off, R + off
        if p in self.turned:
            L, R = 20, page.rect.width - 20
        self.affil = []
        draws = []
        for d in page.get_drawings():
            if d.get("fill") and min(d["fill"]) > 0.985 and not d.get("color"):
                continue
            multi = len(d["items"]) > 1 and all(it[0] == "re" for it in d["items"])
            for r in [it[1] for it in d["items"]] if multi else [d["rect"]]:
                if 8 < r.width < page.rect.width * 0.97:
                    draws.append([r.x0, r.y0, r.x1, r.y1])
        if p in self.starts:
            foot = min((d["rect"].y0 for d in page.get_drawings() if d["rect"].height < 1.6 and 80 < d["rect"].width < 125 and d["rect"].y0 > 250 and abs(d["rect"].x0 - L) < 12), default=None) if self.cfg.get("affil") else None
            tail = [q for q in lines if foot and q["base"] > foot and self.colof(q) != "r" and q["role"] in ("body", "small", "label")]
            stop = min((q["base"] for q in tail if q["text"].startswith("©")), default=1e9)
            lines = [q for q in lines if q not in tail]
            self.affil = [q for q in tail if q["base"] < stop - 1]
            for q in lines:
                if q["base"] < self.cfg.get("title_bottom", 0) and q["role"] in ("small", "h4", "body"):
                    q["role"] = "affil" if q["role"] == "small" else "author"
            tl = [q for q in lines if q["role"] in ("title", "chapnum", "author", "affil")]
            num = " ".join(q["text"] for q in tl if q["role"] == "chapnum")
            if num:
                self.blocks.append({"type": "chapter_num", "text": re.sub(r"(?i)chapter\s*", "", num).strip(), "skip_translate": True, "page": p})
            title = [q for q in tl if q["role"] == "title"]
            if title and re.match(r"^Chapter\s+\d+$", title[0]["text"]):
                self.blocks.append({"type": "chapter_num", "text": title.pop(0)["text"].split()[-1], "skip_translate": True, "page": p})
            if title:
                self.has_title = True
                self.blocks.append(self.rec("chapter_title", strip_tags(self.text(title)), page=p))
            for role in ("author", "affil"):
                ls = [q for q in tl if q["role"] == role]
                if ls:
                    self.blocks.append({"type": "author", "text": self.text(ls), "skip_translate": True, "page": p})
            lines = [q for q in lines if q not in tl]
        else:
            for q in lines:
                if q["role"] in ("title", "chapnum", "author", "affil"):
                    q["role"] = "h2" if q["role"] == "title" else "body"
        caps, taken, used = [], [], set()
        stops = [(r[0], r[1], r[2]) for r in draws]
        for q in lines:
            if id(q) in used or q["role"] in ("body", "h2", "h3") and not self.cfg.get("cap_body"):
                continue
            kind = "fig" if self.fig.match(q["text"]) else "tab" if self.tab.match(q["text"]) else "box" if self.box.match(q["text"]) else None
            if kind == "tab" and any(re.match(rf"^{re.escape(z)}\b", q["text"]) for z in self.cfg.get("tab_as_fig", [])):
                kind = "fig"
            if not kind or q["role"] != "tabcap" and not self.lead_bold(q) and p not in self.cfg.get("plain_caps", []):
                continue
            got = self.block_below(q, [z for z in lines if id(z) not in used], 1.7, stops if kind == "tab" else ()) if kind != "box" else [q] + [z for z in lines if z["role"] == q["role"] and z is not q and 0 < z["base"] - q["base"] < 16 and self.same_col(z, q)]
            if kind != "fig":
                got += [z for z in lines if z not in got and abs(z["base"] - q["base"]) < 14 and z["role"] == "tabcap" and self.same_col(z, q)]
                extra = [z for z in lines if z not in got and z["role"] == "tabcap" and any(0 < z["base"] - g["base"] < 16 for g in got) and z["x0"] > q["x0"] - 4 and self.same_col(z, q)]
                got += extra
                if any(z["role"] == "tabcap" for z in got):
                    got = [z for z in got if z["role"] == "tabcap" or z is q]
                    got = list({id(z): z for z in got}.values())
                    tag = [z for z in got if re.fullmatch(r"(?:TABLE|BOX)|\d+\.\d+", z["text"])]
                    tag.sort(key=lambda z: z["text"][0].isdigit())
                    got = tag + sorted((z for z in got if z not in tag), key=lambda z: (z["base"], z["x0"]))
            if kind == "fig" and self.cfg.get("cap_two_col") and self.colof(q) == "l":
                y0, y1 = q["y0"] - 1.5, got[-1]["y1"] + 14
                side = [z for z in lines if self.colof(z) == "r" and z["role"] == "small" and y0 < z["base"] < y1]
                if side and not any(self.fig.match(z["text"]) or self.tab.match(z["text"]) for z in side) and abs(side[0]["base"] - q["base"]) < 2:
                    got += side
            used |= {id(z) for z in got}
            caps.append({"kind": kind, "lines": got, "bbox": union([[z["x0"], z["y0"], z["x1"], z["y1"]] for z in got])})
        free = [q for q in lines if id(q) not in used]
        for cap in caps:
            if cap["kind"] in ("fig", "eq"):
                continue
            r = self.table_region(cap, free, draws, caps)
            if not r:
                self.report["table_without_region"].append([p, cap["lines"][0]["text"][:60]])
                cap["regions"] = []
                continue
            cap["regions"] = [r]
            taken.append(r)
        eqs = []
        for q in [q for q in free if q["role"] == "eqnum"]:
            side = "l" if self.colof(q) == "l" else "r"
            cx0 = L if side == "l" else self.gutter + 6
            got = [q]
            for z in sorted((z for z in free if z["base"] > q["base"] + 1 and self.colof(z) == side), key=lambda z: z["base"]):
                if z["x0"] < cx0 + 24 and z["role"] == "body" and len(z["text"]) > 14 or z["role"] in ("eqnum", "h2", "h3", "h4") or z["base"] - got[-1]["base"] > 30:
                    break
                got.append(z)
            u = union([[z["x0"], z["y0"], z["x1"], z["y1"]] for z in got])
            r = [cx0 + 30, u[1] - 2, (self.gutter if side == "l" else R) - 20, u[3] + 5]
            taken.append(r)
            eqs.append(r)
            for z in got:
                used.add(id(z))
            caps.append({"kind": "eq", "lines": [], "bbox": r, "regions": [r]})
        free = [q for q in free if id(q) not in used]
        arts = self.figures(p, page, free, caps, taken, rot)
        for name, r in self.cfg.get("cap_regions", {}).get(str(p), {}).items():
            for cap in caps:
                if cap["lines"] and cap["lines"][0]["text"].startswith(name):
                    cap["regions"] = [r]
        self.debug[p] = (caps, taken, arts)
        floats = []
        gone = set(used)
        for cap in sorted(caps, key=lambda c: (c["bbox"][1], c["bbox"][0])):
            y = min([cap["bbox"][1]] + [r[1] for r in cap.get("regions", [])])
            allr = union([cap["bbox"]] + cap.get("regions", []))
            col = "r" if self.cfg["columns"] == 2 and allr[0] > self.gutter - 12 else "l"
            title = self.text(cap["lines"]) if cap["lines"] else ""
            title = re.sub(r"^((?:<\w+>)*)[•\s]+", r"\1", title)
            title = re.sub(r"^((?:<\w+>)*)(\d+\.\d+)\s+(TABLE|Table)\b", r"\1\3 \2", title)
            if cap["kind"] in ("tab", "box") and re.search(r"\S\s+(?:TABLE|BOX) \d+\.\d+(?!\S)", strip_tags(title)):
                title = re.sub(r"^(.+?)\s+((?:TABLE|BOX) \d+\.\d+)(?!\S)", r"\2 \1", strip_tags(title), count=1)
            if re.fullmatch(r"(?:EXAMINATION|DIAGNOSTIC)CHECKLIST", re.sub(r"[^A-Z]", "", strip_tags(title))) and " " in title:
                title = ("Examination" if "X" in title else "Diagnostic") + " checklist"
            blk = []
            if cap["kind"] in ("fig", "art", "eq"):
                for r in cap.get("regions", []):
                    blk.append(self.art(p, r, spans, rot, cap["kind"] == "eq", cap.get("mask")))
                if title:
                    blk.append(self.rec("figure_caption", title, page=p))
            elif cap["kind"] == "tab":
                if title:
                    blk.append(self.rec("table_caption", strip_tags(title), page=p))
                if cap["regions"]:
                    blk += self.table(p, cap, spans, rot)
                    r = cap["regions"][0]
                    notes = [q for q in free if q["role"] in ("small", "label", "note") and r[3] - 1 < q["base"] < r[3] + 90 and q["x0"] >= r[0] - 4 and q["x1"] <= r[2] + 12 and not any(inside(q, z) for z in arts + taken)]
                    ny, take = r[3] + 6, []
                    for q in notes:
                        if q["base"] - ny > 17:
                            break
                        take.append(q)
                        ny = q["base"]
                    grp = []
                    for q in take:
                        gone.add(id(q))
                        if grp and not re.match(r"^(?:[*†‡§‖¶]|[a-z]\s?[A-Z])", q["text"]) and not END.search(grp[-1][-1]["text"][-1:] if grp[-1][-1]["x1"] < r[2] - 40 else "x"):
                            grp[-1].append(q)
                        else:
                            grp.append([q])
                    blk += [self.rec("table_note", self.text(g), page=p) for g in grp]
            else:
                bid = f"{p}:{len(floats)}"
                keep = self.blocks, self.cur, self.pending, self.mode
                self.blocks, self.cur, self.pending, self.mode, self.boxid = [], None, [], None, bid
                self.blocks.append(self.rec("h4", strip_tags(title), page=p, box=bid))
                if cap["regions"]:
                    r = cap["regions"][0]
                    mine = [s for s in spans if r[0] <= (s["bbox"][0] + s["bbox"][2]) / 2 <= r[2] and r[1] <= s["origin"][1] <= r[3] and not any(id(s) in {id(z) for z in ln["spans"]} for ln in cap["lines"])]
                    inner = [q for q in self.rows(mine, 0.9) if q["text"] not in title] if mine else []
                    wide = r[2] - r[0] > 1.3 * (R - L) / 2
                    mid = (r[0] + r[2]) / 2
                    cols = [inner]
                    if wide and inner and sum(q["x0"] < mid - 8 and q["x1"] > mid + 8 for q in inner) < 0.15 * len(inner) and sum(q["x0"] > mid - 8 for q in inner) > 2:
                        cols = [[q for q in inner if q["x0"] <= mid - 8], [q for q in inner if q["x0"] > mid - 8]]
                    for cc in cols:
                        for q in cc:
                            q["role"] = "h4" if q["bold"] and q["role"] in ("boxhead", "h2", "h3", "h4") else "body"
                        self.flow(cc, p, [])
                self.close()
                blk = self.blocks
                for b in blk:
                    b["box"] = bid
                self.blocks, self.cur, self.pending, self.mode = keep
                self.boxid = None
            if blk:
                floats.append({"y": y, "col": col, "blocks": blk, "done": False})
        regs = arts + taken
        eaten = [q["text"][:60] for q in free if id(q) not in gone and q["role"] == "body" and len(q["text"]) > 25 and any(inside(q, r, 2) for r in arts)]
        if eaten:
            self.report["body_in_art"].append([p, len(eaten), eaten[:2]])
        rest = [q for q in free if id(q) not in gone and not any(inside(q, r, 2) for r in taken) and (q["role"] == "body" or not any(inside(q, r, 2) for r in arts))]
        for q in rest:
            if q["role"] == "label":
                self.unknown[(q["font"], q["size"], f"{q['color']:06x}")] += len(q["text"])
                self.report["label_in_flow"].append([p, q["text"][:70], f"{q['font']}|{q['size']}|{q['color']:06x}"])
        if self.cfg["columns"] == 1:
            self.flow(sorted(rest, key=lambda q: q["base"]), p, floats)
        else:
            wide = [q for q in rest if self.colof(q) == "f"]
            cuts = sorted(q["base"] for q in wide)
            bands, cur_b, ys = [], [], self.cfg.get("split_y", {}).get(str(p), [])
            for q in sorted(rest, key=lambda q: q["base"]):
                f = self.colof(q) == "f"
                if cur_b and (f != cur_b[0] or any(cur_b[1][-1]["base"] < y <= q["base"] for y in ys)):
                    bands.append(cur_b)
                    cur_b = []
                cur_b = cur_b or [f, []]
                cur_b[1].append(q)
            if cur_b:
                bands.append(cur_b)
            if cuts and len(wide) < 0.5 * len(rest):
                self.report["wide_lines"].append([p, len(wide), wide[0]["text"][:60]])
            for i, (f, qs) in enumerate(bands):
                hi = qs[-1]["base"] if i < len(bands) - 1 else 1e9
                if f:
                    self.flow(qs, p, [z for z in floats if not z["done"] and z["y"] <= hi])
                    continue
                for k in "lr":
                    self.flow([q for q in qs if self.colof(q) == k], p, [z for z in floats if not z["done"] and z["col"] == k and z["y"] <= hi])
        left = [f for f in floats if not f["done"]]
        for f in left:
            self.pending.append([True, f["blocks"]])
        if self.affil:
            rows = self.text([q for q in self.affil])
            k = max((i for i, b in enumerate(self.blocks[:6]) if b["type"] in ("author", "chapter_title")), default=-1)
            self.blocks.insert(k + 1, {"type": "author", "text": rows, "skip_translate": True, "page": p})

    def run(self):
        self.geometry()
        use = Counter()
        for p in self.pages:
            use.update({im["xref"] for im in self.doc[p - 1].get_image_info(xrefs=True)})
        self.deco = {x for x, n in use.items() if n >= 4 and x}
        for p in self.pages:
            self.page(p)
        self.close()
        self.flush(True)
        out = []
        for b in self.blocks:
            out += self.grid(b) if b["type"] == "table" else [b]
        self.blocks = out
        self.stitch()
        self.captions()
        self.rejoin()
        return self.blocks

    def captions(self):
        out = []
        for b in self.blocks:
            prev = out[-1] if out else {}
            if b["type"] == "table_note" and prev.get("type") == "figure_caption" and re.match(r"(?:Fig(?:ure|\.)|Table) \d", strip_tags(b["text"])) and not re.search(r"[.!?)\]”\"]\s*$", strip_tags(prev["text"])):
                prev["text"] = self.join([prev["text"], b["text"]])
                continue
            if b["type"] == "table_note" and prev.get("clips") and not re.search(r"[.!?]\s*$", strip_tags(prev["text"])) and prev["page"] == b["page"]:
                prev["text"] = self.join([prev["text"], b["text"]])
                continue
            if b["type"] == "table_note" and b["text"].startswith("<strong>Video "):
                b["clips"] = True
            out.append(b)
        self.blocks = []
        for b in out:
            for old, new in self.cfg.get("fix_text", {}).get(str(b.get("page")), []):
                if b.get("text"):
                    b["text"] = b["text"].replace(old, new)
            if b["type"] == "paragraph" and re.fullmatch(r"[∘•▪*]", strip_tags(b["text"]).strip()) or b["type"] == "table_note" and re.fullmatch(r"\d", strip_tags(b["text"]).strip()):
                continue
            if b["type"] in ("list_item", "table_note") and self.blocks and is_citation(strip_tags(b["text"])):
                b = {"type": "reference", "text": b["text"], "skip_translate": True, "page": b["page"]}
            if b["type"] == "reference":
                self.blocks += [{**b, "text": q} for q in split_refs(b["text"])]
                continue
            marks = self.cfg.get("breaks", {}).get(str(b.get("page")), [])
            cuts = [q.strip() for q in re.split("(?=" + "|".join(map(re.escape, marks)) + ")", b["text"]) if q.strip()] if marks and b["type"] == "paragraph" else []
            if len(cuts) > 1:
                self.blocks += [self.rec("paragraph", q, page=b["page"]) for q in cuts]
                continue
            parts = [q.strip() for q in re.split(r"(?=<strong>Video \d)", b["text"]) if q.strip()] if b.pop("clips", False) else []
            if len(parts) > 1:
                self.blocks += [self.rec("table_note", q, page=b["page"]) for q in parts]
            else:
                self.blocks.append(b)

    def rejoin(self):
        skip = {"image", "figure_caption", "table_caption", "table", "table_note", "author"}
        out = []
        for b in self.blocks:
            if b["type"] == "paragraph" and out and out[-1]["type"] == "h4" and b.get("box") == out[-1].get("box") and re.match(r"[a-z]", strip_tags(b["text"])) and re.search(r"[a-z,\-]$", strip_tags(out[-1]["text"])):
                h = out.pop()
                b["text"] = self.join([f"<strong>{strip_tags(h['text'])}</strong>", b["text"]])
            elif b["type"] == "paragraph" and not b.get("box"):
                prev = next((q for q in reversed(out[-90:]) if q["type"] not in skip and not q.get("box")), None)
                if prev and prev["type"] in ("paragraph", "list_item", "list_item_sub") and b["page"] - prev["page"] <= 2 and not any(q.get("eq") for q in out[-2:]):
                    a = html.unescape(strip_tags(re.sub(r"(?:<sup>[^<]*</sup>\s*)+$", "", prev["text"]))).strip()
                    t = html.unescape(strip_tags(b["text"])).strip()
                    if re.search(r"[,;] (?:and |or )?\([a-z]\)$", a) and re.match(r"[a-z]", t) or a and not END.search(a) and not re.search(r"</su[bp]>$", prev["text"]) and (re.match(r"[a-z(\[]", t) or a.endswith("-") or len(a) > 90 and prev["type"] == "paragraph") or a and re.match(r"[a-z]{2,}", t) and not END.search(a):
                        prev["text"] = self.join([prev["text"], b["text"]])
                        prev.pop("skip_translate", None)
                        self.report["rejoined"].append([b["page"], a[-25:] + " | " + t[:25]])
                        continue
            out.append(b)
        self.blocks = out

    def append(self, prev, t, cut):
        add = [c for c in t["cells"] if c["r"] >= cut]
        for c in add:
            c["r"] += prev["nrows"] - cut
        prev["cells"] += add
        prev["nrows"] += t["nrows"] - cut
        prev["end_page"] = t["page"]

    def stitch(self):
        out = []
        for b in self.blocks:
            if b["type"] == "table_caption" and re.search(r"(?i)\(?\bcont(?:inued|['’]d|\.)\)?\s*$|^\(?continued", b["text"]):
                n = re.search(r"\d+[.\-–]\d+", b["text"])
                prev = next((q for q in reversed(out) if q["type"] == "table_caption"), None)
                if prev and (not n or n.group() in prev["text"]):
                    self.report["continued"].append([b["page"], b["text"][:50]])
                    out.append({**b, "cont": True})
                    continue
            out.append(b)
        res, i = [], 0
        while i < len(out):
            b = out[i]
            if b.pop("orphan", False):
                prev = next((q for q in reversed(res) if q["type"] == "table"), None)
                if prev and prev["ncols"] == b["ncols"] and b["page"] - prev["end_page"] <= 1:
                    self.append(prev, b, 0 if b["nhead"] == 0 or not same_head(prev, b) else min(b["nhead"], prev["nhead"]))
                    i += 1
                    continue
            if b.get("cont") and i + 1 < len(out) and out[i + 1]["type"] == "table":
                t = out[i + 1]
                prev = next((q for q in reversed(res) if q["type"] == "table"), None)
                if prev and prev["ncols"] == t["ncols"]:
                    self.append(prev, t, (t["nhead"] if row_text(t, t["nhead"] - 1) == row_text(prev, prev["nhead"] - 1) else min(t["nhead"], prev["nhead"])) if same_head(prev, t) else 0)
                    i += 2
                    continue
            b.pop("cont", None)
            res.append(b)
            i += 1
        self.blocks = res


def is_citation(t):
    return bool(re.match(r"\d{1,3}\.\s+[^\W\d_]", t) and re.search(r"\b(19|20)\d\d;\s?\d+|\b(19|20)\d\d[a-z]?\.\s*$|doi:|^\d{1,3}\.\s+[^.]{3,200}\bet al\b[.,:]*\s+[\[“\"]?[A-Z]|\beds?\. |\bIn: ", t) and len(re.findall(r"\b(?:was|were|is|are|should|can|may|has|have)\b", t)) < 5)


def split_refs(text):
    m = re.match(r"(\d+)(\.?)\s", text)
    if not m:
        return [q.strip() for q in re.split(r"(?<=\d\.)\s+(?=[A-Z][\w’'\-]+(?: [A-Z][\w’'\-]+)? [A-Z]{1,3},)", text) if q.strip()]
    out, n = [], int(m[1]) + 1
    dot = r"\." if m[2] else ""
    before = r"(?<=[.\d>])" if m[2] else r"(?<=[.>])"
    while (k := re.search(rf"{before}\s+(?={n}{dot}\s+(?:[^\W\d_a-z]|van |de |von |le |el ))", text)):
        out.append(text[:k.start()].strip())
        text, n = text[k.end():], n + 1
    return out + [text.strip()]


def row_text(t, r):
    return squeeze(" ".join(q["text"] for c in t["cells"] if c["r"] == r for q in c["parts"]))


def same_head(a, b):
    def head(t):
        return squeeze(" ".join(q["text"] for c in t["cells"] if c["r"] < max(1, t["nhead"]) for q in c["parts"]))
    x, y = head(a), head(b)
    return x == y or (len(x) > 10 and x[:10] == y[:10])


def prev_text(c):
    return c["ls"][-1]["core"]


def simple_grid(segs):
    edges = []
    for x0, x1 in sorted((q["x0"], q["x1"]) for q in segs):
        edges.append((x0, x1))
    xs = sorted({round(q["x0"]) for q in segs})
    lo, hi = min(xs), round(max(q["x1"] for q in segs))
    cover = [sum(q["x0"] - 0.5 <= x <= q["x1"] + 0.5 for q in segs) for x in range(lo, hi + 1)]
    lim, cuts, run = max(1, 0.06 * len({round(q["base"]) for q in segs})), [], None
    for i, c in enumerate(cover + [10 ** 6]):
        if c <= lim:
            run = i if run is None else run
        elif run is not None:
            if i - run >= 4 and run > 3:
                cuts.append(lo + (run + i) / 2)
            run = None
    ncols = len(cuts) + 1
    rows, last = [], None
    lead = min((b - a for a, b in zip(sorted({round(q["base"], 1) for q in segs}), sorted({round(q["base"], 1) for q in segs})[1:]) if b - a > 5), default=10)
    for y in sorted({round(q["base"]) for q in segs}):
        ls = [i for i, q in enumerate(segs) if round(q["base"]) == y]
        by = defaultdict(list)
        for i in ls:
            by[sum((segs[i]["x0"] + segs[i]["x1"]) / 2 > c for c in cuts)].append(i)
        new = last is None or (0 in by and (len(by) > 1 or ncols == 1)) or y - last > 1.35 * lead
        if new:
            rows.append(defaultdict(list))
        for c, v in by.items():
            rows[-1][c] += v
        last = y
    out = [[{"c": c, "parts": [{"ids": row.get(c, []), "bullet": 0}]} for c in range(ncols)] for row in rows]
    return out, 1 if len(out) > 1 else 0, ncols


def fill_ocr(jd, cache):
    path = jd / "ocr_cache.json"
    old = read_json(path, {})
    ocr = None
    done = {}
    for name, c in cache.items():
        rows = c["rows"]
        if c["ocr"]:
            key = name + "@raw"
            sha = hashlib.sha1((jd / "images_orig" / name).read_bytes()).hexdigest()[:12]
            if old.get(key, {}).get("sha") != sha:
                from rapidocr_onnxruntime import RapidOCR
                ocr = ocr or RapidOCR(intra_op_num_threads=2)
                got = ocr(str(jd / "images_orig" / name))[0] or []
                old[key] = {"sha": sha, "rows": [[[[float(v) for v in q] for q in poly], text, float(score)] for poly, text, score in got]}
            boxes = [(min(q[0] for q in r[0]), min(q[1] for q in r[0]), max(q[0] for q in r[0]), max(q[1] for q in r[0])) for r in rows]
            extra = []
            for r in old[key]["rows"]:
                x0, y0, x1, y1 = min(q[0] for q in r[0]), min(q[1] for q in r[0]), max(q[0] for q in r[0]), max(q[1] for q in r[0])
                if not any(overlap(x0, x1, b[0], b[2]) > 0 and overlap(y0, y1, b[1], b[3]) > 0.3 * min(y1 - y0, b[3] - b[1]) for b in boxes) and r[2] >= 0.75:
                    extra.append(r)
            rows = rows + extra
            done[key] = old[key]
        done[name] = rows
    write_json(path, done)


def prepare(book, job, pages, starts, no_ocr=False):
    cfg = {**DEFAULTS, **book.get("columns_cfg", {})}
    doc = upright(pymupdf.open(book_pdf(book)), pages)
    jd = get_job_dir(book, job)
    tasks, imgs = jd / "tasks", jd / "images_orig"
    tasks.mkdir(parents=True, exist_ok=True)
    imgs.mkdir(parents=True, exist_ok=True)
    tm = read_json(tasks / "tm.json", {})
    for old in sorted(tasks.glob("text_chunk_*.json")):
        if re.fullmatch(r"text_chunk_\d+\.json", old.name):
            vi_p = old.with_name(old.stem + "_vi.json")
            if vi_p.exists():
                vi = {i["id"]: i.get("vi") for i in read_json(vi_p, {}).get("items", [])}
                tm.update({i["text"]: vi[i["id"]] for i in read_json(old)["items"] if vi.get(i["id"])})
                vi_p.unlink()
            old.unlink()
    if tm:
        write_json(tasks / "tm.json", tm)
    for f in imgs.glob("fig_*.png"):
        f.unlink()
    raw = "\n".join(doc[p - 1].get_text("text", flags=pymupdf.TEXTFLAGS_TEXT | pymupdf.TEXT_IGNORE_ACTUALTEXT) for p in pages)
    ex = Columns(doc, pages, cfg, imgs, Joiner(clean_keep(raw), cfg.get("join_words", [])), starts, read_json(JOBS_DIR / book["id"] / "table_cache.json", {}))
    blocks = ex.run()
    if not ex.has_title:
        blocks.insert(0, ex.rec("chapter_title", next((c["title"] for c in book["chapters"] if c["start_page"] == pages[0]), "")))
    write_json(jd / "tables.json", ex.tables)
    if not no_ocr:
        fill_ocr(jd, ex.cache)
        names = [b["file"] for b in blocks if b["type"] == "image"]
        lm = ocr_labels([imgs / n for n in names], int(cfg.get("ocr_max_labels", 120)))
        ids = (f"L{i:04d}" for i in count(1))
        skip = re.compile(cfg.get("label_skip", r"(?!)"))
        for b in blocks:
            if b["type"] == "image" and b["file"] in lm:
                b["labels"] = [{"id": next(ids), "type": "figure_label", "text": html.escape(lb["text"], quote=False), "bbox": lb["bbox"], "lines": lb.get("lines", 1),
                                **{k: lb[k] for k in ("vert", "left", "ang", "quad", "size") if k in lb}} for lb in lm[b["file"]] if not skip.search(lb["text"])]
    items = []
    for b in blocks:
        if b["type"] == "table":
            items += [q for c in b["cells"] for q in c["parts"] if not q.get("skip_translate")]
        elif b["type"] == "image":
            items += b.get("labels", [])
        elif b.get("id") and not b.get("skip_translate"):
            items.append(b)
    glossary = load_glossary(book_glossaries(book))
    cached, fresh = [i for i in items if i["text"] in tm], [i for i in items if i["text"] not in tm]
    chunks = []
    for group in (cached, fresh):
        cur, n = [], 0
        for it in group:
            if cur and n + len(it["text"]) > cfg["chunk_chars"]:
                chunks.append(cur)
                cur, n = [], 0
            cur.append(it)
            n += len(it["text"])
        if cur:
            chunks.append(cur)
    for ci, part in enumerate(chunks, 1):
        write_json(tasks / f"text_chunk_{ci:02d}.json", {"chunk": ci, "matched_glossary": match_glossary("\n".join(x["text"] for x in part), glossary),
                                                         "items": [{"id": x["id"], "role": x["type"], "text": x["text"]} for x in part]})
    write_json(jd / "new_terms_candidates.json", find_new_terms(raw, glossary))
    src = pymupdf.open()
    src.insert_pdf(doc, from_page=pages[0] - 1, to_page=pages[-1] - 1)
    src.save(jd / "source.pdf", garbage=4, deflate=True)

    lost, seen = lost_lines(book, pages, blocks, ex)
    ex.report["lost_lines"] = lost
    write_json(jd / "prepare_report.json", {**ex.report, "unknown_styles": [[*k, n] for k, n in ex.unknown.most_common(20)]})
    names = [b["file"] for b in blocks if b["type"] == "image"]
    write_json(jd / "structure.json", {"book": book["id"], "job": jd.name, "pages_1idx": pages, "source_images": len(names), "translatable_count": len(items),
                                       "translatable_chars": sum(len(x["text"]) for x in items), "chunk_count": len(chunks), "blocks": blocks,
                                       "text_coverage_pct": round(100 - 100 * len(lost) / max(1, seen), 2)})
    roles = Counter(b["type"] for b in blocks)
    note = {k: len(v) for k, v in ex.report.items() if k != "lost_lines"}
    print(f"PREPARED {book['id']}/{jd.name}: {len(pages)}p {len(items)} items {sum(len(x['text']) for x in items)} chars {len(chunks)} chunks {len(names)} figs lost {len(lost)}/{seen} lines {dict(roles)} {note}")


def upright(doc, pages):
    turn = {}
    for p in pages:
        if doc[p - 1].rotation:
            doc[p - 1].set_rotation(0)
        w = Counter()
        for b in doc[p - 1].get_text("dict", flags=pymupdf.TEXTFLAGS_DICT | pymupdf.TEXT_IGNORE_ACTUALTEXT)["blocks"]:
            for ln in b.get("lines", []):
                w[(round(ln["dir"][0]), round(ln["dir"][1]))] += sum(len(s["text"]) for s in ln["spans"])
        if w and w.most_common(1)[0][0] in ((0, -1), (0, 1)) and sum(w.values()) > 150:
            turn[p] = -90 if w.most_common(1)[0][0] == (0, -1) else 90
    if not turn:
        return doc
    new = pymupdf.open()
    for p in range(1, len(doc) + 1):
        if p in turn:
            r = doc[p - 1].rect
            new.new_page(width=r.height, height=r.width).show_pdf_page(pymupdf.Rect(0, 0, r.height, r.width), doc, p - 1, rotate=turn[p])
        elif p in pages:
            new.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
        else:
            new.new_page()
    new.turned = set(turn)
    return new


def squeeze(t):
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", clean_keep(t)).lower())


def plain_pages(pdf, pages):
    if shutil.which("pdftotext"):
        r = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", "-f", str(pages[0]), "-l", str(pages[-1]), str(pdf), "-"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        if r.returncode == 0:
            return r.stdout.split("\f")
    with pymupdf.open(pdf) as doc:
        return [doc[p - 1].get_text("text") for p in range(pages[0], pages[-1] + 1)]


def lost_lines(book, pages, blocks, ex):
    parts = []
    for b in blocks:
        if b["type"] == "table":
            parts += [q["text"] for c in b["cells"] for q in c["parts"]]
        else:
            parts.append(b.get("text", ""))
    have = squeeze(" ".join(html.unescape(strip_tags(t)) for t in parts)) + "|" + "|".join(squeeze(r[1]) for c in ex.cache.values() for r in c["rows"])
    txt = plain_pages(book_pdf(book), pages)
    lost, n, rep = [], 0, Counter()
    for p, t in zip(pages, txt):
        rep.update({re.sub(r"\d", "", ln).strip() for ln in t.split("\n")})
    for p, t in zip(pages, txt):
        for ln in t.split("\n"):
            k = squeeze(ln)
            if len(k) < 8 or rep[re.sub(r"\d", "", ln).strip()] > 3:
                continue
            n += 1
            if k not in have:
                ws = [squeeze(w) for w in ln.split()]
                bad = [w for w in ws if len(w) > 3 and w not in have]
                half = len(k) // 2
                if bad or (k[:half] not in have and k[half:] not in have and len(k) > 24):
                    lost.append([p, ln.strip()[:110]])
    return lost, n


def clean_keep(t):
    for a, b in LIG.items():
        t = t.replace(a, b)
    return t.replace("\u2010", "-").replace("\u2011", "-").replace("\xad", "-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--chapter", type=int)
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    book = load_book(a.book)
    c = next(c for c in book["chapters"] if c["chapter"] == a.chapter)
    prepare(book, f"ch_{a.chapter:02d}", list(range(c["start_page"], c["end_page"] + 1)), {c["start_page"]}, a.no_ocr)


if __name__ == "__main__":
    main()
