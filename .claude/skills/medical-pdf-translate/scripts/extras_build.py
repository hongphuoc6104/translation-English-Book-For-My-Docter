#!/usr/bin/env python3
import html
import re
from bisect import bisect_left, bisect_right
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_job import load_translations
from common import CSS_PATH, find_chrome, find_font_dir, job_dir, read_json, strip_tags, write_json
from extras_extract import norm

GOTO = "http://p.invalid/"
STOP = {"with", "from", "that", "this", "also", "after", "before", "other", "liver", "hepatic", "disease", "patients"}
CSS_EXTRA = """
@page { @bottom-right { content: counter(page, lower-roman); } }
@page cover { margin: 0; @bottom-right { content: none; } }
a { color: inherit; text-decoration: none; }
.cover { page: cover; width: 100%; height: 10.95in; overflow: hidden; }
.cover img { width: 100%; height: 10.95in; display: block; object-fit: contain; }
.sec { break-before: page; }
h1.x { font: 700 22pt/1.25 'NotoSansVN'; margin: 0 0 14px 0; padding-bottom: 8px; border-bottom: 1px solid #111827; }
h2.x { font-size: 15pt; }
.toc { font: 10.5pt/1.4 'NotoSansVN'; }
.toc a { display: flex; align-items: flex-end; margin: 0 0 3px 0; break-inside: avoid; }
.toc a .n { flex: 1 1 auto; padding-right: 6px; }
.toc a .p { flex: 0 0 34px; text-align: right; }
.toc a.c { font-weight: 700; font-size: 11.5pt; margin-top: 10px; break-after: avoid; }
.toc a.s { padding-left: 20px; }
.toc a.t { padding-left: 20px; }
.toc .g { font-weight: 700; font-size: 11pt; margin: 9px 0 3px 0; break-after: avoid; }
.two { column-count: 2; column-gap: 26px; }
.person { font: 9.5pt/1.4 'NotoSansVN'; margin: 0 0 9px 0; break-inside: avoid; }
.person div { margin-top: 3px; }
.legal p { font: 9.5pt/1.45 'NotoSansVN'; text-align: left; margin: 0 0 6px 0; }
.legal.en p { font-size: 8.2pt; color: #374151; }
.tp { text-align: left; }
.tp h1 { font: 700 27pt/1.25 'NotoSansVN'; margin: 60px 0 10px 0; }
.tp .vi { font: 700 17pt/1.35 'NotoSansVN'; color: #374151; margin: 0 0 26px 0; }
.tp p { font: 10.5pt/1.45 'NotoSansVN'; text-align: left; margin: 0 0 10px 0; }
.ix { font: 9pt/1.38 'NotoSansVN'; }
.ix p { text-align: left; margin: 0 0 2.2px 0; text-indent: -10px; }
.ix .l0 { padding-left: 10px; margin-top: 4px; }
.ix .l1 { padding-left: 22px; }
.ix .l2 { padding-left: 34px; }
.ix .l3 { padding-left: 46px; }
.ix .v { color: #374151; }
.ix .note { font-size: 8pt; text-indent: 0; margin-top: 10px; }
.ix h2 { font-size: 15pt; margin: 12px 0 4px 0; }
.ix h2:first-child { margin-top: 0; }
"""


class Locator:
    def __init__(self, book, starts, index):
        self.book, self.starts = book, starts
        self.blocks, self.bychap, self.vi = [], defaultdict(list), {}
        for c in book["chapters"]:
            n = c["chapter"]
            if n not in starts:
                continue
            jd = job_dir(book, f"ch_{n:02d}")
            bs = read_json(jd / "structure.json")["blocks"]
            an = read_json(jd / "anchors.json")
            tmap = load_translations(jd / "tasks")
            per = Counter()
            size = Counter()
            rows = []
            last = None
            for i, b in enumerate(bs):
                txt = strip_tags(b.get("text", "") or " ".join(p.get("text", "") for cc in b.get("cells", []) for p in cc["parts"]))
                w = len(txt) + (900 if b["type"] == "image" else 60)
                last = an.get(str(i), last)
                rows.append({"ch": n, "i": i, "type": b["type"], "src": b.get("page", 0), "off": per[b.get("page", 0)],
                             "text": txt, "vi": tmap.get(b.get("id"), b.get("text", "")), "out": last[0] + starts[n] - 1, "y": last[1]})
                per[b.get("page", 0)] += w
                size[b.get("page", 0)] += w
            for r in rows:
                r["pos"] = r["src"] + 0.999 * r["off"] / max(size[r["src"]], 1)
            self.bychap[n] = rows
            self.blocks += [r for r in rows if r["type"] != "reference"]
        self.blocks.sort(key=lambda r: r["pos"])
        self.keys = [r["pos"] for r in self.blocks]
        votes = defaultdict(Counter)
        for e in index:
            for r in e.get("refs", []):
                if r["d"] and not r["i"] and not r["b"] and r["t"].strip().isdigit():
                    votes[int(r["t"])][(r["d"][0], round(r["d"][1]))] += 1
        self.print_pos = {n: c.most_common(1)[0][0][0] + min(c.most_common(1)[0][0][1], 791) / 792 for n, c in votes.items()}
        self.missed = 0

    def span(self, num, dest=None):
        a = self.print_pos.get(num) or (dest[0] + min(dest[1], 791) / 792 if dest else None)
        if a is None:
            lo = [k for k in self.print_pos if k < num]
            hi = [k for k in self.print_pos if k > num]
            if not lo or not hi:
                return None
            l, h = max(lo), min(hi)
            a = self.print_pos[l] + (self.print_pos[h] - self.print_pos[l]) * (num - l) / (h - l)
        nxt = next(((k, self.print_pos[k]) for k in range(num + 1, num + 12) if self.print_pos.get(k, 0) > a), None)
        return a, min(a + (nxt[1] - a) / (nxt[0] - num) if nxt else a + 2.6, a + 5)

    def find(self, num, dest, words, style, tail=False):
        sp = self.span(num, dest)
        if not sp:
            self.missed += 1
            return None
        a, z = sp
        if style:
            kinds = ("table", "table_caption") if style == "b" else ("image", "figure_caption")
            d = dest[0] + min(dest[1], 791) / 792 if dest else a
            near = [r for r in self.blocks[bisect_left(self.keys, a - 1.2):bisect_right(self.keys, z + 1.2)] if r["type"] in kinds]
            if near:
                return min(near, key=lambda r: abs(r["pos"] - d))["out"]
        cut = bisect_right(self.keys, a + 0.02)
        prior = self.blocks[max(cut - 1, 0):cut]
        inside = self.blocks[cut:bisect_left(self.keys, z)]
        cand = prior[-1:] + inside if (not inside or inside[0]["ch"] == (prior[-1]["ch"] if prior else None)) else inside
        if not cand:
            self.missed += 1
            return None
        if tail:
            return cand[-1]["out"]
        best = max(range(len(cand)), key=lambda k: (sum(w in cand[k]["text"].lower() for w in words), -k))
        return cand[best]["out"]


def words_of(term, parents):
    ws = [w for t in (term, *parents) for w in re.findall(r"[a-z0-9α-ω]{4,}", t.lower())]
    return {w[:7] for w in ws if w not in STOP}


def ref_tokens(refs):
    toks = []
    for r in refs:
        st = "i" if r["i"] else "b" if r["b"] else ""
        for m in re.finditer(r"([–\-])?\s*(\d+)", r["t"]):
            rng = bool(m.group(1))
            if toks and re.search(r"[–\-]\s*$", r["_prev"] if "_prev" in r else "") and m.start() == 0:
                rng = True
            toks.append([int(m.group(2)), st, r["d"], rng])
        nxt = refs.index(r) + 1
        if nxt < len(refs):
            refs[nxt]["_prev"] = r["t"]
    return toks


def link(p, label=None):
    return f'<a href="{GOTO}{p}">{label or p}</a>'


def index_html(data, vi, loc):
    out, stack = [], []
    by_term = {}
    for e in data["index"]:
        if "id" in e and e["x"] < 85:
            by_term.setdefault(norm(e["term"]), e["id"])
    for e in data["index"]:
        if "letter" in e:
            out.append(f'<h2 id="L{e["letter"]}">{e["letter"]}</h2>')
            continue
        lv = 0 if e["x"] < 85 else 1 if e["x"] < 110 else 2 if e["x"] < 140 else 3
        if len(e["term"]) > 250:
            out.append(f'<p class="note">{html.escape(e["term"])}</p><p class="note">{html.escape(html.unescape(vi.get(e["id"], "")))}</p>')
            continue
        stack = stack[:lv] + [e["term"]]
        ws = words_of(e["term"], stack[:-1])
        parts, seen = [], set()
        for num, st, dest, rng in ref_tokens(e["refs"]):
            if rng and parts:
                q = loc.find(num, None, ws, "", tail=True)
                a = parts[-1]
                if q and q > a[1]:
                    a[1] = q
                continue
            q = loc.find(num, dest, ws, st)
            if q and (q, st) not in seen:
                seen.add((q, st))
                parts.append([q, q, st])
        txt = []
        for a, z, st in parts:
            s = link(a) + (f"–{link(z)}" if z > a else "")
            txt.append(f"<em>{s}</em>" if st == "i" else f"<strong>{s}</strong>" if st == "b" else s)
        en, v = html.escape(e["term"]), vi.get(e["id"], "=").strip()
        body = en + ("" if v == "=" or norm(v) == norm(e["term"]) and v.isascii() else f' – <span class="v">{html.escape(html.unescape(v))}</span>') if en else ""
        see = ""
        if e["see"]:
            m = re.match(r"see( also)?\s*(.*)", e["see"])
            tgt = m.group(2) if m else e["see"]
            items = []
            for t in re.split(r";\s*", tgt):
                k = by_term.get(norm(t)) or by_term.get(norm(t.split(",")[0]))
                items.append(f'<a href="#{k}">{html.escape(t)}</a>' if k else html.escape(t))
            see = f'<em>xem{" thêm" if m and m.group(1) else ""}</em> ' + "; ".join(items)
        out.append(f'<p class="l{lv}" id="{e["id"]}">{body}{"&emsp;" if txt else ""}{", ".join(txt)}{" " if see and (body or txt) else ""}{see}</p>')
    return "".join(out)


def contents_html(data, loc, book, own):
    chap = {c["chapter"]: c for c in book["chapters"]}
    out, unmatched, marks = [], [], []
    mode, cur = "toc", None
    heads = {"titlepage": ("title", "Trang tên sách"), "copyrightpage": ("copyright", "Bản quyền"), "tableofcontents": ("contents", "Mục lục"),
             "listofcontributors": ("contributors", "Danh sách tác giả"), "cover": ("cover", "Bìa"),
             "index": ("index", "Bảng tra cứu"), "enduserlicenseagreement": ("end", "Thỏa thuận cấp phép người dùng cuối")}
    for k in range(len(data["prefaces"])):
        heads[norm(data["prefaces"][k][0]["text"])] = (f"preface{k}", own["front_vi"].get(f"preface{k}_0", ""))
    rank = {"table": ("table_caption", "table"), "fig": ("figure_caption",)}

    def row(cls, label, p):
        href = f"{GOTO}{p}" if isinstance(p, int) else f"#{p[0]}"
        num = p if isinstance(p, int) else p[1]
        out.append(f'<a class="{cls}" href="{href}"><span class="n">{label}</span><span class="p">{num}</span></a>')

    listed = defaultdict(set)
    for e in data["contents"]:
        m = re.match(r"(Table|Fig)\S*\s*(\d+)\.(\d+)", e["text"])
        if m:
            listed[m.group(1)].add((int(m.group(2)), int(m.group(3))))
    source = []
    for e in data["contents"][1:]:
        source.append(e)
    for kind, types in (("Table", ("table_caption",)), ("Fig", ("figure_caption",))):
        for n, rows_ in loc.bychap.items():
            for b in rows_:
                m = b["type"] in types and re.match(rf"{kind}\S*\s*(\d+)\.(\d+)", b["text"].strip())
                key = m and (int(m.group(1)), int(m.group(2)))
                if not m or key in listed[kind] or key[0] != n:
                    continue
                listed[kind].add(key)
                at = [i for i, e in enumerate(source) if (q := re.match(rf"{kind}\S*\s*(\d+)\.(\d+)", e["text"])) and int(q.group(1)) == n and int(q.group(2)) < key[1]]
                if at:
                    source.insert(at[-1] + 1, {"x": 137, "text": b["text"][:80], "dest": [b["src"], 0]})
                else:
                    figs = next((i for i, e in enumerate(source) if norm(e["text"]) in ("listofillustrations", "listoffigures")), len(source))
                    tabs = next((i for i, e in enumerate(source) if norm(e["text"]) == "listoftables"), 0)
                    lo, hi = (figs, len(source)) if kind == "Fig" else (tabs, figs)
                    chs = [(int(m.group(1)), i) for i in range(lo, hi) if (m := re.fullmatch(r"Chapter (\d+)", source[i]["text"].strip()))]
                    at = next((i for c, i in chs if c == n), None)
                    if at is None:
                        at = next((i for c, i in chs if c > n), hi)
                        source.insert(at, {"x": 107, "text": f"Chapter {n}", "dest": None})
                    source.insert(at + 1, {"x": 137, "text": b["text"][:80], "dest": [b["src"], 0]})
    for e in source:
        t, k = e["text"], norm(e["text"])
        if k in ("listoftables", "listofillustrations", "listoffigures"):
            mode = "table" if "table" in k else "fig"
            sid = "lot" if mode == "table" else "lof"
            title = "Danh mục bảng" if mode == "table" else "Danh mục hình"
            out.append(f'</div><h1 class="x sec" id="{sid}">{title}</h1><div class="toc">')
            continue
        if mode == "toc":
            m = re.match(r"(\d+)\s+(.+)", t)
            if e["x"] < 120 and m and int(m.group(1)) in loc.bychap:
                cur = int(m.group(1))
                r = next(b for b in loc.bychap[cur] if b["type"] == "chapter_title")
                row("c", f'{cur}. {strip_tags(r["vi"]).strip().rstrip("*:")}', loc.starts[cur])
                marks.append((1, cur, None, loc.starts[cur]))
            elif e["x"] < 120:
                key = heads.get(k)
                if not key:
                    unmatched.append(t)
                    continue
                if key[0] in ("index", "end"):
                    row("c", key[1], own["back_start"] + own["back_pages"].get(key[0], 1) - 1)
                else:
                    row("c", strip_tags(key[1]), (key[0], roman(own["front_pages"].get(key[0], 1))))
            else:
                pool = [b for b in loc.bychap[cur] if b["type"] in ("h2", "h3", "h4", "paragraph", "table_caption")]
                hit = [b for b in pool if norm(b["text"]) == k] or [b for b in pool if b["type"][0] == "h" and k and (norm(b["text"]).startswith(k[:28]) or k.startswith(norm(b["text"]) or "#"))]
                if not hit:
                    special = {"references": ("reference", "Tài liệu tham khảo"), "listofabbreviations": ("abbr", "Danh mục chữ viết tắt")}.get(k)
                    b = special and next((b for b in loc.bychap[cur] if b["type"] == special[0]), None)
                    if b:
                        row("s", special[1], b["out"])
                        continue
                    unmatched.append(f"{cur}: {t}")
                    row("s", html.escape(t), min(loc.bychap[cur], key=lambda b: abs(b["pos"] - e["dest"][0]))["out"])
                    continue
                b = min(hit, key=lambda b: abs(b["pos"] - (e["dest"][0] if e["dest"] else 0)))
                row("s", strip_tags(b["vi"]).strip(), b["out"])
                marks.append((2, cur, strip_tags(b["vi"]).strip(), b["out"]))
            continue
        m = re.match(r"Chapter (\d+)", t)
        if m:
            cur = int(m.group(1))
            out.append(f'<div class="g">Chương {cur}</div>')
            continue
        m = re.match(r"(?:Table|Fig\.?|Figure)\s*([\d.]+\d)", t)
        if not m:
            continue
        b = next((b for b in loc.bychap[cur] if b["type"] in rank[mode] and re.match(rf"(?:Table|Fig\.?|Figure)\s*{re.escape(m.group(1))}(?!\d)", b["text"].strip())), None)
        if not b:
            unmatched.append(f"{cur}: {t}")
            row("t", html.escape(t), min(loc.bychap[cur], key=lambda b: abs(b["pos"] - e["dest"][0]))["out"])
            continue
        label = strip_tags(b["vi"]).strip()
        if mode == "fig":
            cut = re.search(r"(?<=[^\d\s(].)[.:](?=\s)", label[12:])
            label = label[:12 + cut.start()] if cut else label
            if len(label) > 150:
                label = label[:150].rsplit(" ", 1)[0] + "…"
        row("t", label, b["out"])
    return "".join(out), unmatched, marks


def roman(n):
    s = ""
    for v, r in ((100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            s, n = s + r, n - v
    return s


def doc_html(body):
    css = CSS_PATH.read_text(encoding="utf-8").replace("{{FONT_DIR}}", str(find_font_dir()))
    return f'<!DOCTYPE html><html lang="vi"><head><meta charset="UTF-8"><style>{css}{CSS_EXTRA}</style></head><body>{body}</body></html>'


def print_pdf(jd, name, body, ids, roman_pages=True):
    body += '<div class="anchors">' + " ".join(f'<a href="#{k}">@{k}@</a>' for k in ids) + "</div>"
    h, p = jd / f"{name}.html", jd / f"{name}.pdf"
    page = doc_html(body)
    h.write_text(page if roman_pages else page.replace("counter(page, lower-roman)", "counter(page)"), encoding="utf-8")
    r = subprocess.run([find_chrome(), "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                        "--allow-file-access-from-files", f"--print-to-pdf={p}", f"file://{h}"], text=True, capture_output=True, timeout=600)
    if r.returncode:
        raise SystemExit(r.stderr[-800:])
    doc = pymupdf.open(p)
    pages, extra = {}, []
    for pg in reversed(doc):
        if "@" + ids[-1] + "@" not in pg.get_text() and not extra:
            continue
        got = 0
        for l in pg.get_links():
            m = re.search(r"@(\w+)@", pg.get_textbox(l["from"]))
            if m and l.get("page", -1) >= 0:
                pages[m.group(1)] = l["page"] + 1
                got += 1
        if not got:
            break
        extra.append(pg.number)
    doc.close()
    return p, pages, extra


def load_vi(jd):
    vi = {}
    for f in sorted((jd / "tasks").glob("*_vi*.tsv")):
        for line in f.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("\t")
            if v.strip():
                vi[k.strip()] = v.strip()
    return vi


def build(book, starts, total):
    jd = job_dir(book, "extras")
    data, vi = read_json(jd / "extras.json"), load_vi(jd)
    loc = Locator(book, starts, data["index"])
    need = [e["id"] for e in data["index"] if e.get("term")]
    miss = [k for k in need if k not in vi]
    own = {"front_vi": vi, "front_pages": {}, "back_pages": {"index": 1, "end": 1}, "back_start": total + 1}

    end = "".join(f"<p>{vi.get(f'end_{i}', p['text'])}</p>" for i, p in enumerate(data["end"]) if not p["head"])
    back = ('<h1 class="x" id="index">Bảng tra cứu</h1><p>Số trang <em>in nghiêng</em> là trang có hình minh họa; số trang <strong>in đậm</strong> là trang có bảng. '
            "Mục từ xếp theo thứ tự chữ cái tiếng Anh như sách gốc, kèm nghĩa tiếng Việt; số trang đã được tính lại theo bản tiếng Việt này.</p>"
            f'<div class="ix two">{index_html(data, vi, loc)}</div>'
            f'<h1 class="x sec" id="end">Thỏa thuận cấp phép người dùng cuối (Wiley End User License Agreement)</h1>{end}')
    letters = [f'L{e["letter"]}' for e in data["index"] if "letter" in e]
    bpdf, own["back_pages"], bextra = print_pdf(jd, "back", back, ["index", "end", *letters], False)

    img = {}
    for im in data["images"]:
        img.setdefault(im["page"], []).append(f'file://{jd / im["file"]}')
    title = data["title"]
    name = strip_tags(" ".join(p["text"] for p in title if p["head"]))
    tr = {"Fourteenth Edition": "Ấn bản lần thứ 14 (Fourteenth Edition)", "Edited by": "Chủ biên (Edited by)"}
    tp = f'<div class="tp sec" id="title"><h1>{name}</h1><div class="vi">{book["title_vi"]}</div>' + "".join(
        f'<p>{tr.get(p["text"], re.sub(r"(</strong>) ", r"\1<br>", p["text"]))}</p>' for p in title if not p["head"])
    tp += "".join(f'<img src="{f}" style="width:130px;margin-top:24px">' for f in img.get(book["extras"]["title"][1], [])) + "</div>"
    cp = '<h1 class="x sec" id="copyright">Bản quyền</h1><div class="legal">' + "".join(
        f"<p>{vi.get(f'copyright_{i}', p['text'])}</p>" for i, p in enumerate(data["copyright"]))
    cp += '</div><h3>Nguyên văn tiếng Anh</h3><div class="legal en">' + "".join(f'<p>{p["text"]}</p>' for p in data["copyright"]) + "</div>"
    people, prev = [], None
    for p in data["contributors"][1:]:
        if p["text"].startswith("<strong>"):
            people.append([p["text"]])
        elif prev and prev["page"] == p["page"] and p["y"] - prev["y"] > 26:
            people[-1].append(f"<div>{p['text']}</div>")
        else:
            people[-1].append(("<br>" if not people[-1][-1].endswith("</div>") else "") + p["text"])
        prev = p
    ct = '<h1 class="x sec" id="contributors">Danh sách tác giả</h1><div class="two">' + "".join(f'<div class="person">{"".join(x)}</div>' for x in people) + "</div>"
    pf = ""
    for k, ps in enumerate(data["prefaces"]):
        for i, p in enumerate(ps):
            s = vi.get(f"preface{k}_{i}", p["text"])
            pf += f'<h1 class="x sec" id="preface{k}">{strip_tags(s)}</h1>' if i == 0 else f"<p>{s}</p>"
    ids = ["contents", "lot", "lof", "title", "copyright", "contributors", *[f"preface{k}" for k in range(len(data["prefaces"]))]]
    for _ in range(4):
        toc, unmatched, marks = contents_html(data, loc, book, own)
        front = (f'<div class="cover" id="cover"><img src="{img[book["extras"]["cover"]][0]}"></div>'
                 f'<h1 class="x sec" id="contents">Mục lục</h1><div class="toc">{toc}</div>{tp}{cp}{ct}{pf}')
        fpdf, pages, fextra = print_pdf(jd, "front", front, ids)
        if pages == own["front_pages"]:
            break
        own["front_pages"] = pages
    rep = {"index_entries": len(need), "index_untranslated": len(miss), "unlocated_refs": loc.missed, "contents_unmatched": unmatched,
           "front_pages": own["front_pages"], "back_pages": own["back_pages"]}
    write_json(jd / "extras_report.json", rep)
    print({k: (v if not isinstance(v, list) else (len(v), v[:12])) for k, v in rep.items()})
    names = {"contents": "Mục lục", "lot": "Danh mục bảng", "lof": "Danh mục hình", "title": "Trang tên sách", "copyright": "Bản quyền", "contributors": "Danh sách tác giả",
             **{f"preface{k}": strip_tags(vi.get(f"preface{k}_0", "")) for k in range(len(data["prefaces"]))}}
    fmarks = [(names[k], own["front_pages"][k]) for k in ids]
    bmarks = [(1, "Bảng tra cứu", 1)] + [(2, l[1], own["back_pages"][l]) for l in letters] + [(1, "Thỏa thuận cấp phép", own["back_pages"]["end"])]
    return {"front": (fpdf, fextra), "back": (bpdf, bextra), "front_marks": fmarks, "back_marks": bmarks, "chapter_marks": marks}
