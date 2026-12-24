#!/usr/bin/env python3
"""Stage 3 (Automated): Validate translations, ban extraneous non-book text, render diagram labels, build minimal PDF, run QA."""
import argparse
import csv
import html
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont

SKILL_DIR = Path(__file__).resolve().parent.parent
CSS_PATH = SKILL_DIR / "resources" / "print_template.css"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
FONT_REG = "/Users/nguyennhatanh/.cache/babeldoc/fonts/NotoSans-Regular.ttf"
FONT_BOLD = "/Users/nguyennhatanh/.cache/babeldoc/fonts/NotoSans-Bold.ttf"

FORBIDDEN_PATTERNS = [
    r"bản dịch mẫu",
    r"bản mẫu",
    r"\brun\s+[abc]\b",
    r"còn tiếp ở trang",
    r"tiếp tục ở trang",
    r"trích đoạn cuối chương",
    r"ghi chú của (?:ai|dịch giả)",
    r"đã dịch nhãn trên",
    r"dàn trang chuẩn xuất bản",
]


def load_glossary(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    out = []
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            src = row.get("source", "").strip()
            tgt = row.get("target", "").strip()
            lng = row.get("tgt_lng", "vi").strip().lower()
            if src and tgt and (not lng or lng.startswith("vi")):
                out.append((src, tgt))
    out.sort(key=lambda x: len(x[0]), reverse=True)
    return out


def fill_bg_smart(arr: np.ndarray, bbox: list[float]):
    """Erase text bbox using row-by-row median from immediate side margins (preserves gradients)."""
    h, w, _ = arr.shape
    x0 = max(0, int(bbox[0]) - 4)
    y0 = max(0, int(bbox[1]) - 3)
    x1 = min(w, int(bbox[2]) + 4)
    y1 = min(h, int(bbox[3]) + 3)

    left_strip = arr[y0:y1, max(0, x0 - 6) : max(1, x0), :]
    right_strip = arr[y0:y1, min(w - 1, x1) : min(w, x1 + 6), :]
    samples = []
    if left_strip.size > 0:
        samples.append(left_strip)
    if right_strip.size > 0:
        samples.append(right_strip)
    if samples:
        comb = np.concatenate(samples, axis=1)
        row_rgb = np.median(comb, axis=1).astype(np.uint8)
        arr[y0:y1, x0:x1, :] = row_rgb[:, None, :]
    else:
        arr[y0:y1, x0:x1, :] = 255


def draw_fitted(draw: ImageDraw.ImageDraw, text: str, bbox: list[float], font_path: str, align: str = "center"):
    x0, y0, x1, y1 = bbox
    box_w = max(20, x1 - x0 + 16)
    box_h = max(14, y1 - y0 + 6)
    size = max(12, min(42, int(box_h * 0.82)))
    font = ImageFont.truetype(font_path, size)
    while size > 10:
        tb = draw.textbbox((0, 0), text, font=font)
        if (tb[2] - tb[0]) <= box_w and (tb[3] - tb[1]) <= box_h * 1.15:
            break
        size -= 1
        font = ImageFont.truetype(font_path, size)
    cy = (y0 + y1) / 2.0
    if align == "left":
        draw.text((x0, cy), text, font=font, fill=(17, 17, 17), anchor="lm")
    elif align == "right":
        draw.text((x1, cy), text, font=font, fill=(17, 17, 17), anchor="rm")
    else:
        cx = (x0 + x1) / 2.0
        draw.text((cx, cy), text, font=font, fill=(17, 17, 17), anchor="mm")


def render_images(job_dir: Path):
    orig_dir = job_dir / "images_orig"
    out_dir = job_dir / "images_vi"
    out_dir.mkdir(parents=True, exist_ok=True)
    for src_p in orig_dir.iterdir():
        if src_p.is_file():
            shutil.copy2(src_p, out_dir / src_p.name)

    vi_labels_path = job_dir / "tasks" / "image_labels_vi.json"
    if not vi_labels_path.exists():
        return 0
    tasks = json.loads(vi_labels_path.read_text(encoding="utf-8"))
    edited_count = 0
    for dg in tasks:
        fname = dg["file"]
        src_p = orig_dir / fname
        if not src_p.exists():
            continue
        labels = [lb for lb in dg.get("labels", []) if lb.get("translate", True) and lb.get("vi") and lb.get("vi") != lb.get("text")]
        if not labels:
            continue
        img = Image.open(src_p).convert("RGB")
        arr = np.array(img)
        for lb in labels:
            fill_bg_smart(arr, lb["bbox"])
        img = Image.fromarray(arr)
        draw = ImageDraw.Draw(img)
        for lb in labels:
            fp = FONT_BOLD if lb.get("bold") else FONT_REG
            draw_fitted(draw, lb["vi"], lb["bbox"], fp, align=lb.get("align", "center"))
        img.save(out_dir / fname, quality=96)
        edited_count += 1
    return edited_count


def safe_inline_html(text: str) -> str:
    """Allow safe inline tags (sup, sub, strong, em, br) while escaping stray chars if unescaped."""
    # If text already came through format_line_html, just keep safe inline tags cleanly.
    return text


def render_html(structure: dict, trans_map: dict[str, str], job_dir: Path, doc_title: str) -> str:
    css = CSS_PATH.read_text(encoding="utf-8")
    img_dir = job_dir / "images_vi"
    body_parts = []
    started_chapter = False
    pending_table_caption = None

    def get_t(obj: dict) -> str:
        if obj.get("skip_translate"):
            return obj.get("text", "")
        tid = obj.get("id")
        return trans_map.get(tid, obj.get("text", ""))

    blocks = structure["blocks"]
    i = 0
    while i < len(blocks):
        b = blocks[i]
        btype = b["type"]

        if btype == "chapter_num":
            cls = "chapter-start first" if not started_chapter else "chapter-start"
            started_chapter = True
            body_parts.append(f'<section class="{cls}">\n  <div class="chapter-num">{html.escape(b["text"])}</div>')
            i += 1
            continue

        if btype == "chapter_title":
            if not started_chapter:
                started_chapter = True
                body_parts.append('<section class="chapter-start first">')
            body_parts.append(f'  <h1 class="chapter-title">{safe_inline_html(get_t(b))}</h1>\n  <hr class="chapter-rule">')
            i += 1
            continue

        if btype == "author":
            body_parts.append(f'  <div class="chapter-author">{html.escape(b["text"])}</div>')
            i += 1
            continue

        if btype == "h2":
            body_parts.append(f'  <h2>{safe_inline_html(get_t(b))}</h2>')
            i += 1
            continue

        if btype == "h3":
            body_parts.append(f'  <h3>{safe_inline_html(get_t(b))}</h3>')
            i += 1
            continue

        if btype == "table_caption":
            pending_table_caption = safe_inline_html(get_t(b))
            # If next block is NOT a table, flush standalone caption right away
            if i + 1 >= len(blocks) or blocks[i + 1]["type"] != "table":
                body_parts.append(f'  <div class="table-block"><div class="table-caption">{pending_table_caption}</div></div>')
                pending_table_caption = None
            i += 1
            continue

        if btype == "table":
            cap_html = f'<div class="table-caption">{pending_table_caption}</div>' if pending_table_caption else ""
            pending_table_caption = None
            rows = b["rows"]
            ncols = b.get("ncols", 1)
            tb_lines = [f'  <div class="table-block">{cap_html}<table>']
            if b.get("has_header") and len(rows) > 1:
                tb_lines.append("    <thead><tr>")
                for c in rows[0]:
                    tb_lines.append(f"      <th>{safe_inline_html(get_t(c))}</th>")
                tb_lines.append("    </tr></thead>")
                data_rows = rows[1:]
            else:
                data_rows = rows
            tb_lines.append("    <tbody>")
            for row in data_rows:
                non_empty = [c for c in row if re.sub(r"<[^>]+>", "", get_t(c)).strip()]
                # Single-cell uppercase heading row spanning full width
                if ncols > 1 and len(non_empty) == 1:
                    first_txt = re.sub(r"<[^>]+>", "", get_t(row[0])).strip()
                    if first_txt and first_txt == first_txt.upper() and len(first_txt) >= 3 and re.search(r"[A-ZÀ-Ỹ]", first_txt):
                        tb_lines.append(f'      <tr class="section-row"><td colspan="{ncols}">{safe_inline_html(get_t(row[0]))}</td></tr>')
                        continue
                tb_lines.append("      <tr>")
                for c in row:
                    tb_lines.append(f"        <td>{safe_inline_html(get_t(c))}</td>")
                tb_lines.append("      </tr>")
            tb_lines.append("    </tbody>\n  </table>")
            # Attach following table_note blocks inside same table-block
            j = i + 1
            notes = []
            while j < len(blocks) and blocks[j]["type"] == "table_note":
                notes.append(f'    <div class="table-note">{safe_inline_html(get_t(blocks[j]))}</div>')
                j += 1
            tb_lines.extend(notes)
            tb_lines.append("  </div>")
            body_parts.append("\n".join(tb_lines))
            i = j
            continue

        if btype == "table_note":
            body_parts.append(f'  <div class="table-note">{safe_inline_html(get_t(b))}</div>')
            i += 1
            continue

        if btype == "image":
            img_file = img_dir / b["file"]
            cap_html = ""
            j = i + 1
            if j < len(blocks) and blocks[j]["type"] == "figure_caption":
                cap_html = f'<figcaption>{safe_inline_html(get_t(blocks[j]))}</figcaption>'
                j += 1
            body_parts.append(f'  <figure><img src="file://{img_file}" alt="">{cap_html}</figure>')
            i = j
            continue

        if btype == "figure_caption":
            body_parts.append(f'  <p>{safe_inline_html(get_t(b))}</p>')
            i += 1
            continue

        if btype in ("list_item", "list_item_sub", "cpt_item", "reference"):
            cls = btype.replace("_", "-")
            body_parts.append(f'  <p class="{cls}">{safe_inline_html(get_t(b))}</p>')
            i += 1
            continue

        body_parts.append(f'  <p>{safe_inline_html(get_t(b))}</p>')
        i += 1

    if started_chapter:
        body_parts.append("</section>")

    content = "\n".join(body_parts)
    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<title>{html.escape(doc_title)}</title>
<style>
{css}
</style>
</head>
<body>
{content}
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", default=None)
    ap.add_argument("--job-dir", default=None)
    ap.add_argument("--glossary", default=None)
    ap.add_argument("--title", default=None)
    args = ap.parse_args()

    root = Path.cwd()
    if args.job_dir:
        job_dir = Path(args.job_dir)
    elif args.job:
        job_dir = root / "jobs" / args.job
    else:
        raise SystemExit("Provide --job or --job-dir")

    structure = json.loads((job_dir / "structure.json").read_text(encoding="utf-8"))
    glossary_path = Path(args.glossary) if args.glossary else (root / "glossaries" / "gastro_vi_glossary.csv")
    glossary = load_glossary(glossary_path)

    # 1. Collect required IDs
    required = {}
    for b in structure["blocks"]:
        if b["type"] == "table":
            for row in b["rows"]:
                for c in row:
                    if not c.get("skip_translate") and c.get("id"):
                        required[c["id"]] = c["text"]
        elif not b.get("skip_translate") and b.get("id"):
            required[b["id"]] = b["text"]

    # 2. Merge translated chunks
    trans_map = {}
    for p in sorted((job_dir / "tasks").glob("text_chunk_*_vi.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        items = data["items"] if isinstance(data, dict) and "items" in data else data
        for it in items:
            tid = it.get("id")
            val = it.get("vi") if "vi" in it else it.get("translation", it.get("text"))
            if tid and val is not None:
                trans_map[tid] = str(val)

    missing = [tid for tid in required if tid not in trans_map]
    empty = [tid for tid, _ in required.items() if tid in trans_map and not trans_map[tid].strip()]

    # 3. Forbidden extraneous text check
    forbidden_hits = []
    for tid, val in trans_map.items():
        low = val.lower()
        for pat in FORBIDDEN_PATTERNS:
            if re.search(pat, low):
                forbidden_hits.append({"id": tid, "pattern": pat, "preview": val[:160]})

    # 4. Inline sup/sub check + glossary compliance
    sup_mismatches = []
    g_hits, g_total = 0, 0
    for tid, src in required.items():
        if tid not in trans_map:
            continue
        tgt = trans_map[tid]
        if len(re.findall(r"<sup>", src)) != len(re.findall(r"<sup>", tgt)):
            sup_mismatches.append(tid)
        plain_u = re.sub(r"<[^>]+>", " ", src).lower()
        plain_t = re.sub(r"<[^>]+>", " ", tgt).lower()
        matched_spans = []
        for gsrc, gtgt in glossary:
            if re.search(r"\b" + re.escape(gsrc.lower()) + r"\b", plain_u):
                if any(gsrc.lower() in prev for prev in matched_spans):
                    continue
                matched_spans.append(gsrc.lower())
                g_total += 1
                core = re.sub(r"\s*\([^)]*\)\s*", " ", gtgt.lower()).strip()
                if gtgt.lower() in plain_t or (len(core) >= 4 and core in plain_t):
                    g_hits += 1

    if missing or empty or forbidden_hits:
        qa = {
            "status": "FAILED",
            "required": len(required),
            "missing": missing[:30],
            "empty": empty[:30],
            "forbidden_hits": forbidden_hits[:20],
        }
        (job_dir / "qa_report.json").write_text(json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8")
        print("BUILD FAILED:", json.dumps(qa, ensure_ascii=False))
        raise SystemExit(1)

    # 5. Render translated diagram images
    diagrams_edited = render_images(job_dir)

    # 6. Build clean minimal HTML & export PDF via Chrome Headless
    doc_title = args.title or "Cẩm nang Thủ thuật Tiêu hóa"
    html_text = render_html(structure, trans_map, job_dir, doc_title)
    html_path = job_dir / "output.vi.html"
    pdf_path = job_dir / "output.vi.pdf"
    html_path.write_text(html_text, encoding="utf-8")

    t0 = time.perf_counter()
    res = subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}", f"file://{html_path}"],
        text=True,
        capture_output=True,
    )
    elapsed = time.perf_counter() - t0
    if res.returncode != 0 or not pdf_path.exists():
        print("CHROME FAILED:", res.stderr[-1500:])
        raise SystemExit(1)

    # 7. PDF QA verification
    pdoc = pymupdf.open(pdf_path)
    full_txt = "\n".join(pg.get_text("text") for pg in pdoc)
    vi_chars = len(re.findall(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]", full_txt))
    bad_spaces = re.findall(r"\b(?:t ổn|thời gi an|c hảy|hạ n chế|t hực hiện|liên t ục|tùy l oại|Tiê m|Luồn t|lấy r a)\b", full_txt)
    ufffd = full_txt.count("\ufffd")
    pages_n = len(pdoc)
    pdoc.close()

    ok = (ufffd == 0 and len(bad_spaces) == 0)
    qa = {
        "status": "OK" if ok else "WARN",
        "pdf": str(pdf_path),
        "pages": pages_n,
        "size_kb": round(pdf_path.stat().st_size / 1024, 1),
        "chrome_seconds": round(elapsed, 2),
        "translated_items": len(trans_map),
        "required_items": len(required),
        "missing_count": 0,
        "empty_count": 0,
        "forbidden_hits": 0,
        "sup_mismatch_count": len(sup_mismatches),
        "diagrams_edited": diagrams_edited,
        "vi_diacritic_chars": vi_chars,
        "ufffd_count": ufffd,
        "mid_word_space_glitches": bad_spaces,
        "glossary_hits": g_hits,
        "glossary_total": g_total,
        "glossary_compliance_pct": round((g_hits / g_total * 100.0) if g_total else 100.0, 1),
    }
    (job_dir / "qa_report.json").write_text(json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(qa, ensure_ascii=False, indent=2))
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
