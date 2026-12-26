import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, load_book, read_json, write_json

DASH = "[-\u2010\u2011\u2012\u2013\u2212]"


def slanted_origins(page) -> set:
    return {(round(c[2][0]), round(c[2][1])) for t in page.get_texttrace() for c in t["chars"]
            if c[3][3] - c[3][1] > t["size"] * 1.015}


def split_span(span, slanted):
    runs = []
    for ch in span["chars"]:
        it = (round(ch["origin"][0]), round(ch["origin"][1])) in slanted if ch["c"].isalnum() else None
        if it is None:
            it = runs[-1][0] if runs and not ch["c"].isspace() else False
        if runs and runs[-1][0] == it:
            runs[-1][1].append(ch)
        elif runs and ch["c"].isspace() and runs[-1][0]:
            runs.append([False, [ch]])
        else:
            runs.append([it, [ch]])
    for it, chars in runs:
        boxes = [c["bbox"] for c in chars]
        yield {**span, "chars": chars, "origin": chars[0]["origin"], "text": "".join(c["c"] for c in chars),
               "flags": span["flags"] | 2 if it else span["flags"],
               "bbox": (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))}


def page_text(page, flags=None) -> dict:
    d, slanted = page.get_text("rawdict", flags=flags), slanted_origins(page)
    for b in d["blocks"]:
        for ln in b.get("lines", []):
            ln["spans"] = [q for s in ln["spans"] for q in split_span(s, slanted)]
    return d


def tidy_em(s: str) -> str:
    s = re.sub(r"</em>(\s*)<em>", r"\1", s)
    s = re.sub(r"<em>(\s*)(.*?)(\s*)</em>", lambda m: f"{m[1]}<em>{m[2]}</em>{m[3]}" if m[2] else m[1] + m[3], s)
    return s


def strip_em(s: str) -> str:
    return re.sub(r"</?em>", "", s)


def pattern(phrase: str) -> str:
    out = "".join(r"\s+" if c == " " else DASH if re.fullmatch(DASH, c) else re.escape(c) for c in re.sub(r"\s+", " ", phrase))
    return (r"(?<!\w)" if phrase[0].isalnum() else "") + out + (r"(?!\w)" if phrase[-1].isalnum() else "")


def wrap(vi: str, spans) -> str:
    for a, b in sorted(spans, reverse=True):
        vi = vi[:a] + "<em>" + vi[a:b] + "</em>" + vi[b:]
    return vi


def carry_em(src: str, vi: str) -> tuple[str, list[str]]:
    vi, plain = strip_em(vi), strip_em(src)
    runs, off = [], 0
    for m in re.finditer(r"<em>(.*?)</em>", src):
        a = m.start() - off
        runs.append((a, a + len(m[1]), m[1]))
        off += 9
    if not runs:
        return vi, []
    bare = lambda s: re.sub(r"<[^>]+>|\W", "", s)
    if bare("".join(r[2] for r in runs)) == bare(plain):
        return (f"<em>{vi}</em>" if vi else vi), []
    spans, lost = set(), []
    for a, b, phrase in runs:
        for text, flags in ((phrase, 0), (phrase, re.I), (phrase.rstrip(" ,;.:)"), 0), (phrase.rstrip(" ,;.:)"), re.I)):
            pat = pattern(text or phrase)
            here = [m.start() for m in re.finditer(pat, plain, flags)]
            there = [m.span() for m in re.finditer(pat, vi, flags)]
            if there:
                break
        ital = {r[0] for r in runs}
        got = []
        if there and len(here) == len(there) and a in here:
            got = [there[here.index(a)]]
        elif there and here and all(h in ital for h in here):
            got = there
        elif a == 0 and (phrase.endswith((":", ".")) or plain[b:b + 1] in (":", ".")):
            end = ":" if ":" in phrase[-1:] + plain[b:b + 1] else "."
            i = vi.find(end)
            if 0 < i <= max(30, 3 * len(phrase)) and "<" not in vi[:i]:
                got = [(0, i + phrase.endswith(end))]
        if not got and phrase.lower() not in ("via", "and", "or", "a", "one", "vs"):
            lost.append(phrase)
        for g in got:
            if not any(g[0] < y and x < g[1] for x, y in spans):
                spans.add(g)
    return wrap(vi, spans), lost


def chunk_items(tasks: Path):
    for p in sorted(tasks.glob("text_chunk_*_vi.json")):
        data, src = read_json(p), read_json(p.with_name(p.name.replace("_vi", "")))
        yield p, data, {it["id"]: it["text"] for it in src["items"]}


def export(root: Path, parts: int):
    rows = []
    for f in sorted(root.glob("ch_*/tasks/italics_todo.json")):
        todo = read_json(f)
        for _, data, src in chunk_items(f.parent):
            for it in data["items"]:
                for k, phrase in enumerate(todo.get(it["id"], [])):
                    rows.append(f"{f.parent.parent.name}:{it['id']}:{k}\t{phrase}\t{src[it['id']]}\t{it['vi']}")
    out = root / "italics"
    out.mkdir(exist_ok=True)
    size = -(-len(rows) // parts) or 1
    for i in range(0, len(rows), size):
        path = out / f"part_{i // size + 1}.tsv"
        path.write_text("\n".join(rows[i:i + size]) + "\n", encoding="utf-8")
        print(path)
    print("phrases to place:", len(rows))


def apply(root: Path):
    ans, stats, bad = {}, {"placed": 0, "none": 0}, []
    for f in sorted((root / "italics").glob("part_*_vi.tsv")):
        for ln in f.read_text(encoding="utf-8").splitlines():
            key, _, text = ln.partition("\t")
            if text.strip():
                ans[key.strip()] = text.strip()
    for f in sorted(root.glob("ch_*/tasks/italics_todo.json")):
        todo, tasks, ch = read_json(f), f.parent, f.parent.parent.name
        tm = read_json(tasks / "tm.json", {})
        for p, data, src in chunk_items(tasks):
            for it in data["items"]:
                left = []
                for k, phrase in enumerate(todo.get(it["id"], [])):
                    text = ans.get(f"{ch}:{it['id']}:{k}")
                    if text == "-":
                        stats["none"] += 1
                        continue
                    hits = [m for m in re.finditer(re.escape(text), it["vi"])] if text else []
                    hits = [m for m in hits if it["vi"][:m.start()].count("<em>") == it["vi"][:m.start()].count("</em>")]
                    if not hits or "em>" in text:
                        left.append(phrase)
                        bad.append(f"{ch}:{it['id']}:{k}\t{phrase}\t{text}")
                        continue
                    it["vi"] = wrap(it["vi"], [hits[0].span()])
                    stats["placed"] += 1
                if it["id"] in todo:
                    tm[src[it["id"]]] = it["vi"]
            write_json(p, data)
        write_json(tasks / "tm.json", tm)
        f.unlink()
    print(stats, "not placed:", len(bad))
    print("\n".join(bad))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["export", "apply"])
    ap.add_argument("--book")
    ap.add_argument("--parts", type=int, default=4)
    a = ap.parse_args()
    root = JOBS_DIR / load_book(a.book)["id"]
    export(root, a.parts) if a.action == "export" else apply(root)


if __name__ == "__main__":
    main()
