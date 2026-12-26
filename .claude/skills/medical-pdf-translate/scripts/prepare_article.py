#!/usr/bin/env python3
import argparse
import html
import re
import sys
from collections import Counter
from itertools import count
from pathlib import Path

import pymupdf
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import book_glossaries, book_pdf, job_dir as get_job_dir, load_book, load_glossary, match_glossary, read_json, strip_tags, write_json
from figure_regions import region_labels
from prepare_job import find_new_terms, line_html, ocr_labels, should_skip

pymupdf.TOOLS.mupdf_display_errors(False)
SCALE = 300 / 72
LIG = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}


def tidy(h: str) -> str:
    for a, b in LIG.items():
        h = h.replace(a, b)
    h = re.sub(r"\s+(<su[bp]>)", r"\1", h)
    h = re.sub(r"(<su[bp]>)\s+", r"\1", h)
    h = re.sub(r"\s+(</su[bp]>)", r"\1", h)
    h = re.sub(r"</(sup|sub|em|strong)>(\s*)<\1>", r"\2", h)
    h = re.sub(r"</(su[bp])>\s+(?=[),.;:\]]|FPEF)", r"</\1>", h)
    h = re.sub(r"\bVO 2\b", "VO<sub>2</sub>", h)
    h = re.sub(r"\bH 2 ?FPEF\b", "H<sub>2</sub>FPEF", h)
    h = h.replace("PHD", "PhD").replace("PHARMD", "PharmD").replace(" JR,", " Jr,")
    return re.sub(r"\s+", " ", h).strip()


class Joiner:
    def __init__(self, text: str, force=()):
        self.force = set(force)
        self.doc = Counter(w.lower() for w in re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)*", re.sub(r"-\s*\n\S*", " ", text)))
        p = Path("/usr/share/dict/words")
        self.dic = {w.strip().lower() for w in p.read_text(encoding="utf-8").splitlines()} if p.exists() else set()
        self.log = []

    def known(self, w):
        return w.lower() in self.doc or w.lower() in self.dic

    def __call__(self, parts):
        out = ""
        for h in parts:
            if not out:
                out = h
                continue
            m = re.search(r"([A-Za-z]+)-((?:</\w+>)*)$", out)
            n = re.match(r"((?:<\w+>)*)([A-Za-z]+)", h)
            if m and n:
                a, b = m.group(1), n.group(2)
                if (a + b).lower() in self.force:
                    keep = False
                elif a.lower() in ("to", "of", "the", "and") and out[:m.start()].endswith("-"):
                    keep = True
                elif self.doc[f"{a}-{b}".lower()] > self.doc[(a + b).lower()]:
                    keep = True
                elif self.known(a + b):
                    keep = False
                elif b[0].isupper():
                    keep = True
                else:
                    keep = len(a) >= 3 and len(b) >= 3 and self.known(a) and self.known(b)
                self.log.append(f"{a}{'-' if keep else ''}{b}")
                out = out[:m.start()] + a + ("-" if keep else "") + m.group(2) + h
            elif re.search(r"[-–—/]$", strip_tags(out)) and not re.search(r"\s[-–]$", strip_tags(out)):
                out += h
            else:
                out += " " + h
        return tidy(out)


def page_lines(page, glyphs):
    out, raw = [], []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                for g in glyphs:
                    if re.search(g["font"], s["font"]) and page.number + 1 in g.get("pages", [page.number + 1]):
                        s["text"] = s["text"].replace(g["from"], g["to"])
                if re.search("Math|Symbol|ESSTIX", s["font"]):
                    s["flags"] &= ~2
                    s["font"] = "Symbols"
            k = next((i for i, s in enumerate(ln["spans"]) if s["text"].strip()), 0)
            if len(ln["spans"]) > k + 1 and "Dingbats" in ln["spans"][k]["font"]:
                raw += [{**ln, "spans": ln["spans"][k:k + 1]}, {**ln, "spans": ln["spans"][k + 1:]}]
            else:
                raw.append(ln)
    for ln in raw:
        spans = [s for s in ln["spans"] if s["text"].strip()]
        if not spans or abs(ln["dir"][0]) < 0.9:
            continue
        x0, x1 = min(s["bbox"][0] for s in spans), max(s["bbox"][2] for s in spans)
        big = max(s["size"] for s in spans)
        base = max((s for s in spans if s["size"] > 0.8 * big), key=lambda s: len(s["text"]))
        out.append({"x0": x0, "x1": x1, "y0": base["bbox"][1], "y1": base["bbox"][3], "base": base["origin"][1], "spans": ln["spans"],
                    "font": base["font"], "size": base["size"], "color": base["color"], "text": "".join(s["text"] for s in ln["spans"]).strip()})
    return out


def merge_rows(lines):
    out = []
    for ln in sorted(lines, key=lambda q: (q["base"], q["x0"])):
        if out and abs(out[-1]["base"] - ln["base"]) < 2.5:
            out[-1]["ps"].append(ln)
        else:
            out.append({"base": ln["base"], "ps": [ln]})
    res = []
    for r in out:
        ps = sorted(r["ps"], key=lambda q: q["x0"])
        spans = []
        for i, p in enumerate(ps):
            if i:
                spans.append({**p["spans"][0], "text": " "})
            spans += p["spans"]
        lead = max(ps, key=lambda q: len(q["text"]))
        res.append({**lead, "spans": spans, "x0": ps[0]["x0"], "x1": ps[-1]["x1"], "text": " ".join(p["text"] for p in ps), "ps": ps})
    return res


def rich(ln):
    spans = [s for s in ln["spans"] if "Dingbats" not in s["font"]]
    return tidy(line_html({"spans": spans})[0])


class Article:
    def __init__(self, doc, cfg, imgs):
        self.doc, self.cfg, self.imgs = doc, cfg, imgs
        self.lines = {p: [q for q in page_lines(doc[p - 1], cfg.get("glyphs", [])) if cfg["content_y"][0] < q["base"] < cfg["content_y"][1]] for p in range(1, len(doc) + 1)}
        self.join = Joiner("\n".join(p.get_text() for p in doc), cfg.get("join_words", []))
        self.blocks, self.nid, self.cache, self.used = [], 1, {}, set()
        self.floats = []

    def rec(self, role, text, **kw):
        r = {"type": role, "id": f"t{self.nid:04d}", "text": text, **kw}
        self.nid += 1
        if should_skip(text) or re.fullmatch(self.cfg.get("keep_re", r"(?!)"), html.unescape(strip_tags(text))):
            r["skip_translate"] = True
        return r

    def take(self, p, x0, y0, x1, y1):
        got = [q for q in self.lines[p] if id(q) not in self.used and x0 <= (q["x0"] + q["x1"]) / 2 <= x1 and y0 <= (q["y0"] + q["y1"]) / 2 <= y1]
        self.used |= {id(q) for q in got}
        return got

    def paras(self, lines, base):
        groups = []
        for ln in merge_rows(lines):
            if not groups or re.match(r"^[*†‡§|‖]", ln["text"]) or ln["x0"] > base + 4 or groups[-1][-1]["text"].endswith("respectively."):
                groups.append([ln])
            else:
                groups[-1].append(ln)
        return [self.join([rich(q) for q in g]) for g in groups]

    def figure(self, f):
        p = f["page"]
        x0, x1 = f["x"]
        cap = self.take(p, x0, f["cap"][0], x1, f["cap"][1])
        title = re.sub(r"^FIGURE\s+(\d+)\s*", r"Figure \1. ", " ".join(q["text"] for q in merge_rows(cap)))
        clip = pymupdf.Rect(x0 + 3, f["art"][0], x1 - 3, f["art"][1])
        name = f"fig_{f['n']:02d}.png"
        self.doc[p - 1].get_pixmap(matrix=pymupdf.Matrix(SCALE, SCALE), clip=clip).save(self.imgs / name)
        inner = self.take(p, x0, f["art"][0], x1, f["art"][1])
        if inner:
            rows = []
            for q in inner:
                t = re.sub(r"\s+", " ", q["text"]).strip()
                for a, b in LIG.items():
                    t = t.replace(a, b)
                vis = [s["bbox"] for s in q["spans"] if s["text"].strip()]
                a, b = min(v[0] for v in vis), max(v[2] for v in vis)
                X0, Y0, X1, Y1 = [(a - clip.x0) * SCALE, (q["y0"] - clip.y0) * SCALE, (b - clip.x0) * SCALE, (q["y1"] - clip.y0) * SCALE]
                rows.append([[[X0, Y0], [X1, Y0], [X1, Y1], [X0, Y1]], t, 1.0])
            self.cache[name] = rows
        legend = self.paras(self.take(p, x0, f["art"][1], x1, f["bottom"]), 9999)
        im = {"type": "image", "page": p, "file": name, "width": Image.open(self.imgs / name).width, "height": Image.open(self.imgs / name).height,
              "disp_w": round(clip.width, 1), "disp_h": round(clip.height, 1)}
        out = [im, self.rec("figure_caption", f"<strong>{html.escape(title, quote=False)}</strong>", page=p)]
        return out + [self.rec("table_note", t, page=p) for t in legend]

    def cell_parts(self, lines):
        parts, minx = [], min((q["x0"] for q in lines), default=0)
        marks = [q for q in lines if "Dingbats" in q["font"] and len(q["text"]) == 1]
        bx = min((m["x0"] for m in marks), default=0)
        for ln in merge_rows([q for q in lines if q not in marks]):
            m = next((m for m in marks if abs(m["base"] - ln["base"]) < 3.5), None)
            if m or not parts or (not parts[-1]["bullet"] and ln["x0"] < parts[-1]["last"] - 5 and ln["x0"] < minx + 2 and self.hang):
                parts.append({"bullet": 0 if not m else 2 if m["x0"] > bx + 6 else 1, "ls": []})
            parts[-1]["ls"].append(ln)
            parts[-1]["last"] = ln["x0"]
        return parts

    def table_rows(self, t, skip_head=False):
        page = self.doc[t["page"] - 1]
        e = t["cols"]
        y0, y1 = t["y"]
        ys = []
        for dr in page.get_drawings():
            r = dr["rect"]
            if r.height < 1.6 and r.width > 15 and r.x0 < e[-1] and r.x1 > e[0] and y0 - 1 <= r.y0 <= y1 + 1:
                ys.append(r.y0)
        rules = []
        for y in sorted(ys):
            if not rules or y - rules[-1] > 3:
                rules.append(y)
        lines = self.take(t["page"], e[0] - 3, y0, e[-1] + 4, y1)
        bounds = [y0, *[y for y in rules if y > y0 + 6], y1 + 5]
        rows = []
        self.hang = t.get("hang", True)
        for a, b in zip(bounds, bounds[1:]):
            ls = [q for q in lines if a <= (q["y0"] + q["y1"]) / 2 < b]
            if not ls:
                continue
            if skip_head and not rows and a == y0:
                skip_head = False
                continue
            ncols = len(e) - 1
            if all(q["x0"] < e[1] for q in ls) and rows and ncols > 1:
                rows.append([(0, ncols, ls)])
                continue
            cells = [[] for _ in range(ncols)]
            for q in ls:
                x = q["x0"] + 2 if "Dingbats" in q["font"] else (q["x0"] + q["x1"]) / 2
                cells[next((i for i in range(ncols) if x < e[i + 1]), ncols - 1)].append(q)
            rows.append([(i, 1, c) for i, c in enumerate(cells)])
        return rows

    def table(self, t):
        cap = self.take(t["page"], t["cols"][0] - 3, t["cap"][0], t["cols"][-1] + 3, t["cap"][1]) if t.get("cap") else []
        rows = self.table_rows(t)
        for c in t.get("cont", []):
            if c.get("cap"):
                self.take(c["page"], c["cols"][0] - 3, c["cap"][0], c["cols"][-1] + 3, c["cap"][1])
            rows += self.table_rows(c, True)
        out = []
        if cap:
            title = re.sub(r"\s*TABLE\s+(\d+)\s*", " ", " ".join(q["text"] for q in merge_rows(cap)))
            n = re.search(r"TABLE\s+(\d+)", " ".join(q["text"] for q in cap)).group(1)
            out.append(self.rec("table_caption", f"Table {n}. " + html.escape(re.sub(r"\s+", " ", title).strip(), quote=False), page=t["page"]))
        cells, last = [], None
        for r, row in enumerate(rows):
            for c, cs, ls in row:
                parts = []
                for q in self.cell_parts(ls):
                    txt = self.join([rich(x) for x in q["ls"]])
                    rec = self.rec("table_cell", txt)
                    rec["bullet"] = q["bullet"]
                    parts.append(rec)
                bold = bool(ls) and all("Black" in q["font"] or "Bold" in q["font"] for q in ls if "Dingbats" not in q["font"])
                cells.append({"r": r, "c": c, "rs": 1, "cs": cs, "bold": bold or cs > 1, "parts": parts})
        w = t["cols"][-1] - t["cols"][0]
        colw = t.get("colw") or [round(100 * (b - a) / w, 1) for a, b in zip(t["cols"], t["cols"][1:])]
        end = t.get("cont", [t])[-1]
        out.append({"type": "table", "page": t["page"], "end_page": end["page"], "ncols": len(t["cols"]) - 1, "nrows": len(rows), "nhead": 1,
                    "clipped_right": False, "colw": colw, "cells": cells})
        if end.get("notes"):
            out += [self.rec("table_note", s, page=end["page"]) for s in self.paras(self.take(end["page"], end["cols"][0] - 3, end["y"][1] + 0.5, end["cols"][-1] + 4, end["notes"]), end["cols"][0])]
        return out

    def push(self, role, text, **kw):
        self.blocks.append(self.rec(role, text, **kw))

    def flush(self, page):
        while self.floats and self.floats[0][0] <= page:
            self.blocks += self.floats.pop(0)[1]

    def refs(self, pages, first_y):
        cur = []

        def done():
            if cur:
                self.blocks.append({"type": "reference", "text": self.join(cur), "skip_translate": True})
                cur.clear()
        for p in pages:
            base = self.cfg["col_x"][str(p % 2)][0]
            for i in range(3):
                x = base + i * 158.7
                ls = self.take(p, x - 3, first_y if p == pages[0] else 0, x + 152, self.cfg.get("ref_end", {}).get(str(p), [999] * 3)[i])
                for ln in merge_rows(ls):
                    if re.match(r"^\d{1,3}\.\s", ln["text"]) and "Black" in ln["ps"][0]["spans"][0]["font"]:
                        done()
                    h = rich(ln)
                    cur.append(re.sub(r"^(\d{1,3}\.)\s*", r"<strong>\1</strong> ", h) if not cur else h)
        done()

    def run(self):
        cfg = self.cfg
        for f in cfg["figures"]:
            self.floats.append((f["page"], self.figure(f), f["cap"][0]))
        for t in cfg["tables"]:
            if not t.get("inline"):
                self.floats.append((t["page"], self.table(t), t["y"][0]))
        self.floats.sort(key=lambda q: (q[0], q[2]))
        inline = {(t["page"], t["col"]): t for t in cfg["tables"] if t.get("inline")}
        inline = {k: self.table(t) for k, t in inline.items()}
        for role, text in cfg["front"]:
            if role == "toc":
                self.blocks.append({"type": "toc", "text": "", "skip_translate": True})
            elif role.startswith("raw:"):
                self.blocks.append({"type": role[4:], "text": text, "skip_translate": True})
            else:
                self.push(role, text)
        cur = None

        def close(p):
            nonlocal cur
            if cur:
                self.push(cur["role"], self.join(cur["h"]), page=cur["page"], **({"numbered": True} if cur.get("num") else {}))
                head = cur["role"][0] == "h"
                cur = None
                if not head:
                    self.flush(p)
        mode = None
        for p in range(cfg["body"][0], cfg["body"][1] + 1):
            for ci, x in enumerate(cfg["col_x"][str(p % 2)]):
                y0 = cfg.get("col_y", {}).get(str(p), [[0, 999], [0, 999]])[ci]
                for ln in merge_rows(self.take(p, x - 4, y0[0], x + 232, y0[1])):
                    plain, font = ln["text"], ln["font"]
                    if any(re.search(z, plain) for z in cfg.get("ignore", [])):
                        continue
                    mk = "Dingbats" in ln["ps"][0]["font"]
                    red = font.startswith("Gotham")
                    num = re.match(r"^(\d+(?:\.\d+)*)\.?\s", plain)
                    head = red or ("Sans" in font and num and "." in num.group(1) and re.search("Bold|Medium", ln["ps"][0]["font"]))
                    if not head and cur and cur["role"][0] == "h" and re.search("Sans-(Bold|Medium)", font) and ln["x0"] > x + 8 and len(plain) < 40:
                        head = "more"
                    if head:
                        if cur and cur["role"][0] == "h" and (head == "more" or (red and not num)):
                            cur["h"].append(rich(ln))
                            continue
                        close(p)
                        role = "h2" if red else "h3" if num.group(1).count(".") == 1 else "h4"
                        cur = {"role": role, "h": [rich(ln)], "page": p}
                        mode = "staff" if "STAFF" in plain else None
                        continue
                    if cur and cur["role"][0] == "h":
                        close(p)
                        fresh = True
                    else:
                        fresh = cur is None
                    ind = ln["x0"] > x + 5
                    if mk:
                        close(p)
                        mode = "bul"
                        cur = {"role": "list_item", "h": [rich(ln)], "page": p}
                    elif mode is None and not ind and fresh and re.match(r"^1\.\s", plain) or mode == "num" and re.match(r"^\d\.\s", plain):
                        close(p)
                        mode = "num"
                        cur = {"role": "list_item", "h": [rich(ln)], "page": p, "num": True}
                    elif mode in ("num", "bul") and ind or cur and mode == "staff" and ind:
                        cur["h"].append(rich(ln))
                    elif fresh or (ind and mode != "staff") or mode in ("staff", "bul"):
                        close(p)
                        mode = mode if mode == "staff" else None
                        cur = {"role": "paragraph", "h": [rich(ln)], "page": p}
                    else:
                        cur["h"].append(rich(ln))
                if (p, ci) in inline:
                    close(p)
                    self.blocks += inline[(p, ci)]
            if not cur:
                self.flush(p)
        close(99)
        self.flush(99)
        r = cfg["refs"]
        self.push("h2", "References")
        self.refs(range(r["pages"][0], r["pages"][1] + 1), r["y"])
        for role, text in cfg.get("after_refs", []):
            self.push(role, text)
        for a in cfg["appendix"]:
            self.take(a["page"], 0, a["title"][0], 999, a["title"][1])
            self.push("h2", a["text"])
            self.blocks += self.table(a)
        return self.blocks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--job", default="ch_01")
    args = ap.parse_args()
    book = load_book(args.book)
    cfg = read_json(Path(book["_path"]).with_name("article.json"))
    doc = pymupdf.open(book_pdf(book))
    jd = get_job_dir(book, args.job)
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

    art = Article(doc, cfg, imgs)
    blocks = art.run()
    cache = {k: v for k, v in read_json(jd / "ocr_cache.json", {}).items() if k not in art.cache}
    write_json(jd / "ocr_cache.json", {**cache, **art.cache})
    names = [b["file"] for b in blocks if b["type"] == "image"]
    ocr_labels([imgs / n for n in names], 120)
    cache = read_json(jd / "ocr_cache.json", {})
    ids = (f"L{i:04d}" for i in count(1))
    for b in blocks:
        if b["type"] == "image":
            b["labels"] = region_labels(cfg["figure_regions"][b["file"]], cache[b["file"]], b["width"], lambda: next(ids))
            print(b["file"], len(b["labels"]), "labels")

    items = []
    for b in blocks:
        if b["type"] == "table":
            items += [q for c in b["cells"] for q in c["parts"] if not q.get("skip_translate")]
        elif b["type"] == "image":
            items += [q for q in b["labels"] if not q.get("skip_translate")]
        elif b.get("id") and not b.get("skip_translate"):
            items.append(b)
    glossary = load_glossary(book_glossaries(book))
    chunks, cur, n = [], [], 0
    for it in items:
        if cur and n + len(it["text"]) > cfg.get("chunk_chars", 7000):
            chunks.append(cur)
            cur, n = [], 0
        cur.append(it)
        n += len(it["text"])
    chunks.append(cur)
    for ci, part in enumerate(chunks, 1):
        write_json(tasks / f"text_chunk_{ci:02d}.json", {"chunk": ci, "matched_glossary": match_glossary("\n".join(x["text"] for x in part), glossary),
                                                         "items": [{"id": x["id"], "role": x["type"], "text": x["text"]} for x in part]})
    raw = "\n".join(p.get_text() for p in doc)
    write_json(jd / "new_terms_candidates.json", find_new_terms(raw, glossary))
    doc.save(jd / "source.pdf", garbage=4, deflate=True)
    left = [(p, round(q["x0"]), round(q["y0"]), q["text"]) for p, ls in art.lines.items() for q in ls
            if p >= cfg["body"][0] and id(q) not in art.used and q["font"] != "Arial_rm" and not any(re.search(z, q["text"]) for z in cfg.get("ignore", []))]
    write_json(jd / "prepare_report.json", {"unused_lines": left, "hyphen_joins": sorted(set(art.join.log))})
    write_json(jd / "structure.json", {"book": book["id"], "job": jd.name, "pages_1idx": list(range(1, len(doc) + 1)), "source_images": len(names),
                                       "translatable_count": len(items), "chunk_count": len(chunks), "blocks": blocks})
    print(f"PREPARED {jd.name}: {len(items)} items in {len(chunks)} chunks, {len(names)} figures, unused lines {len(left)}, roles={dict(Counter(b['type'] for b in blocks))}")


if __name__ == "__main__":
    main()
