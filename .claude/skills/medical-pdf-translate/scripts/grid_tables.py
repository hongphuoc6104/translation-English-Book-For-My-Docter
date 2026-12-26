#!/usr/bin/env python3
import re

TOL = 1.6


def _segments(page):
    hs, vs = [], []
    for d in page.get_drawings():
        f, r = d.get("fill"), d["rect"]
        if d["type"] != "f" or not f or not (0.6 < f[0] < 0.9 and max(f) - min(f) < 0.05):
            continue
        if r.height <= 1.3 and r.width > 1.3:
            hs.append((r.y0, r.x0, r.x1))
        elif r.width <= 1.3 and r.height > 1.3:
            vs.append((r.x0, r.y0, r.y1))
    return hs, vs


def _uniq(vals):
    out = []
    for v in sorted(vals):
        if not out or v - out[-1] > TOL:
            out.append(v)
    return out


def _covered(segs, pos, a, b):
    m = (a + b) / 2
    return any(abs(s[0] - pos) <= TOL and s[1] - TOL <= m <= s[2] + TOL for s in segs)


def _components(hs, vs):
    rects = [(x0, y, x1, y) for y, x0, x1 in hs] + [(x, y0, x, y1) for x, y0, y1 in vs]
    groups = []
    for r in rects:
        hit = [g for g in groups if any(r[0] <= q[2] + TOL and r[2] >= q[0] - TOL and r[1] <= q[3] + TOL and r[3] >= q[1] - TOL for q in g)]
        new = [r]
        for g in hit:
            new += g
            groups.remove(g)
        groups.append(new)
    return groups


def _grid(hs, vs, g):
    x0, y0 = min(r[0] for r in g), min(r[1] for r in g)
    x1, y1 = max(r[2] for r in g), max(r[3] for r in g)
    gh = [h for h in hs if y0 - TOL <= h[0] <= y1 + TOL and x0 - TOL <= h[1] and h[2] <= x1 + TOL]
    gv = [v for v in vs if x0 - TOL <= v[0] <= x1 + TOL and y0 - TOL <= v[1] and v[2] <= y1 + TOL]
    if not gv or not gh:
        return None
    xs = _uniq([v[0] for v in gv] + [x0])
    clipped = x1 - max(v[0] for v in gv) > 3
    if clipped:
        xs.append(x1)
    ys = _uniq([h[0] for h in gh] + [y0, y1])
    nr, nc = len(ys) - 1, len(xs) - 1
    if nr < 1 or nc < 1:
        return None
    owner, cells = set(), []
    for r in range(nr):
        for c in range(nc):
            if (r, c) in owner:
                continue
            c2 = c
            while c2 + 1 < nc and (r, c2 + 1) not in owner and not _covered(gv, xs[c2 + 1], ys[r], ys[r + 1]):
                c2 += 1
            r2 = r
            while r2 + 1 < nr and not any(_covered(gh, ys[r2 + 1], xs[k], xs[k + 1]) for k in range(c, c2 + 1)):
                r2 += 1
            owner.update((a, b) for a in range(r, r2 + 1) for b in range(c, c2 + 1))
            cells.append({"r": r, "c": c, "rs": r2 - r + 1, "cs": c2 - c + 1, "bbox": (xs[c], ys[r], xs[c2 + 1], ys[r2 + 1])})
    return {"bbox": [x0, y0, x1, y1], "xs": xs, "ys": ys, "nrows": nr, "ncols": nc, "cells": cells, "clipped_right": clipped}


class PageStitcher:

    def __init__(self, doc, pages, top, bottom):
        self.doc, self.pages, self.top, self.bottom = doc, pages, top, bottom
        self.span = bottom - top
        self.index = {p: i for i, p in enumerate(pages)}

    def to_global(self, p1, y):
        return self.index[p1] * self.span + (y - self.top)

    def tables(self, lines):
        hs, vs = [], []
        for p1 in self.pages:
            h, v = _segments(self.doc[p1 - 1])
            o = self.to_global(p1, 0)
            hs += [(y + o, a, b) for y, a, b in h]
            vs += [(x, a + o, b + o) for x, a, b in v]
        hs, vs = sorted(set((round(a, 1), round(b, 1), round(c, 1)) for a, b, c in hs)), sorted(set((round(a, 1), round(b, 1), round(c, 1)) for a, b, c in vs))
        first = [t for g in _components(hs, vs) if len(g) >= 3 and (t := _grid(hs, vs, g))]
        for t in sorted(first, key=lambda t: t["bbox"][1]):
            Y0 = t["bbox"][1]
            for p_i in range(int(Y0 // self.span) + 1, len(self.pages)):
                top = p_i * self.span
                best = 0
                for k in range(1, min(4, t["nrows"]) + 1):
                    H = t["ys"][k] - Y0
                    head = [ln for ln in lines if Y0 - 1 <= (ln["Y0"] + ln["Y1"]) / 2 <= Y0 + H and t["bbox"][0] - 2 <= ln["x0"] <= t["bbox"][2]]
                    hit = [m for ln in head for m in lines if m is not ln and m["plain"] == ln["plain"] and abs(m["x0"] - ln["x0"]) < 1.5
                           and abs((m["Y0"] - top) - (ln["Y0"] - Y0)) < 2.0]
                    if head and len(hit) >= len(head) and any(abs(h[0] - (top + H)) <= TOL for h in hs):
                        best, bhit = H, hit
                    else:
                        break
                if not best:
                    break
                for m in bhit:
                    m["drop"] = True
                lo, hi = top, top + best
                vs = [v for v in vs if not (v[1] >= lo - TOL and v[2] <= hi + TOL)]
                body = [v for v in vs if v[1] < hi - TOL and v[2] > hi + TOL]
                hs = [h for h in hs if not (lo - TOL <= h[0] < hi - TOL)
                      and not (abs(h[0] - hi) <= TOL and any(h[1] - TOL <= v[0] <= h[1] + TOL for v in body)
                               and any(h[2] - TOL <= v[0] <= h[2] + TOL for v in body))]
        live = [ln for ln in lines if not ln.get("drop")]
        grids = sorted((t for g in _components(hs, vs) if len(g) >= 3 and (t := _grid(hs, vs, g))), key=lambda t: t["bbox"][1])
        out = []
        for t in grids:
            prev = out[-1] if out else None
            if prev and prev["ncols"] == t["ncols"] and all(
                    abs(a - b) < 3 for a, b in list(zip(prev["xs"], t["xs"]))[:-1 if t["clipped_right"] or prev["clipped_right"] else None]):
                a, b = prev["bbox"][3], t["bbox"][1]
                if int((a - 2) // self.span) != int((b + 2) // self.span) or b - a < 3:
                    if b - a < self.span * 0.95 and not any(a < (ln["Y0"] + ln["Y1"]) / 2 < b for ln in live):
                        off = prev["nrows"]
                        prev["cells"] += [{**c, "r": c["r"] + off} for c in t["cells"]]
                        prev["nrows"] += t["nrows"]
                        prev["bbox"][3] = t["bbox"][3]
                        prev["clipped_right"] |= t["clipped_right"]
                        continue
            out.append(t)
        return out


def cell_parts(lines, bullets, cell_x1, cut=False):
    parts = []
    prev = None
    for ln in lines:
        x0, y0, x1, y1 = ln["bbox"]
        h = max(4.0, y1 - y0)
        bu = next((b for b in bullets if y0 - 2 <= b[1] <= y1 + 2 and 0 < x0 - b[0] < 26), None)
        same_row = prev is not None and abs(y0 - prev["bbox"][1]) < 0.4 * h and x0 >= prev["bbox"][2] - 1
        brk = prev is None or bu is not None
        if not brk and not same_row:
            gap = y0 - prev["bbox"][3]
            if gap > 0.45 * h:
                brk = True
            else:
                first = re.split(r"(?<=[\s‐\-–/])", ln["plain"].strip())[0]
                w = (x1 - x0) * len(first) / max(1, len(ln["plain"].strip()))
                space = 0.3 * h
                room = cell_x1 - 2.0 - prev["bbox"][2]
                brk = not cut and room > w * 1.12 + space + 1.5 and not re.search(r"[‐\-/]$", prev["plain"].strip())
        if brk and not same_row:
            parts.append({"lines": [ln], "bullet": bu, "y0": y0})
        else:
            parts[-1]["lines"].append(ln)
        prev = ln
    return parts
