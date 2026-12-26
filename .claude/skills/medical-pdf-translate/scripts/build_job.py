#!/usr/bin/env python3
import argparse
import html
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from figure_regions import render_regions
from common import (
    BOOKS_DIR, CSS_PATH, VI_DIACRITICS, book_glossaries, find_chrome, find_font_dir, font_path,
    job_dir as get_job_dir, load_book, load_glossary, read_json, strip_tags, write_json,
)

FALLBACK_FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/Library/Fonts/Arial Unicode.ttf",
                  "/System/Library/Fonts/Supplemental/Arial Unicode.ttf"]
FORBIDDEN_PATTERNS = [
    r"bản dịch mẫu", r"bản mẫu", r"\brun\s+[abc]\b", r"còn tiếp ở trang", r"tiếp tục ở trang",
    r"ghi chú của (?:ai|dịch giả|người dịch)", r"đã dịch nhãn", r"dưới đây là bản dịch",
    r"here is the translation", r"```",
]


def iter_items(blocks):
    for b in blocks:
        if b["type"] == "table":
            for c in b["cells"]:
                yield from (q for q in c["parts"] if q.get("id"))
        elif b["type"] == "image":
            yield from b.get("labels", [])
        else:
            yield b


def load_translations(tasks: Path) -> dict[str, str]:
    out = {}
    for p in sorted(tasks.glob("text_chunk_*_vi.json")):
        data = read_json(p, {})
        for it in data.get("items", []) if isinstance(data, dict) else data:
            if it.get("id") and it.get("vi") is not None:
                out[it["id"]] = str(it["vi"])
    return out


def untranslated(src: str, tgt: str) -> bool:
    plain = strip_tags(src)
    if "|" in plain and re.search(r"\d+\s?dB|Persist|Opt:\s?Res|Fr\s?Rate|\bMap\s?\d|\bMI\b.*\bTI", plain):
        return False
    words = re.findall(r"[A-Za-z]{3,}", plain)
    return len(words) >= 6 and not VI_DIACRITICS.search(tgt) and strip_tags(tgt).strip() == plain.strip()


def dominant(px: np.ndarray, near=60):
    px = px.reshape(-1, 3).astype(np.int32)
    vals, inv, cnt = np.unique((px // 24) @ np.array([10000, 100, 1]), return_inverse=True, return_counts=True)
    best = None
    for i in cnt.argsort()[::-1][:6]:
        c = np.median(px[inv.reshape(-1) == i], axis=0)
        share = float((np.abs(px - c).sum(axis=1) < near).mean())
        if best is None or share > best[1] + 0.02:
            best = (c, share)
    return best


def ring_background(arr: np.ndarray, x0, y0, x1, y1):
    m = max(3, (y1 - y0) // 10)
    big = arr[max(0, y0 - m):y1 + m, max(0, x0 - m):x1 + m]
    return dominant(np.concatenate([q.reshape(-1, 3) for q in (big[:2 * m], big[-2 * m:], big[:, :2 * m], big[:, -2 * m:])]), 75)


def graphics_mask(arr: np.ndarray, x0, y0, x1, y1, bg, ink, line_h):
    import cv2
    h, w, _ = arr.shape
    pad = max(6, int(line_h * 0.8))
    X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
    win = arr[Y0:Y1, X0:X1].astype(np.int32)
    diff = np.abs(win - bg).sum(axis=2) > 90
    n, lab, stats, _ = cv2.connectedComponentsWithStats(diff.astype(np.uint8), connectivity=8)
    keep, glyphs = np.zeros(diff.shape, bool), np.zeros(diff.shape, bool)
    near_ink = np.abs(win - ink).sum(axis=2)
    rx0, ry0, rx1, ry1 = x0 - X0, y0 - Y0, x1 - X0, y1 - Y0
    mx, my = min(int(line_h * 0.6), (rx1 - rx0) // 4), max(2, int(line_h * 0.2))
    shift = 0
    for i in range(1, n):
        cx, cy, cw, ch, area = stats[i]
        if cx >= rx1 or cx + cw <= rx0 or cy >= ry1 or cy + ch <= ry0:
            continue
        comp = lab == i
        inside = comp[ry0:ry1, rx0:rx1]
        tot = inside.sum()
        if not tot:
            continue
        col = np.median(win[comp], axis=0)
        off_ink = np.abs(col - ink).sum()
        reach = max(rx0 - cx, ry0 - cy, cx + cw - rx1, cy + ch - ry1)
        core = inside[my:-my or None, mx:-mx or None].sum() / tot
        swatch = off_ink > 100 and area > 0.78 * cw * ch and 0.35 * line_h < min(cw, ch) and max(cw, ch) < 1.6 * line_h \
            and float(np.mean(win[comp].std(axis=0))) < 45 and (cx < rx0 + line_h or cx + cw > rx1 - line_h) \
            and (near_ink[comp] < 70).mean() < 0.08
        if swatch or (reach > 0.45 * line_h and (core < 0.05 or off_ink > 170)):
            if swatch:
                keep |= comp
            elif off_ink < 100:
                run = max(5, int(1.2 * line_h))
                u8 = comp.astype(np.uint8)
                lines = cv2.morphologyEx(u8, cv2.MORPH_OPEN, np.ones((run, 1), np.uint8)) | cv2.morphologyEx(u8, cv2.MORPH_OPEN, np.ones((1, run), np.uint8))
                keep |= lines > 0 if lines[ry0:ry1, rx0:rx1].any() else comp
            else:
                far = np.abs(win - col).sum(axis=2)
                keep |= comp & (far < near_ink)
                r = max(3, int(0.16 * line_h) | 1)
                glyphs |= cv2.dilate((comp & (near_ink < 0.6 * far)).astype(np.uint8), np.ones((r, r), np.uint8)) > 0
            if swatch and cx < rx0 + line_h:
                shift = max(shift, cx + cw - rx0 + int(0.25 * line_h))
    if keep[ry0:ry1, rx0:rx1].mean() > 0.4:
        return np.zeros((ry1 - ry0, rx1 - rx0), bool), 0
    if keep.any():
        keep = cv2.dilate(keep.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    keep &= ~glyphs
    return keep[ry0:ry1, rx0:rx1], shift


def erase_label(arr: np.ndarray, bbox, quad=None, ink_col=(17, 17, 17), lines=1, vert=False, plain=False):
    import cv2
    h, w, _ = arr.shape
    x0, y0 = max(0, int(bbox[0]) - 3), max(0, int(bbox[1]) - 3)
    x1, y1 = min(w, int(bbox[2]) + 4), min(h, int(bbox[3]) + 4)
    if x1 - x0 < 3 or y1 - y0 < 3:
        return None, 0
    roi = arr[y0:y1, x0:x1]
    region = np.full(roi.shape[:2], 255, np.uint8)
    if quad is not None:
        region[:] = 0
        q = np.array(quad, np.float32) - [x0, y0]
        q = q.mean(axis=0) + (q - q.mean(axis=0)) * [1.06, 1.06]
        cv2.fillPoly(region, [q.astype(np.int32)], 255)
    bg, _ = dominant(roi[region > 0])
    dist = np.abs(roi.astype(np.int32) - bg).sum(axis=2)
    shift = 0
    if quad is None:
        frame = dist > 110
        rows, cols = frame.mean(axis=1) > 0.85, frame.mean(axis=0) > 0.85
        e = max(3, (y1 - y0) // 4)
        region[:e][rows[:e]] = 0
        region[-e:][rows[-e:]] = 0
        region[:, :4][:, cols[:4]] = 0
        region[:, -4:][:, cols[-4:]] = 0
        keep, shift = (np.zeros(dist.shape, bool), 0) if plain else graphics_mask(arr, x0, y0, x1, y1, bg, np.array(ink_col), (x1 - x0 if vert else y1 - y0) / max(1, lines))
        region[keep] = 0
    ink = ((dist > 48) & (region > 0)).astype(np.uint8) * 255
    k = max(3, (y1 - y0) // 14 | 1)
    ink = cv2.bitwise_and(cv2.dilate(ink, np.ones((k, k), np.uint8)), region)
    free = max(1, (region > 0).sum())
    if (ink > 0).sum() / free > 0.72 or (dist[region > 0] < 70).mean() < 0.3:
        if quad is None:
            ring_bg, share = ring_background(arr, x0, y0, x1, y1)
            if share < 0.6 and (dist[region > 0] < 70).mean() < 0.3:
                roi[region > 0] = 255
                return "plate", shift
            bg = ring_bg if share >= 0.6 else bg
        roi[region > 0] = bg
        return tuple(int(v) for v in bg), shift
    arr[y0:y1, x0:x1] = cv2.inpaint(roi.copy(), ink, 4, cv2.INPAINT_TELEA)
    return None, shift


def tinted_ink(arr: np.ndarray, bbox):
    h, w, _ = arr.shape
    x0, y0, x1, y1 = max(0, int(bbox[0])), max(0, int(bbox[1])), min(w, int(bbox[2]) + 1), min(h, int(bbox[3]) + 1)
    if x1 - x0 < 6 or y1 - y0 < 6:
        return None
    px = arr[y0:y1, x0:x1].reshape(-1, 3).astype(np.int32)
    sat = px.max(axis=1) - px.min(axis=1)
    strong = sat > 90
    if not 0.03 < strong.mean() < 0.55 or np.median(sat[~strong]) > 45:
        return None
    m = y1 - y0
    ring = arr[max(0, y0 - m):y1 + m, max(0, x0 - m):x1 + m].reshape(-1, 3).astype(np.int32)
    if np.median(ring.max(axis=1) - ring.min(axis=1)) > 40 or np.median(ring.mean(axis=1)) > 130:
        return None
    top = px[sat >= np.quantile(sat[strong], 0.6)]
    ink = np.median(top, axis=0)
    chroma = px[strong] - px[strong].mean(axis=1, keepdims=True)
    ref = ink - ink.mean()
    cos = (chroma @ ref) / (np.linalg.norm(chroma, axis=1) * np.linalg.norm(ref) + 1e-6)
    return ink if (cos > 0.85).mean() > 0.85 else None


def erase_tinted(arr: np.ndarray, bbox, ink, line_h):
    import cv2
    h, w, _ = arr.shape
    far, pad = int(2 * line_h), int(0.35 * line_h)
    x0, y0, x1, y1 = max(0, int(bbox[0]) - far), max(0, int(bbox[1]) - far), min(w, int(bbox[2]) + far), min(h, int(bbox[3]) + far)
    win = arr[y0:y1, x0:x1].astype(np.int32)
    chroma = win - win.mean(axis=2, keepdims=True)
    ref = ink - ink.mean()
    size = np.linalg.norm(chroma, axis=2)
    alike = (chroma @ ref) / (size * np.linalg.norm(ref) + 1e-6) > 0.75
    core = (alike & (size > 0.38 * np.linalg.norm(ref))).astype(np.uint8)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(core, connectivity=8)
    bx0, by0, bx1, by1 = bbox[0] - x0, bbox[1] - y0, bbox[2] - x0, bbox[3] - y0
    glyph, other = np.zeros(core.shape, np.uint8), np.zeros(core.shape, np.uint8)
    for i in range(1, n):
        cx, cy, cw, ch, _ = stats[i]
        mid = bx0 - pad <= cent[i][0] <= bx1 + pad and by0 - 0.2 * line_h <= cent[i][1] <= by1 + 0.2 * line_h
        fits = cx >= bx0 - pad and cx + cw <= bx1 + pad and cy >= by0 - pad and cy + ch <= by1 + pad
        (glyph if mid and fits else other)[lab == i] = 1
    r = max(3, int(0.14 * line_h) | 1)
    halo = cv2.dilate(glyph, np.ones((2 * r + 1, 2 * r + 1), np.uint8)) & ((alike & (size > 6)).astype(np.uint8))
    mask = cv2.dilate(glyph | halo, np.ones((5, 5), np.uint8)) & (1 - cv2.dilate(other, np.ones((3, 3), np.uint8)))
    arr[y0:y1, x0:x1] = cv2.inpaint(arr[y0:y1, x0:x1].copy(), mask * 255, 3, cv2.INPAINT_TELEA)


class Outlined:
    def __init__(self, draw):
        self.draw = draw

    def textlength(self, *a, **k):
        return self.draw.textlength(*a, **k)

    def text(self, xy, text, font=None, fill=None, anchor=None):
        self.draw.text(xy, text, font=font, fill=fill, anchor=anchor, stroke_width=max(1, font.size // 22), stroke_fill=(0, 0, 0))


def draw_slanted(img, text, lb, k, fpath, colour):
    L, H = lb["size"][0] * k, lb["size"][1] * k
    text = text.replace("|", " ")
    size = max(12, int(H * 0.8))
    while size > 11 and ImageFont.truetype(fpath, size).getlength(text) > L * 1.12:
        size -= 1
    font = ImageFont.truetype(fpath, size)
    tw = int(font.getlength(text)) + 6
    layer = Image.new("RGBA", (tw, int(size * 1.5)), (*colour, 0))
    ImageDraw.Draw(layer).text((tw / 2, size * 0.75), text, font=font, fill=(*colour, 255), anchor="mm")
    layer = layer.rotate(-lb["ang"], expand=True, resample=Image.BICUBIC)
    cx, cy = np.mean(lb["quad"], axis=0) * k
    img.paste(layer, (int(cx - layer.width / 2), int(cy - layer.height / 2)), layer)


def wrap(draw, text, font, width) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        cand = f"{cur} {w}".strip()
        if cur and draw.textlength(cand, font=font) > width:
            lines.append(cur)
            cur = w
        else:
            cur = cand
    return lines + ([cur] if cur else [])


def text_colour(arr: np.ndarray, bbox):
    x0, y0, x1, y1 = max(0, int(bbox[0])), max(0, int(bbox[1])), int(bbox[2]) + 1, int(bbox[3]) + 1
    px = arr[y0:y1, x0:x1].reshape(-1, 3).astype(np.int32)
    if len(px) < 20:
        return (17, 17, 17)
    bg, _ = dominant(px)
    dist = np.abs(px - bg).sum(axis=1)
    ink = np.median(px[dist >= np.quantile(dist, 0.93)], axis=0)
    if np.abs(ink - bg).sum() < 150:
        ink = np.array([255, 255, 255]) if bg.mean() < 110 else np.array([17, 17, 17])
    return tuple(int(v) for v in ink)


def grow_box(arr: np.ndarray, bbox, others, room=0.7):
    h, w, _ = arr.shape
    x0, y0, x1, y1 = [int(v) for v in bbox]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w - 1, x1), min(h - 1, y1)
    if x1 <= x0 or y1 <= y0:
        return bbox
    a = arr.astype(np.int16)
    bg = np.median(a[y0:y1, x0:x1].reshape(-1, 3), axis=0)
    clear = np.abs(a - bg).sum(axis=2) < 45

    def free(xa, ya, xb, yb):
        return not any(o[0] - 5 < xb and o[2] + 5 > xa and o[1] - 3 < yb and o[3] + 3 > ya for o in others)
    step = max(2, (y1 - y0) // 12)
    lim_x, lim_y = max(20, int((x1 - x0) * room), int(2.2 * min(y1 - y0, x1 - x0))), max(6, int((y1 - y0) * room))
    side = [True] * 4
    ox0, oy0, ox1, oy1 = x0, y0, x1, y1
    while any(side):
        if side[0]:
            n = x0 - step
            side[0] = n > 3 and ox0 - n <= lim_x and clear[y0:y1, n - 3:x0].all() and free(n, y0, x0, y1)
            x0 = n if side[0] else x0
        if side[1]:
            n = x1 + step
            side[1] = n < w - 4 and n - ox1 <= lim_x and clear[y0:y1, x1:n + 3].all() and free(x1, y0, n, y1)
            x1 = n if side[1] else x1
        if side[2]:
            n = y0 - step
            side[2] = n > 3 and oy0 - n <= lim_y and clear[n - 3:y0, x0:x1].all() and free(x0, n, x1, y0)
            y0 = n if side[2] else y0
        if side[3]:
            n = y1 + step
            side[3] = n < h - 4 and n - oy1 <= lim_y and clear[y1:n + 3, x0:x1].all() and free(x0, y1, x1, n)
            y1 = n if side[3] else y1
    return [x0, y0, x1, y1]


def split_bands(src: str, vi: str, bbox, n_lines: int):
    a, b = [[q.strip() for q in t.split("|") if q.strip()] for t in (src, vi)]
    if len(a) != len(b) or not 1 < len(a) < n_lines:
        return None
    rows, tot = [1] * len(a), sum(len(q) for q in a)
    while sum(rows) < n_lines:
        i = max(range(len(a)), key=lambda j: len(a[j]) / tot * n_lines / rows[j])
        rows[i] += 1
    lh, y, out = (bbox[3] - bbox[1]) / n_lines, bbox[1], []
    for q, n in zip(b, rows):
        out.append((q, [bbox[0], y, bbox[2], y + n * lh], n))
        y += n * lh
    return out


def draw_fitted(draw, text, bbox, box, fpath, n_lines, colour, left=False):
    x0, y0, x1, y1 = box
    box_w, box_h = max(20, x1 - x0), max(12, y1 - y0)
    size = want = max(12, int((bbox[3] - bbox[1]) / n_lines * 0.82))
    segs = [q.strip() for q in text.split("|") if q.strip()]
    if len(segs) == n_lines > 1:
        while size > 11 and max(ImageFont.truetype(fpath, size).getlength(q) for q in segs) > box_w:
            size -= 1
        if size >= 0.6 * want:
            font, band = ImageFont.truetype(fpath, size), (bbox[3] - bbox[1]) / n_lines
            for i, q in enumerate(segs):
                tw, y = font.getlength(q), bbox[1] + (i + 0.5) * band
                if left:
                    draw.text((min(bbox[0], max(x0, x1 - tw)), y), q, font=font, fill=colour, anchor="lm")
                else:
                    draw.text((min(max((bbox[0] + bbox[2]) / 2, x0 + tw / 2), x1 - tw / 2), y), q, font=font, fill=colour, anchor="mm")
            return size
        size = want
    while True:
        font = ImageFont.truetype(fpath, size)
        lines = [ln for seg in text.split("|") if seg.strip() for ln in wrap(draw, seg, font, box_w)] or [""]
        lh = size * 1.16
        tw = max(draw.textlength(ln, font=font) for ln in lines)
        if (len(lines) * lh <= max(box_h, lh * 0.9) and tw <= box_w) or size <= 11:
            break
        size -= 1
    th = len(lines) * lh
    cx = min(max((bbox[0] + bbox[2]) / 2, x0 + tw / 2), x1 - tw / 2) if tw <= box_w else (x0 + x1) / 2
    cy = min(max((bbox[1] + bbox[3]) / 2, y0 + th / 2), y1 - th / 2) if th <= box_h else (y0 + y1) / 2
    for i, ln in enumerate(lines):
        y = cy - th / 2 + (i + 0.5) * lh
        if left:
            draw.text((min(bbox[0], max(x0, x1 - tw)), y), ln, font=font, fill=colour, anchor="lm")
        else:
            draw.text((cx, y), ln, font=font, fill=colour, anchor="mm")
    return size


_CMAP: dict[str, set] = {}


def label_font(text: str, main: str) -> tuple[str, str]:
    best = None
    for f in [main, *FALLBACK_FONTS]:
        if f not in _CMAP:
            _CMAP[f] = set(pymupdf.Font(fontfile=f).valid_codepoints()) if Path(f).exists() else set()
        miss = {c for c in text if not c.isspace() and ord(c) not in _CMAP[f]}
        if best is None or len(miss) < len(best[1]):
            best = (f, miss)
        if not miss:
            break
    return best[0], "".join(c for c in text if c not in best[1])


def styled_font(text: str, name: str) -> str:
    base = label_font(text, font_path(name))[0]
    alt = {"NotoSans-Bold.ttf": "DejaVuSans-Bold.ttf", "NotoSans-Italic.ttf": "DejaVuSans-Oblique.ttf"}.get(name)
    if alt and Path(base).name == "DejaVuSans.ttf" and Path(base).with_name(alt).exists():
        return str(Path(base).with_name(alt))
    return base


def squash(t: str) -> str:
    return re.sub(r"[\s|]", "", html.unescape(t)).lower()


def label_parts(labels, raw):
    parts, used = {}, set()
    boxes = [[min(q[0] for q in p), min(q[1] for q in p), max(q[0] for q in p), max(q[1] for q in p)] for p, _, _ in raw]
    for lb, _ in labels:
        if lb.get("vert") or lb.get("ang") or lb["id"] == "add":
            continue
        x0, y0, x1, y1 = lb["bbox"]
        mine = [j for j, (bb, r) in enumerate(zip(boxes, raw)) if j not in used and squash(r[1]) and squash(r[1]) in squash(lb["text"])
                and x0 - 2 <= (bb[0] + bb[2]) / 2 <= x1 + 2 and y0 - 2 <= (bb[1] + bb[3]) / 2 <= y1 + 2]
        if sum(len(squash(raw[j][1])) for j in mine) >= 0.9 * len(squash(lb["text"])):
            parts[lb["id"]] = [boxes[j] for j in mine]
            used |= set(mine)
    def covered(bb):
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        return any(lb["bbox"][0] - 6 <= cx <= lb["bbox"][2] + 6 and lb["bbox"][1] - 6 <= cy <= lb["bbox"][3] + 6 for lb, _ in labels
                   if lb["id"] not in parts)
    return parts, [bb for j, bb in enumerate(boxes) if j not in used and raw[j][2] > 0.5 and not covered(bb)]


def override_labels(labels, ov: dict):
    out = []
    for lb, vi in labels:
        o = ov.get("set", {}).get(lb["text"])
        if lb["text"] in ov.get("drop", []):
            continue
        if o is not None:
            o = {"vi": o} if isinstance(o, str) else o
            lb, vi = {**lb, **{k: v for k, v in o.items() if k != "vi"}}, o.get("vi", lb["text"])
        out.append(({**lb, "left": True, "pin": True} if ov.get("left_all") else lb, vi))
    return out + [({"id": "add", "text": "", "lines": 1, **o}, o["vi"]) for o in ov.get("add", [])]


def render_images(jd: Path, blocks, tmap) -> int:
    src_dir, out_dir = jd / "images_orig", jd / "images_vi"
    out_dir.mkdir(exist_ok=True)
    for p in src_dir.iterdir():
        shutil.copy2(p, out_dir / p.name)
    reg = font_path("NotoSans-Regular.ttf")
    done = set()
    overrides = read_json(BOOKS_DIR / jd.parent.name / "figure_overrides.json", {})
    ocr_cache = read_json(jd / "ocr_cache.json", {})
    regions = (read_json(BOOKS_DIR / jd.parent.name / "article.json", {}) or {}).get("figure_regions", {})
    for b in blocks:
        if b["type"] == "image" and b["file"] in regions:
            small = render_regions(src_dir / b["file"], out_dir / b["file"], regions[b["file"]], b["labels"],
                                   lambda lb: html.unescape(strip_tags(tmap.get(lb["id"], lb["text"]))).replace("|", " ").strip(),
                                   lambda t, name: styled_font(t, name))
            if small:
                print(f"NOTE {b['file']}: shrunk labels {small}")
            done.add(b["file"])
            continue
        if b["type"] != "image" or b["file"] in done or not (src_dir / b["file"]).exists():
            continue
        labels = [(lb, html.unescape(strip_tags(tmap.get(lb["id"], lb["text"]))).strip()) for lb in b.get("labels", [])]
        labels = override_labels(labels, overrides.get(b["file"], {}))
        def same(lb, vi):
            return not vi or re.sub(r"[\s|]", "", vi) == re.sub(r"[\s|]", "", html.unescape(lb["text"]))
        moved = {id(lb) for lb, _ in labels if lb["bbox"] not in [q["bbox"] for q in b.get("labels", [])]}
        parts, loose = label_parts(labels, ocr_cache.get(b["file"], []))
        parts = {lb["id"]: parts[lb["id"]] for lb, _ in labels if lb["id"] in parts and id(lb) not in moved}
        keep = [lb["bbox"] for lb, vi in labels if same(lb, vi) and not lb.get("ang")] + loose
        labels = [(lb, vi) for lb, vi in labels if not same(lb, vi)]
        if not labels:
            continue
        img = Image.open(src_dir / b["file"]).convert("RGB")
        k = 2 if max(img.size) < 1500 else 1
        if k > 1:
            img = img.resize((img.width * k, img.height * k), Image.LANCZOS)
        arr = np.array(img)
        boxes = [[v * k for v in lb["bbox"]] for lb, _ in labels]
        keep = [[v * k for v in bb] for bb in keep]
        inks = [text_colour(arr, bb) for bb in boxes]
        plain_fig = overrides.get(b["file"], {}).get("erase_all")
        tints = [None if plain_fig or lb.get("ang") or lb.get("vert") else tinted_ink(arr, bb) for (lb, _), bb in zip(labels, boxes)]
        for i, ((lb, _), bb) in enumerate(zip(labels, boxes)):
            if tints[i] is not None:
                erase_tinted(arr, bb, tints[i], (bb[3] - bb[1]) / lb.get("lines", 1))
                inks[i] = tuple(int(0.68 * v + 0.32 * 255) for v in tints[i])
                continue
            res, shift, n = None, 0, len(parts.get(lb["id"], [])) or 1
            for q in [[v * k for v in q] for q in parts.get(lb["id"], [])] or [bb]:
                one, sh = erase_label(arr, q, [[v * k for v in c] for c in lb["quad"]] if lb.get("ang") else None,
                                      inks[i], lb.get("lines", 1) if n == 1 else 1, lb.get("vert"),
                                      overrides.get(b["file"], {}).get("erase_all"))
                res, shift = one or res, max(shift, sh)
            if shift and shift < 0.4 * (bb[2] - bb[0]):
                boxes[i] = [bb[0] + shift, *bb[1:]]
            if res == "plate":
                inks[i] = (17, 17, 17)
            elif res and sum(abs(u - v) for u, v in zip(res, inks[i])) < 200:
                inks[i] = (255, 255, 255) if sum(res) < 420 else (17, 17, 17)
        grown = []
        for i, bb in enumerate(boxes):
            others = [o for j, o in enumerate(boxes) if j > i and not labels[j][0].get("ang")] + grown + keep
            grown.append(bb if labels[i][0].get("ang") else grow_box(arr, bb, others))
            if labels[i][0].get("pin"):
                grown[-1] = [bb[0], *grown[-1][1:]]

        def is_left(i):
            b0, hh = boxes[i], (boxes[i][3] - boxes[i][1]) / labels[i][0].get("lines", 1)
            return any(j != i and abs(o[0] - b0[0]) < 0.5 * hh and abs((o[0] + o[2]) - (b0[0] + b0[2])) > 2 * hh
                       and min(abs(o[1] - b0[3]), abs(b0[1] - o[3])) < 3 * hh for j, o in enumerate(boxes))
        img = Image.fromarray(arr)
        draw = ImageDraw.Draw(img)
        for i, ((lb, vi), bb, g, ink) in enumerate(zip(labels, boxes, grown, inks)):
            f, vi = label_font(vi, reg)
            if lb.get("ang"):
                draw_slanted(img, vi, lb, k, f, ink)
            elif not lb.get("vert"):
                bands = split_bands(html.unescape(lb["text"]), vi, bb, lb.get("lines", 1)) if lb.get("left") else None
                if bands:
                    fits = []
                    for q, qb, n in bands:
                        size = max(12, int((qb[3] - qb[1]) / n * 0.82))
                        while size > 11 and len(wrap(draw, q, ImageFont.truetype(f, size), g[2] - qb[0])) * size * 1.16 > qb[3] - qb[1] + 2:
                            size -= 1
                        fits.append(size)
                    font = ImageFont.truetype(f, min(fits))
                    for q, qb, n in bands:
                        for m, ln in enumerate(wrap(draw, q, font, g[2] - qb[0])):
                            draw.text((qb[0], qb[1] + (m + 0.5) * min(fits) * 1.16), ln, font=font, fill=ink, anchor="lm")
                else:
                    draw_fitted(Outlined(draw) if tints[i] is not None else draw, vi, bb, g, f, lb.get("lines", 1), ink, lb.get("left") or is_left(i))
        if any(lb.get("vert") for lb, _ in labels):
            img = img.transpose(Image.ROTATE_270)
            draw, W = ImageDraw.Draw(img), img.width

            def turn(q):
                return [W - q[3], q[0], W - q[1], q[2]]
            for (lb, vi), bb, g, ink in zip(labels, boxes, grown, inks):
                if lb.get("vert"):
                    f, vi = label_font(vi, reg)
                    draw_fitted(draw, vi, turn(bb), turn(g), f, 1, ink)
            img = img.transpose(Image.ROTATE_90)
        img.save(out_dir / b["file"], quality=90)
        done.add(b["file"])
    return len(done)


def slim(path: Path) -> Path:
    if path.suffix.lower() != ".png" or not path.exists() or path.stat().st_size < 250_000:
        return path
    out = path.with_name(path.stem + "_slim.jpg")
    if not out.exists() or out.stat().st_mtime < path.stat().st_mtime:
        Image.open(path).convert("RGB").save(out, quality=88, subsampling=0, optimize=True)
    return out if out.stat().st_size < path.stat().st_size else path


def render_html(blocks, tmap, jd: Path, title: str) -> str:
    css = CSS_PATH.read_text(encoding="utf-8").replace("{{FONT_DIR}}", str(find_font_dir()))
    img_dir = jd / "images_vi"
    out = []
    open_box = None
    started = False

    def t(b):
        return b.get("text", "") if b.get("skip_translate") else tmap.get(b.get("id"), b.get("text", ""))

    i = 0
    while i < len(blocks):
        b = blocks[i]
        bt = b["type"]
        first = i
        box = b.get("box")
        if box != open_box:
            if open_box:
                out.append("</div>")
            if box:
                out.append('<div class="box">')
            open_box = box
        mark = len(out)

        if bt == "chapter_num":
            out.append(f'<section class="chapter-start{"" if started else " first"}"><div class="chapter-num">{html.escape(b["text"])}</div></section>')
            started = True
        elif bt == "chapter_title":
            out.append(f'<h1 class="chapter-title">{t(b)}</h1><hr class="chapter-rule">')
            started = True
        elif bt == "author":
            out.append(f'<div class="chapter-author">{b["text"]}</div>')
        elif bt in ("h2", "h3", "h4"):
            out.append(f"<{bt}>{t(b)}</{bt}>")
        elif bt == "table_caption":
            if i + 1 < len(blocks) and blocks[i + 1]["type"] == "table":
                b2 = blocks[i + 1]
                out.append(table_html(b2, t, t(b), img_dir))
                out[mark] = re.sub(r"^<(\w+)", rf'<\1 id="b{first}"', out[mark])
                i += 2
                continue
            out.append(f'<div class="table-caption">{t(b)}</div>')
        elif bt == "table":
            out.append(table_html(b, t, None, img_dir))
        elif bt == "image":
            cap = ""
            if i + 1 < len(blocks) and blocks[i + 1]["type"] == "figure_caption":
                cap = f'<figcaption id="b{i + 1}">{t(blocks[i + 1])}</figcaption>'
                i += 1
            small = b.get("disp_h", 999) < 75
            style = f' style="width:{b["disp_w"]}pt"' if small else ' style="max-width:62%"' if b["file"].startswith("fig_") and b.get("disp_w", 999) < 300 else ""
            path, wide = img_dir / b["file"], b.get("turned") and b.get("disp_w", 0) > 1.2 * b.get("disp_h", 1e9)
            if wide:
                path = img_dir / f"{Path(b['file']).stem}_turned.png"
                Image.open(img_dir / b["file"]).convert("RGB").rotate(90, expand=True).save(path)
            out.append(f'<figure class="{"eq" if small else "turned" if wide else "plain"}"><img src="file://{slim(path)}"{style} alt="">{cap}</figure>')
        elif bt == "figure_caption":
            out.append(f'<p class="caption">{t(b)}</p>')
        elif bt == "abbr":
            out.append(f'<p class="abbr"><strong>{b.get("term", "")}</strong>{t(b)}</p>')
        elif bt in ("list_item", "list_item_sub"):
            cls = bt.replace("_", "-") + (" numbered" if b.get("numbered") else "")
            out.append(f'<p class="{cls}">{t(b)}</p>')
        elif bt == "table_note":
            out.append(f'<p class="table-note">{t(b)}</p>')
        elif bt == "toc":
            pages = read_json(jd / "anchors.json", {})
            rows = [(j, q) for j, q in enumerate(blocks) if q["type"] in ("h2", "h3", "h4", "figure_caption", "table_caption") and j > i]
            out.append('<div class="toc"><div class="toc-title">Mục lục</div>' + "".join(
                f'<a class="toc-{q["type"]}" href="#b{j}"><span>{strip_tags(t(q))}</span><i></i><b>{pages.get(str(j), ["–"])[0]}</b></a>' for j, q in rows) + "</div>")
        elif bt == "reference":
            out.append(f'<p class="reference">{b["text"]}</p>')
        else:
            out.append(f"<p>{t(b)}</p>")
        out[mark] = re.sub(r"^<(\w+)", rf'<\1 id="b{first}"', out[mark])
        i += 1
    if open_box:
        out.append("</div>")
    ids = list(dict.fromkeys(re.findall(r'<\w+ id="(b\d+)"', "\n".join(out))))
    out.append('<div class="anchors">' + " ".join(f'<a href="#{k}">{k}</a>' for k in ids) + "</div>")
    body = "\n".join(out)
    return (f'<!DOCTYPE html>\n<html lang="vi">\n<head>\n<meta charset="UTF-8">\n<title>{html.escape(title)}</title>\n'
            f"<style>\n{css}\n</style>\n</head>\n<body>\n{body}\n</body>\n</html>\n")


def collect_anchors(jd, pdf_path):
    doc = pymupdf.open(pdf_path)
    ids = re.findall(r'<a href="#(b\d+)">', (jd / "output.vi.html").read_text(encoding="utf-8"))
    found, extra = {}, []
    for pg in reversed(doc):
        links = [l for l in pg.get_links() if l.get("page", -1) >= 0 and l["kind"] in (pymupdf.LINK_GOTO, pymupdf.LINK_NAMED)]
        if not links:
            break
        extra.append(pg.number)
        for l in links:
            k = pg.get_textbox(l["from"]).strip()
            m = re.search(r"b\d+", k)
            if m:
                y = pg.rect.height - l["to"].y if l.get("to") else 0
                found[m.group(0)[1:]] = [l["page"] + 1, round(y, 1)]
    if len(found) != len(ids) or not extra:
        raise SystemExit(f"anchors: {len(found)} of {len(ids)} resolved")
    doc.delete_pages(extra)
    tmp = pdf_path.with_suffix(".tmp.pdf")
    doc.save(tmp, garbage=3, deflate=True)
    doc.close()
    tmp.replace(pdf_path)
    write_json(jd / "anchors.json", found)
    return found


def add_outline(pdf_path, blocks, tmap, found):
    doc = pymupdf.open(pdf_path)
    rank = {"h2": 1, "h3": 2, "h4": 3, "figure_caption": 2, "table_caption": 2}
    toc, last = [], 0
    start = next(i for i, b in enumerate(blocks) if b["type"] == "toc")
    for i, b in enumerate(blocks):
        if i > start and b["type"] in rank and str(i) in found:
            last = min(rank[b["type"]], last + 1)
            name = html.unescape(strip_tags(tmap.get(b["id"], b["text"])))
            toc.append([last, name, found[str(i)][0]])
    doc.set_toc(toc)
    tmp = pdf_path.with_suffix(".tmp.pdf")
    doc.save(tmp, garbage=3, deflate=True)
    doc.close()
    tmp.replace(pdf_path)


def table_html(b, t, caption=None, img_dir=None) -> str:
    wide = b["ncols"] >= 7
    parts = ['<div class="table-block">']
    if caption:
        parts.append(f'<div class="table-caption">{caption}</div>')
    parts.append(f'<table class="{"wide" if wide else ""}">')
    if b.get("colw"):
        parts.append("<colgroup>" + "".join(f'<col style="width:{w}%">' for w in b["colw"]) + "</colgroup>")
    nhead = b.get("nhead", 0)
    for r in range(b["nrows"]):
        if r == 0:
            parts.append("<thead>" if nhead else "<tbody>")
        elif r == nhead:
            parts.append("</thead><tbody>")
        tag = "th" if r < nhead else "td"
        row = sorted((c for c in b["cells"] if c["r"] == r), key=lambda c: c["c"])
        section = r >= nhead and b["ncols"] > 1 and len(row) == 1 and row[0]["cs"] == b["ncols"]
        parts.append('<tr class="section-row">' if section else "<tr>")
        for c in row:
            body = []
            for q in c["parts"]:
                if q.get("img"):
                    body.append(f'<img class="cell-img" src="file://{img_dir / q["img"]}" style="width:{q["w"]}pt" alt="">')
                else:
                    cls = ("cp", "cp cb", "cp cb cs")[q.get("bullet", 0)]
                    inner = re.sub(r"^\s*[–\-·•∙]\s*(?=\D)", "", t(q)) if q.get("bullet") else t(q)
                    body.append(f'<div class="{cls}">{inner}</div>')
            span = (f' rowspan="{c["rs"]}"' if c["rs"] > 1 else "") + (f' colspan="{c["cs"]}"' if c["cs"] > 1 else "")
            strong = ' class="b"' if c.get("bold") and r >= nhead else ""
            parts.append(f"<{tag}{span}{strong}>{''.join(body)}</{tag}>")
        parts.append("</tr>")
    parts.append("</tbody></table>")
    if b.get("clipped_right"):
        parts.append('<p class="table-note">[Lưu ý: file PDF gốc bị cắt mép phải ở bảng này; phần chữ hoặc cột nằm ngoài mép không có trong file nguồn.]</p>')
    parts.append("</div>")
    return "".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default=None)
    ap.add_argument("--job", required=True)
    ap.add_argument("--title", default=None)
    args = ap.parse_args()

    book = load_book(args.book)
    jd = get_job_dir(book, args.job)
    st = read_json(jd / "structure.json")
    if not st:
        raise SystemExit(f"{jd}/structure.json missing — run prepare_job.py first")
    blocks = st["blocks"]
    tmap = load_translations(jd / "tasks")
    glossary = load_glossary(book_glossaries(book))

    required = {it["id"]: it["text"] for it in iter_items(blocks) if it.get("id") and not it.get("skip_translate")}
    missing = [k for k in required if k not in tmap]
    empty = [k for k in required if k in tmap and not strip_tags(tmap[k]).strip()]
    forbidden = [{"id": k, "pattern": p, "preview": v[:120]} for k, v in tmap.items()
                 for p in FORBIDDEN_PATTERNS if re.search(p, v.lower())]
    untrans = [k for k, s in required.items() if k in tmap and untranslated(s, tmap[k])]
    sup_bad = [k for k, s in required.items() if k in tmap and s.count("<sup>") != tmap[k].count("<sup>")]

    g_hits = g_total = 0
    for k, s in required.items():
        if k not in tmap:
            continue
        low_s, low_t = strip_tags(s).lower(), strip_tags(tmap[k]).lower()
        for src, tgt in glossary:
            if src.lower() in low_s and re.search(r"\b" + re.escape(src.lower()) + r"\b", low_s):
                g_total += 1
                core = re.sub(r"\s*\([^)]*\)", "", tgt.lower()).strip()
                g_hits += (core in low_t) or (tgt.lower() in low_t)
                break

    fail_untrans = len(untrans) > max(2, 0.02 * len(required))
    if missing or empty or forbidden or fail_untrans:
        qa = {"status": "FAILED", "required": len(required), "missing": missing[:50], "missing_count": len(missing),
              "empty": empty[:30], "forbidden_hits": forbidden[:20], "untranslated": untrans[:30]}
        write_json(jd / "qa_report.json", qa)
        print("BUILD FAILED:", json.dumps({k: (v if not isinstance(v, list) else len(v)) for k, v in qa.items()}, ensure_ascii=False))
        raise SystemExit(1)

    edited = render_images(jd, blocks, tmap)
    title = args.title or book.get("title_vi") or book.get("title", "")
    html_path, pdf_path = jd / "output.vi.html", jd / "output.vi.pdf"
    t0 = time.perf_counter()
    for attempt in range(3 if any(b["type"] == "toc" for b in blocks) else 1):
        before = read_json(jd / "anchors.json", {})
        html_path.write_text(render_html(blocks, tmap, jd, title), encoding="utf-8")
        res = subprocess.run([find_chrome(), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                              "--allow-file-access-from-files", f"--print-to-pdf={pdf_path}", f"file://{html_path}"],
                             text=True, capture_output=True, timeout=900)
        if res.returncode != 0 or not pdf_path.exists():
            print("CHROME FAILED:", res.stderr[-1500:])
            raise SystemExit(1)
        found = collect_anchors(jd, pdf_path)
        if {k: v[0] for k, v in before.items()} == {k: v[0] for k, v in found.items()}:
            break
    if any(b["type"] == "toc" for b in blocks):
        add_outline(pdf_path, blocks, tmap, found)
    sdoc = pymupdf.open(jd / "source.pdf")
    src_imgs = st["source_images"] if st.get("source_images") is not None else sum(1 for pg in sdoc for im in pg.get_image_info() if im["height"] > 3 and im["width"] > 3)
    sdoc.close()
    pdoc = pymupdf.open(pdf_path)
    out_imgs = sum(1 for pg in pdoc for _ in pg.get_image_info())
    txt = "\n".join(pg.get_text() for pg in pdoc)
    pages = len(pdoc)
    pdoc.close()
    ufffd = txt.count("�")
    qa = {
        "status": "OK" if ufffd == 0 and out_imgs >= src_imgs else "WARN",
        "source_images": src_imgs, "output_images": out_imgs,
        "clipped_source_tables": [b["page"] for b in blocks if b.get("clipped_right")],
        "pdf": str(pdf_path), "pages": pages, "source_pages": len(st["pages_1idx"]),
        "text_coverage_pct": st.get("text_coverage_pct"),
        "size_kb": round(pdf_path.stat().st_size / 1024, 1), "chrome_seconds": round(time.perf_counter() - t0, 1),
        "required_items": len(required), "translated_items": len(required) - len(missing),
        "missing_count": 0, "forbidden_hits": 0, "untranslated_suspects": untrans[:20],
        "sup_mismatch": sup_bad[:20], "diagrams_edited": edited, "ufffd_count": ufffd,
        "vi_diacritic_chars": len(VI_DIACRITICS.findall(txt)),
        "glossary_compliance_pct": round(100.0 * g_hits / g_total, 1) if g_total else 100.0,
    }
    write_json(jd / "qa_report.json", qa)
    print(json.dumps(qa, ensure_ascii=False))
    if qa["status"] != "OK":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
