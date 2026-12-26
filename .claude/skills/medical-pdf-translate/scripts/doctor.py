#!/usr/bin/env python3
import argparse
import json
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BOOKS_DIR, JOBS_DIR, OUTPUT_DIR, ROOT, SCRIPTS_DIR, find_chrome, find_font_dir, read_json, write_json

BOOK = "_selftest"
VI = {
    "Portal hypertension": "Tăng áp lực tĩnh mạch cửa",
    "Clinical features": "Đặc điểm lâm sàng",
    "Portal hypertension is defined as a hepatic venous pressure gradient above 5 mmHg in adult patients.":
        "Tăng áp lực tĩnh mạch cửa được định nghĩa là chênh áp tĩnh mạch gan trên 5 mmHg ở bệnh nhân người lớn.",
    "Bleeding from varices occurs in 12% of patients every year and needs urgent endoscopic treatment.":
        "Chảy máu do giãn tĩnh mạch xảy ra ở 12% bệnh nhân mỗi năm và cần điều trị nội soi cấp cứu.",
    "Fig. 1.1 Causes of portal hypertension.": "Hình 1.1 Nguyên nhân gây tăng áp lực tĩnh mạch cửa.",
    "Cirrhosis": "Xơ gan",
}


def say(ok, name, info=""):
    print(f"[{'OK' if ok else 'FAIL'}] {name}{': ' + str(info) if info else ''}", flush=True)
    return ok


def attempt(name, fn):
    try:
        return say(True, name, fn())
    except BaseException as e:
        return say(False, name, f"{type(e).__name__}: {e}")


def libraries():
    import cv2
    import numpy
    import onnxruntime
    import PIL
    import pymupdf
    from rapidocr_onnxruntime import RapidOCR
    RapidOCR()
    return f"pymupdf {pymupdf.__version__}, opencv {cv2.__version__}, onnxruntime {onnxruntime.__version__}, numpy {numpy.__version__}, pillow {PIL.__version__}"


def free_space():
    gb = shutil.disk_usage(ROOT).free / 1e9
    if gb < 5:
        raise RuntimeError(f"only {gb:.1f} GB free, at least 5 GB needed")
    return f"{gb:.0f} GB"


def step(script, *args):
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / script), *args], cwd=ROOT, text=True, encoding="utf-8", errors="replace", capture_output=True)
    if r.returncode:
        raise RuntimeError(f"{script} {' '.join(args)} rc={r.returncode}\n{(r.stdout + r.stderr)[-2500:]}")
    return r.stdout


def clean():
    for d in (BOOKS_DIR, JOBS_DIR, OUTPUT_DIR):
        shutil.rmtree(d / BOOK, ignore_errors=True)


def make_pdf(path):
    import pymupdf
    from PIL import Image, ImageDraw, ImageFont
    path.parent.mkdir(parents=True, exist_ok=True)
    pic = path.with_suffix(".png")
    im = Image.new("RGB", (900, 420), "white")
    d = ImageDraw.Draw(im)
    d.rectangle((250, 130, 650, 290), outline="black", width=4)
    d.text((330, 180), "Cirrhosis", fill="black", font=ImageFont.truetype(str(find_font_dir() / "NotoSans-Regular.ttf"), 52))
    im.save(pic)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    texts = list(VI)
    page.insert_text((60, 140), texts[0], fontname="hebo", fontsize=22)
    page.insert_textbox((60, 180, 535, 230), texts[2], fontname="tiro", fontsize=11)
    page.insert_text((60, 260), texts[1], fontname="hebo", fontsize=14)
    page.insert_textbox((60, 280, 535, 330), texts[3], fontname="tiro", fontsize=11)
    page.insert_image((147, 360, 447, 500), filename=pic)
    page.insert_text((60, 530), texts[4], fontname="helv", fontsize=9)
    doc.set_toc([[1, "1. Portal hypertension", 1]])
    doc.save(path)
    doc.close()


def pipeline():
    import pymupdf
    t0 = time.time()
    clean()
    src = JOBS_DIR / BOOK / "source_test.pdf"
    make_pdf(src)
    step("init_book.py", "--id", BOOK, "--pdf", str(src), "--title-vi", "Kiểm tra cài đặt")
    book = BOOKS_DIR / BOOK / "book.json"
    write_json(book, {**read_json(book), "extractor": "columns", "columns_cfg": {
        "columns": 1, "content_y": [50, 780], "first_y": [50, 780], "title_bottom": 160,
        "styles": [["^Helvetica-Bold\\|2", "title"], ["^Helvetica-Bold\\|14", "h2"], ["^Times", "body"], ["^Helvetica\\|", "small"]]}})
    step("book_runner.py", "prepare", "--book", BOOK)
    step("agent_packs.py", "make", "--book", BOOK, "--jobs", "ch_01")
    maps = sorted((JOBS_DIR / BOOK / "packs").glob("T_*.map.json"))
    if not maps:
        raise RuntimeError("no translation pack was made")
    seen = []
    for m in maps:
        items = json.loads(m.read_text(encoding="utf-8"))
        seen += [i["text"] for i in items]
        unknown = [i["text"] for i in items if i["text"] not in VI]
        if unknown:
            raise RuntimeError(f"text extracted wrongly: {unknown}")
        answer = m.with_name(m.name.replace(".map.json", ".vi.txt"))
        answer.write_text("\n".join(f"### {i['id']}\n{VI[i['text']]}" for i in items) + "\n", encoding="utf-8")
        step("agent_packs.py", "check", str(answer))
    lost = [t for t in VI if t not in seen]
    if lost:
        raise RuntimeError(f"text not extracted: {lost}")
    step("agent_packs.py", "merge", "--book", BOOK, "--jobs", "ch_01")
    step("book_runner.py", "build", "--book", BOOK)
    step("book_runner.py", "merge", "--book", BOOK)
    step("check_output.py", "--book", BOOK)
    out = OUTPUT_DIR / BOOK / f"{BOOK}.vi.pdf"
    with pymupdf.open(out) as doc:
        text = " ".join(" ".join(p.get_text() for p in doc).split())
        fonts = {f[3] for p in doc for f in p.get_fonts()}
    lost = [v for k, v in VI.items() if v not in text and k != "Cirrhosis"]
    if lost:
        raise RuntimeError(f"missing in the PDF: {lost}")
    if not any("NotoSerif" in f for f in fonts):
        raise RuntimeError(f"Noto fonts were not used: {fonts}")
    pics = [JOBS_DIR / BOOK / "ch_01" / d for d in ("images_orig", "images_vi")]
    if any((pics[1] / p.name).read_bytes() == p.read_bytes() for p in pics[0].iterdir()):
        raise RuntimeError("the label in the figure was not translated")
    return f"PDF to translated PDF, OCR and figure label, {time.time() - t0:.0f} s"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="skip the end-to-end test")
    ap.add_argument("--keep", action="store_true", help="keep the files of the end-to-end test")
    a = ap.parse_args()
    ok = say(sys.version_info[:2] == (3, 12), "python", f"{platform.python_version()} on {platform.platform()}")
    ok &= attempt("libraries", libraries)
    ok &= attempt("fonts", find_font_dir)
    ok &= attempt("browser", find_chrome)
    ok &= attempt("free disk space", free_space)
    if ok and not a.quick:
        ok = attempt("end-to-end test", pipeline)
        if not a.keep:
            clean()
    print("READY" if ok else "NOT READY: fix the FAIL lines above, see SETUP.md")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
