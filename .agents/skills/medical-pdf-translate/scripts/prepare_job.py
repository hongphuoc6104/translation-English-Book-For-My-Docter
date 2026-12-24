#!/usr/bin/env python3
"""Stage 1 (Automated): Split pages, extract structured text/tables/images, OCR clean diagrams, emit Agent tasks."""
import argparse
import csv
import html
import json
import re
from collections import Counter
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

SKILL_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CHAPTERS_JSON = SKILL_DIR / "references" / "book_chapters.json"


def clean_str(s: str) -> str:
    return (
        s.replace("\u200b", "")
        .replace("\xad", "")
        .replace("\xa0", " ")
        .replace("\ufeff", "")
    )


def parse_pages_spec(spec: str, max_pages: int) -> list[int]:
    """Parse '18-22,38-42' -> sorted unique 1-indexed page numbers."""
    pages = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            for p in range(int(a.strip()), int(b.strip()) + 1):
                if 1 <= p <= max_pages:
                    pages.add(p)
        else:
            p = int(part)
            if 1 <= p <= max_pages:
                pages.add(p)
    return sorted(pages)


def resolve_pdf(root: Path, pdf_arg: str | None) -> Path:
    if pdf_arg:
        p = Path(pdf_arg)
        return p if p.is_absolute() else (root / p)
    pdfs = sorted(root.glob("*.pdf"))
    if not pdfs:
        raise FileNotFoundError(f"No PDF found in {root}")
    return pdfs[0]


def load_glossary(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    entries = []
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            src = row.get("source", "").strip()
            tgt = row.get("target", "").strip()
            lng = row.get("tgt_lng", "vi").strip().lower()
            if src and tgt and (not lng or lng.startswith("vi")):
                entries.append((src, tgt))
    entries.sort(key=lambda x: len(x[0]), reverse=True)
    return entries


def bbox_overlaps(b1, b2, tol=2.0) -> bool:
    return not (b1[2] <= b2[0] + tol or b1[0] >= b2[2] - tol or b1[3] <= b2[1] + tol or b1[1] >= b2[3] - tol)


def is_inside_any(bbox, regions, tol=3.0) -> bool:
    cx = (bbox[0] + bbox[2]) / 2.0
    cy = (bbox[1] + bbox[3]) / 2.0
    for r in regions:
        if (r[0] - tol) <= cx <= (r[2] + tol) and (r[1] - tol) <= cy <= (r[3] + tol):
            return True
    return False


def should_skip_text(text: str, role: str) -> bool:
    plain = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
    if not plain:
        return True
    if role in ("chapter_num", "author", "reference"):
        return True
    # Pure numbers, percentages, ranges, N/A, dashes
    if re.fullmatch(r"[\d\s\.,–\-−+<>=≤≥%/:()N/A—–]+", plain):
        return True
    if re.fullmatch(r"(?:[A-Z]{2,6})", plain):
        return True
    return False


def format_line_html(line: dict, base_size: float = 9.5) -> tuple[str, float, bool, int]:
    """Convert a PyMuPDF line dict into inline HTML preserving sup/sub/strong/em."""
    spans = [s for s in line.get("spans", []) if clean_str(s.get("text", ""))]
    if not spans:
        return "", 0.0, False, 0

    max_sz = max(s["size"] for s in spans)
    all_bold = all((s["flags"] & 16) != 0 for s in spans if s["text"].strip())
    color0 = spans[0]["color"]

    # Baseline estimate from largest non-superscript spans in this line
    main_spans = [s for s in spans if s["size"] >= max(base_size * 0.78, max_sz * 0.78)]
    ref_y = float(np.median([s["origin"][1] for s in main_spans])) if main_spans else float(spans[0]["origin"][1])

    parts = []
    for s in spans:
        raw = clean_str(s["text"])
        if not raw:
            continue
        esc = html.escape(raw, quote=False)
        if not raw.strip():
            parts.append(esc)
            continue
        sz = s["size"]
        oy = s["origin"][1]
        is_bold = bool(s["flags"] & 16) and not all_bold
        is_italic = bool(s["flags"] & 2)

        tag_open = ""
        tag_close = ""
        if sz < max_sz * 0.76 and oy < ref_y - 1.5 and len(raw.strip()) <= 14:
            tag_open, tag_close = "<sup>", "</sup>"
        elif sz < max_sz * 0.76 and oy > ref_y + 1.0 and len(raw.strip()) <= 6:
            tag_open, tag_close = "<sub>", "</sub>"
        else:
            if is_bold:
                tag_open += "<strong>"
                tag_close = "</strong>" + tag_close
            if is_italic:
                tag_open += "<em>"
                tag_close = "</em>" + tag_close
        parts.append(f"{tag_open}{esc}{tag_close}")

    joined = "".join(parts)
    # Clean redundant adjacent tags
    joined = joined.replace("</strong><strong>", "").replace("</em><em>", "").replace("</sup><sup>", "")
    return joined.strip(), max_sz, all_bold, color0


def detect_single_col_tables(page: pymupdf.Page, existing_bboxes: list, caption_bboxes: list) -> list[dict]:
    """Catch single-column horizontal-rule tables (like Table 1.3) missed by default find_tables()."""
    extra = []
    drawings = page.get_drawings()
    hlines = []
    for dr in drawings:
        r = dr["rect"]
        if r.height <= 3.0 and r.width >= 380.0:
            hlines.append((r.y0, r.x0, r.x1))
        for item in dr.get("items", []):
            if item[0] == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= 1.5 and abs(p2.x - p1.x) >= 380.0:
                    hlines.append((min(p1.y, p2.y), min(p1.x, p2.x), max(p1.x, p2.x)))
    # Deduplicate close horizontal lines
    hlines.sort()
    ys = []
    for y, x0, x1 in hlines:
        if not ys or abs(y - ys[-1][0]) > 3.0:
            ys.append((y, x0, x1))

    for cap_bbox, cap_text in caption_bboxes:
        if any(eb[1] >= cap_bbox[1] - 5 and eb[1] <= cap_bbox[3] + 100 for eb in existing_bboxes):
            continue
        # Find consecutive horizontal lines starting below caption with consistent row spacing (10..42pt)
        cand = [h for h in ys if h[0] >= cap_bbox[3] - 2]
        if len(cand) < 3:
            continue
        # Take contiguous group starting from cand[0]
        group = [cand[0]]
        for h in cand[1:]:
            gap = h[0] - group[-1][0]
            if 8.0 <= gap <= 55.0:
                group.append(h)
            else:
                break
        if len(group) < 3:
            continue
        tx0 = min(h[1] for h in group)
        tx1 = max(h[2] for h in group)
        ty0 = group[0][0]
        ty1 = group[-1][0]
        tbbox = [tx0, ty0, tx1, ty1]
        if any(bbox_overlaps(tbbox, eb) for eb in existing_bboxes):
            continue
        # Extract text lines falling into each row slot
        d = page.get_text("dict")
        raw_lines = []
        for b in d["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:
                if is_inside_any(ln["bbox"], [tbbox], tol=2.0):
                    t_html, _, _, _ = format_line_html(ln)
                    if t_html:
                        raw_lines.append((ln["bbox"][1], ln["bbox"][3], t_html))
        raw_lines.sort()
        rows = []
        for r_idx in range(len(group) - 1):
            ry0, ry1 = group[r_idx][0], group[r_idx + 1][0]
            cell_parts = [t for ly0, ly1, t in raw_lines if ry0 - 2 <= (ly0 + ly1) / 2 <= ry1 + 2]
            if cell_parts:
                rows.append([" ".join(cell_parts)])
        if rows:
            extra.append({"bbox": tbbox, "rows": rows, "ncols": 1, "single_col": True})
    return extra


def clean_cell(val) -> str:
    if val is None:
        return ""
    s = clean_str(str(val))
    s = re.sub(r"\s*\n\s*", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return html.escape(s, quote=False)


def normalize_ocr_label(text: str) -> str:
    s = text.strip()
    # Common RapidOCR artifacts on Roman numerals
    s = re.sub(r"\bGrade\s+l\b", "Grade I", s)
    s = re.sub(r"\bGrade\s+Il\b", "Grade II", s)
    s = re.sub(r"\bGrade\s+Ill\b", "Grade III", s)
    s = re.sub(r"\bGrade\s+lV\b", "Grade IV", s)
    return s


def is_diagram_label_valid(text: str, score: float, bbox: list, img_arr: np.ndarray) -> tuple[bool, float]:
    """Filter out drawing noise, single panel letters (A-E), Paris codes, and non-uniform photo regions."""
    s = text.strip()
    if score < 0.72 or len(s) < 2:
        return False, 999.0
    # Exclude pure symbols / single panel tags / unchanged endoscopic staging codes
    if re.fullmatch(r"[A-Fa-f]", s):
        return False, 999.0
    if re.fullmatch(r"[0Oo]-?(?:I|l|1)+(?:[pPaAbBcC]|s|S)?", s):
        return False, 999.0
    latin_letters = re.findall(r"[A-Za-z]", s)
    if len(latin_letters) < 2:
        return False, 999.0
    # Sample thin ring around bbox to detect uniform diagram background vs complex endoscopic photo
    h, w, _ = img_arr.shape
    x0, y0, x1, y1 = [int(v) for v in bbox]
    pad = 4
    ox0, oy0 = max(0, x0 - pad), max(0, y0 - pad)
    ox1, oy1 = min(w, x1 + pad), min(h, y1 + pad)
    border_pixels = []
    if oy0 < y0:
        border_pixels.append(img_arr[oy0:y0, ox0:ox1].reshape(-1, 3))
    if y1 < oy1:
        border_pixels.append(img_arr[y1:oy1, ox0:ox1].reshape(-1, 3))
    if ox0 < x0:
        border_pixels.append(img_arr[oy0:oy1, ox0:x0].reshape(-1, 3))
    if x1 < ox1:
        border_pixels.append(img_arr[oy0:oy1, x1:ox1].reshape(-1, 3))
    if not border_pixels:
        return False, 999.0
    ring = np.vstack(border_pixels).astype(np.float32)
    std_val = float(np.mean(np.std(ring, axis=0)))
    return std_val < 36.0, std_val


def run_ocr_on_image(ocr: RapidOCR, img_path: Path) -> list[dict]:
    arr = np.array(Image.open(img_path).convert("RGB"))
    res, _ = ocr(str(img_path))
    if not res:
        return []
    raw_valid = []
    for poly, text, score in res:
        xs = [float(p[0]) for p in poly]
        ys = [float(p[1]) for p in poly]
        bbox = [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)]
        ok, bg_std = is_diagram_label_valid(text, float(score), bbox, arr)
        if ok:
            raw_valid.append({
                "text": normalize_ocr_label(text),
                "score": round(float(score), 4),
                "bbox": bbox,
                "bg_std": round(bg_std, 1),
            })
    # Require >= 2 valid uniform-background labels to consider an image a labeled diagram (skips clinical photos)
    if len(raw_valid) < 2:
        return []
    # Merge vertically adjacent multi-line labels? Keep individual boxes cleanly labeled so agent sees exact text
    return raw_valid


def match_glossary_for_text(text: str, glossary: list[tuple[str, str]]) -> dict[str, str]:
    plain = re.sub(r"<[^>]+>", " ", text).lower()
    found = {}
    matched_spans = []
    for src, tgt in glossary:
        if re.search(r"\b" + re.escape(src.lower()) + r"\b", plain):
            if any(src.lower() in prev for prev in matched_spans):
                continue
            matched_spans.append(src.lower())
            found[src] = tgt
    return found


def find_new_terms(all_text: str, glossary: list[tuple[str, str]]) -> list[dict]:
    known_low = {s.lower() for s, _ in glossary}
    stop_abbr = {
        "THE", "AND", "FOR", "WITH", "NOT", "ALL", "TABLE", "FIGURE", "FIG", "MD", "DO", "PHD",
        "MS", "MPH", "BS", "USA", "LLC", "INC", "PDF", "DOI", "PMID", "ASGE", "ACG", "AGA", "ESGE",
        "FDA", "APAGE", "APSDE", "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII",
        "EGD", "ERCP", "EUS", "EMR", "ESD", "POEM", "FNA", "FNB", "DOAC", "DAPT", "LMWH", "INR",
        "PT", "ASA", "ULN", "AF", "CVA", "TIA", "PCI", "AVR", "VTE", "GI", "PPI", "NSAID", "HD",
        "TNM", "CPT", "BAE", "APC", "RFA", "PEG", "PEJ", "COPD", "CHF", "MI", "ALP", "AST", "ALT",
        "OCT", "EET", "LN", "HGT", "HGD", "OTSC",
    }
    abbrs = Counter()
    for m in re.findall(r"\b[A-Z]{2,}(?:-[A-Z0-9]{2,})*\b", all_text):
        if m not in stop_abbr and m.lower() not in known_low:
            abbrs[m] += 1
    paren = re.findall(r"([A-Za-z][A-Za-z\- ]{4,55}?)\s*[\(\[]([A-Z][A-Za-z0-9\-]{1,10})[\)\]]", all_text)
    cands = []
    seen = set()
    for term, ab in paren:
        t = re.sub(r"\s+", " ", term).strip(" ,.;:")
        words = t.split()
        if len(words) > 6:
            t = " ".join(words[-5:])
        if t.lower() not in known_low and t.lower() not in seen and len(t) >= 5:
            seen.add(t.lower())
            cands.append({"term": t, "abbr": ab, "type": "paren_def"})
    for ab, cnt in abbrs.most_common(40):
        if ab.lower() not in seen:
            cands.append({"term": ab, "count": cnt, "type": "abbr"})
    return cands


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", default=None)
    ap.add_argument("--chapter", type=int, default=None)
    ap.add_argument("--chapters", default=None, help="e.g. 1-4")
    ap.add_argument("--pages", default=None, help="1-indexed pages, e.g. 18-22,38-42")
    ap.add_argument("--job", default=None)
    ap.add_argument("--glossary", default=None)
    ap.add_argument("--max-chars-per-chunk", type=int, default=9000)
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--force", action="store_true", help="Re-prepare even if job already completed (QA OK)")
    args = ap.parse_args()

    root = Path.cwd()
    pdf_path = resolve_pdf(root, args.pdf)
    glossary_path = Path(args.glossary) if args.glossary else (root / "glossaries" / "gastro_vi_glossary.csv")
    glossary = load_glossary(glossary_path)

    doc = pymupdf.open(pdf_path)
    total_pages = len(doc)

    # Resolve target pages (1-indexed)
    if args.pages:
        pages_1idx = parse_pages_spec(args.pages, total_pages)
        default_job = "pages_" + args.pages.replace(",", "_").replace("-", "to")
    elif args.chapter or args.chapters:
        ch_data = json.loads(DEFAULT_CHAPTERS_JSON.read_text(encoding="utf-8"))["chapters"]
        ch_map = {c["chapter"]: c for c in ch_data}
        if args.chapter:
            c = ch_map[args.chapter]
            pages_1idx = list(range(c["start_page"], c["end_page"] + 1))
            default_job = f"ch_{args.chapter:02d}"
        else:
            a, b = [int(x) for x in args.chapters.split("-", 1)]
            pages_1idx = []
            for num in range(a, b + 1):
                if num in ch_map:
                    c = ch_map[num]
                    pages_1idx.extend(range(c["start_page"], c["end_page"] + 1))
            pages_1idx = sorted(set(pages_1idx))
            default_job = f"ch_{a:02d}_to_{b:02d}"
    else:
        raise SystemExit("Provide --chapter, --chapters, or --pages")

    job_name = args.job or default_job
    job_dir = root / "jobs" / job_name

    # Skip already completed jobs unless --force is explicitly passed
    qa_path = job_dir / "qa_report.json"
    out_pdf = job_dir / "output.vi.pdf"
    if not args.force and out_pdf.exists() and qa_path.exists():
        try:
            qa = json.loads(qa_path.read_text(encoding="utf-8"))
        except Exception:
            qa = {}
        if qa.get("status") == "OK":
            doc.close()
            print(f"SKIPPED job={job_name}: already completed (QA OK). Pass --force to re-prepare.")
            return

    orig_img_dir = job_dir / "images_orig"
    tasks_dir = job_dir / "tasks"
    orig_img_dir.mkdir(parents=True, exist_ok=True)
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Clean old source chunk files if re-preparing same job (preserve *_vi.json)
    for old in tasks_dir.glob("text_chunk_*.json"):
        if re.fullmatch(r"text_chunk_\d+\.json", old.name):
            old.unlink()

    # Save sliced source.pdf
    src_out = job_dir / "source.pdf"
    sdoc = pymupdf.open()
    for p1 in pages_1idx:
        sdoc.insert_pdf(doc, from_page=p1 - 1, to_page=p1 - 1)
    sdoc.save(src_out, garbage=4, deflate=True)
    sdoc.close()

    blocks_out = []
    trans_items = []
    next_tid = 1
    seen_xrefs = set()
    extracted_images = []
    raw_all_text = []
    last_table_block = None
    last_table_page = None
    in_references = False
    in_cpt = False

    def register_item(text_html: str, role: str) -> dict:
        nonlocal next_tid
        skip = should_skip_text(text_html, role)
        item_id = f"t{next_tid:04d}"
        next_tid += 1
        rec = {"id": item_id, "role": role, "text": text_html, "skip_translate": skip}
        if not skip:
            trans_items.append({"id": item_id, "role": role, "text": text_html})
        return rec

    for p1 in pages_1idx:
        page = doc[p1 - 1]
        raw_all_text.append(page.get_text("text"))

        # 1. Detect standard bordered tables via find_tables()
        ft = page.find_tables()
        detected_tables = []
        for tb in ft.tables:
            ext = tb.extract()
            if not ext or len(ext) < 1:
                continue
            cleaned_rows = [[clean_cell(c) for c in row] for row in ext]
            # Drop completely empty rows
            cleaned_rows = [r for r in cleaned_rows if any(c for c in r)]
            if not cleaned_rows:
                continue
            ncols = max(len(r) for r in cleaned_rows)
            detected_tables.append({"bbox": list(tb.bbox), "rows": cleaned_rows, "ncols": ncols, "single_col": False})

        # 2. Extract page text dict and identify table captions first
        pd = page.get_text("dict")
        caption_bboxes = []
        for b in pd["blocks"]:
            if b.get("type") != 0:
                continue
            btxt = clean_str(" ".join("".join(s["text"] for s in ln["spans"]) for ln in b["lines"])).strip()
            if re.match(r"^TABLE\s+\d+\.\d+", btxt, re.I):
                caption_bboxes.append((list(b["bbox"]), btxt))

        existing_tb_bboxes = [t["bbox"] for t in detected_tables]
        extra_tables = detect_single_col_tables(page, existing_tb_bboxes, caption_bboxes)
        all_tables = detected_tables + extra_tables
        table_bboxes = [t["bbox"] for t in all_tables]

        # 3. Collect reading-order page items (text blocks outside tables, tables, unique images)
        page_elements = []
        for t in all_tables:
            page_elements.append((t["bbox"][1], t["bbox"][0], "table", t))

        for im in page.get_images(full=True):
            xref = im[0]
            if xref in seen_xrefs:
                continue
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            r = rects[0]
            if r.width < 60 or r.height < 60:
                continue
            seen_xrefs.add(xref)
            info = doc.extract_image(xref)
            ext = info.get("ext", "png")
            fname = f"img_p{p1:03d}_x{xref}.{ext}"
            fpath = orig_img_dir / fname
            fpath.write_bytes(info["image"])
            im_obj = {"xref": xref, "file": fname, "width": info["width"], "height": info["height"], "page": p1, "bbox": [r.x0, r.y0, r.x1, r.y1]}
            extracted_images.append(im_obj)
            page_elements.append((r.y0, r.x0, "image", im_obj))

        # Check chapter-start marker on this page
        page_chapter_num = None
        for b in pd["blocks"]:
            if b.get("type") != 0:
                continue
            if is_inside_any(b["bbox"], table_bboxes):
                continue
            lines_info = []
            for ln in b["lines"]:
                if is_inside_any(ln["bbox"], table_bboxes, tol=1.5):
                    continue
                lh, max_sz, all_bold, color0 = format_line_html(ln)
                plain = re.sub(r"<[^>]+>", "", lh).strip()
                if plain:
                    lines_info.append((ln["bbox"], lh, plain, max_sz, all_bold, color0))
            if not lines_info:
                continue
            # Split distinct leading sub-lines (author line, h2 heading, TABLE X.Y label) from body paragraph
            split_groups = []
            cur_g = [lines_info[0]]
            for li in lines_info[1:]:
                prev = cur_g[-1]
                prev_plain, prev_sz, prev_bold, prev_col = prev[2], prev[3], prev[4], prev[5]
                cur_plain, cur_sz, cur_bold, cur_col = li[2], li[3], li[4], li[5]
                is_prev_author = bool(re.search(r",\s*(?:MD|DO|PhD|MS|MPH|MBBS|FACG|FASGE)\b", prev_plain)) and len(prev_plain) < 90
                is_prev_heading = (prev_sz >= 11.5 and cur_sz < prev_sz - 1.5) or (prev_col != cur_col and abs(prev_sz - cur_sz) >= 1.2)
                is_prev_tablabel = bool(re.fullmatch(r"TABLE\s+\d+\.\d+", prev_plain, re.I))
                is_prev_perm_end = bool(re.search(r"(?:With permission\.|permission\))\s*$", prev_plain))
                if is_prev_author or is_prev_heading or is_prev_tablabel or is_prev_perm_end:
                    split_groups.append(cur_g)
                    cur_g = [li]
                else:
                    cur_g.append(li)
            split_groups.append(cur_g)
            for grp in split_groups:
                page_elements.append((grp[0][0][1], grp[0][0][0], "text_block", grp))

        page_elements.sort(key=lambda e: (round(e[0], 1), round(e[1], 1)))

        # Convert elements into unified document blocks
        saw_chapter_num_on_page = False
        for _, _, kind, payload in page_elements:
            if kind == "image":
                blocks_out.append({"type": "image", "file": payload["file"], "page": p1, "width": payload["width"], "height": payload["height"]})
                continue

            if kind == "table":
                tb = payload
                # Merge table continuing across top of next page (same column count, no caption right above)
                is_continuation = (
                    last_table_block is not None
                    and last_table_page == p1 - 1
                    and tb["bbox"][1] < 95
                    and last_table_block["ncols"] == tb["ncols"]
                )
                # Build cell items
                row_objs = []
                for r_i, row in enumerate(tb["rows"]):
                    cell_objs = []
                    for c_val in row:
                        cell_objs.append(register_item(c_val, "table_cell"))
                    row_objs.append(cell_objs)
                if is_continuation:
                    last_table_block["rows"].extend(row_objs)
                    last_table_page = p1
                else:
                    r0_plain = re.sub(r"<[^>]+>", "", tb["rows"][0][0]).strip() if tb["rows"] and tb["rows"][0] else ""
                    has_hdr = (tb["ncols"] >= 2) and not re.match(r"^(?:Class|Grade)\s+\d", r0_plain, re.I)
                    tblock = {"type": "table", "page": p1, "ncols": tb["ncols"], "has_header": has_hdr, "rows": row_objs}
                    blocks_out.append(tblock)
                    last_table_block = tblock
                    last_table_page = p1
                continue

            # text_block
            lines_info = payload
            joined_plain = " ".join(x[2] for x in lines_info).strip()
            joined_html = " ".join(x[1] for x in lines_info).strip()
            max_sz = max(x[3] for x in lines_info)
            first_bb = lines_info[0][0]
            all_bold = all(x[4] for x in lines_info)

            # Skip pure page numbers at bottom/top margins
            if first_bb[1] > page.rect.height - 45 and re.fullmatch(r"\d+", joined_plain):
                continue

            # Determine role
            if re.fullmatch(r"\d\s*\d?", joined_plain) and first_bb[1] < 120 and max_sz >= 13:
                num_clean = re.sub(r"\s+", "", joined_plain)
                saw_chapter_num_on_page = True
                in_references = False
                in_cpt = False
                last_table_block = None
                blocks_out.append({"type": "chapter_num", "page": p1, "text": num_clean})
                continue

            if max_sz >= 18 and first_bb[1] < 280:
                in_references = False
                in_cpt = False
                last_table_block = None
                rec = register_item(joined_html, "chapter_title")
                blocks_out.append({"type": "chapter_title", "page": p1, **rec})
                continue

            if first_bb[1] < 320 and re.search(r",\s*(?:MD|DO|PhD|MS|MPH|MBBS|FACG|FASGE)\b", joined_plain) and len(joined_plain) < 120:
                # Author line (keep original English)
                blocks_out.append({"type": "author", "page": p1, "text": joined_plain})
                continue

            if re.match(r"^TABLE\s+\d+\.\d+", joined_plain, re.I):
                last_table_block = None
                in_references = False
                in_cpt = False
                rec = register_item(joined_html, "table_caption")
                blocks_out.append({"type": "table_caption", "page": p1, **rec})
                continue

            # If previous block is standalone 'TABLE X.Y', merge its title line into a single table_caption
            if blocks_out and blocks_out[-1]["type"] == "table_caption" and re.fullmatch(r"TABLE\s+\d+\.\d+", re.sub(r"<[^>]+>", "", blocks_out[-1]["text"]).strip(), re.I) and len(joined_plain) < 200:
                prev_b = blocks_out[-1]
                prev_b["text"] = f"{prev_b['text']}: {joined_html}"
                # Sync translatable item text
                for ti in trans_items:
                    if ti["id"] == prev_b["id"]:
                        ti["text"] = prev_b["text"]
                        break
                continue

            # Continuation lines of an immediately preceding figure_caption
            if blocks_out and blocks_out[-1]["type"] == "figure_caption" and not re.match(r"^(?:TABLE|FIGURE)\s+\d", joined_plain, re.I) and max_sz <= 11.0 and blocks_out[-1]["page"] == p1 and len(blocks_out[-1]["text"]) < 1200 and not re.match(r"^[A-Z][a-z]+(?: [a-z]+){0,3}:", joined_plain):
                prev_b = blocks_out[-1]
                prev_b["text"] = f"{prev_b['text']} {joined_html}"
                for ti in trans_items:
                    if ti["id"] == prev_b["id"]:
                        ti["text"] = prev_b["text"]
                        break
                continue

            if re.match(r"^FIGURE\s+\d+\.\d+", joined_plain, re.I):
                in_references = False
                in_cpt = False
                rec = register_item(joined_html, "figure_caption")
                blocks_out.append({"type": "figure_caption", "page": p1, **rec})
                continue

            if re.fullmatch(r"(?:Bibliography|References)", joined_plain, re.I):
                in_references = True
                in_cpt = False
                last_table_block = None
                rec = register_item(joined_html, "h2")
                blocks_out.append({"type": "h2", "page": p1, **rec})
                continue

            if re.fullmatch(r"CPT Codes", joined_plain, re.I):
                in_cpt = True
                in_references = False
                last_table_block = None
                rec = register_item(joined_html, "h2")
                blocks_out.append({"type": "h2", "page": p1, **rec})
                continue

            if in_references:
                blocks_out.append({"type": "reference", "page": p1, "text": joined_html})
                continue

            if in_cpt and re.match(r"^\d{5}\b", joined_plain):
                rec = register_item(joined_html, "cpt_item")
                blocks_out.append({"type": "cpt_item", "page": p1, **rec})
                continue

            # Section headings (larger font or colored heading <= ~90 chars)
            if (max_sz >= 11.8 or (all_bold and max_sz >= 10.2 and len(joined_plain) < 80)) and len(joined_plain) < 110 and not joined_plain.endswith("."):
                role = "h2" if max_sz >= 11.8 else "h3"
                in_cpt = False
                rec = register_item(joined_html, role)
                blocks_out.append({"type": role, "page": p1, **rec})
                continue

            # Table footnotes/citations right below tables
            if re.match(r"^\(?(?:Reprinted|Data from|From |Key priority indicators|EMR,\s|DAPT,\s|AF,\s|ASA Physical Status)", joined_plain):
                last_table_block = None
                if re.match(r"^\(?(?:Reprinted|Data from|From |ASA Physical Status)", joined_plain) and len(joined_plain) > 60:
                    blocks_out.append({"type": "table_note", "page": p1, "text": joined_html, "skip_translate": True})
                else:
                    rec = register_item(joined_html, "table_note")
                    blocks_out.append({"type": "table_note", "page": p1, **rec})
                continue

            # List items
            if re.match(r"^(?:•|◦|\d+\.|[a-z]\.|[ivx]+\.)\s+", joined_plain):
                is_sub = bool(re.match(r"^(?:•|◦|[a-z]\.|[ivx]+\.)\s+", joined_plain))
                rec = register_item(joined_html, "list_item_sub" if is_sub else "list_item")
                blocks_out.append({"type": rec["role"], "page": p1, **rec})
                continue

            # Normal paragraph
            rec = register_item(joined_html, "paragraph")
            blocks_out.append({"type": "paragraph", "page": p1, **rec})

    doc.close()

    # 4. Run RapidOCR on extracted images to find clean labeled diagrams only
    image_label_tasks = []
    if not args.no_ocr and extracted_images:
        ocr = RapidOCR()
        for im in extracted_images:
            labels = run_ocr_on_image(ocr, orig_img_dir / im["file"])
            if labels:
                image_label_tasks.append({
                    "file": im["file"],
                    "page": im["page"],
                    "width": im["width"],
                    "height": im["height"],
                    "labels": [
                        {
                            "id": f"{im['file']}#{li+1}",
                            "text": lb["text"],
                            "bbox": lb["bbox"],
                            "align": "center",
                            "bold": True if re.match(r"^(?:Grade|HGD|Intramucosal|Submucosal)", lb["text"]) else False,
                            "translate": True,
                        }
                        for li, lb in enumerate(labels)
                    ],
                })

    img_task_path = tasks_dir / "image_labels.json"
    img_task_path.write_text(json.dumps(image_label_tasks, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. Split translatable text items into balanced chunks with matched glossary hints
    chunks = []
    cur_items = []
    cur_chars = 0
    for it in trans_items:
        ln = len(it["text"])
        if cur_items and cur_chars + ln > args.max_chars_per_chunk:
            chunks.append(cur_items)
            cur_items = []
            cur_chars = 0
        cur_items.append(it)
        cur_chars += ln
    if cur_items:
        chunks.append(cur_items)

    for ci, part in enumerate(chunks, 1):
        combined_text = "\n".join(x["text"] for x in part)
        matched = match_glossary_for_text(combined_text, glossary)
        out_chunk = {
            "chunk": ci,
            "matched_glossary": matched,
            "items": part,
        }
        (tasks_dir / f"text_chunk_{ci:02d}.json").write_text(json.dumps(out_chunk, ensure_ascii=False, indent=2), encoding="utf-8")

    # 6. Candidate new glossary terms
    new_terms = find_new_terms("\n".join(raw_all_text), glossary)
    (job_dir / "new_terms_candidates.json").write_text(json.dumps(new_terms, ensure_ascii=False, indent=2), encoding="utf-8")

    # 7. Save structure.json
    structure = {
        "job": job_name,
        "source_pdf": str(pdf_path),
        "pages_1idx": pages_1idx,
        "image_count": len(extracted_images),
        "diagram_task_count": len(image_label_tasks),
        "translatable_count": len(trans_items),
        "chunk_count": len(chunks),
        "blocks": blocks_out,
    }
    (job_dir / "structure.json").write_text(json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8")

    total_labels = sum(len(d["labels"]) for d in image_label_tasks)
    print(
        f"PREPARED job={job_name}: {len(pages_1idx)} pages, {len(trans_items)} translatable items in {len(chunks)} chunks, "
        f"{len(extracted_images)} unique images ({len(image_label_tasks)} diagrams / {total_labels} labels), "
        f"{len(new_terms)} new term candidates -> {job_dir}"
    )


if __name__ == "__main__":
    main()
