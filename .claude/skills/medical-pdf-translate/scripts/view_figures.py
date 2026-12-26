import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
from book_runner import select
from build_job import load_translations, render_images
from common import JOBS_DIR, font_path, job_dir, load_book, read_json


def fit(path, w, h, grow=False):
    im = Image.open(path).convert("RGB")
    s = min(w / im.width, h / im.height)
    return im.resize((max(1, int(im.width * s)), max(1, int(im.height * s)))) if s < 1 or grow else im


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book")
    ap.add_argument("--chapters")
    ap.add_argument("--find", help="comma-separated parts of image file names: original and translated side by side")
    ap.add_argument("--render", action="store_true", help="redraw the figures first, without building the PDF")
    ap.add_argument("--per-sheet", type=int, default=12)
    a = ap.parse_args()
    book = load_book(a.book)
    out = JOBS_DIR / book["id"] / "figure_view"
    out.mkdir(parents=True, exist_ok=True)
    font, items = ImageFont.truetype(font_path("NotoSans-Regular.ttf"), 18), []
    keys = [k.strip() for k in a.find.split(",") if k.strip()] if a.find else []
    for n in select(book, a.chapters):
        jd = job_dir(book, f"ch_{n:02d}")
        blocks = read_json(jd / "structure.json", {}).get("blocks", [])
        mine = [b for b in blocks if b["type"] == "image" and b.get("labels") and (not keys or any(k in b["file"] for k in keys))]
        if mine and a.render:
            render_images(jd, blocks, load_translations(jd / "tasks"))
        items += [(n, jd, b) for b in mine if (jd / "images_vi" / b["file"]).exists()]
    if keys:
        for n, jd, b in items:
            pair = [fit(jd / d / b["file"], 1000, 1100, True) for d in ("images_orig", "images_vi")]
            sheet = Image.new("RGB", (2020, max(p.height for p in pair) + 30), "white")
            ImageDraw.Draw(sheet).text((4, 2), f"ch{n:02d} {b['file']}", fill="red", font=font)
            for i, p in enumerate(pair):
                sheet.paste(p, (i * 1020, 30))
            path = out / f"pair_ch{n:02d}_{Path(b['file']).stem}.png"
            sheet.save(path)
            print(path, "|", " ; ".join(f"{lb['text']} {lb['bbox']}" for lb in b["labels"]))
        print("figures:", len(items))
        return
    w, h = 590, 470
    for s in range(0, len(items), a.per_sheet):
        part = items[s:s + a.per_sheet]
        sheet = Image.new("RGB", (w * 4, h * -(-len(part) // 4)), "white")
        d = ImageDraw.Draw(sheet)
        for k, (n, jd, b) in enumerate(part):
            x, y = k % 4 * w, k // 4 * h
            sheet.paste(fit(jd / "images_vi" / b["file"], w - 10, h - 30), (x, y + 26))
            d.text((x + 4, y), f"ch{n:02d} {b['file'].split('.')[0]}", fill="red", font=font)
        path = out / f"sheet_{s // a.per_sheet:02d}.png"
        sheet.save(path)
        print(path)
    print("figures:", len(items))


if __name__ == "__main__":
    main()
