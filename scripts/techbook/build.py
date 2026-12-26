import argparse
import base64
import html
import json
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

HERE = Path(__file__).parent
TOK = re.compile(r"⟦(\w+)⟧")
CSS = """
@page { size: 7.4in 9.9in; margin: 0.75in 0.15in 0.75in 0.15in; }
* { box-sizing: border-box; }
body { font: 10pt/1.5 'Noto Serif', serif; color: #111; margin: 0; padding: 0 .57in 0 %LEFT%; hyphens: none; overflow-wrap: break-word; }
p { margin: 0 0 7pt; text-align: justify; orphans: 2; widows: 2; position: relative; }
p.li { padding-left: 15pt; text-indent: -12pt; margin-bottom: 4pt; }
p.li2 { padding-left: 30pt; }
p.fn { font-size: 8.3pt; line-height: 1.4; color: #333; border-top: .5pt solid #bbb; padding-top: 3pt; }
p.cap { font-size: 8.7pt; line-height: 1.42; margin: 3pt 0 13pt; }
p.small { font-size: 8.8pt; }
h1 { font-size: 23pt; line-height: 1.22; color: #12306e; margin: 0 0 22pt; padding-bottom: 10pt; border-bottom: 2pt solid #12306e; break-before: page; }
h1 .no { display: block; font-size: 11pt; letter-spacing: 1.5pt; color: #777; margin-bottom: 6pt; font-weight: 400; }
h2 { font-size: 15.5pt; line-height: 1.28; color: #12306e; margin: 19pt 0 8pt; break-after: avoid; }
h3 { font-size: 11.8pt; line-height: 1.32; color: #12306e; margin: 14pt 0 5pt; break-after: avoid; }
code { font-family: 'DejaVu Sans Mono', monospace; font-size: .84em; background: #f3f4f6; padding: 0 1.5pt; border-radius: 2pt; }
pre { font: 7.7pt/1.42 'DejaVu Sans Mono', monospace; background: #f6f7f9; border: .5pt solid #d8dbe0; border-radius: 3pt; padding: 7pt 9pt; margin: 4pt 0 10pt; white-space: pre-wrap; overflow-wrap: anywhere; }
.crop { margin: 7pt 0 8pt; text-align: center; break-inside: avoid; }
.crop img { max-width: 100%; max-height: 7.7in; }
.crop.keep { break-after: avoid; }
img.m { display: inline-block; margin: 0 .3pt; }
.note { position: absolute; left: -1.27in; width: 1.17in; top: 1pt; font: bold 6.9pt/1.2 'Noto Sans', sans-serif; color: #1d4ed8; text-align: right; text-indent: 0; }
.note span { display: block; margin-bottom: 2.5pt; }
.pg { position: absolute; right: -.52in; font: 6.6pt 'Noto Sans', sans-serif; color: #999; text-indent: 0; }
.anchor { position: relative; height: 0; }
table.vt { border-collapse: collapse; width: 100%; font-size: 8.3pt; line-height: 1.38; text-align: left; margin: 0 auto; }
table.vt th, table.vt td { border: .5pt solid #b9c0cc; padding: 3pt 5pt; vertical-align: top; }
table.vt th { background: #e8eef9; color: #12306e; }
table.vt tr { break-inside: avoid; }
.crop.tab { break-inside: auto; text-align: left; }
.vb { border: .5pt solid #b9c0cc; background: #f8fafd; border-radius: 3pt; padding: 6pt 9pt; font-size: 8.8pt; line-height: 1.45; text-align: left; }
.vb p { margin: 0 0 4pt; text-align: left; } .vb ul, .vb ol { margin: 2pt 0 4pt; padding-left: 14pt; }
a { color: inherit; text-decoration: none; }
a.r { color: #1d4ed8; }
.part { break-before: page; padding-top: 2.3in; text-align: center; }
"""


def media_tag(root, name, meta, scale):
    p = root / "work/media" / f"{name}.png"
    m = meta[name]
    k = 10.0 / m["s"] * scale
    return f'<img class="m" src="{p.resolve().as_uri()}" style="width:{m["w"] * k:.2f}pt;height:{m["h"] * k:.2f}pt;vertical-align:{-m["d"] * k:.2f}pt">'


def link(t, have):
    def f(m):
        key = {"Hình": "f", "Bảng": "t", "Mục": "s", "Chương": "c"}[m.group(1)] + m.group(2)
        return f'<a class="r" href="#{key}">{m.group(0)}</a>' if key in have else m.group(0)
    return re.sub(r"\b(Hình|Bảng|Mục|Chương)[ \u00a0]([A-Z]?\d+(?:[.\-–]\d+)*)", f, t)


def render_text(root, vi, meta, have, scale=1.0, links=True):
    t = re.sub(r"(?<=[\w>⟧]) +([,.;:)])(?!\w)", r"\1", vi)
    if links:
        t = link(t, have)
    t = re.sub(r"([(\[“]*)⟦(\w+)⟧([,.;:!?)\]”]*)", lambda m: f'<span style="white-space:nowrap">{m.group(1)}{media_tag(root, m.group(2), meta, scale)}{m.group(3)}</span>' if m.group(2) in meta else m.group(0), t)
    return t


def tail_key(b, vi):
    m = re.match(r"^(Figure|Table|Fig\.)\s+([A-Z]?\d+(?:[.\-–]\d+)*)", b["text"])
    if m:
        return ("t" if m.group(1) == "Table" else "f") + m.group(2)
    return None


def chapters(blocks, prof):
    marks = prof.get("chapters")
    if marks:
        starts = {c["page"]: c for c in marks}
    else:
        starts = {b["n"]: {"page": b["n"], "no": b["chap"]} for b in blocks if b["t"] == "page" and b["chap"]}
        for pg in prof.get("parts", []):
            starts[pg["page"]] = pg
    out, cur = [], None
    for b in blocks:
        if b["t"] == "page" and b["n"] in starts or cur is None:
            cur = {"meta": starts.get(b.get("n"), {}), "blocks": []}
            out.append(cur)
        cur["blocks"].append(b)
    return out


def chapter_html(root, ch, tm, prof, have, missing):
    parts, pending = [], ""
    meta = {}
    for b in ch["blocks"]:
        meta.update(b.get("media") or {})
    no = ch["meta"].get("no")
    bl = ch["blocks"]
    title = None
    if ch["meta"].get("title"):
        src = ch["meta"]["title"]
        title = html.escape(tm.get(src, src))
        lab = f'<span class="no">{ch["meta"].get("label") or "CHƯƠNG"} {no}</span>' if no else ""
        parts.append(f'<h1 id="c{no}">{lab}<span id="hc{ch["idx"]}">{title}</span></h1>')
        prof["_heads"].append((ch["idx"], f"hc{ch['idx']}", 1, tm.get(src, src), f"{(ch['meta'].get('label') or 'CHƯƠNG').capitalize()} {no}" if no else None))
        nt = re.sub(r"[^a-z0-9]", "", src.lower())
        first = next((b["n"] for b in bl if b["t"] == "page"), 0)
        bl = [b for b in bl if not (b["t"] == "text" and b["page"] <= first + 1 and b["size"] > 1.12 * prof["_size"] and len(re.sub(r"[^a-z0-9]", "", b["text"].lower())) > 2 and re.sub(r"^chapter\d+|^appendix[a-g]|^\d+", "", re.sub(r"[^a-z0-9]", "", b["text"].lower())) in nt)]
        bl = [b for b in bl if not (b["t"] == "text" and re.fullmatch(r"(?i)(chapter|appendix)\s+\w+|\d{1,2}", b["text"].strip()))]
    for i, b in enumerate(bl):
        if b["t"] == "page":
            pending = f'<span class="pg">[{b["n"]}]</span>' if prof.get("pagemarks", True) else ""
            continue
        if b["t"] == "crop" and ch["meta"].get("skip_crops"):
            continue
        if b["t"] == "crop":
            nx = next((x for x in bl[i + 1:i + 3] if x["t"] != "page"), None)
            keep = " keep" if nx and nx["t"] == "text" and nx["kind"] == "cap" else ""
            k = min(1.12, 425 / b["w"])
            tr = (root / "work/tables" / (b["file"] + ".html"))
            if tr.exists():
                parts.append(f'<div class="crop tab{keep}">{tr.read_text()}</div>')
            else:
                parts.append(f'<div class="crop{keep}">' + (f'<div class="anchor">{pending}</div>' if pending else "") + f'<img src="{(root / "work/media" / b["file"]).resolve().as_uri()}" style="width:{b["w"] * k:.1f}pt"></div>')
            pending = ""
            continue
        if b["t"] == "code":
            mn = min((l[0] for l in b["lines"] if l[1].strip()), default=0)
            txt = "\n".join(" " * max(0, round((l[0] - mn) / max(1, b["cw"]))) + l[1] if l[1] else "" for l in b["lines"])
            parts.append("<pre>" + re.sub(r"⟦(\w+)⟧", lambda m: media_tag(root, m.group(1), meta, 0.8) if m.group(1) in meta else "", html.escape(txt)) + "</pre>")
            continue
        vi = tm.get(b["html"])
        if vi is None:
            if re.search(r"[A-Za-z]{2,}", re.sub(r"</?\w+>|⟦\w+⟧", "", b["html"])):
                missing.append((b["page"], b["html"][:80]))
            vi = b["html"]
        notes = "".join(f"<span>{html.escape(tm.get(n, n))}</span>" for n in b["notes"])
        side = pending + (f'<span class="note">{notes}</span>' if notes else "")
        pending = ""
        if b["lvl"]:
            t = re.sub(r"</?(?:b|i)>", "", vi)
            t = render_text(root, t, meta, have, {1: 2.2, 2: 1.55, 3: 1.18}[b["lvl"]], links=False)
            sec = re.match(r"^([A-Z]?\d+(?:\.\d+)+)", re.sub(r"</?\w+>", "", b["html"]))
            hid = f"h{b['id']}"
            prof["_heads"].append((ch["idx"], hid, b["lvl"] if b["lvl"] > 1 or title else 1, " ".join(html.unescape(re.sub(r"<[^>]+>|⟦\w+⟧", "", vi)).split()), f"{prof.get('label', 'CHƯƠNG').capitalize()} {no}" if no and b["lvl"] == 1 and title is None else None))
            idt = f' id="s{sec.group(1)}"' if sec else ""
            if b["lvl"] == 1 and title is None and not ch["meta"].get("title"):
                title = t
                lab = f'<span class="no">{prof.get("label", "CHƯƠNG")} {no}</span>' if no else ""
                parts.append(f'<h1 id="c{no}">{lab}<span id="{hid}">{t}</span></h1>')
            else:
                lv = max(2, b["lvl"])
                parts.append(f'<h{lv}{idt}><span id="{hid}">{t}</span></h{lv}>')
            if side:
                parts.append(f'<div class="anchor">{side}</div>')
            continue
        t = render_text(root, vi, meta, have, 0.87 if b["kind"] == "cap" else 0.83 if b["kind"] == "fn" else 1.0)
        if b["kind"] == "cap":
            t = re.sub(r'^((?:<b>)?)<a class="r"[^>]*>(.*?)</a>', r"\1\2", t)
        key = tail_key(b, vi) if b["kind"] == "cap" else None
        cls = {"p": "", "li": "li", "cap": "cap", "fn": "fn"}[b["kind"]]
        if b["kind"] == "li" and b["x0"] > 32:
            cls += " li2"
        if b["kind"] == "p" and b["size"] < 0.93 * prof["_size"]:
            cls = "small"
        idt = f' id="{key}"' if key else ""
        parts.append(f'<p class="{cls}"{idt}>{side}{t}</p>')
    return title or ch["meta"].get("title") or "", "\n".join(parts)


def chrome(src, dst):
    with tempfile.TemporaryDirectory(prefix="tbc_") as prof:
        subprocess.run(["google-chrome", "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={prof}", "--allow-file-access-from-files", "--no-pdf-header-footer", "--virtual-time-budget=60000", f"--print-to-pdf={dst}", src.resolve().as_uri()], capture_output=True, timeout=300, check=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("book")
    ap.add_argument("--only")
    ap.add_argument("--out")
    args = ap.parse_args()
    root = Path("jobs/techbook") / args.book
    prof = json.loads((HERE / "books" / f"{args.book}.json").read_text())
    data = json.loads((root / "work/blocks.json").read_text())
    prof["_size"] = data["size"]
    tm = json.loads((root / "work/tm.json").read_text())
    chs = chapters(data["blocks"], prof)
    have = set()
    for c in chs:
        for b in c["blocks"]:
            if b["t"] == "text" and b["kind"] == "cap":
                have.add(tail_key(b, "") or "")
            if b["t"] == "text" and b["lvl"]:
                m = re.match(r"^([A-Z]?\d+(?:\.\d+)+)", re.sub(r"</?\w+>", "", b["html"]))
                if m:
                    have.add("s" + m.group(1))
        if c["meta"].get("no"):
            if not c["meta"].get("label"):
                have.add(f"c{c['meta']['no']}")
    build = root / "work/build"
    build.mkdir(exist_ok=True)
    css = CSS.replace("%LEFT%", "1.4in" if prof.get("notes") else "0.62in")
    missing, jobs, bodies = [], [], []
    prof["_heads"] = []
    for i, c in enumerate(chs):
        if args.only and str(i) not in args.only.split(","):
            continue
        c["idx"] = i
        title, body = chapter_html(root, c, tm, prof, have, missing)
        bodies.append((i, title, c["meta"].get("no"), body))
    local = {}
    for i, _, _, body in bodies:
        for k in re.findall(r' id="([^"]+)"', body):
            local.setdefault(k, i)
    for i, title, no, body in bodies:
        body = re.sub(r'href="#([^"]+)"', lambda m: m.group(0) if local.get(m.group(1)) == i else f'href="https://x.invalid/{m.group(1)}"', body)
        dests = "".join(f'<a href="#{k}" style="position:absolute;top:0;left:0;width:1px;height:1px;display:block"></a>' for k, v in local.items() if v == i)
        src = build / f"{i:03d}.html"
        src.write_text(f"<!doctype html><html lang=vi><meta charset=utf-8><title>{html.escape(re.sub('<[^>]+>', '', title))}</title><style>{css}</style><body>{body}{dests}</body></html>")
        jobs.append((src, build / f"{i:03d}.pdf"))
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda j: chrome(*j), jobs))
    print("chapters", len(jobs), "untranslated", len(missing), missing[:6])
    if args.only:
        return
    merge(root, prof, bodies, jobs, local, args.out)


def merge(root, prof, bodies, jobs, local, out):
    doc = pymupdf.open()
    src0 = pymupdf.open(root / "source.pdf")
    for a, b in prof.get("front", []):
        doc.insert_pdf(src0, from_page=a - 1, to_page=b - 1)
    toc, where, starts = [], {}, {}
    if doc.page_count:
        toc.append([1, "Phần đầu (nguyên bản)", 1])
    for (i, title, no, body), (_, pdf) in zip(bodies, jobs):
        d = pymupdf.open(pdf)
        base = doc.page_count
        starts[i] = base
        names = d.resolve_names()
        for k, v in names.items():
            if v.get("page", -1) >= 0:
                where[k] = (base + v["page"], v.get("to"))
        if not any(h[0] == i and h[2] == 1 for h in prof["_heads"]) and title:
            toc.append([1, re.sub(r"<[^>]+>", "", title), base + 1])
        for ci, hid, lv, t, cno in prof["_heads"]:
            if ci == i and hid in where:
                toc.append([lv, (cno + ". " if cno else "") + t, where[hid][0] + 1])
        doc.insert_pdf(d)
    base = doc.page_count
    for a, b, label in prof.get("back", []):
        toc.append([1, label, doc.page_count + 1])
        doc.insert_pdf(src0, from_page=a - 1, to_page=b - 1)
    fixed = lost = 0
    nf = sum(b - a + 1 for a, b in prof.get("front", []))
    for pg in doc:
        if nf <= pg.number < base:
            n = str(pg.number + 1)
            pg.insert_text((pg.rect.width / 2 - 2.4 * len(n), pg.rect.height - 28), n, fontsize=8.5, color=(.35, .35, .35))
        for l in list(pg.links()):
            u = l.get("uri") or ""
            if u.startswith("https://x.invalid/"):
                k = u.rsplit("/", 1)[1]
                pg.delete_link(l)
                if k in where:
                    pg.insert_link({"kind": pymupdf.LINK_GOTO, "from": l["from"], "page": where[k][0], "to": pymupdf.Point(0, 0)})
                    fixed += 1
                else:
                    lost += 1
    lvl = 0
    clean = []
    for lv, t, p in toc:
        lv = min(lv, lvl + 1)
        lvl = lv
        clean.append([lv, t, min(p, doc.page_count)])
    doc.set_toc(clean)
    doc.set_metadata({"title": prof["title_vi"], "subject": "Bản dịch cá nhân, không phát hành"})
    dst = Path(out or root / f"{prof['id']}.vi.pdf")
    doc.save(dst, garbage=4, deflate=True)
    print(dst, doc.page_count, "pages", round(dst.stat().st_size / 1e6, 1), "MB; cross links", fixed, "lost", lost, "toc", len(clean))


if __name__ == "__main__":
    main()
