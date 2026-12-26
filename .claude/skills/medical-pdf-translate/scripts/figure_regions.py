#!/usr/bin/env python3
import re

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONTS = {"": "NotoSans-Regular.ttf", "B": "NotoSans-Bold.ttf", "i": "NotoSans-Italic.ttf"}


def region_labels(spec, lines, width, next_id):
    k = width / 1300
    out = []
    rows = sorted(([min(q[0] for q in p) / k, min(q[1] for q in p) / k, max(q[0] for q in p) / k, max(q[1] for q in p) / k, t] for p, t, _ in lines),
                  key=lambda r: (r[1] + r[3]) / 2)
    for ri, reg in enumerate(spec["regions"]):
        x0, y0, x1, y1 = reg["r"]
        mine = [r for r in rows if x0 <= (r[0] + r[2]) / 2 <= x1 and y0 <= (r[1] + r[3]) / 2 <= y1]
        groups = reg.get("g") or [str(len(mine))]
        need = sum(int(re.match(r"\d+", g).group()) for g in groups)
        if need != len(mine):
            raise SystemExit(f"region {spec['n']}/{ri}: {len(mine)} lines, spec wants {need}: {[m[4] for m in mine]}")
        i = 0
        for gi, g in enumerate(groups):
            n = int(re.match(r"\d+", g).group())
            text = ""
            for r in mine[i:i + n]:
                t = re.sub(r"^\s*(?:[•◦]|-(?!\d))\s*", "", r[4])
                text = t if not text else text + ("" if text.endswith(("-", "/")) else " ") + t
            i += n
            for a, b in spec.get("fix", []):
                text = text.replace(a, b)
            lab = {"id": next_id(), "type": "figure_label", "text": text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"), "region": ri, "style": g[len(re.match(r"\d+", g).group()):], "bbox": reg["r"]}
            if reg.get("vi"):
                lab.update(text=reg["vi"][gi], skip_translate=True)
            out.append(lab)
    return out


def flow(texts, styles, width, size, fonts, indent):
    out = []
    for t, st in zip(texts, styles):
        f = ImageFont.truetype(fonts["B" if "B" in st else "i" if "i" in st else ""](t), size)
        mark = next((c for c in st if c in "-•◦"), "")
        ind = (indent if mark else 0) + (indent if mark == "◦" else 0)
        cur, first = "", True
        words = t.split()
        for w in words + [None]:
            cand = f"{cur} {w}".strip() if w else None
            if w is None or (cur and f.getlength(cand) > width - ind):
                out.append((cur, f, ind, mark if first else "", first and "^" in st))
                first, cur = False, w or ""
            else:
                cur = cand
    return out


def render_regions(src, dst, spec, labels, tr, pick):
    import cv2
    img = Image.open(src).convert("RGB")
    k = img.width / 1300
    arr = np.array(img)
    orig = arr.copy()
    fonts = {s: (lambda t, n=n: pick(t, n)) for s, n in FONTS.items()}
    small = []
    for ri, reg in enumerate(spec["regions"]):
        x0, y0, x1, y1 = [int(v * k) for v in reg["r"]]
        n = int(max(22, spec["size"] * k * 0.8)) | 1
        pad = n
        X0, Y0, X1, Y1 = max(0, x0 - pad), max(0, y0 - pad), min(arr.shape[1], x1 + pad), min(arr.shape[0], y1 + pad)
        win = orig[y0:y1, x0:x1]
        bg = cv2.morphologyEx(cv2.copyMakeBorder(win, pad, pad, pad, pad, cv2.BORDER_REPLICATE), cv2.MORPH_CLOSE, np.ones((n, n), np.uint8))
        bg = cv2.GaussianBlur(bg, (n, n), 0)[pad:-pad, pad:-pad]
        if spec.get("flat") and not reg.get("grad"):
            px = win.reshape(-1, 3)
            q, cnt = np.unique(px // 8, axis=0, return_counts=True)
            bg = np.median(px[(px // 8 == q[cnt.argmax()]).all(axis=1)], axis=0)
        elif spec.get("flat"):
            ink = cv2.dilate((win.max(axis=2) < 150).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
            rows = np.array([np.median(win[r][~ink[r]] if (~ink[r]).any() else win[r], axis=0) for r in range(len(win))])
            bg = np.where(ink[..., None], rows[:, None, :], win)
        arr[y0:y1, x0:x1] = bg
    out = Image.fromarray(arr)
    draw = ImageDraw.Draw(out)
    for ri, reg in enumerate(spec["regions"]):
        mine = [lb for lb in labels if lb["region"] == ri]
        x0, y0, x1, y1 = [v * k for v in reg["r"]]
        win = orig[int(y0):int(y1), int(x0):int(x1)].reshape(-1, 3).astype(int)
        d = np.abs(win - np.median(win, axis=0)).sum(axis=1)
        ink = np.median(win[d >= np.quantile(d, 0.985)], axis=0)
        ink = tuple(int(v) for v in ink) if reg.get("tint") else (25, 25, 25)
        texts, styles = [tr(lb) for lb in mine], [lb["style"] for lb in mine]
        size = want = int(reg.get("size", spec["size"]) * k)
        pad = 0 if reg.get("a") == "l" and not reg.get("pad") else 6 * k
        while True:
            ls = flow(texts, styles, x1 - x0 - 2 * pad, size, fonts, size * 0.85)
            lh = size * 1.2
            gap = size * 0.6
            tot = len(ls) * lh + gap * sum(q[4] for q in ls)
            wide = max(q[1].getlength(q[0]) + q[2] for q in ls)
            if (tot <= y1 - y0 + 2 and wide <= x1 - x0 - 2 * pad + 1) or size <= 12:
                break
            size -= 1
        if size < 0.72 * want:
            small.append((ri, size, want, texts[0][:40]))
        y = y0 + (0 if reg.get("top") else max(0, (y1 - y0 - tot) / 2))
        for t, f, ind, mark, sp in ls:
            y += gap if sp else 0
            if reg.get("a") == "l":
                if mark:
                    draw.text((x0 + pad + ind - size * 0.42, y + lh / 2), {"-": "–"}.get(mark, mark), font=ImageFont.truetype(pick(mark, FONTS[""]), size), fill=ink, anchor="mm")
                draw.text((x0 + pad + ind, y + lh / 2), t, font=f, fill=ink, anchor="lm")
            else:
                draw.text(((x0 + x1) / 2, y + lh / 2), t, font=f, fill=ink, anchor="mm")
            y += lh
    out.save(dst)
    return small
