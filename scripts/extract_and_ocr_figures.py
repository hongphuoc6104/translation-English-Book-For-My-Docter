#!/usr/bin/env python3
"""Extract 4 figures from sample_20pages.pdf and run RapidOCR on the 3 labeled diagrams."""
import json
from pathlib import Path
import pymupdf
from rapidocr_onnxruntime import RapidOCR

ROOT = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
SAMPLE_PDF = ROOT / "benchmark" / "sample_20pages.pdf"
ORIG_DIR = ROOT / "benchmark" / "run_c_retypeset" / "images_orig"
OCR_OUT = ROOT / "benchmark" / "run_c_retypeset" / "ocr_boxes.json"

TARGETS = {
    48: "fig_1_1_mallampati.jpg",
    82: "fig_10_1_staging.jpg",
    85: "fig_10_2_paris.jpg",
    86: "fig_10_3_emr.jpg",
}


def main():
    ORIG_DIR.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open(SAMPLE_PDF)
    extracted = {}
    for xref, fname in TARGETS.items():
        info = doc.extract_image(xref)
        out_p = ORIG_DIR / fname
        out_p.write_bytes(info["image"])
        extracted[fname] = {
            "xref": xref,
            "width": info["width"],
            "height": info["height"],
            "ext": info["ext"],
            "size_kb": round(len(info["image"]) / 1024, 1),
            "path": str(out_p),
        }
        print(f"Extracted {fname}: {info['width']}x{info['height']} ({len(info['image'])/1024:.1f} KB)")
    doc.close()

    ocr = RapidOCR()
    results = {"images": extracted, "ocr": {}}
    for fname in ["fig_1_1_mallampati.jpg", "fig_10_1_staging.jpg", "fig_10_2_paris.jpg"]:
        img_path = str(ORIG_DIR / fname)
        res, elapse = ocr(img_path)
        boxes = []
        if res:
            for item in res:
                poly, text, score = item
                xs = [float(p[0]) for p in poly]
                ys = [float(p[1]) for p in poly]
                boxes.append({
                    "text": text,
                    "score": round(float(score), 4),
                    "bbox": [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)],
                    "poly": [[round(float(p[0]), 1), round(float(p[1]), 1)] for p in poly],
                })
        results["ocr"][fname] = {"elapse": elapse, "boxes": boxes}
        print(f"\n=== OCR {fname} ({len(boxes)} boxes) ===")
        for b in boxes:
            print(f"  {b['bbox']} ({b['score']:.2f}): {b['text']!r}")

    OCR_OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nSaved OCR results -> {OCR_OUT}")


if __name__ == "__main__":
    main()
