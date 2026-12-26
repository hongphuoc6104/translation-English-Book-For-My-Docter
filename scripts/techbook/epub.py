import html
import json
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree

NS = "http://www.w3.org/1999/xhtml"
Q = "{%s}" % NS
BLOCK = {"p", "div", "ul", "ol", "li", "table", "figure", "pre", "blockquote", "dl", "dt", "dd", "section", "aside", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th", "tbody", "thead", "caption", "img", "figcaption", "math", "nav"}
LEAF = {"p", "li", "dt", "dd", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "caption", "figcaption"}
MAP = {"em": "i", "i": "i", "strong": "b", "b": "b", "code": "code", "sup": "sup", "tt": "code"}
SKIP = ("cover", "titlepage", "copyright", "dedication", "colophon", "toc", "ix")


def name(e):
    return e.tag.replace(Q, "") if isinstance(e.tag, str) else ""


def esc(t):
    return html.escape(t or "", quote=False)


def inner(e):
    out = esc(e.text)
    for c in e:
        n = name(c)
        body = inner(c) if n else ""
        if n in MAP and body.strip():
            t = MAP[n]
            body = re.sub(rf"</?{t}>", "", body)
            l, r = body[: len(body) - len(body.lstrip())], body[len(body.rstrip()):]
            body = f"{l}<{t}>{body.strip()}</{t}>{r}"
        elif n == "br":
            body = " "
        out += body + esc(c.tail)
    return out


def leaves(root):
    for e in root.iter():
        n = name(e)
        if n not in LEAF:
            continue
        if any(name(d) in BLOCK for d in e.iterdescendants()):
            continue
        anc = list(e.iterancestors())
        if any(name(a) == "pre" for a in anc):
            continue
        if any("references" in ((a.get("class") or "") + (a.get("data-type") or "") + (a.get("epub:type") or "")).lower() or (a.get("data-pdf-bookmark") or "") == "References" for a in anc):
            continue
        yield e


def files(z):
    opf = z.read("OEBPS/content.opf").decode()
    hrefs = dict((m.group(1), m.group(2)) for m in [re.search(r'id="([^"]+)".*?href="([^"]+)"', x) or re.search(r'href="([^"]+)".*?id="([^"]+)"', x) for x in re.findall(r"<item [^>]+>", opf)] if m)
    inv = {v: k for k, v in hrefs.items()}
    order = [hrefs.get(i) or inv.get(i) for i in re.findall(r'<itemref[^>]*idref="([^"]+)"', opf)]
    return [f for f in order if f and f.endswith("html")]


def text_of(e):
    return re.sub(r"\s+", " ", inner(e)).strip()


def extract(k):
    z = zipfile.ZipFile(f"jobs/techbook/{k}/source.epub")
    blocks, i = [], 0
    for c, f in enumerate(files(z)):
        if f.startswith(SKIP):
            continue
        root = etree.fromstring(z.read("OEBPS/" + f))
        for e in leaves(root):
            t = text_of(e)
            if not t:
                continue
            n = name(e)
            cap = n in ("h6", "h5") and re.match(r"(Figure|Table|Example)", re.sub("<[^>]+>", "", t))
            lvl = int(n[1]) if n[0] == "h" and len(n) == 2 and not cap else 0
            blocks.append({"t": "text", "id": i, "kind": "cap" if cap else "li" if n in ("li", "td", "th", "dt") else "p", "lvl": lvl, "html": t, "text": re.sub("<[^>]+>", "", t), "notes": [], "page": c, "media": {}})
            i += 1
    w = Path(f"jobs/techbook/{k}/work")
    w.mkdir(parents=True, exist_ok=True)
    (w / "blocks.json").write_text(json.dumps({"blocks": blocks}, ensure_ascii=False))
    print(k, len(blocks), sum(len(b["html"]) for b in blocks))


def put(e, vi):
    keep = []
    for d in e.iterdescendants():
        if isinstance(d.tag, str) and d.get("id") and not (d.get("id") or "").startswith("kobo."):
            keep.append(d.get("id"))
    links = {}
    for a in e.iter(Q + "a"):
        t = re.sub(r"\s+", " ", "".join(a.itertext())).strip()
        if a.get("href") and t:
            links.setdefault(t, a.get("href"))
    for old, new in (("Chapter", "Chương"), ("Figure", "Hình"), ("Table", "Bảng"), ("Example", "Ví dụ"), ("Section", "Mục")):
        for t in list(links):
            if re.match(rf"{old}\s+[\w-]+$", t):
                links[t.replace(old, new)] = links[t]
    vi = re.sub(r"<(/?)i>", r"<\1em>", vi)
    vi = re.sub(r"<(/?)b>", r"<\1strong>", vi)
    for t in sorted(links, key=len, reverse=True):
        pat = re.escape(esc(t))
        if len(t) < 3 and not re.fullmatch(r"\[?\d+\]?", t):
            continue
        vi = re.sub(rf"(?<![\w>\"/#=-]){pat}(?![\w-])", lambda m: f'<a href="{html.escape(links[t])}">{m.group(0)}</a>', vi, count=1)
    ids = "".join(f'<a id="{html.escape(x)}"></a>' for x in keep)
    try:
        new = etree.fromstring(f'<x xmlns="{NS}">{ids}{vi}</x>')
    except etree.XMLSyntaxError:
        vi = re.sub(r"</?a[^>]*>", "", vi)
        try:
            new = etree.fromstring(f'<x xmlns="{NS}">{ids}{vi}</x>')
        except etree.XMLSyntaxError:
            new = etree.fromstring(f'<x xmlns="{NS}">{ids}{esc(re.sub("<[^>]+>", "", html.unescape(vi)))}</x>')
    for c in list(e):
        e.remove(c)
    e.text = new.text
    for c in new:
        e.append(c)


def build(k):
    prof = json.loads(Path(f"scripts/techbook/books/{k}.json").read_text())
    tm = json.loads(Path(f"jobs/techbook/{k}/work/tm.json").read_text())
    z = zipfile.ZipFile(f"jobs/techbook/{k}/source.epub")
    dst = Path(f"jobs/techbook/{k}/{k}.vi.epub")
    miss, titles = [], {}
    out = {}
    order = files(z)
    for f in order:
        root = etree.fromstring(z.read("OEBPS/" + f))
        if not f.startswith(SKIP):
            for e in list(leaves(root)):
                t = text_of(e)
                if not t:
                    continue
                vi = tm.get(t)
                if vi:
                    if name(e) in ("h1", "h2", "h3"):
                        titles[re.sub(r"\s+", " ", re.sub("<[^>]+>", "", html.unescape(t)))] = re.sub("<[^>]+>", "", html.unescape(vi))
                    put(e, vi)
                elif re.search(r"[A-Za-z]{2,}", re.sub("<[^>]+>", "", t)):
                    miss.append((f, t[:60]))
        root.set("lang", "vi")
        out["OEBPS/" + f] = etree.tostring(root, encoding="UTF-8", xml_declaration=True, doctype="<!DOCTYPE html>")
    def look(x):
        s = re.sub(r"\s+", " ", x).strip()
        n = re.match(r"(\d+)\. (.*)", s)
        v = titles.get(s)
        if not v and n:
            v = titles.get(f"Chapter {n.group(1)}. {n.group(2)}") or titles.get(n.group(2))
            v = re.sub(r"^Chương \d+\. ", f"{n.group(1)}. ", v) if v else None
        return v
    ncx = etree.fromstring(z.read("OEBPS/toc.ncx"))
    for e in ncx.iter():
        if isinstance(e.tag, str) and e.tag.endswith("}text") and (v := look(e.text or "")):
            e.text = v
    out["OEBPS/toc.ncx"] = etree.tostring(ncx, encoding="UTF-8", xml_declaration=True)
    for f in ("OEBPS/toc01.html",):
        if f in z.namelist():
            r = etree.fromstring(out.get(f) or z.read(f))
            for e in r.iter(Q + "a"):
                if v := look("".join(e.itertext())):
                    for c in list(e):
                        e.remove(c)
                    e.text = v
            out[f] = etree.tostring(r, encoding="UTF-8", xml_declaration=True, doctype="<!DOCTYPE html>")
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as o:
        o.writestr("mimetype", z.read("mimetype"), zipfile.ZIP_STORED)
        for n in z.namelist():
            if n != "mimetype":
                data = out.get(n, z.read(n))
                if n.endswith("content.opf"):
                    s = re.sub(r"(<dc:title[^>]*>).*?(</dc:title>)", lambda m: m.group(1) + html.escape(prof["title_vi"]) + m.group(2), data.decode(), flags=re.S)
                    data = re.sub(r"(<dc:language[^>]*>).*?(</dc:language>)", r"\1vi\2", s).encode()
                o.writestr(n, data)
    print(dst, round(dst.stat().st_size / 1e6, 1), "MB; untranslated", len(miss), miss[:5])


if __name__ == "__main__":
    {"extract": extract, "build": build}[sys.argv[1]](sys.argv[2])
