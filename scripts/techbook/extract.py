import argparse
import io
import json
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image

MATH_FONT = re.compile(r"(?:^TeX-vect|^X-vect|-vect\d)|^(CM(?!U)|MSAM|MSBM|EU[FSR]|rtx|tx(sy|mi|ex)|px(sy|mi|ex)|ntx|STIX.*Math|CambriaMath|Symbol|MathJax|wasy|stmary|LASY|LM(Math|RomanMath))", re.I)
MONO_FONT = re.compile(r"mono|courier|txtt|cmtt|consol|code|menlo|typewriter|LucidaSans|inconsolata|zcoN", re.I)
BOLD = re.compile(r"bold|medi|black|heavy|semib|-bd|demi", re.I)
ITAL = re.compile(r"ital|obli|-it\b|slant", re.I)
CAPTION = re.compile(r"^(Figure|Table|Fig\.|Listing|Example|Algorithm)\s+[A-Z]?\d*[.\-–]?\d+")
BULLET = re.compile(r"^([•●■▪◦‣–\u2022\uf0b7\u25cf\u25aa\u25a0\u2219∙]|\(?\d{1,2}[.)]|\([a-z]\)|\[\d+\]|#[A-Z])(\s|$)")
PUA = re.compile(r"[\ue000-\uf8ff]")
LIGS = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\u00ad": "-", "\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u200b": ""}


def base(font):
    return font.split("+")[-1]


def clean(t):
    for a, b in LIGS.items():
        t = t.replace(a, b)
    return re.sub(r"[\x00-\x1f]", "", t)


def esc(t):
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def book_stats(doc, prof):
    sizes, lefts, rights = Counter(), {0: Counter(), 1: Counter()}, {0: Counter(), 1: Counter()}
    pages = range(prof["first"] - 1, prof["last"], ((prof["last"] - prof["first"]) // 80) | 1)
    dicts = []
    for i in pages:
        d = doc[i].get_text("dict")
        dicts.append((i, d))
        for b in d["blocks"]:
            for l in b.get("lines", []):
                for s in l["spans"]:
                    if not MONO_FONT.search(s["font"]):
                        sizes[round(s["size"], 1)] += len(s["text"])
    size = sizes.most_common(1)[0][0]
    for i, d in dicts:
        for b in d["blocks"]:
            for l in b.get("lines", []):
                if abs(l["spans"][0]["size"] - size) < 0.3 and sum(len(s["text"]) for s in l["spans"]) > 45:
                    lefts[i % 2][round(l["bbox"][0])] += 1
                    rights[i % 2][round(l["bbox"][2])] += 1
    cols = {}
    for k in (0, 1):
        cols[k] = (lefts[k].most_common(1)[0][0], rights[k].most_common(1)[0][0])
    return size, cols


def get_spans(page, prof):
    out = []
    mono = prof.get("mono_fonts")
    for b in page.get_text("dict", flags=pymupdf.TEXT_PRESERVE_LIGATURES | pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_CLIP | pymupdf.TEXT_MEDIABOX_CLIP)["blocks"]:
        for l in b.get("lines", []):
            if abs(l["dir"][0] - 1) > 0.01:
                continue
            for s in l["spans"]:
                if s["text"].strip() or s["text"]:
                    s["f"] = base(s["font"])
                    if mono and re.search(mono, s["f"]):
                        s["f"] = "Mono-" + s["f"]
                    if prof.get("softbox") and len(s["text"].strip()) == 1 and (PUA.search(s["text"]) or re.search(r"dingbat|wingding|symbol", s["f"], re.I)) and s["text"].strip() not in "→←×≥≤±≈":
                        s["text"] = "•"
                        s["f"] = "Bullet"
                    s["y"] = s["origin"][1]
                    out.append(s)
    return out


def build_rows(spans, size):
    spans = [s for s in spans if s["text"].strip()]
    plain = [s for s in spans if s["size"] >= DOWN[1] * size and not MATH_FONT.search(s["f"])]
    rest = [s for s in spans if s["size"] < DOWN[1] * size or MATH_FONT.search(s["f"])]
    rows = []
    for s in sorted(plain, key=lambda s: (s["y"], s["bbox"][0])):
        for r in reversed(rows[-6:]):
            if abs(r["y"] - s["y"]) <= 0.16 * size:
                r["spans"].append(s)
                break
        else:
            rows.append({"y": s["y"], "spans": [s], "rs": s["size"]})
    rest.sort(key=lambda s: s["bbox"][0])
    for _ in range(3):
        left = []
        for s in rest:
            best = None
            for r in rows:
                small = s["size"] < 0.86 * r["rs"]
                up, down = (0.95, 0.1) if "vect" in s["f"] else (0.75, DOWN[0]) if small else (0.24, 0.24)
                if r["y"] - up * r["rs"] <= s["y"] <= r["y"] + down * r["rs"]:
                    gap = min(max(s["bbox"][0] - t["bbox"][2], t["bbox"][0] - s["bbox"][2]) for t in r["spans"])
                    if gap < 0.6 * size and (best is None or abs(r["y"] - s["y"]) < abs(best["y"] - s["y"])):
                        best = r
            if best:
                best["spans"].append(s)
            else:
                left.append(s)
        rest = left
    for s in sorted(rest, key=lambda s: (s["y"], s["bbox"][0])):
        for r in reversed(rows[-8:]):
            if r.get("rest") and abs(r["y"] - s["y"]) <= 0.16 * size:
                r["spans"].append(s)
                break
        else:
            rows.append({"y": s["y"], "spans": [s], "rs": s["size"], "rest": True})
    final = []
    for r in rows:
        r["spans"].sort(key=lambda s: s["bbox"][0])
        cur = [r["spans"][0]]
        for s in r["spans"][1:]:
            if s["bbox"][0] - max(t["bbox"][2] for t in cur) > 2.6 * size:
                final.append({"y": r["y"], "spans": cur, "split": True})
                cur = [s]
            else:
                cur.append(s)
        final.append({"y": r["y"], "spans": cur, "split": len(cur) != len(r["spans"])})
    for r in final:
        ss = r["spans"]
        r["x0"], r["x1"] = min(s["bbox"][0] for s in ss), max(s["bbox"][2] for s in ss)
        w = Counter()
        for s in ss:
            w[round(s["size"], 1)] += len(s["text"].strip()) * (0.01 if MONO_FONT.search(s["f"]) else 1)
        r["size"] = w.most_common(1)[0][0]
        r["top"], r["bot"] = r["y"] - 0.78 * r["size"], r["y"] + 0.27 * r["size"]
        r["text"] = joined(ss, r["size"])
        r["mono"] = sum(len(s["text"].strip()) for s in ss if MONO_FONT.search(s["f"])) / max(1, sum(len(s["text"].strip()) for s in ss))
        r["text"] = "" if r["text"] in ("CHAPTER", "PART") else r["text"]
        r["cap"] = bool(CAPTION.match(r["text"])) and (r["size"] < 0.96 * size or bool(BOLD.search(ss[0]["f"])) or bool(ITAL.search(ss[0]["f"])))
        r["bold"] = all(BOLD.search(s["f"]) for s in ss if s["text"].strip())
    final.sort(key=lambda r: (r["y"], r["x0"]))
    return final


def joined(spans, size):
    out, x = "", None
    for s in spans:
        t = clean(s["text"])
        if x is not None and s["bbox"][0] - x > 0.12 * size and out[-1:] != " " and t[:1] != " ":
            out += " "
        out += t
        x = s["bbox"][2]
    return re.sub(r" {2,}", " ", out).strip()


def tokens(row, body_y):
    toks, x = [], None
    vec = [s["bbox"] for s in row["spans"] if "vect" in s["f"]]
    for s in row["spans"]:
        t = clean(s["text"])
        if x is not None and s["bbox"][0] - x > 0.12 * row["size"] and t[:1] != " " and toks[-1]["t"][-1:] != " ":
            t = " " + t
        x = s["bbox"][2]
        small = s["size"] < 0.82 * row["size"] and abs(s["y"] - body_y) > 0.08 * row["size"]
        math = any(min(s["bbox"][2], v[2]) - max(s["bbox"][0], v[0]) > 0.5 * (s["bbox"][2] - s["bbox"][0]) for v in vec) or bool(MATH_FONT.search(s["f"])) or bool(PUA.search(s["text"])) or "\ufffd" in s["text"] or bool(re.search(r"[\u0370-\u03ff\u2200-\u22ff\U0001d400-\U0001d7ff\u0300-\u036f]", t))
        if small and re.fullmatch(r"\s*[\d,*†‡]+\s*", t) and not math and s["y"] < body_y:
            kind = "sup"
        elif math or small:
            kind = "math"
        elif MONO_FONT.search(s["f"]):
            kind = "code"
        elif BOLD.search(s["f"]) and ITAL.search(s["f"]):
            kind = "bi"
        elif BOLD.search(s["f"]):
            kind = "b"
        elif ITAL.search(s["f"]):
            kind = "i"
        else:
            kind = "t"
        toks.append({"k": kind, "t": t, "s": [s]})
    split = []
    for tk in toks:
        if tk["k"] in ("t", "i", "b", "bi") and split and split[-1]["k"] == tk["k"]:
            split[-1]["t"] += tk["t"]
            split[-1]["s"] += tk["s"]
        else:
            split.append(tk)
    return split


def absorb(toks):
    n = len(toks)
    for i, tk in enumerate(toks):
        if tk["k"] == "sup":
            prev = toks[i - 1] if i else None
            if prev and (prev["k"] == "math" or (prev["k"] in ("i", "bi") and len(prev["t"].split()[-1:] or [""]) and len((prev["t"].split() or [""])[-1]) == 1)):
                tk["k"] = "math"
    changed = True
    while changed:
        changed = False
        for i, tk in enumerate(toks):
            if tk["k"] == "math" or tk["k"] in ("code", "sup"):
                continue
            near = (i and toks[i - 1]["k"] == "math") or (i + 1 < n and toks[i + 1]["k"] == "math")
            both = i and i + 1 < n and toks[i - 1]["k"] == "math" and toks[i + 1]["k"] == "math"
            words = re.findall(r"[A-Za-z]{3,}", tk["t"])
            if tk["k"] in ("i", "b", "bi") and near and not words and len(tk["t"].strip()) <= 4:
                tk["k"] = "math"
                changed = True
            elif tk["k"] == "t" and both and not re.search(r"[A-Za-z]{2,}", tk["t"]) and len(tk["t"].strip()) <= 7 and not re.search(r"[.;]\s|,\s+$", tk["t"]):
                tk["k"] = "math"
                changed = True
    return toks


def add_icons(row, gray, scale):
    ss = row["spans"]
    out, x = [], None
    for s in ss:
        if x is not None:
            gap = s["bbox"][0] - x
            if gap > 0.42 * row["size"]:
                y0, y1 = int((row["y"] - 0.85 * row["size"]) * scale), int((row["y"] + 0.22 * row["size"]) * scale)
                a, b = int((x + 0.7) * scale), int((s["bbox"][0] - 0.7) * scale)
                z = gray[max(0, y0):y1, a:b] < 150
                if z.size and z.any(axis=1).sum() >= 4 * scale / 2 and z.sum() > 8:
                    xs = np.where(z.any(axis=0))[0]
                    g0, g1 = (a + xs[0]) / scale - 0.4, (a + xs[-1] + 1) / scale + 0.4
                    out.append({"text": "\ue000", "f": "Icon", "font": "Icon", "size": row["size"], "bbox": (g0, row["y"] - row["size"], g1, row["y"]), "origin": (g0, row["y"]), "y": row["y"], "color": 0, "flags": 0})
        out.append(s)
        x = max(x or 0, s["bbox"][2])
    row["spans"] = out


def row_text(row, page, media, prefix, counter):
    big = [s for s in row["spans"] if s["size"] >= 0.82 * row["size"]] or row["spans"]
    ys = Counter(round(s["y"], 1) for s in big)
    by = ys.most_common(1)[0][0]
    toks = absorb(tokens(row, by))
    out, run, prev_x1 = [], [], None
    math_chars = 0

    def flush():
        nonlocal math_chars
        if not run:
            return ""
        sp = [s for tk in run for s in tk["s"]]
        raw = "".join(tk["t"] for tk in run)
        math_chars += len(raw.strip())
        plain = raw.strip()
        run.clear()
        if re.fullmatch(r"[·•→←×≥≤±=<>+…≈]", plain) and not PUA.search("".join(s["text"] for s in sp)):
            return (" " if raw[:1] == " " else "") + esc(plain) + (" " if raw[-1:] == " " else "")
        x0 = min(s["bbox"][0] for s in sp if s["text"].strip())
        x1 = max(s["bbox"][2] for s in sp if s["text"].strip())
        lead = re.match(r"\s*", sp[0]["text"]).group()
        if lead and len(sp[0]["text"]) > len(lead):
            x0 += 0.22 * sp[0]["size"]
        top = min(s["y"] - 0.86 * s["size"] for s in sp)
        bot = max(s["y"] + 0.3 * s["size"] for s in sp)
        if any(c in raw for c in "̂ˆ˜¯"):
            top -= 0.15 * row["size"]
        rect = pymupdf.Rect(x0 - 0.4, top, x1 + 0.6, bot)
        if all(s["f"] == "Icon" for s in sp):
            name = f"{prefix}i{counter[1]}"
            counter[1] += 1
        else:
            name = f"{prefix}m{counter[0]}"
            counter[0] += 1
        pix = page.get_pixmap(clip=rect, dpi=360, colorspace=pymupdf.csGRAY)
        im = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        im.quantize(16).save(media / f"{name}.png", optimize=True)
        row_media[name] = {"w": round(rect.width, 2), "h": round(rect.height, 2), "d": round(rect.y1 - by, 2), "s": row["size"], "raw": plain}
        return (" " if raw[:1] == " " else "") + f"⟦{name}⟧" + (" " if raw[-1:] == " " else "")

    row_media = row.setdefault("media", {})
    for tk in toks:
        x0 = tk["s"][0]["bbox"][0]
        gap = prev_x1 is not None and x0 - prev_x1 > 0.12 * row["size"]
        if tk["k"] == "math":
            if gap and run and run[-1]["t"][-1:] != " " and tk["t"][:1] != " ":
                run[-1]["t"] += " "
            elif gap and not run and out and out[-1][-1:] != " ":
                out.append(" ")
            run.append(tk)
        else:
            was = bool(run)
            m = flush()
            if m:
                out.append(m)
            t = esc(tk["t"])
            if gap and (was or out) and (out and out[-1][-1:] != " ") and t[:1] != " ":
                out.append(" ")
            tag = {"i": "i", "b": "b", "code": "code", "sup": "sup"}.get(tk["k"])
            core = t.strip()
            if tag and core:
                l, r_ = t[: len(t) - len(t.lstrip())], t[len(t.rstrip()):]
                t = f"{l}<{tag}>{core}</{tag}>{r_}"
            elif tk["k"] == "bi" and core:
                t = t.replace(core, f"<b><i>{core}</i></b>", 1)
            out.append(t)
        prev_x1 = max(s["bbox"][2] for s in tk["s"])
    m = flush()
    if m:
        out.append(m)
    row["mathfrac"] = math_chars / max(1, len(row["text"]))
    return re.sub(r" {2,}", " ", "".join(out)).strip()


def boxes(page, x0, x1, prof):
    regs, vert, cells = [], [], {}
    w = x1 - x0
    for d in page.get_drawings():
        r = d["rect"]
        fill = d.get("fill")
        if fill and d["type"] in ("f", "fs") and min(fill) < 0.985 and r.height > 9 and r.width > 0.3 * w and r.height < 0.97 * page.rect.height:
            if fill == (0, 0, 0) and r.height < 14:
                continue
            regs.append((r.y0, r.y1, r.x0, r.x1, "fill"))
        elif fill and d["type"] in ("f", "fs") and min(fill) < 0.985 and max(fill) > 0.1 and r.height > 9 and r.width > 12 and r.height < 60:
            cells.setdefault((round(r.y0), round(r.y1), tuple(round(f, 2) for f in fill)), []).append(r)
        elif d["type"] in ("s", "fs"):
            if r.width < 1.5 and r.height > 14:
                vert.append(r)
            elif r.width > 0.5 * w and r.height > 14 and len(d["items"]) <= 4 and any(it[0] == "re" for it in d["items"]):
                regs.append((r.y0, r.y1, r.x0, r.x1, "frame"))
    for (ya, yb, _), rs in cells.items():
        l, r = min(q.x0 for q in rs), max(q.x1 for q in rs)
        if len(rs) > 1 and r - l > 0.3 * w:
            regs.append((ya, yb, l, r, "table"))
    for a in vert:
        for b in vert:
            if b.x0 - a.x0 > 0.5 * w and abs(a.y0 - b.y0) < 3 and abs(a.y1 - b.y1) < 3:
                regs.append((a.y0, a.y1, a.x0, b.x0, "frame"))
    if prof.get("softbox"):
        mids = {}
        for d in page.get_drawings():
            r = d["rect"]
            if r.width < 2 and r.height > 8 and x0 + 0.12 * w < r.x0 < x0 + 0.88 * w:
                mids.setdefault(round(r.x0), []).append((r.y0, r.y1))
        for v in mids.values():
            v.sort()
            run = list(v[0])
            for a, b in v[1:] + [(1e9, 1e9)]:
                if a <= run[1] + 3:
                    run[1] = max(run[1], b)
                else:
                    if run[1] - run[0] > 60:
                        regs.append((run[0], run[1], x0 - 4, x1 + 4, "table"))
                    run = [a, b]
    for im in page.get_image_info():
        r = pymupdf.Rect(im["bbox"])
        if r.height > 14 and r.width > 14 and r.height < 0.97 * page.rect.height:
            regs.append((r.y0, r.y1, r.x0, r.x1, "image"))
    return regs


NEAR = [30]
DOWN = [0.56, 0.78]


def is_prose(r, x0, x1, size, prev):
    if r["split"] and not r["cap"]:
        return False
    if r["cap"]:
        r["incap"] = True
        return True
    if r["mono"] > 0.65:
        return False
    if r["size"] < 0.7 * size:
        return False
    if r["cap"]:
        return True
    if prev and prev.get("incap") and abs(r["size"] - prev["size"]) < 0.3 and 0 < r["y"] - prev["y"] < 1.8 * r["size"] and r["bold"] == prev["bold"]:
        r["incap"] = True
        return True
    if BULLET.match(r["text"]) and -24 <= r["x0"] - x0 <= 75 and re.search(r"[A-Za-z]{2,}", r["text"]) and r["mono"] < 0.5:
        return True
    if prev and prev["prose"] and BULLET.match(prev["text"]) and 3 < r["x0"] - prev["x0"] < 30 and 0 < r["y"] - prev["y"] < 1.75 * size and re.search(r"[A-Za-z]{2,}", r["text"]):
        return True
    if NEAR[1:] and prev and prev["prose"] and abs(r["size"] - prev["size"]) < 0.3 and len(r["text"]) < 15 and abs(r["x0"] - x0) < 4 and prev["x1"] > x0 + 0.6 * (x1 - x0) and 0 < r["y"] - prev["y"] < 1.7 * size and not re.search(r"[.:?!]$", prev["text"]):
        return True
    if prev and prev["prose"] and abs(r["size"] - prev["size"]) < 0.3 and 0 < r["y"] - prev["y"] < 1.4 * size and (prev["x1"] > x1 - 25 or not re.search(r"[.:?!]$", prev["text"])) and abs(r["x0"] - (prev["x0"] if prev["x0"] < x0 + 10 else x0)) < 3 and r["x1"] - r["x0"] < 0.7 * (x1 - x0) and re.search(r"[A-Za-z]", r["text"]):
        return True
    letters = len(re.findall(r"[A-Za-z]", r["text"]))
    if letters < 0.45 * len(r["text"].replace(" ", "")) and not re.match(r"^\d+(\.\d+)*\s+\S", r["text"]):
        return False
    if not re.search(r"[A-Za-z]{2,}", r["text"]):
        return False
    near = -4 <= r["x0"] - x0 <= NEAR[0]
    cont = prev and prev["prose"] and abs(prev["x0"] - r["x0"]) < 3 and 0 < r["y"] - prev["y"] < 2.0 * size
    wide = r["x1"] - r["x0"] > 0.55 * (x1 - x0)
    mathy = sum(len(s["text"].strip()) for s in r["spans"] if MATH_FONT.search(s["f"]) or (s["size"] < 0.75 * r["size"] and len(s["text"].strip()) < 3)) / max(1, len(r["text"].replace(" ", "")))
    if mathy > 0.3 and not cont:
        return False
    if mathy > 0.55:
        return False
    if r["size"] > 1.15 * size:
        return r["x0"] < x0 + 0.75 * (x1 - x0)
    words = len(re.findall(r"[A-Za-z]{2,}", r["text"]))
    return bool(near or cont or (wide and words > 5))


def do_page(args):
    pdf, pno, prof, size, cols, outdir = args
    media = Path(outdir) / "media"
    doc = pymupdf.open(pdf)
    page = doc[pno]
    x0, x1 = cols[pno % 2]
    DOWN[:] = [prof.get("subdown", 0.56), prof.get("smallmax", 0.78)]
    NEAR[:] = [prof.get("near", 30)] + ([1] if prof.get("softbox") else [])
    H = page.rect.height
    regs = boxes(page, x0, x1, prof)
    wide = sum(1 for g in page.get_drawings() if g["rect"].width > 25 and g["rect"].height < page.rect.height * 0.9)
    if prof.get("softbox") and wide > 3:
        for t in page.find_tables(strategy="lines").tables:
            if t.col_count >= 2 and t.row_count >= 2 and len(re.findall(r"\w+", page.get_text(clip=t.bbox))) > 5:
                regs.append((t.bbox[1], t.bbox[3], t.bbox[0], t.bbox[2], "table"))
    allspans = get_spans(page, prof)
    huge = [s for s in allspans if s["size"] > prof.get("huge", 36) and re.fullmatch(r"\s*([A-Z]|\d+)\s*", s["text"])]
    chap = huge[0]["text"].strip() if huge else None
    rows = build_rows([s for s in allspans if s not in huge], size)
    prefix = f"{pno + 1}"
    counter = [0, 0]
    pre = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY)
    gray = np.frombuffer(pre.samples, np.uint8).reshape(pre.height, pre.width)
    kept, notes, masked = [], [], [r for r in rows if not r["text"]]
    rows = [r for r in rows if r["text"]]
    prev = None
    for r in rows:
        if r["bot"] < prof["top"] or r["top"] > prof["bottom"]:
            masked.append(r)
            continue
        if prof.get("notes") and r["x1"] < x0 - 3 and r["size"] < 0.8 * size and r["bold"] and r["spans"][0]["color"] == prof["note_color"]:
            masked.append(r)
            notes.append(r)
            continue
        if prof.get("skip") and re.search(prof["skip"], r["text"]):
            masked.append(r)
            continue
        c = (r["top"] + r["bot"]) / 2
        inside = [g for g in regs if g[0] - 1 <= c <= g[1] + 1 and g[2] - 3 <= (r["x0"] + r["x1"]) / 2 <= g[3] + 3]
        r["prose"] = is_prose(r, x0, x1, size, prev)
        if prof.get("prose_fonts") and r["prose"]:
            good = sum(len(s["text"]) for s in r["spans"] if re.search(prof["prose_fonts"], s["f"]) or MONO_FONT.search(s["f"]))
            r["prose"] = good > 0.6 * sum(len(s["text"]) for s in r["spans"])
        cap = r["cap"]
        if inside and not cap and not (r.get("incap") and prev and prev.get("incap") and r["y"] - prev["y"] < 1.75 * r["size"]):
            soft = prof.get("softbox") and all(g[4] in ("fill", "frame") for g in inside)
            if not soft:
                r["prose"] = False
        if prof.get("codetext") and not r["prose"] and (not inside or re.search(r"https?://|^www\.", r["text"])) and r["mono"] > 0.65 and prev and prev["prose"] and 0 < r["y"] - prev["y"] < 1.7 * size and abs(r["x0"] - prev["x0"]) < 3 and not re.search(r"[.:;?!]$", prev["text"]) and prev["x1"] > x0 + 0.6 * (x1 - x0):
            r["prose"] = True
        r["code"] = (not r["prose"]) and r["mono"] > 0.65 and prof.get("codetext") and not [g for g in inside if g[4] in ("image", "table")]
        if r["code"] and prof.get("code_fonts") and not all(re.search(prof["code_fonts"], f"{s['f']}@{s['size']:.1f}") for s in r["spans"] if s["text"].strip()):
            r["code"] = False
        kept.append(r)
        prev = r
    if prof.get("anno_fonts"):
        for i, r in enumerate(kept):
            if not all(re.search(prof["anno_fonts"], s["f"]) for s in r["spans"] if s["text"].strip()):
                continue
            nx = next((q for q in kept[i + 1:] if q["cap"] or q["code"] or (q["prose"] and not re.search(prof["anno_fonts"], q["spans"][0]["f"]))), None)
            if nx and nx["cap"] and nx["text"].startswith("Figure"):
                r["prose"] = False
    for q in kept:
        if not q["prose"] and not q["code"] and q["x1"] - q["x0"] > 6:
            for r in kept:
                if r["prose"] and not r["cap"] and abs(r["y"] - q["y"]) < 0.62 * size and r["x0"] - 2 < q["x0"] and q["x1"] < r["x1"] + 2:
                    r["prose"] = False
    for q in kept:
        same = [r for r in kept if abs(r["y"] - q["y"]) < 0.3 * size]
        if len(same) > 1 and any(not r["prose"] for r in same) and not any(r["cap"] for r in same):
            if q["prose"] and q["x1"] - q["x0"] < 0.75 * (x1 - x0):
                q["prose"] = False
    for i, r in enumerate(kept):
        if r["prose"]:
            if prof.get("softbox"):
                add_icons(r, gray, 2)
            r["html"] = row_text(r, page, media, prefix, counter)
            if r["mathfrac"] > 0.6 and not (i and kept[i - 1]["prose"]):
                r["prose"] = False
    scale = 2
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB)
    img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
    ink = (img.min(axis=2) < 238)
    if prof.get("softbox"):
        for g in regs:
            if g[4] == "frame":
                a0, a1, b0, b1 = (max(0, int(v * scale)) for v in g[:4])
                for sl in ((slice(max(0, a0 - 3), a0 + 4), slice(b0, b1)), (slice(max(0, a1 - 3), a1 + 4), slice(b0, b1)), (slice(a0, a1), slice(max(0, b0 - 3), b0 + 4)), (slice(a0, a1), slice(max(0, b1 - 3), b1 + 4))):
                    ink[sl] = False
            if g[4] == "fill":
                a = img[max(0, int(g[0] * scale)):int(g[1] * scale), max(0, int(g[2] * scale)):int(g[3] * scale)]
                if a.size:
                    q = (a.reshape(-1, 3) // 4)
                    vals, cnt = np.unique(q, axis=0, return_counts=True)
                    bg = vals[cnt.argmax()] * 4 + 2
                    same = (np.abs(a.astype(int) - bg).max(axis=2) < 9)
                    ink[max(0, int(g[0] * scale)):int(g[1] * scale), max(0, int(g[2] * scale)):int(g[3] * scale)] &= ~same
    ink = ink.copy()
    if prof.get("softbox"):
        for g in page.get_drawings():
            q = g["rect"]
            if q.width < 6 and q.height > 14 and any(h[4] == "fill" and abs(h[2] - q.x0) < 8 and h[0] - 4 < q.y0 and q.y1 < h[1] + 4 for h in regs):
                ink[max(0, int(q.y0 * scale) - 2):int(q.y1 * scale) + 3, max(0, int(q.x0 * scale) - 4):int(q.x1 * scale) + 5] = False
    ink[: int(prof["top"] * scale)] = False
    ink[int(prof["bottom"] * scale):] = False
    if huge and prof.get("chapter_rule"):
        tx = min([r["x0"] for r in kept if r["size"] > 2 * size] or [x0])
        ink[: int((huge[0]["bbox"][3] + 4) * scale), : int((tx - 2) * scale)] = False
        ink[: int((huge[0]["y"] + 8) * scale)] = False
    for s in huge:
        ink[int(s["bbox"][1] * scale):int(s["bbox"][3] * scale), int(s["bbox"][0] * scale) - 2:int(s["bbox"][2] * scale) + 2] = False
    for r in masked + [r for r in kept if r["prose"] or r["code"]]:
        t = min(s["y"] - 0.95 * s["size"] for s in r["spans"])
        b = max(s["y"] + 0.33 * s["size"] for s in r["spans"])
        ink[max(0, int(t * scale)):int(b * scale) + 1, max(0, int((r["x0"] - 3) * scale)):int((r["x1"] + 3) * scale) + 1] = False
    for r in kept:
        if not prof.get("softbox") or not (r["prose"] or r["code"]):
            continue
        t0, t1 = int((r["y"] - 1.0 * size) * scale), int((r["y"] + 0.4 * size) * scale)
        if r["prose"]:
            l0, l1 = int(max(0, r["x0"] - 34) * scale), int((r["x0"] - 3) * scale)
        else:
            l0, l1 = int((r["x1"] + 3.5) * scale), int((r["x1"] + 95) * scale)
        z = ink[t0:t1, l0:l1]
        if z.size == 0 or not z.any():
            continue
        ys, xs = np.where(z)
        w_, h_ = (xs.max() - xs.min() + 1) / scale, (ys.max() - ys.min() + 1) / scale
        if w_ > 18 or h_ > 18 or w_ < 1.5 or h_ < 1.5 or xs.min() == 0 and l0 > 0 and ink[t0:t1, l0 - 1].any():
            continue
        if r["prose"] and (ink[max(0, t0 - 5):max(0, t0 - 1), l0:l1].any() or ink[t1 + 1:t1 + 5, l0:l1].any()):
            continue
        bx = pymupdf.Rect(l0 / scale + xs.min() / scale - 0.5, t0 / scale + ys.min() / scale - 0.5, l0 / scale + (xs.max() + 1) / scale + 0.5, t0 / scale + (ys.max() + 1) / scale + 0.5)
        ink[t0:t1, l0:l1] = False
        if r["prose"] and w_ < 7:
            r["html"], r["text"], r["bul"] = "• " + r["html"], "• " + r["text"], True
            continue
        name = f"{prefix}m{counter[0]}"
        counter[0] += 1
        q = page.get_pixmap(clip=bx, dpi=360, colorspace=pymupdf.csRGB)
        Image.frombytes("RGB", (q.width, q.height), q.samples).quantize(32).save(media / f"{name}.png", optimize=True)
        r.setdefault("media", {})[name] = {"w": round(bx.width, 2), "h": round(bx.height, 2), "d": round(bx.y1 - r["y"], 2), "s": r["size"], "raw": ""}
        if r["prose"]:
            r["html"], r["bul"] = f"⟦{name}⟧ " + r["html"], True
        else:
            r["mark"] = f" ⟦{name}⟧"
    items = []
    prose = [r for r in kept if r["prose"] or r["code"]]
    edges = [prof["top"]] + sorted(r["y"] + 0.05 * r["size"] for r in prose) + [prof["bottom"]]
    bands = []
    for a, b in zip(edges, edges[1:]):
        sub = ink[int(a * scale):int(b * scale)]
        if sub.size == 0:
            continue
        ys = np.where(sub.sum(axis=1) > 0)[0]
        if len(ys) == 0:
            continue
        bands.append([a + ys[0] / scale, a + (ys[-1] + 1) / scale])
    merged = []
    for b in bands:
        if merged and b[0] - merged[-1][1] < 4:
            between = [r for r in prose if merged[-1][1] - 2 < r["y"] < b[0] + 2 and r["x1"] - r["x0"] > 0.7 * (x1 - x0)]
            if not between or b[0] - merged[-1][1] < 0.6:
                merged[-1][1] = b[1]
                continue
        merged.append(b)
    n = 0
    for a, b in merged:
        sub = ink[int(a * scale):int(b * scale) + 1]
        xs = np.where(sub.sum(axis=0) > 0)[0]
        if len(xs) == 0:
            continue
        cx0, cx1 = xs[0] / scale, (xs[-1] + 1) / scale
        if prof.get("softbox") and cx1 - cx0 < 9 and b - a > 12:
            continue
        if (b - a) < 5 and int(sub.sum()) < 0.9 * (cx1 - cx0) * scale * 6 and (b - a) < 3.2:
            continue
        if int(sub.sum()) < 14:
            continue
        clip = pymupdf.Rect(max(0, cx0 - 2), a - 1.5, min(page.rect.width, cx1 + 2), b + 1.5)
        if prof.get("softbox") and b - a < 32 and cx1 - cx0 > 0.6 * (x1 - x0) and not any(a - 3 <= r["y"] <= b + 3 for r in kept if not r["prose"] and not r["code"]):
            continue
        name = f"{prefix}c{n}"
        n += 1
        p2 = page.get_pixmap(clip=clip, dpi=260, colorspace=pymupdf.csRGB)
        im = Image.frombytes("RGB", (p2.width, p2.height), p2.samples)
        ov = [r for r in prose if r["top"] < clip.y1 and r["bot"] > clip.y0 and r["x0"] < clip.x1 and r["x1"] > clip.x0]
        k = 260 / 72
        for r in ov:
            box = [int((r["x0"] - 1 - clip.x0) * k), int((min(s["y"] - 0.9 * s["size"] for s in r["spans"]) - clip.y0) * k), int((r["x1"] + 1 - clip.x0) * k), int((r["bot"] - clip.y0) * k)]
            box = [max(0, box[0]), max(0, box[1]), min(im.width, box[2]), min(im.height, box[3])]
            if box[2] > box[0] and box[3] > box[1]:
                im.paste((255, 255, 255), box)
        photo = len(im.resize((200, 200)).getcolors(40000) or range(40000)) > 9000
        if photo:
            im.save(media / f"{name}.jpg", quality=88)
            fn = f"{name}.jpg"
        else:
            im.quantize(128, dither=0).save(media / f"{name}.png", optimize=True)
            fn = f"{name}.png"
        txt = " ".join(r["text"] for r in kept if not r["prose"] and not r["code"] and clip.y0 <= r["y"] <= clip.y1 + 2)
        items.append({"t": "crop", "file": fn, "y": a, "y1": b, "x": clip.x0 - x0, "w": round(clip.width, 1), "h": round(clip.height, 1), "text": txt, "page": pno + 1})
    for r in prose:
        base_item = {"y": r["y"], "x0": round(r["x0"] - x0, 1), "x1": round(r["x1"] - x1, 1), "size": r["size"], "page": pno + 1}
        if r["code"]:
            cw = np.median([(s["bbox"][2] - s["bbox"][0]) / max(1, len(s["text"])) for s in r["spans"] if s["text"].strip()])
            line, first = "", r["x0"]
            for s in r["spans"]:
                col = round((s["bbox"][0] - first) / cw)
                line += " " * max(0, col - len(line)) + clean(s["text"])
            items.append({**base_item, "t": "code", "cw": round(float(cw), 2), "text": line.rstrip() + r.get("mark", ""), "media": r.get("media", {})})
        else:
            items.append({**base_item, "t": "row", "html": r["html"], "bold": r["bold"], "cap": r["cap"], "bul": r.get("bul", False), "media": r.get("media", {}), "text": r["text"], "color": r["spans"][-1]["color"]})
    items.sort(key=lambda t: t["y"] if t["t"] != "crop" else t["y"] + 1)
    notes_out = []
    for r in notes:
        t = r["text"]
        if notes_out and r["y"] - notes_out[-1]["yl"] < 9:
            notes_out[-1]["text"] += " " + t
            notes_out[-1]["yl"] = r["y"]
        else:
            notes_out.append({"y": r["y"], "yl": r["y"], "text": t})
    return pno, items, notes_out, chap


def norm(t):
    t = re.sub(r"^\s*(chapter|appendix)\s+\w+\s*[.:—-]", "", t.lower())
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"^\s*[a-z]?\d+(\.\d+)*\.?\s", "", t))


def toc_map(doc, prof):
    m = {}
    for lv, t, p in doc.get_toc():
        for q in (p, p + 1):
            m.setdefault(q, []).append((norm(t), min(lv + prof.get("toc_shift", 0), 3)))
    return m


def heading_level(it, size, prof):
    t = it["text"]
    if prof.get("toc") is not None:
        n = norm(t)
        if it["size"] < 1.04 * size and not it["bold"] and not prof.get("weak_heads"):
            return 0
        for title, lv in prof["toc"].get(it["page"], []):
            if len(n) > 3 and (title == n or (len(n) > 7 and (title.startswith(n) or title.endswith(n)))):
                return max(1, lv)
        if prof.get("toc_only"):
            return 3 if it["size"] > 1.12 * size and len(n) > 3 else 0
    if prof.get("bold_h3") and it["size"] < 1.05 * size and it["bold"] and not it["cap"] and not it["bul"] and 0.97 * size < it["size"] and len(t.split()) > 2 and it["x0"] < 5 and not t.endswith((".", ":")):
        return 3
    for lo, lv in prof.get("sizes", []):
        if it["size"] >= lo:
            return lv
    if prof.get("sizes"):
        return 0
    if t in prof.get("h2_names", []) and it["size"] > 1.3 * size:
        return 2
    if it["size"] > 1.55 * size:
        return 2 if re.match(r"^[A-Z\d]+\.\d+\s", t) else (2 if prof.get("plain_h2") else 1)
    if it["size"] > 1.12 * size:
        return 3
    if it["bold"] and re.match(r"^\d+\.\d+\.\d+\s", t):
        return 3
    return 0


def join_html(a, b):
    m = re.search(r"([A-Za-z]{2,})-(</\w+>)?$", a)
    if m and re.match(r"(<\w+>)?[a-z]", b):
        k = a.rfind("-")
        tail = a[k + 1:]
        mt = re.match(r"^<(\w+)>", b)
        if tail and mt and tail == f"</{mt.group(1)}>":
            return a[:k] + "\u2010" + b[mt.end():]
        return a[:k] + "\u2010" + tail + b
    mt, me = re.match(r"^<(\w+)>", b), re.search(r"</(\w+)>$", a)
    if mt and me and mt.group(1) == me.group(1) and mt.group(1) in ("b", "i", "code"):
        return a[: me.start()] + " " + b[mt.end():]
    return a + " " + b


def assemble(pages, size, cols, prof):
    blocks, cur, hyph = [], None, 0
    col_w = cols[0][1] - cols[0][0]

    def close():
        nonlocal cur
        cur = None

    for pno, items, notes, chap in pages:
        prev = None
        fresh = True
        blocks.append({"t": "page", "n": pno + 1, "chap": chap})
        page_start = len(blocks)
        for it in items:
            if it["t"] == "crop":
                blocks.append(it)
                prev = None if prev is None else {**prev, "crop": True}
                continue
            if it["t"] == "code":
                if blocks[-1]["t"] == "code" and blocks[-1]["page"] == it["page"] and it["y"] - blocks[-1]["ly"] < 3.7 * size:
                    b = blocks[-1]
                    if it["y"] - b["ly"] > 1.75 * b.get("pitch", size * 1.2):
                        b["lines"].append([0, ""])
                    b["lines"].append([it["x0"], it["text"]])
                    b["media"].update(it["media"])
                    b["ly"] = it["y"]
                else:
                    blocks.append({"t": "code", "lines": [[it["x0"], it["text"]]], "cw": it["cw"], "media": dict(it["media"]), "ly": it["y"], "page": it["page"]})
                prev = it
                close()
                continue
            lvl = heading_level(it, size, prof)
            cap = it["cap"]
            if cur is not None and cur["kind"] == "cap" and prev and prev["t"] == "row" and it["y"] - prev["y"] < 1.5 * it["size"] and abs(it["size"] - prev["size"]) < 0.35:
                lvl = 0
            exer = re.match(r"^<b>[A-Z\d]+\.\d+</b>\s", it["html"]) and it["size"] <= 1.05 * size
            bul = BULLET.match(it["text"]) or it["bul"] or exer
            cont = False
            jump = fresh or bool(prev and prev.get("crop"))
            capgap = False
            incap = cur is not None and cur["kind"] == "cap" and prev and prev["t"] == "row" and not cap and 0 < it["y"] - prev["y"] < 1.75 * it["size"] and abs(cur["size"] - it["size"]) < 0.35 and it["bold"] == cur["lastbold"]
            if cur is not None and not incap and abs(it["size"] - size) < 0.35 and (cur["kind"] == "cap" or (jump and cur["size"] < 0.93 * size)):
                for q in reversed(blocks[-14:]):
                    if q["t"] == "text" and q["kind"] in ("p", "li") and abs(q["size"] - size) < 0.35:
                        cur, jump, capgap = q, True, True
                        break
            if cur is not None:
                b = cur
                same = abs(b["size"] - it["size"]) < 0.35
                end = re.search(r"[.!?:][)”’\"\]]*\s*$", b["text"])
                low = re.match(r"(<\w+>)?[a-z]", it["html"]) and not re.match(r"<code>", it["html"])
                if jump:
                    base_ok = same and not end and not lvl and not b["lvl"] and not cap and not bul and b["kind"] in ("p", "li")
                    if fresh:
                        cont = base_ok and (low or it["x0"] < 6 or abs(it["x0"] - b["xl"]) < 6 or b["kind"] == "li") and not (it["bold"] and not b["boldall"])
                        if blocks[-1]["t"] == "crop" and not any(q["t"] == "text" and q["kind"] == "cap" for q in blocks[-6:]):
                            cont = False
                    else:
                        cont = base_ok and low and capgap
                elif prev and prev["t"] == "row":
                    dy = it["y"] - prev["y"]
                    if dy <= 0:
                        dy = size * 1.2 if not bul else 99
                    if b["lvl"]:
                        cont = same and dy < 1.6 * it["size"] and (bool(lvl) or (it["bold"] and b["boldall"] and prev["x1"] > -0.3 * col_w and not cap and not bul))
                    else:
                        pitch = prof.get("pitch", 1.2) * it["size"]
                        indent = it["x0"] - prev["x0"]
                        brk = dy > 1.5 * pitch or lvl or cap or bul or not same
                        if indent > 7 and not (b["n"] == 1 and b["kind"] == "li") and b["kind"] != "cap":
                            brk = True
                        if indent < -7 and not (b["n"] == 1 and b["kind"] in ("p", "cap")) and end:
                            brk = True
                        if prev["x1"] < -0.16 * col_w and end and prev["x0"] < 40 and b["kind"] != "cap":
                            brk = True
                        if it["bold"] and not b["boldall"] and (end or prev["x1"] < -0.16 * col_w):
                            brk = True
                        cont = not brk or (b["kind"] == "cap" and not cap and not bul and incap)
            if cont:
                before = cur["html"]
                cur["html"] = join_html(before, it["html"])
                cur["text"] = cur["text"] + " " + it["text"]
                cur["media"].update(it["media"])
                cur["n"] += 1
                cur["xl"] = it["x0"]
                cur["lastbold"] = it["bold"]
                cur["boldall"] = cur["boldall"] and it["bold"]
            else:
                kind = "cap" if cap else "li" if bul else "p"
                cur = {"t": "text", "kind": kind, "lvl": lvl, "html": it["html"], "text": it["text"], "media": dict(it["media"]), "n": 1, "size": it["size"], "x0": it["x0"], "xl": it["x0"], "x1": it["x1"], "boldall": it["bold"], "lastbold": it["bold"], "page": it["page"], "color": it["color"], "notes": [], "y": it["y"]}
                blocks.append(cur)
            fresh = False
            prev = it
            for nt in notes:
                if not nt.get("used") and nt["y"] <= it["y"] + 6:
                    cur["notes"].append(nt["text"])
                    nt["used"] = True
        for nt in notes:
            if not nt.get("used"):
                tb = [b for b in blocks[page_start:] if b["t"] == "text"]
                (tb[-1]["notes"] if tb else blocks[-1].setdefault("notes", [])).append(nt["text"])
    return blocks


def footnotes(blocks, size):
    out = []
    for b in blocks:
        if b["t"] == "text" and out and out[-1]["t"] == "crop" and re.fullmatch(r"[\d*†‡]{0,2}", out[-1]["text"].strip()) and out[-1]["h"] < 17 and b["size"] < 0.93 * size and b["kind"] != "cap":
            c = out.pop()
            b["html"] = f"<sup>{c['text'].strip()}</sup> " + b["html"]
            b["kind"] = "fn"
        out.append(b)
    return out


def fix_hyphens(blocks, vocab):
    def sub(m):
        a, b = m.group(1), m.group(2)
        joined, hy = (a + b).lower(), (a + "-" + b).lower()
        return a + ("-" if vocab[hy] > vocab[joined] or (vocab[joined] == 0 and vocab[a.lower()] > 2 and vocab[b.lower()] > 2) else "") + b
    for b in blocks:
        if b["t"] == "text":
            b["html"] = re.sub(r"([A-Za-z]+)\u2010([A-Za-z]+)", sub, b["html"]).replace("\u2010", "-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("book")
    ap.add_argument("--pages")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()
    root = Path("jobs/techbook") / args.book
    prof = json.loads((Path("scripts/techbook/books") / f"{args.book}.json").read_text())
    out = root / ("pilot" if args.pages else "work")
    (out / "media").mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(root / "source.pdf")
    size, cols = book_stats(doc, prof)
    if prof.get("cols"):
        cols = {int(k): v for k, v in prof["cols"].items()}
    print("size", size, "cols", cols)
    if args.pages:
        a, b = map(int, args.pages.split("-"))
    else:
        a, b = prof["first"], prof["last"]
    jobs = [(str(root / "source.pdf"), i, prof, size, cols, str(out)) for i in range(a - 1, b)]
    with ProcessPoolExecutor(args.workers) as ex:
        pages = list(ex.map(do_page, jobs, chunksize=4))
    if prof.get("use_toc"):
        prof["toc"] = toc_map(doc, prof)
        prof["toc_only"] = True
    blocks = assemble(pages, size, cols, prof)
    blocks = footnotes(blocks, size)
    vocab = Counter()
    for i in range(prof["first"] - 1, prof["last"]):
        vocab.update(w.lower() for w in re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)*(?=[\s.,;:)])", doc[i].get_text()))
    fix_hyphens(blocks, vocab)
    for i, b in enumerate(blocks):
        b["id"] = i
    (out / "blocks.json").write_text(json.dumps({"size": size, "cols": cols, "blocks": blocks}, ensure_ascii=False))
    print(Counter((b["t"], b.get("kind"), b.get("lvl")) for b in blocks))


if __name__ == "__main__":
    main()
