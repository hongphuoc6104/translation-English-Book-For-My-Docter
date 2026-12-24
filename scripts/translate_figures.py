#!/usr/bin/env python3
"""Translate embedded English labels on 3 medical diagrams into crisp Vietnamese using Noto Sans."""
import shutil
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
ORIG_DIR = ROOT / "benchmark" / "run_c_retypeset" / "images_orig"
OUT_DIR = ROOT / "benchmark" / "run_c_retypeset" / "images_vi"
FONT_REG = "/Users/nguyennhatanh/.cache/babeldoc/fonts/NotoSans-Regular.ttf"
FONT_BOLD = "/Users/nguyennhatanh/.cache/babeldoc/fonts/NotoSans-Bold.ttf"


def fill_row_gradient(arr: np.ndarray, x0: int, y0: int, x1: int, y1: int, sample_x: int):
    """Fill rectangle [x0:x1, y0:y1] using the exact RGB of clean vertical strip around sample_x."""
    strip = arr[y0:y1, max(0, sample_x - 3) : min(arr.shape[1], sample_x + 4), :]
    row_colors = np.median(strip, axis=1).astype(np.uint8)  # (h, 3)
    arr[y0:y1, x0:x1, :] = row_colors[:, None, :]


def draw_text_fit(draw: ImageDraw.ImageDraw, text: str, x: int, y: int, font_path: str, size: int, fill=(17, 17, 17), anchor="la", max_w: int | None = None):
    cur = size
    font = ImageFont.truetype(font_path, cur)
    if max_w is not None:
        while cur > 10:
            bbox = draw.textbbox((0, 0), text, font=font)
            if (bbox[2] - bbox[0]) <= max_w:
                break
            cur -= 1
            font = ImageFont.truetype(font_path, cur)
    draw.text((x, y), text, font=font, fill=fill, anchor=anchor)
    return cur


def translate_fig_1_1():
    img = Image.open(ORIG_DIR / "fig_1_1_mallampati.jpg").convert("RGB")
    draw = ImageDraw.Draw(img)
    # OCR boxes:
    # Grade I: [154, 4, 299, 41] -> center ~226, y ~22
    # Grade II: [651, 4, 806, 41] -> center ~728, y ~22
    # Grade III: [142, 584, 311, 628] -> center ~226, y ~606
    # Grade IV: [641, 587, 811, 627] -> center ~726, y ~607
    items = [
        ((130, 0, 325, 48), "Độ I", 227, 25),
        ((625, 0, 830, 48), "Độ II", 728, 25),
        ((120, 578, 330, 636), "Độ III", 226, 608),
        ((620, 578, 830, 636), "Độ IV", 726, 608),
    ]
    for box, label, cx, cy in items:
        draw.rectangle(box, fill=(255, 255, 255))
        draw_text_fit(draw, label, cx, cy, FONT_BOLD, 38, fill=(10, 10, 10), anchor="mm")
    out = OUT_DIR / "fig_1_1_mallampati.jpg"
    img.save(out, quality=96)
    print(f"Saved {out}")


def find_box_bounds(gray: np.ndarray, approx_x: int, y_probe: int = 20):
    """Detect exact inner border of a top card box in fig_10_1_staging."""
    h, w = gray.shape
    # Walk left/right from approx_x at y=y_probe to find dark vertical borders (<110)
    # Note: text is also dark, so probe near bottom of header area / white area y=90? Better scan column darkness count over y=5..100
    col_dark = (gray[5:105, :] < 95).sum(axis=0)
    dark_cols = np.where(col_dark > 75)[0]
    # Group contiguous cols into vertical lines
    lines = []
    for c in dark_cols:
        if not lines or c > lines[-1][-1] + 2:
            lines.append([int(c)])
        else:
            lines[-1].append(int(c))
    xs = [(min(g), max(g)) for g in lines]
    # Find enclosing pair around approx_x
    left = max([g for g in xs if g[1] < approx_x], key=lambda g: g[1])
    right = min([g for g in xs if g[0] > approx_x], key=lambda g: g[0])
    # Horizontal borders inside [left[1]+3 : right[0]-3]
    mid_slice = gray[:130, left[1] + 3 : right[0] - 3]
    row_dark = (mid_slice < 95).mean(axis=1)
    hlines = np.where(row_dark > 0.7)[0]
    hgroups = []
    for r in hlines:
        if not hgroups or r > hgroups[-1][-1] + 2:
            hgroups.append([int(r)])
        else:
            hgroups[-1].append(int(r))
    hy = [(min(g), max(g)) for g in hgroups]
    # expect 3 horizontal lines: top, divider, bottom
    return left[1] + 2, right[0] - 1, hy


def translate_fig_10_1():
    img = Image.open(ORIG_DIR / "fig_10_1_staging.jpg").convert("RGB")
    arr = np.array(img)
    gray = arr.mean(axis=2)

    cards = [
        (160, "Loạn sản độ cao (HGD)", "Nguy cơ di căn hạch: 0%", "Chỉ định EET: Có"),
        (480, "Ung thư trong niêm mạc", "Nguy cơ di căn hạch: 0%–2%", "Chỉ định EET: Có"),
        (860, "Ung thư dưới niêm mạc", "Nguy cơ di căn hạch: 0%–54%", "Chỉ định EET: Không"),
    ]
    detected = []
    for probe_x, title, l1, l2 in cards:
        x0, x1, hy = find_box_bounds(gray, probe_x)
        detected.append((x0, x1, hy, title, l1, l2))
        print(f"Card near x={probe_x}: x=[{x0},{x1}], hlines={hy}")
        y_top = hy[0][1] + 1
        y_div_top = hy[1][0] - 1
        y_div_bot = hy[1][1] + 1
        y_bot = hy[2][0] - 1
        # Sample clean right strip inside each box (avoiding any letters)
        sample_x_hdr = x1 - 6
        sample_x_body = x1 - 6
        fill_row_gradient(arr, x0, y_top, x1, y_div_top, sample_x_hdr)
        fill_row_gradient(arr, x0, y_div_bot, x1, y_bot, sample_x_body)

    # Erase left anatomical labels (pure white background, safely left of black leader lines around x=209..214)
    # Check carefully: OCR right edge is x=204 for Submucosa, leaders start around x=209!
    # Erase strictly inside x=[0, 206] for y=[224, 558] so zero leader lines are touched!
    arr[224:560, 0:206, :] = 255

    # Erase bottom labels (carefully avoid clipping pink lymph node on left of 'Regional lymphadenopathy')
    # Regional lymphatics: [264..368, 525..577]
    # Regional lymphadenopathy: 'Regional' [497..585, 534..559], 'lymphadenopathy' [457..624, 562..583]
    arr[522:582, 258:372, :] = 255
    arr[534:561, 494:590, :] = 255
    arr[560:585, 452:629, :] = 255

    # Convert back to PIL for ultra-crisp antialiased Vietnamese typography
    img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img)

    # Draw card text
    for x0, x1, hy, title, l1, l2 in detected:
        w = x1 - x0
        pad = 10
        y_top, y_div_top = hy[0][1] + 1, hy[1][0] - 1
        y_div_bot, y_bot = hy[1][1] + 1, hy[2][0] - 1
        hdr_cy = (y_top + y_div_top) // 2
        body_h = y_bot - y_div_bot
        draw_text_fit(draw, title, x0 + pad, hdr_cy, FONT_BOLD, 21, fill=(15, 15, 15), anchor="lm", max_w=w - pad * 2)
        draw_text_fit(draw, l1, x0 + pad, y_div_bot + int(body_h * 0.30), FONT_REG, 18, fill=(20, 20, 20), anchor="lm", max_w=w - pad * 2)
        draw_text_fit(draw, l2, x0 + pad, y_div_bot + int(body_h * 0.71), FONT_REG, 18, fill=(20, 20, 20), anchor="lm", max_w=w - pad * 2)

    # Left anatomical labels (right-aligned at rx=204, leaving clean gap before black leader lines)
    rx = 204
    left_labels = [
        (240, "Biểu mô", 17),
        (261, "Màng đáy", 17),
        (281, "Lớp đệm", 17),
        (301, "Cơ niêm", 17),
        (321, "Lớp dưới niêm mạc", 17),
    ]
    for cy, lbl, fs in left_labels:
        draw_text_fit(draw, lbl, rx, cy, FONT_REG, fs, fill=(18, 18, 18), anchor="rm", max_w=198)

    # Two-line / spaced left labels centered vertically with original bracket
    # Muscularis propria bracket center ~391
    draw_text_fit(draw, "Lớp cơ riêng", rx, 391, FONT_REG, 17, fill=(18, 18, 18), anchor="rm", max_w=195)
    # Adventitia line ~459
    draw_text_fit(draw, "Lớp vỏ ngoài", rx, 459, FONT_REG, 17, fill=(18, 18, 18), anchor="rm", max_w=195)
    # Paraesophageal tissue bracket center ~527 (two crisp lines)
    draw_text_fit(draw, "Mô quanh", rx, 517, FONT_REG, 17, fill=(18, 18, 18), anchor="rm", max_w=195)
    draw_text_fit(draw, "thực quản", rx, 538, FONT_REG, 17, fill=(18, 18, 18), anchor="rm", max_w=195)

    # Bottom labels (avoiding leader line pointing to lymph node & pink node body!)
    draw_text_fit(draw, "Bạch huyết", 315, 539, FONT_REG, 17, fill=(18, 18, 18), anchor="mm")
    draw_text_fit(draw, "vùng", 315, 560, FONT_REG, 17, fill=(18, 18, 18), anchor="mm")
    draw_text_fit(draw, "Hạch vùng", 542, 549, FONT_REG, 17, fill=(18, 18, 18), anchor="mm")
    draw_text_fit(draw, "phì đại", 542, 570, FONT_REG, 17, fill=(18, 18, 18), anchor="mm")

    out = OUT_DIR / "fig_10_1_staging.jpg"
    img.save(out, quality=96)
    print(f"Saved {out}")


def translate_fig_10_2():
    img = Image.open(ORIG_DIR / "fig_10_2_paris.jpg").convert("RGB")
    draw = ImageDraw.Draw(img)
    # Keep 0-Ip, 0-Is, 0-IIa, 0-IIb, 0-IIc, 0-III untouched!
    # Erase ONLY the English text below each gray diagram (pure white background)
    # Gray block visual centers: 0-Ip ~209, 0-Is ~636, 0-IIa ~146, 0-IIb ~454, 0-IIc ~743, 0-III ~454
    labels = [
        ((60, 182, 455, 232), ["Lồi, có cuống"], 209, 206, 28),
        ((505, 182, 800, 232), ["Lồi, không cuống"], 636, 206, 28),
        ((0, 348, 315, 398), ["Nông, nâng nhẹ"], 146, 372, 27),
        ((380, 344, 505, 398), ["Phẳng"], 454, 372, 28),
        ((590, 348, 886, 438), ["Nông, lõm nhẹ"], 743, 372, 27),
        ((350, 534, 550, 576), ["Lõm sâu (loét)"], 454, 555, 27),
    ]
    for box, lines, cx, cy, fs in labels:
        draw.rectangle(box, fill=(255, 255, 255))
        if len(lines) == 1:
            draw_text_fit(draw, lines[0], cx, cy, FONT_REG, fs, fill=(20, 20, 20), anchor="mm", max_w=box[2] - box[0] - 4)
        else:
            for i, ln in enumerate(lines):
                draw_text_fit(draw, ln, cx, cy + i * (fs + 6), FONT_REG, fs, fill=(20, 20, 20), anchor="mm", max_w=box[2] - box[0] - 4)

    out = OUT_DIR / "fig_10_2_paris.jpg"
    img.save(out, quality=96)
    print(f"Saved {out}")


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    translate_fig_1_1()
    translate_fig_10_1()
    translate_fig_10_2()
    # Keep real endoscopic photo Fig 10.3 100% untouched
    shutil.copy2(ORIG_DIR / "fig_10_3_emr.jpg", OUT_DIR / "fig_10_3_emr.jpg")
    print(f"Copied untouched clinical photo -> {OUT_DIR / 'fig_10_3_emr.jpg'}")


if __name__ == "__main__":
    main()
