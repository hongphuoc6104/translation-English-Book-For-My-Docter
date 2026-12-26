#!/usr/bin/env python3
import argparse
import bisect
import html
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_columns as pc
from book_runner import chapter_state, stamp_number, vi_title
from common import CSS_PATH, OUTPUT_DIR, book_glossaries, book_pdf, find_chrome, find_font_dir, job_dir, load_book, load_glossary, match_glossary, read_json, strip_tags, write_json

REFS = re.compile(r"(?:^|[,;:.]?\s+)((?:\d{1,3}(?:\.?e\d+)?[ftb]*(?:\s*[–-]\s*\d{1,3}(?:\.?e\d+)?[ftb]*)?)(?:\s*,\s*(?:\d{1,3}(?:\.?e\d+)?[ftb]*(?:\s*[–-]\s*\d{1,3}(?:\.?e\d+)?[ftb]*)?))*)\s*[,.]?\s*$")


def printed_pages(book, doc):
    seen = {}
    for c in book["chapters"]:
        for p in range(c["start_page"], c["end_page"] + 1):
            pg = doc[p - 1]
            h, w = pg.rect.height, pg.rect.width
            seen[p] = {int(x[4]) for x in pg.get_text("words") if (x[1] < 56 or x[3] > h - 72) and (x[0] < 130 or x[2] > w - 130) and re.fullmatch(r"\d{1,3}", x[4])}
    out, votes = {}, Counter(n - p for p, ns in seen.items() for n in ns)
    ordered = sorted(seen)
    for i, p in enumerate(ordered):
        local = Counter(n - q for q in ordered[max(0, i - 6):i + 7] for n in seen[q])
        best = [d for d, k in local.most_common(4) if p + d in seen[p] and k > 1]
        if best:
            out[p + best[0]] = p
    if not out and votes:
        d = votes.most_common(1)[0][0]
        out = {p + d: p for p in ordered}
    return out


def index_entries(book, doc):
    a, b = book["index"]
    ncol = book.get("index_cols", 2)
    entries = []
    for p in range(a, b + 1):
        pg = doc[p - 1]
        W, H = pg.rect.width, pg.rect.height
        segs = []
        for bl in pg.get_text("dict", flags=pc.FLAGS & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
            for ln in bl.get("lines", []):
                t = pc.clean("".join(s["text"] for s in ln["spans"])).replace("\xad", "-").strip()
                y = ln["spans"][0]["origin"][1]
                if t and 52 < y < H - 48 and not any(re.search(z, t) for z in pc.DEFAULTS["ignore"]):
                    segs.append((ln["bbox"][0], y, ln["bbox"][2], t, all("Bold" in s["font"] for s in ln["spans"])))
        if p == a:
            segs = [s for s in segs if s[1] > book.get("index_top", 60)]
        if not segs:
            continue
        L, R = min(s[0] for s in segs), max(s[2] for s in segs)
        cw = (R - L) / ncol
        for k in range(ncol):
            col = [s for s in segs if k == min(ncol - 1, int((s[0] - L + 4) / cw))]
            rows = []
            for s in sorted(col, key=lambda s: (s[1], s[0])):
                if rows and abs(rows[-1][1] - s[1]) < 3:
                    rows[-1] = [rows[-1][0], rows[-1][1], max(rows[-1][2], s[2]), rows[-1][3] + " " + s[3], rows[-1][4] and s[4]]
                else:
                    rows.append(list(s))
            if not rows:
                continue
            x0 = min(r[0] for r in rows)
            steps = sorted({round(r[0] - x0) for r in rows})
            for x, y, x1, t, bold in rows:
                if re.fullmatch(r"[A-Z]", t) or re.search(r"(?i)\(cont(?:inued|\.|’d)?\.?\s*\)", t) or re.search(r"(?i)page numbers|^note[:\s]", t):
                    continue
                entries.append([round(x - x0, 1), t, p])
    out = []
    for ind, t, p in entries:
        prev = out[-1] if out else None
        numeric = re.match(r"^[\d–\-, ftb.e]+$", t)
        if prev and (numeric or prev["raw"].rstrip().endswith((",", "-", "–")) and ind > prev["ind"] + 3 or not re.search(r"\d[ftb]*\s*$", prev["raw"]) and ind > prev["ind"] + 13 and re.match(r"[a-z(]", t)):
            joiner = "" if re.search(r"[A-Za-z]-$", prev["raw"]) else " "
            prev["raw"] = (prev["raw"][:-1] if joiner == "" else prev["raw"]) + joiner + t
            continue
        out.append({"ind": ind, "raw": t, "page": p})
    levels = sorted({round(e["ind"] / 3) * 3 for e in out})
    common = [x for x, n in Counter(round(e["ind"] / 3) * 3 for e in out).most_common(5) if n > 0.01 * len(out)]
    common.sort()
    for i, e in enumerate(out):
        e["level"] = max(0, bisect.bisect_right(common, round(e["ind"] / 3) * 3 + 1) - 1)
        m = REFS.search(e["raw"])
        e["refs"] = [r.strip() for r in m.group(1).split(",")] if m else []
        e["term"] = (e["raw"][:m.start()] if m else e["raw"]).strip(" ,;:")
        e["level"] = min(e["level"], (out[i - 1]["level"] + 1) if i else 0)
    return [e for e in out if e["term"]]


def write_chunks(jd, items, book, chars=6000):
    glossary = load_glossary(book_glossaries(book))
    tasks = jd / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    chunks, cur, n = [], [], 0
    for it in items:
        if cur and n + len(it["text"]) + 14 > chars:
            chunks.append(cur)
            cur, n = [], 0
        cur.append(it)
        n += len(it["text"]) + 14
    if cur:
        chunks.append(cur)
    for i, c in enumerate(chunks, 1):
        write_json(tasks / f"text_chunk_{i:02d}.json", {"chunk": i, "matched_glossary": match_glossary("\n".join(x["text"] for x in c), glossary), "items": c})
    return len(chunks)


def cmd_prepare(book, force):
    doc = pymupdf.open(book_pdf(book))
    if book.get("front") and (force or not (job_dir(book, "front") / "structure.json").exists()):
        front(book)
    if book.get("index") and (force or not (job_dir(book, "index") / "index.json").exists()):
        jd = job_dir(book, "index")
        ents = index_entries(book, doc)
        pages = printed_pages(book, doc)
        terms = list(dict.fromkeys(e["term"] for e in ents))
        ids = {t: f"i{k:05d}" for k, t in enumerate(terms, 1)}
        for e in ents:
            e["id"] = ids[e["term"]]
        write_json(jd / "index.json", {"entries": ents, "pages": {str(k): v for k, v in pages.items()}})
        write_json(jd / "structure.json", {"blocks": [{"type": "chapter_title", "text": "Index (chỉ mục thuật ngữ cuối sách; role index_term: dịch ngắn gọn từng mục, giữ nguyên viết tắt)"}]})
        n = write_chunks(jd, [{"id": ids[t], "role": "figure_label", "text": html.escape(t, quote=False)} for t in terms], book)
        miss = Counter(r for e in ents for r in e["refs"] if not dest(r, pages))
        print(f"index {book['id']}: {len(ents)} entries, {len(terms)} terms, {n} chunks, levels {dict(Counter(e['level'] for e in ents))}, refs {sum(len(e['refs']) for e in ents)}, unlocated {sum(miss.values())} {list(miss)[:12]}, printed pages {len(pages)}")


def front(book):
    cfg = dict(book["columns_cfg"], first_y=book["columns_cfg"]["content_y"])
    blocks, n = [], 0
    jd = job_dir(book, "front")
    imgs = jd / "images_orig"
    imgs.mkdir(parents=True, exist_ok=True)
    for title, (a, b) in book["front"].items():
        doc = pymupdf.open(book_pdf(book))
        raw = "\n".join(doc[p - 1].get_text() for p in range(a, b + 1))
        ex = pc.Columns(doc, list(range(a, b + 1)), {**pc.DEFAULTS, **cfg, "video_list": "ideo" in title}, imgs, pc.Joiner(pc.clean_keep(raw), []), set(), {})
        ex.nid = n + 1
        got = ex.run()
        n = ex.nid
        blocks.append({"type": "h2", "text": title, "skip_translate": True, "page": a})
        blocks += [q for q in got if not re.fullmatch(r"(?i)(preface|acknowledge?ments?|video contents|contents|about the companion website|[ivxl]+|this page intentionally left blank)", strip_tags(q.get("text", "")).strip()) and q["type"] != "image"]
    title = {"type": "chapter_title", "text": "Lời nói đầu", "skip_translate": True}
    items = [q for q in blocks if q.get("id") and not q.get("skip_translate")]
    src = pymupdf.open()
    write_json(jd / "structure.json", {"book": book["id"], "job": "front", "pages_1idx": [], "source_images": 0, "blocks": [title] + blocks})
    src.new_page()
    src.save(jd / "source.pdf")
    k = write_chunks(jd, [{"id": x["id"], "role": x["type"], "text": x["text"]} for x in items], book)
    print(f"front {book['id']}: {len(items)} items {sum(len(x['text']) for x in items)} chars {k} chunks")


def dest(ref, pages):
    m = re.match(r"(\d{1,3})", ref)
    if not m:
        return None
    n = int(m.group(1))
    return pages.get(n) or pages.get(n - 1) and pages[n - 1] + 1 or pages.get(n + 1) and pages[n + 1] - 1


def chrome(html_text, out):
    tmp = out.with_suffix(".html")
    tmp.write_text(html_text, encoding="utf-8")
    subprocess.run([find_chrome(), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer", "--allow-file-access-from-files", f"--print-to-pdf={out}", f"file://{tmp}"],
                   check=True, capture_output=True, timeout=600)
    return pymupdf.open(out)


def page_shell(body, extra=""):
    css = CSS_PATH.read_text(encoding="utf-8").replace("{{FONT_DIR}}", str(find_font_dir()))
    return f'<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><style>{css}\n{extra}</style></head><body>{body}</body></html>'


def grab_links(doc):
    out = []
    for pg in doc:
        for l in pg.get_links():
            m = re.match(r"https?://goto\.local/(\d+)", l.get("uri", ""))
            if m:
                out.append((pg.number, l["from"], int(m.group(1))))
    return out


def translations(jd):
    out = {}
    for p in sorted((jd / "tasks").glob("text_chunk_*_vi.json")):
        out.update({i["id"]: i["vi"] for i in read_json(p, {}).get("items", [])})
    return out


def heading_marks(book, n):
    jd = job_dir(book, f"ch_{n:02d}")
    tm, anchors = translations(jd), read_json(jd / "anchors.json", {})
    out = []
    for i, b in enumerate(read_json(jd / "structure.json", {}).get("blocks", [])):
        if b["type"] == "h2" and str(i) in anchors:
            out.append((html.unescape(strip_tags(tm.get(b.get("id"), b["text"]))), anchors[str(i)][0]))
    return out


def cmd_merge(book):
    root = job_dir(book, "extras")
    root.mkdir(parents=True, exist_ok=True)
    chs = book["chapters"]
    done = [c["chapter"] for c in chs if chapter_state(book, c["chapter"])[0] == "DONE"]
    if not done:
        raise SystemExit("no finished chapter")
    starts, total = {}, 0
    for n in done:
        starts[n] = total + 1
        with pymupdf.open(job_dir(book, f"ch_{n:02d}") / "output.vi.pdf") as d:
            total += len(d)
    parts = {}
    ptm = translations(job_dir(book, "parts"))
    for i, (pg, name) in enumerate(book.get("parts", [])):
        first = next((c["chapter"] for c in chs if c["start_page"] >= pg and c["chapter"] in starts), None)
        if first:
            parts.setdefault(first, []).append(ptm.get(f"p{i:02d}", name))
    missing = [c for c in chs if c["chapter"] not in starts]
    toc = ['<div class="toc"><div class="toc-title">Mục lục</div>']
    marks = []
    for c in chs:
        n = c["chapter"]
        for name in parts.get(n, []):
            toc.append(f'<div class="part">{html.escape(html.unescape(strip_tags(name)))}</div>')
        if n in starts:
            toc.append(f'<a class="toc-h2" href="https://goto.local/{starts[n]}"><span>{html.escape(vi_title(book, n, c["title"]))}</span><i></i><b>{starts[n]}</b></a>')
            for t, p in heading_marks(book, n):
                if not re.fullmatch(r"(?i)tài liệu tham khảo.*", t):
                    toc.append(f'<a class="toc-h3" href="https://goto.local/{starts[n] + p - 1}"><span>{html.escape(t)}</span><i></i><b>{starts[n] + p - 1}</b></a>')
        else:
            toc.append(f'<div class="wait">Chương {n}. {html.escape(c["title"])} (chưa dịch xong)</div>')
    toc.append("</div>")
    sub = html.escape(book.get("subtitle_vi", ""))
    cover = f'<div class="cover"><h1>{html.escape(book["title_vi"])}</h1><p class="en">{html.escape(book.get("title_en", book["title"]))}</p><p>{sub}</p><p class="by">{html.escape(book.get("authors", ""))}</p></div>'
    extra = ".cover{break-after:page;padding-top:2.4in;text-align:center}.cover h1{font:700 27pt/1.3 NotoSansVN}.cover p{text-align:center}.cover .en{font-style:italic;font-size:14pt}.part{font:700 12pt NotoSansVN;margin:12px 0 4px;border-bottom:1px solid #111}.wait{color:#777;margin:2px 0}"
    fr = chrome(page_shell(cover + "".join(toc), extra), root / "front.pdf")
    merged = pymupdf.open()
    outline, links = [], []
    src = pymupdf.open(book_pdf(book))
    r = src[0].rect
    pg = merged.new_page(width=612, height=792)
    pix = src[0].get_pixmap(matrix=pymupdf.Matrix(min(2.2, 1500 / r.height), min(2.2, 1500 / r.height)))
    pg.insert_image(pymupdf.Rect(36, 36, 576, 756), stream=pix.tobytes("jpeg", jpg_quality=88))
    outline.append([1, "Bìa", 1])
    links += [(len(merged) + a, b, c) for a, b, c in grab_links(fr)]
    outline.append([1, "Mục lục", len(merged) + 2])
    merged.insert_pdf(fr, links=False)
    fp = job_dir(book, "front") / "output.vi.pdf"
    if fp.exists():
        outline.append([1, "Lời nói đầu", len(merged) + 1])
        with pymupdf.open(fp) as d:
            merged.insert_pdf(d, links=False)
    front_n = len(merged)
    for n in done:
        lvl = 2 if book.get("parts") else 1
        for name in parts.get(n, []):
            outline.append([1, html.unescape(strip_tags(name)), front_n + starts[n]])
        if lvl == 2 and not any(o[0] == 1 and o[2] > front_n - 1 for o in outline):
            lvl = 1
        c = next(c for c in chs if c["chapter"] == n)
        outline.append([lvl, vi_title(book, n, c["title"]), front_n + starts[n]])
        outline += [[lvl + 1, t, front_n + starts[n] + p - 1] for t, p in heading_marks(book, n)]
        with pymupdf.open(job_dir(book, f"ch_{n:02d}") / "output.vi.pdf") as d:
            merged.insert_pdf(d)
    idx = job_dir(book, "index")
    if not missing and read_json(idx / "index.json") and translations(idx):
        body = index_html(book, idx, starts)
        ip = chrome(page_shell(body, ".idx{columns:2;column-gap:22px;font:8.4pt/1.36 NotoSansVN}.idx p{margin:0 0 1px;text-align:left;break-inside:avoid;padding-left:14px;text-indent:-14px}.idx p.l1{padding-left:26px}.idx p.l2{padding-left:38px}.idx p.l3{padding-left:50px}.idx h4{margin:8px 0 2px;font-style:normal}.idx a{color:#111827;text-decoration:none}.idx em{color:#4B5563}"), root / "index.pdf")
        outline.append([1, "Chỉ mục", len(merged) + 1])
        links += [(len(merged) + a, b, c) for a, b, c in grab_links(ip)]
        merged.insert_pdf(ip, links=False)
    for i in range(front_n, len(merged)):
        stamp_number(merged[i], i - front_n + 1)
    for a, rect, target in links:
        merged[a].insert_link({"kind": pymupdf.LINK_GOTO, "from": rect, "page": front_n + target - 1, "to": pymupdf.Point(0, 0)})
    fixed, last = [], 0
    for lv, t, p in outline:
        last = min(lv, last + 1)
        fixed.append([last, t, p])
    merged.set_toc(fixed)
    merged.set_page_labels([{"startpage": 0, "style": "r", "firstpagenum": 1}, {"startpage": front_n, "style": "D", "firstpagenum": 1}])
    merged.set_metadata({"title": book["title_vi"]})
    out = OUTPUT_DIR / book["id"] / f"{book['id']}.vi.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    merged.save(out, garbage=4, deflate=True)
    print(f"MERGED {len(done)}/{len(chs)} chapters, {len(merged)} pages, {len(links)} links, {out.stat().st_size / 1e6:.0f} MB -> {out}")


def index_html(book, idx, starts):
    data, tm = read_json(idx / "index.json"), translations(idx)
    pages = {int(k): v for k, v in data["pages"].items()}
    by_page = {}
    for c in book["chapters"]:
        n = c["chapter"]
        jd = job_dir(book, f"ch_{n:02d}")
        anchors = read_json(jd / "anchors.json", {})
        for i, b in enumerate(read_json(jd / "structure.json")["blocks"]):
            if b.get("page") and str(i) in anchors:
                by_page.setdefault(b["page"], starts[n] + anchors[str(i)][0] - 1)
    keys = sorted(by_page)

    def out_page(p):
        k = bisect.bisect_right(keys, p) - 1
        return by_page[keys[k]] if k >= 0 else None
    groups = []
    for e in data["entries"]:
        vi = html.unescape(strip_tags(tm.get(e["id"], e["term"]))).replace("|", " ").strip()
        ps = sorted({q for q in (out_page(d) for d in (dest(r, pages) for r in e["refs"]) if d) if q})
        en = html.unescape(e["term"])
        label = html.escape(vi) + ("" if vi.lower() == en.lower() else f" <em>({html.escape(en)})</em>")
        refs = ", ".join(f'<a href="https://goto.local/{q}">{q}</a>' for q in ps)
        row = (e["level"], label + (f" {refs}" if refs else ""), vi)
        if e["level"] == 0 or not groups:
            groups.append([row])
        else:
            groups[-1].append(row)
    order = {c: i for i, c in enumerate("aàảãáạăằẳẵắặâầẩẫấậbcdđeèẻẽéẹêềểễếệfghiìỉĩíịjklmnoòỏõóọôồổỗốộơờởỡớợpqrstuùủũúụưừửữứựvwxyỳỷỹýỵz")}

    def key(t):
        return [order.get(c, 200) if c.isalpha() else -1 for c in t.lower()]
    groups.sort(key=lambda g: key(re.sub(r"^[^\w]+", "", g[0][2])))
    out, cur = ['<h1 class="chapter-title">Chỉ mục</h1><div class="idx">'], None
    base = {c: b for b, cs in {"A": "aàảãáạ", "Ă": "ăằẳẵắặ", "Â": "âầẩẫấậ", "E": "eèẻẽéẹ", "Ê": "êềểễếệ", "I": "iìỉĩíị", "O": "oòỏõóọ", "Ô": "ôồổỗốộ", "Ơ": "ơờởỡớợ", "U": "uùủũúụ", "Ư": "ưừửữứự", "Y": "yỳỷỹýỵ"}.items() for c in cs}
    for g in groups:
        ch = re.sub(r"^[^\w]+", "", g[0][2])[:1].lower()
        head = base.get(ch, ch.upper()) if ch.isalpha() else "#"
        if head != cur:
            out.append(f"<h4>{head}</h4>")
            cur = head
        out += [f'<p class="l{min(3, lv)}">{t}</p>' for lv, t, _ in g]
    return "".join(out) + "</div>"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["prepare", "merge"])
    ap.add_argument("--book", required=True)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    book = load_book(a.book)
    if a.cmd == "prepare":
        cmd_prepare(book, a.force)
        if book.get("parts"):
            jd = job_dir(book, "parts")
            if a.force or not (jd / "structure.json").exists():
                write_json(jd / "structure.json", {"blocks": []})
                write_chunks(jd, [{"id": f"p{i:02d}", "role": "h2", "text": t} for i, (_, t) in enumerate(book["parts"])], book)
    else:
        cmd_merge(book)


if __name__ == "__main__":
    main()
