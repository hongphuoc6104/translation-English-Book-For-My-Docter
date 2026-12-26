#!/usr/bin/env python3
import argparse
import html
import re
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    book_glossaries, book_pdf, job_dir as get_job_dir, load_book, load_glossary,
    match_glossary, read_json, strip_tags, write_json,
)
from grid_tables import PageStitcher, _segments, cell_parts
from italics import carry_em, page_text, strip_em, tidy_em

pymupdf.TOOLS.mupdf_display_errors(False)

DEFAULT_PROFILE = {
    "figure_caption_re": r"^(?:Fig\.|Figure|FIGURE)\s*\d+[\.\-–]\d+",
    "table_caption_re": r"^(?:Table|TABLE)\s+\d+[\.\-–]\d+",
    "box_caption_re": r"^(?:Box|BOX)\s+\d+[\.\-–]\d+",
    "reference_headings_re": r"^(?:References|Bibliography|Further [Rr]eading|Suggested [Rr]eading)$",
    "abbreviation_headings_re": r"^(?:List of )?Abbreviations$",
    "author_re": r",\s*(?:MD|DO|PhD|MS|MPH|MBBS|FRCP|FACG|FASGE)\b",
    "chunk_chars": 7000,
    "ocr_figures": True,
}
SENT_END = re.compile(r"[\.\?!:;…”\"'\)\]]\s*$")


def clean_str(s: str) -> str:
    return s.replace("​", "").replace("\xad", "").replace("\xa0", " ").replace("﻿", "")


def parse_pages_spec(spec: str, max_pages: int) -> list[int]:
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        for p in range(int(a), int(b or a) + 1):
            if 1 <= p <= max_pages:
                pages.add(p)
    return sorted(pages)


def center_in(bbox, regions, tol=3.0):
    cx, cy = (bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2
    for i, r in enumerate(regions):
        if r[0] - tol <= cx <= r[2] + tol and r[1] - tol <= cy <= r[3] + tol:
            return i
    return None


def overlaps(b1, b2, tol=2.0):
    return not (b1[2] <= b2[0] + tol or b1[0] >= b2[2] - tol or b1[3] <= b2[1] + tol or b1[1] >= b2[3] - tol)


def is_bold(span) -> bool:
    return bool(span["flags"] & 16) or "bold" in span["font"].lower()


def is_italic(span) -> bool:
    return bool(span["flags"] & 2) or "italic" in span["font"].lower() or "oblique" in span["font"].lower()


def line_html(line: dict) -> tuple[str, float, bool, int, str]:
    spans = [s for s in line.get("spans", []) if clean_str(s.get("text", ""))]
    if not spans:
        return "", 0.0, False, 0, ""
    text_spans = [s for s in spans if s["text"].strip()] or spans
    max_sz = max(s["size"] for s in text_spans)
    all_bold = all(is_bold(s) for s in text_spans)
    main = [s for s in text_spans if s["size"] >= max_sz * 0.8]
    ref_y = float(np.median([s["origin"][1] for s in main]))
    parts = []
    for s in spans:
        raw = clean_str(s["text"])
        esc = html.escape(raw, quote=False)
        if not raw.strip():
            parts.append(esc)
            continue
        small = s["size"] < max_sz * 0.8
        if small and s["origin"][1] < ref_y - 1.0 and len(raw.strip()) <= 16:
            parts.append(f"<sup>{esc}</sup>")
        elif small and s["origin"][1] > ref_y + 1.0 and len(raw.strip()) <= 8:
            parts.append(f"<sub>{esc}</sub>")
        else:
            o, c = "", ""
            if is_bold(s) and not all_bold:
                o, c = "<strong>", "</strong>"
            if is_italic(s):
                o, c = o + "<em>", "</em>" + c
            parts.append(f"{o}{esc}{c}")
    out = "".join(parts)
    for t in ("strong", "em", "sup", "sub"):
        out = out.replace(f"</{t}><{t}>", "")
    weight = Counter()
    for sp in text_spans:
        weight[(sp["color"], sp["font"])] += len(sp["text"].strip())
    color, font = weight.most_common(1)[0][0]
    return tidy_em(out).strip(), max_sz, all_bold, color, font


def join_lines(htmls: list[str]) -> str:
    out = ""
    for h in htmls:
        if not out:
            out = h
        elif re.search(r"[‐\-]$", strip_tags(out)) and not re.search(r"\s[‐\-]$", strip_tags(out)):
            out += h
        else:
            out += " " + h
    return tidy_em(out)


def clean_cell(val) -> str:
    if val is None:
        return ""
    s = clean_str(str(val))
    s = re.sub(r"([‐\-])\s*\n\s*", r"\1", s)
    s = re.sub(r"\s+", " ", s).strip()
    return html.escape(s, quote=False)


SHORT_WORDS = {"TIMING", "TUMOR", "TUMORS", "TOTAL", "PAIN", "CAUSES", "RISKS", "SAFETY", "COST", "COSTS", "STAGE", "STENTS", "LOW", "HIGH", "NOTE", "NOTES", "MASS", "CYSTS", "LIVER", "TYPES", "BENIGN", "MALE", "FEMALE", "AGE", "YES", "NO"}


def should_skip(text: str) -> bool:
    plain = html.unescape(strip_tags(text)).strip()
    if not plain:
        return True
    if re.fullmatch(r"[\d\s\.,–\-−+<>=≤≥%/:()×±~≈▲▼↑↓—]+", plain):
        return True
    if re.fullmatch(r"(?:N/?A|NR|ND|NS|[A-Z]{1,6}\d{0,2}|[a-z])", plain) and plain not in SHORT_WORDS:
        return True
    return False


def page_decorations(page: pymupdf.Page):
    bullets, boxes, hlines = [], [], []
    ph = page.rect.height
    for dr in page.get_drawings():
        r = dr["rect"]
        if r.height > ph * 1.2 or r.width <= 0:
            continue
        fill = dr.get("fill")
        if dr["type"] in ("f", "fs") and fill and r.width <= 7 and r.height <= 7 and max(fill) < 0.6:
            bullets.append(((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2, r.x0))
            continue
        if dr["type"] in ("s", "fs") and r.width > 150 and r.height > 30:
            boxes.append([r.x0, r.y0, r.x1, r.y1])
        if r.height <= 2.0 and r.width >= 100:
            hlines.append((r.y0, r.x0, r.x1))
        for it in dr.get("items", []):
            if it[0] == "l":
                p1, p2 = it[1], it[2]
                if abs(p1.y - p2.y) <= 1.5 and abs(p2.x - p1.x) >= 100:
                    hlines.append((min(p1.y, p2.y), min(p1.x, p2.x), max(p1.x, p2.x)))
    hlines.sort()
    dedup = []
    for h in hlines:
        if not dedup or abs(h[0] - dedup[-1][0]) > 2.5:
            dedup.append(h)
    return bullets, boxes, dedup


def single_col_tables(page, captions, existing, hlines, pd):
    out = []
    for cap_bbox in captions:
        if any(cap_bbox[3] - 5 <= eb[1] <= cap_bbox[3] + 60 for eb in existing):
            continue
        cand = [h for h in hlines if h[0] >= cap_bbox[3] - 2]
        if len(cand) < 2:
            continue
        group = [cand[0]]
        for h in cand[1:]:
            if 6.0 <= h[0] - group[-1][0] <= 90.0 and abs(h[1] - group[0][1]) <= 4 and abs(h[2] - group[0][2]) <= 4:
                group.append(h)
            else:
                break
        if len(group) < 2 or group[0][0] - cap_bbox[3] > 40:
            continue
        tb = [min(h[1] for h in group), group[0][0], max(h[2] for h in group), group[-1][0]]
        if any(overlaps(tb, eb) for eb in existing):
            continue
        lines = []
        for b in pd["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:
                if center_in(ln["bbox"], [tb], tol=1.0) is not None:
                    h, *_ = line_html(ln)
                    if h:
                        lines.append(((ln["bbox"][1] + ln["bbox"][3]) / 2, h))
        rows = []
        for i in range(len(group) - 1):
            cell = [h for cy, h in sorted(lines) if group[i][0] - 1 <= cy <= group[i + 1][0] + 1]
            if cell:
                rows.append([join_lines(cell)])
        if rows:
            out.append({"bbox": tb, "rows": rows, "ncols": 1})
    return out


def rows_to_cells(b: dict) -> dict:
    cells = []
    for r, row in enumerate(b.pop("rows")):
        full = [c for c in row if c["text"]]
        if b["ncols"] > 1 and len(full) == 1 and full[0] is row[0]:
            row[0]["bullet"] = 0
            cells.append({"r": r, "c": 0, "rs": 1, "cs": b["ncols"], "bold": True, "parts": [row[0]]})
            continue
        for c, cell in enumerate(row):
            cell["bullet"] = 0
            cells.append({"r": r, "c": c, "rs": 1, "cs": 1, "bold": False, "parts": [cell] if cell["text"] else []})
    b.update(cells=cells, nrows=r + 1, nhead=1 if b.pop("has_header", False) else 0, clipped_right=False, colw=None)
    return b


class Extractor:
    def __init__(self, doc, pages, profile, chapter_starts):
        self.doc = doc
        self.pages = pages
        self.p = profile
        self.chapter_starts = chapter_starts
        self.blocks = []
        self.next_id = 1
        self.images = []
        self.saved_xrefs = {}
        self.grids = {}
        self.grid_pages = {p for p in pages if len(_segments(doc[p - 1])[0]) + len(_segments(doc[p - 1])[1]) >= 3}
        self.mode = None
        self.body_size = self.detect_body_size()
        self.re_fig = re.compile(profile["figure_caption_re"])
        self.re_tab = re.compile(profile["table_caption_re"])
        self.re_box = re.compile(profile["box_caption_re"])
        self.re_refs = re.compile(profile["reference_headings_re"], re.I)
        self.re_abbr = re.compile(profile["abbreviation_headings_re"], re.I)
        self.re_author = re.compile(profile["author_re"])

    def detect_body_size(self) -> float:
        c = Counter()
        for p1 in self.pages:
            for b in self.doc[p1 - 1].get_text("dict")["blocks"]:
                if b.get("type") == 0:
                    for ln in b["lines"]:
                        for s in ln["spans"]:
                            c[round(s["size"], 1)] += len(s["text"].strip())
        return c.most_common(1)[0][0] if c else 10.0

    def item(self, role: str, text: str, **extra) -> dict:
        rec = {"type": role, "id": f"t{self.next_id:04d}", "text": text, **extra}
        self.next_id += 1
        if should_skip(text):
            rec["skip_translate"] = True
        self.blocks.append(rec)
        return rec

    def raw(self, role: str, text: str, **extra) -> dict:
        rec = {"type": role, "text": text, "skip_translate": True, **extra}
        self.blocks.append(rec)
        return rec

    def heading_level(self, size: float, all_bold: bool, font: str, color: int, plain: str) -> str | None:
        ratio = size / self.body_size
        if len(plain) > 160 or not all_bold:
            return None
        if ratio >= 1.3:
            return "h2"
        if ratio >= 1.05:
            return "h3"
        if ratio >= 0.95 and len(plain) < 100 and not SENT_END.search(plain) and self.mode != "abbr":
            if "sans" in font.lower() or color not in (0, 0x111111, 0x000000):
                return "h4"
        return None


    def grid_lines(self, st, p1, regions=None):
        out = []
        for b in page_text(self.doc[p1 - 1])["blocks"]:
            for ln in b.get("lines", []) if b.get("type") == 0 else []:
                groups = {}
                for s in ln["spans"]:
                    for ch in s["chars"]:
                        x = (ch["bbox"][0] + ch["bbox"][2]) / 2
                        Y = st.to_global(p1, (ch["bbox"][1] + ch["bbox"][3]) / 2)
                        k = None
                        if regions is not None:
                            k = next((i for i, r in enumerate(regions) if r[0] - 1 <= x <= r[2] + 1 and r[1] - 1 <= Y <= r[3] + 1), None)
                        g = groups.setdefault(k, [])
                        if not g or g[-1][0] is not s:
                            g.append((s, []))
                        g[-1][1].append(ch)
                for k, g in groups.items():
                    spans = [{**{a: s[a] for a in ("size", "flags", "font", "color", "origin") if a in s}, "origin": chs[0]["origin"],
                              "text": "".join(c["c"] for c in chs)} for s, chs in g]
                    vis = [c["bbox"] for _, chs in g for c in chs if clean_str(c["c"]).strip()]
                    if not vis:
                        continue
                    bb = (min(v[0] for v in vis), min(v[1] for v in vis), max(v[2] for v in vis), max(v[3] for v in vis))
                    h, sz, bold, color, font = line_html({"spans": spans})
                    out.append({"k": k, "bbox": bb, "Y0": st.to_global(p1, bb[1]), "Y1": st.to_global(p1, bb[3]), "x0": bb[0], "x1": bb[2],
                                "html": h, "plain": strip_tags(h).strip(), "bold": bold, "size": sz, "page": p1})
        return out

    def build_grids(self):
        run_pages = [p for p in self.pages if any(q in self.grid_pages for q in (p - 1, p, p + 1))]
        if not run_pages:
            return
        st = PageStitcher(self.doc, self.pages, *self.p.get("content_y", (72.0, 720.0)))
        self.st = st
        lines = [ln for p in run_pages for ln in self.grid_lines(st, p)]
        tabs = st.tables(lines)
        dropped = {(ln["page"], round(ln["Y0"]), ln["plain"]) for ln in lines if ln.get("drop")}
        for t in tabs:
            t["pages"] = [p for p in self.pages if t["bbox"][1] < st.to_global(p, st.bottom) - 1 and t["bbox"][3] > st.to_global(p, st.top) + 1]
            if not t["pages"]:
                continue
            cells = t["cells"]
            regions = [c["bbox"] for c in cells]
            for c in cells:
                c["_lines"], c["_imgs"], c["_bul"] = [], [], []
            for p in t["pages"]:
                for ln in self.grid_lines(st, p, regions):
                    if ln["k"] is None or not (st.top - 6 <= ln["bbox"][1] <= st.bottom + 6):
                        continue
                    if (p, round(ln["Y0"]), ln["plain"]) in dropped or any(
                            a == p and abs(b - ln["Y0"]) < 2 and ln["plain"] and ln["plain"] in w for a, b, w in dropped):
                        continue
                    cells[ln["k"]]["_lines"].append(ln)
                for cx, cy, x0, lvl in self.page_bullets(p):
                    Y = st.to_global(p, cy)
                    k = next((i for i, r in enumerate(regions) if r[0] <= cx <= r[2] and r[1] <= Y <= r[3]), None)
                    if k is not None:
                        cells[k]["_bul"].append((cx, Y, x0, lvl))
            for c in cells:
                ls = sorted(c.pop("_lines"), key=lambda ln: (round(ln["Y0"] / 3), ln["x0"]))
                for ln in ls:
                    ln["bbox"] = (ln["x0"], ln["Y0"], ln["x1"], ln["Y1"])
                bul = c.pop("_bul")
                minb = min((b[2] for b in bul), default=0)
                c["parts"] = []
                for part in cell_parts(ls, bul, c["bbox"][2], t["clipped_right"] and c["c"] + c["cs"] == t["ncols"]):
                    bu = part["bullet"]
                    c["parts"].append({"text": join_lines([x["html"] for x in part["lines"]]), "Y": part["y0"],
                                       "bullet": 0 if not bu else 2 if bu[3] == 2 or bu[2] - minb > 8 else 1})
                c["bold"] = bool(ls) and all(ln["bold"] for ln in ls)
            self.grids.setdefault(t["pages"][0], []).append(t)
        self.all_grids = [t for v in self.grids.values() for t in v]

    def page_bullets(self, p1):
        page = self.doc[p1 - 1]
        out = [(b[0], b[1], b[2], 1) for b in page_decorations(page)[0]]
        for im in page.get_image_info():
            if im["height"] <= 3 or im["width"] <= 3:
                r = im["bbox"]
                out.append(((r[0] + r[2]) / 2, (r[1] + r[3]) / 2, r[0], 2))
        return out

    def in_grid(self, p1, bbox):
        if not self.grids:
            return None
        cx, cy = (bbox[0] + bbox[2]) / 2, self.st.to_global(p1, (bbox[1] + bbox[3]) / 2)
        return next((t for t in self.all_grids if t["bbox"][0] - 2 <= cx <= t["bbox"][2] + 2 and t["bbox"][1] - 1.5 <= cy <= t["bbox"][3] + 1.5), None)

    def save_image(self, p1, xref):
        if xref not in self.saved_xrefs:
            info = self.doc.extract_image(xref)
            fname = f"img_p{p1:04d}_x{xref}.{info.get('ext', 'png')}"
            self.images.append({"file": fname, "page": p1, "bytes": info["image"], "w": info["width"], "h": info["height"]})
            self.saved_xrefs[xref] = (fname, info["width"], info["height"])
        return self.saved_xrefs[xref]

    def emit_grid(self, t):
        cells = []
        used = sorted({c["r"] for c in t["cells"] if c["parts"]})
        remap = {r: i for i, r in enumerate(used)}
        for c in t["cells"]:
            if c["r"] not in remap:
                continue
            rs = sum(1 for r in used if c["r"] <= r < c["r"] + c["rs"])
            parts = []
            for q in sorted(c["parts"], key=lambda q: q["Y"]):
                if "img" in q:
                    parts.append({"img": q["img"], "w": q["w"]})
                else:
                    rec = self.cell(q["text"])
                    rec["bullet"] = q["bullet"]
                    if t["clipped_right"] and c["c"] + c["cs"] == t["ncols"] and c["cs"] == 1:
                        rec["type"] = "table_cell_cut"
                    parts.append(rec)
            cells.append({"r": remap[c["r"]], "c": c["c"], "rs": rs, "cs": c["cs"], "bold": c.get("bold", False), "parts": parts})
        if not cells:
            return
        nhead = 0
        if t["ncols"] >= 2:
            while nhead < min(3, len(used) - 1):
                if nhead == 1 and not any(c["r"] == 0 and (c["rs"] > 1 or c["cs"] > 1) for c in cells):
                    break
                row = [c for c in cells if c["r"] == nhead and c["parts"]]
                if row and all(c["bold"] for c in row) and not (len(row) == 1 and row[0]["cs"] == t["ncols"]):
                    nhead = max(nhead + 1, *(c["r"] + c["rs"] for c in row))
                else:
                    break
        w = t["xs"][-1] - t["xs"][0]
        self.blocks.append({"type": "table", "page": t["pages"][0], "end_page": t["pages"][-1], "ncols": t["ncols"], "nrows": len(used), "nhead": nhead,
                            "clipped_right": t["clipped_right"], "colw": [round(100 * (b - a) / w, 1) for a, b in zip(t["xs"], t["xs"][1:])], "cells": cells})

    def run(self):
        self.build_grids()
        for p1 in self.pages:
            self.page(p1)
        blocks, self.blocks = self.blocks, []
        for b in blocks:
            if b["type"] == "grid_ref":
                self.emit_grid(b["grid"])
            elif b["type"] == "table":
                self.blocks.append(rows_to_cells(b))
            else:
                self.blocks.append(b)
        return self.blocks

    def page(self, p1: int):
        page = self.doc[p1 - 1]
        pd = page_text(page)
        bullets, boxes, hlines = page_decorations(page)
        dashes = [b for b in self.page_bullets(p1) if b[3] == 2]
        bullets = bullets + [b[:3] for b in dashes]

        tables = []
        try:
            for tb in [] if self.grids else page.find_tables().tables:
                rows = [[clean_cell(c) for c in r] for r in tb.extract()]
                rows = [r for r in rows if any(r)]
                if rows:
                    tables.append({"bbox": list(tb.bbox), "rows": rows, "ncols": max(len(r) for r in rows)})
        except Exception:
            pass
        captions = []
        for b in pd["blocks"]:
            if b.get("type") == 0 and b["lines"]:
                t = clean_str("".join(s["text"] for s in b["lines"][0]["spans"])).strip()
                if self.re_tab.match(t):
                    captions.append(list(b["bbox"]))
        if not self.grids:
            tables += single_col_tables(page, captions, [t["bbox"] for t in tables], hlines, pd)
        tboxes = [t["bbox"] for t in tables]
        boxes = [bx for bx in boxes if not any(overlaps(bx, t) for t in tboxes)]

        elements = [(t["bbox"][1], "table", t) for t in tables]

        for t in self.grids.get(p1, []):
            elements.append((max(self.st.top, t["bbox"][1] - self.st.to_global(p1, 0)), "grid", t))

        for im in page.get_image_info(xrefs=True):
            if im["height"] <= 3 or im["width"] <= 3 or not im["xref"]:
                continue
            r = im["bbox"]
            fname, w, h = self.save_image(p1, im["xref"])
            rec = {"file": fname, "width": w, "height": h, "disp_w": round(r[2] - r[0], 1), "disp_h": round(r[3] - r[1], 1)}
            g = self.in_grid(p1, r)
            if g:
                cx, cy = (r[0] + r[2]) / 2, self.st.to_global(p1, (r[1] + r[3]) / 2)
                cell = next((c for c in g["cells"] if c["bbox"][0] - 1 <= cx <= c["bbox"][2] + 1 and c["bbox"][1] - 1 <= cy <= c["bbox"][3] + 1), None)
                if cell:
                    cell["parts"].append({"img": fname, "w": rec["disp_w"], "Y": self.st.to_global(p1, r[1])})
                    continue
            elements.append((r[1], "image", rec))

        for b in pd["blocks"]:
            if b.get("type") != 0:
                continue
            lines = []
            for ln in b["lines"]:
                if center_in(ln["bbox"], tboxes, tol=1.5) is not None or self.in_grid(p1, ln["bbox"]):
                    continue
                h, sz, bold, color, font = line_html(ln)
                plain = strip_tags(h).strip()
                if plain:
                    lines.append({"bbox": ln["bbox"], "html": h, "plain": plain, "size": sz, "bold": bold, "color": color, "font": font})
            if not lines:
                continue
            groups, cur = [], [lines[0]]
            for ln in lines[1:]:
                prev = cur[-1]
                style_change = abs(prev["size"] - ln["size"]) > 0.8 or prev["bold"] != ln["bold"]
                is_num = re.fullmatch(r"\d{1,3}", prev["plain"]) is not None
                if style_change or is_num:
                    groups.append(cur)
                    cur = [ln]
                else:
                    cur.append(ln)
            groups.append(cur)
            for g in groups:
                elements.append((g[0]["bbox"][1], "text", g))

        elements.sort(key=lambda e: e[0])
        last = next((b for b in reversed(self.blocks) if b["type"] != "image"), None)
        hdr_words = set()
        if last and last["type"] == "table" and "rows" in last and last["page"] == p1 - 1 and last.get("has_header"):
            hdr_words = {w for c in last["rows"][0] for w in strip_tags(c["text"]).split()}
        first_text_on_page = True
        is_ch_start = p1 in self.chapter_starts
        seen_title = False
        before_first_heading = is_ch_start

        for _, kind, payload in elements:
            if kind == "image":
                self.blocks.append({"type": "image", "page": p1, **payload})
                continue
            if kind == "grid":
                self.blocks.append({"type": "grid_ref", "grid": payload})
                continue
            if kind == "table":
                self.add_table(payload, p1)
                continue

            g = payload
            plain = " ".join(x["plain"] for x in g).strip()
            if hdr_words and g[0]["bbox"][1] < 140 and set(plain.split()) <= hdr_words:
                continue
            hl = join_lines([x["html"] for x in g])
            size = max(x["size"] for x in g)
            all_bold = all(x["bold"] for x in g)
            font, color = g[0]["font"], g[0]["color"]
            bbox0 = g[0]["bbox"]
            box_i = center_in(bbox0, boxes)
            extra = {"page": p1}
            if box_i is not None:
                extra["box"] = f"{p1}:{box_i}"

            if re.fullmatch(r"\d{1,4}", plain) and (bbox0[1] < 50 or bbox0[3] > page.rect.height - 40):
                continue

            if is_ch_start and not seen_title:
                if re.fullmatch(r"\d{1,3}", plain) and size >= self.body_size * 1.2:
                    self.raw("chapter_num", plain, **extra)
                    continue
                if size >= self.body_size * 1.2 and all_bold:
                    self.item("chapter_title", hl, **extra)
                    seen_title = True
                    self.mode = None
                    continue
            if is_ch_start and seen_title and before_first_heading:
                lvl = self.heading_level(size, all_bold, font, color, plain)
                if lvl is None and box_i is None:
                    self.raw("author", hl, **extra)
                    continue
                before_first_heading = False

            if self.re_fig.match(plain):
                self.item("figure_caption", hl, **extra)
                first_text_on_page = False
                continue
            if self.re_tab.match(plain):
                self.item("table_caption", hl, **extra)
                first_text_on_page = False
                continue
            if self.re_box.match(plain) and len(plain) < 200:
                self.item("h4", hl, **extra)
                continue

            lvl = self.heading_level(size, all_bold, font, color, plain)
            if lvl:
                if self.re_refs.match(plain):
                    self.mode = "refs"
                elif self.re_abbr.match(plain):
                    self.mode = "abbr"
                elif lvl == "h2" or (self.mode == "refs" and lvl != "h4"):
                    self.mode = None
                self.item(lvl, hl, **extra)
                first_text_on_page = False
                continue

            if self.mode == "refs":
                self.raw("reference", hl, **extra)
                continue

            if self.mode == "abbr":
                if all_bold and len(plain) <= 40:
                    self.raw("abbr_term", hl, **extra)
                else:
                    prev = self.blocks[-1] if self.blocks else None
                    term = prev["text"] if prev and prev["type"] == "abbr_term" else ""
                    if term:
                        self.blocks.pop()
                    self.item("abbr", hl, term=term, **extra)
                continue

            prev = self.blocks[-1] if self.blocks else None
            if (first_text_on_page and prev and prev["type"] in ("paragraph", "list_item", "list_item_sub")
                    and not prev.get("skip_translate") and prev.get("page") == p1 - 1
                    and not SENT_END.search(strip_tags(prev["text"]))):
                prev["text"] = join_lines([prev["text"], hl])
                first_text_on_page = False
                continue
            first_text_on_page = False

            ln0 = g[0]["bbox"]
            has_mark = any(ln0[1] - 2 <= bu[1] <= ln0[3] + 2 and 0 < ln0[0] - bu[0] < 30 for bu in bullets) \
                or re.match(r"^(?:•|◦|▪|–|-|\d{1,2}[\.\)]|\([a-z0-9]{1,3}\))\s+", plain)
            prev = next((b for b in reversed(self.blocks) if b["type"] != "image"), None)
            if (prev and prev["type"] in ("paragraph", "list_item", "list_item_sub") and not prev.get("skip_translate")
                    and not has_mark and prev.get("page", 0) >= p1 - 2 and prev.get("box") == extra.get("box")
                    and len(strip_tags(prev["text"])) > 25 and not SENT_END.search(strip_tags(prev["text"]))
                    and (re.match(r"[a-z(\[+&]", plain) or re.search(r"</su[bp]>$", prev["text"]) or re.search(r"[‐\-]$", strip_tags(prev["text"])))):
                prev["text"] = join_lines([prev["text"], hl])
                prev["page"] = p1
                continue

            ln0 = g[0]["bbox"]
            bullet = next((bu for bu in bullets if ln0[1] - 2 <= bu[1] <= ln0[3] + 2 and 0 < ln0[0] - bu[0] < 30), None)
            if bullet or re.match(r"^(?:•|◦|▪|–|-)\s+", plain):
                hl2 = re.sub(r"^(?:•|◦|▪|–|-)\s+", "", hl)
                peers = [bu[2] for bu in bullets if (center_in((bu[0], bu[1], bu[0], bu[1]), boxes) is None) == (box_i is None)]
                min_x = min(peers, default=bullet[2] if bullet else 0)
                sub = bool(bullet and (bullet[2] - min_x > 10 or any(bullet == d[:3] for d in dashes))) or plain.startswith("◦")
                self.item("list_item_sub" if sub else "list_item", hl2, **extra)
                continue
            if re.match(r"^(?:\d{1,2}[\.\)]|[a-z][\.\)]|\([a-z0-9]{1,3}\))\s+", plain):
                self.item("list_item", hl, numbered=True, **extra)
                continue

            if self.re_author.search(plain) and len(plain) < 140 and is_ch_start:
                self.raw("author", hl, **extra)
                continue
            self.item("paragraph", hl, **extra)

    def add_table(self, tb, p1):
        prev = next((b for b in reversed(self.blocks) if b["type"] not in ("image",)), None)
        if (prev and prev["type"] == "table" and prev["page"] == p1 - 1 and prev["ncols"] == tb["ncols"]
                and tb["bbox"][1] < 130):
            hdr = [c["text"] for c in prev["rows"][0]]
            rows = tb["rows"]
            if rows and rows[0] == hdr:
                rows = rows[1:]
            for r in rows:
                prev["rows"].append([self.cell(c) for c in r])
            prev["page"] = p1
            return
        rows = [[self.cell(c) for c in r] for r in tb["rows"]]
        self.blocks.append({"type": "table", "page": p1, "ncols": tb["ncols"], "has_header": tb["ncols"] >= 2 and len(rows) > 1, "rows": rows})

    def cell(self, text: str) -> dict:
        rec = {"id": f"t{self.next_id:04d}", "type": "table_cell", "text": text}
        self.next_id += 1
        if should_skip(text):
            rec["skip_translate"] = True
        return rec


def merge_label_lines(labels: list[dict], arr=None) -> list[dict]:
    labels = sorted(labels, key=lambda lb: (lb["bbox"][1], lb["bbox"][0]))
    out = []
    for lb in labels:
        x0, y0, x1, y1 = lb["bbox"]
        h = y1 - y0
        if lb.get("vert") or lb.get("ang"):
            out.append({**lb, "lines": 1})
            continue
        for prev in reversed(out):
            if prev.get("vert") or prev.get("ang"):
                continue
            px0, py0, px1, py1 = prev["bbox"]
            ph = (py1 - py0) / prev["lines"]
            gap = y0 - py1
            pcx, cx = (px0 + px1) / 2, (x0 + x1) / 2
            aligned = abs(pcx - cx) < 0.2 * max(px1 - px0, x1 - x0)
            cont = (re.match(r"[a-z(&]", lb["text"]) or re.search(r"[,\-–(/]$|\b(?:and|or|of|the|to|with|for|in|by|a)$", prev["text"])) \
                and not re.search(r"[.;:]$", prev["text"]) and (abs(px0 - x0) < 1.3 * h or aligned)
            ok = -0.35 * h <= gap <= (0.8 if cont else 0.45) * min(h, ph) and (aligned or cont)
            if ok and arr is not None and gap > 3:
                strip = arr[int(py1) + 1:int(y0), int(max(x0, px0)):int(min(x1, px1))].reshape(-1, 3).astype(np.int32)
                if len(strip) and float(np.mean(np.abs(strip - np.median(strip, axis=0)).sum(axis=1) < 60)) < 0.85:
                    ok = False
                elif len(strip) and np.abs(np.median(strip, axis=0) - np.median(arr[int(y0):int(y1), int(x0):int(x1)].reshape(-1, 3), axis=0)).sum() > 90:
                    ok = False
            if ok and 0.7 < h / ph < 1.43:
                prev["text"] += (" " if cont else " | ") + lb["text"]
                prev["bbox"] = [min(px0, x0), py0, max(px1, x1), max(py1, y1)]
                prev["lines"] += 1
                prev["xs"] = prev.get("xs", [px0]) + [x0]
                break
        else:
            out.append({**lb, "lines": 1})
    for lb in out:
        xs = lb.pop("xs", None)
        if xs and max(xs) - min(xs) < 0.5 * (lb["bbox"][3] - lb["bbox"][1]) / lb["lines"]:
            lb["left"] = True
    return out


def ocr_labels(img_paths: list[Path], max_labels: int = 30) -> dict[str, list[dict]]:
    try:
        from PIL import Image
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        print("WARN: rapidocr not installed; skipping diagram OCR")
        return {}
    ocr = None
    cache_p = img_paths[0].parent.parent / "ocr_cache.json" if img_paths else None
    cache = read_json(cache_p, {}) if cache_p else {}
    out = {}
    for p in img_paths:
        try:
            arr = np.array(Image.open(p).convert("RGB"))
            if p.name not in cache:
                ocr = ocr or RapidOCR()
                cache[p.name] = [[[[float(v) for v in q] for q in poly], text, float(score)] for poly, text, score in ocr(str(p))[0] or []]
            res = cache[p.name]
            tall = [r for r in res if max(q[1] for q in r[0]) - min(q[1] for q in r[0]) > max(40, 1.8 * (max(q[0] for q in r[0]) - min(q[0] for q in r[0])))]
            if tall:
                if p.name + "@cw" not in cache:
                    ocr = ocr or RapidOCR()
                    raw = ocr(np.ascontiguousarray(np.rot90(arr, k=-1)[:, :, ::-1]))[0] or []
                    cache[p.name + "@cw"] = [[[[float(v) for v in q] for q in poly], text, float(score)] for poly, text, score in raw]
                H, found = arr.shape[0], []
                for poly, text, score in cache[p.name + "@cw"]:
                    xs, ys = [q[0] for q in poly], [q[1] for q in poly]
                    tiny = re.fullmatch(r"(?i)(?:no|yes)[.:?]?", text.strip())
                    if score >= 0.8 and max(xs) - min(xs) > (1.1 if tiny else 1.8) * (max(ys) - min(ys)) and (tiny or len(re.findall(r"[A-Za-z]", text)) >= 3):
                        x0, x1, y0, y1 = min(ys), max(ys), H - max(xs), H - min(xs)
                        found.append([[[x0, y0], [x1, y0], [x1, y1], [x0, y1]], text, score])

                def inside(r):
                    cx, cy = np.mean([q[0] for q in r[0]]), np.mean([q[1] for q in r[0]])
                    return any(f[0][0][0] - 3 <= cx <= f[0][2][0] + 3 and f[0][0][1] - 3 <= cy <= f[0][2][1] + 3 for f in found)
                res = [r for r in res if not inside(r)] + found
        except Exception:
            continue
        labels = []
        for poly, text, score in res or []:
            s = text.strip()
            short = re.fullmatch(r"(?i)(?:no|yes|or|and)[.:?]?|\d[\d.,]*\s?[MBK]", s)
            if float(score) < 0.65 or (len(re.findall(r"[A-Za-z]", s)) < 3 and not short):
                continue
            xs, ys = [float(q[0]) for q in poly], [float(q[1]) for q in poly]
            bb = [min(xs), min(ys), max(xs), max(ys)]
            h, w, _ = arr.shape
            x0, y0, x1, y1 = [int(v) for v in bb]
            pad = 4
            ring = []
            for sl in (arr[max(0, y0 - pad):y0, max(0, x0 - pad):min(w, x1 + pad)],
                       arr[y1:min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)],
                       arr[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):x0],
                       arr[max(0, y0 - pad):min(h, y1 + pad), x1:min(w, x1 + pad)]):
                if sl.size:
                    ring.append(sl.reshape(-1, 3))
            if not ring:
                continue
            rg = np.vstack(ring).astype(np.float32)
            near = float(np.mean(np.abs(rg - np.median(rg, axis=0)).sum(axis=1) < 45))
            flat = float(np.mean(np.std(rg, axis=0))) < 36.0 or near >= 0.6
            if not flat and (float(score) < 0.85 or len(re.findall(r"[A-Za-z]", s)) < 4) and not short:
                continue
            lab = {"text": s, "bbox": [round(v, 1) for v in bb]}
            (ax, ay), (bx, by), (cx, cy) = [(float(q[0]), float(q[1])) for q in poly[:3]]
            top, side = float(np.hypot(bx - ax, by - ay)), float(np.hypot(cx - bx, cy - by))
            long_v = (bx - ax, by - ay) if top >= side else (cx - bx, cy - by)
            ang = float(np.degrees(np.arctan2(long_v[1], long_v[0])))
            ang = ang - 180 if ang > 90 else ang + 180 if ang <= -90 else ang
            if 12 < abs(ang) < 78 and len(s) >= 3 and max(top, side) > 1.6 * min(top, side):
                lab.update(ang=round(ang, 1), quad=[[round(float(q[0]), 1), round(float(q[1]), 1)] for q in poly],
                           size=[round(max(top, side), 1), round(min(top, side), 1)])
            elif bb[3] - bb[1] > 1.8 * (bb[2] - bb[0]) and len(s) >= 4 or short and short.group(0).isalpha() and bb[3] - bb[1] > 1.1 * (bb[2] - bb[0]):
                lab["vert"] = True
            labels.append(lab)
        labels = merge_label_lines(labels, arr)
        if 1 <= len(labels) <= max_labels:
            out[p.name] = labels
    if cache_p:
        write_json(cache_p, cache)
    return out


def find_new_terms(text: str, glossary) -> list[dict]:
    known = {s.lower() for s, _ in glossary}
    cands, seen = [], set()
    for term, ab in re.findall(r"([A-Za-z][A-Za-z‐\- ]{4,60}?)\s*\(([A-Z][A-Za-z0-9‐\-]{1,10})\)", text):
        t = re.sub(r"\s+", " ", term).strip(" ,.;:")
        t = " ".join(t.split()[-5:])
        if t.lower() not in known and t.lower() not in seen and len(t) >= 5:
            seen.add(t.lower())
            cands.append({"term": t, "abbr": ab})
    return cands[:80]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default=None)
    ap.add_argument("--chapter", type=int, default=None)
    ap.add_argument("--pages", default=None, help="1-indexed PDF pages, e.g. 86-105")
    ap.add_argument("--job", default=None)
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--force", action="store_true", help="Re-prepare even if job is DONE")
    args = ap.parse_args()

    book = load_book(args.book)
    profile = {**DEFAULT_PROFILE, **book.get("profile", {})}
    glossary = load_glossary(book_glossaries(book))
    doc = pymupdf.open(book_pdf(book))
    chapters = {c["chapter"]: c for c in book["chapters"]}

    if args.pages:
        pages = parse_pages_spec(args.pages, len(doc))
        default_job = "pages_" + args.pages.replace(",", "_").replace("-", "to")
    elif args.chapter is not None:
        c = chapters[args.chapter]
        pages = list(range(c["start_page"], c["end_page"] + 1))
        default_job = f"ch_{args.chapter:02d}"
    else:
        raise SystemExit("Provide --chapter or --pages")

    jd = get_job_dir(book, args.job or default_job)
    qa = read_json(jd / "qa_report.json", {})
    if not args.force and qa.get("status") == "OK" and (jd / "output.vi.pdf").exists():
        print(f"SKIPPED {jd.name}: already DONE (pass --force)")
        return

    tasks = jd / "tasks"
    imgs = jd / "images_orig"
    tasks.mkdir(parents=True, exist_ok=True)
    imgs.mkdir(parents=True, exist_ok=True)
    tm = read_json(tasks / "tm.json", {})
    for old in tasks.glob("text_chunk_*.json"):
        if re.fullmatch(r"text_chunk_\d+\.json", old.name):
            vi_p = old.with_name(old.stem + "_vi.json")
            if vi_p.exists():
                vi = {it["id"]: it.get("vi") for it in read_json(vi_p, {}).get("items", [])}
                for it in read_json(old, {}).get("items", []):
                    if vi.get(it["id"]):
                        tm[it["text"]] = vi[it["id"]]
                vi_p.unlink()
            old.unlink()
    if tm:
        write_json(tasks / "tm.json", tm)

    chapter_starts = {c["start_page"] for c in book["chapters"]}
    ex = Extractor(doc, pages, profile, chapter_starts)
    blocks = ex.run()
    for im in ex.images:
        (imgs / im["file"]).write_bytes(im["bytes"])

    label_map = {}
    if profile.get("ocr_figures") and not args.no_ocr and ex.images:
        label_map = ocr_labels([imgs / im["file"] for im in ex.images if min(im["w"], im["h"]) >= 150], int(profile.get("ocr_max_labels", 30)))
    lid = 1
    for b in blocks:
        if b["type"] == "image" and b["file"] in label_map:
            b["labels"] = []
            for lb in label_map[b["file"]]:
                b["labels"].append({"id": f"L{lid:04d}", "type": "figure_label", "text": html.escape(lb["text"], quote=False),
                                    "bbox": lb["bbox"], "lines": lb.get("lines", 1), **{k: lb[k] for k in ("vert", "left", "ang", "quad", "size") if k in lb}})
                lid += 1

    items = []
    for b in blocks:
        if b["type"] == "table":
            items += [q for c in b["cells"] for q in c["parts"] if q.get("id") and not q.get("skip_translate")]
        elif b["type"] == "image":
            items += b.get("labels", [])
        elif b.get("id") and not b.get("skip_translate"):
            items.append(b)

    todo = {}
    for it in items:
        text = it["text"]
        if "<em>" in text and text not in tm and strip_em(text) in tm:
            tm[text], lost = carry_em(text, tm[strip_em(text)])
            if lost:
                todo[it["id"]] = lost
    if tm:
        write_json(tasks / "tm.json", tm)
    if todo:
        write_json(tasks / "italics_todo.json", todo)

    limit = int(profile["chunk_chars"])
    cached = [it for it in items if it["text"] in tm]
    fresh = [it for it in items if it["text"] not in tm]
    chunks, cur, n = [], [], 0
    for it in cached + ([{"__break__": True}] if cached and fresh else []) + fresh:
        if it.get("__break__"):
            if cur:
                chunks.append(cur)
            cur, n = [], 0
            continue
        ln = len(it["text"])
        if cur and (n + ln > limit or (it["type"] == "h2" and n > limit * 0.6)):
            chunks.append(cur)
            cur, n = [], 0
        cur.append(it)
        n += ln
    if cur:
        if chunks and n < limit * 0.25:
            chunks[-1] += cur
        else:
            chunks.append(cur)
    for ci, part in enumerate(chunks, 1):
        combined = "\n".join(x["text"] for x in part)
        write_json(tasks / f"text_chunk_{ci:02d}.json", {
            "chunk": ci,
            "matched_glossary": match_glossary(combined, glossary),
            "items": [{"id": x["id"], "role": x["type"], "text": x["text"]} for x in part],
        })
    all_text = "\n".join(doc[p - 1].get_text() for p in pages)

    def nchars(t: str) -> int:
        return len(re.sub(r"\s", "", html.unescape(strip_tags(t))))
    extracted = sum(nchars(q.get("text", "")) for b in blocks if b["type"] == "table" for c in b["cells"] for q in c["parts"])
    extracted += sum(nchars(b.get("text", "")) + nchars(b.get("term", "")) for b in blocks if b["type"] != "table")
    coverage = round(100.0 * extracted / max(1, len(re.sub(r"\s", "", all_text))), 1)
    write_json(jd / "new_terms_candidates.json", find_new_terms(all_text, glossary))
    src = pymupdf.open()
    for p in pages:
        src.insert_pdf(doc, from_page=p - 1, to_page=p - 1)
    src.save(jd / "source.pdf", garbage=4, deflate=True)
    src.close()
    doc.close()

    write_json(jd / "structure.json", {
        "book": book["id"], "job": jd.name, "pages_1idx": pages, "body_size": ex.body_size, "text_coverage_pct": coverage,
        "translatable_count": len(items), "chunk_count": len(chunks),
        "translatable_chars": sum(len(x["text"]) for x in items), "blocks": blocks,
    })
    roles = Counter(b["type"] for b in blocks)
    if coverage < 97:
        print(f"WARN: only {coverage}% of the page text was extracted — check structure.json")
    print(f"PREPARED {book['id']}/{jd.name}: {len(pages)} pages, body={ex.body_size}pt, {len(items)} items "
          f"({sum(len(x['text']) for x in items)} chars) in {len(chunks)} chunks, {len(ex.images)} images "
          f"({len(label_map)} diagrams OCR), coverage {coverage}% | roles={dict(roles)}")


if __name__ == "__main__":
    main()
