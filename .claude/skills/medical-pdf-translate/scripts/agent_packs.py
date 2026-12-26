#!/usr/bin/env python3
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, ROOT, SCRIPTS_DIR, book_glossaries, load_book, load_glossary, match_glossary, read_json, write_json
import review_job as rj
import structure_tables as st
import translate_chunks as tc

STAGES = {"tables": "G", "translate": "T", "review": "R"}
SIZES = {"tables": 14000, "translate": 15000, "review": 26000}


def jobs(book):
    root = JOBS_DIR / book["id"]
    if book.get("_jobs"):
        return [root / j for j in book["_jobs"]]
    return sorted(p for p in root.iterdir() if (p / "tasks").is_dir() and (p.name.startswith("ch_") or p.name in ("front", "parts", "index")))


def chunks(jd):
    return [p for p in sorted((jd / "tasks").glob("text_chunk_*.json")) if re.fullmatch(r"text_chunk_\d+\.json", p.name)]


def vi_path(p):
    return p.with_name(p.stem + "_vi.json")


def pack_dir(book):
    d = JOBS_DIR / book["id"] / "packs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def answer_path(m):
    name = m.name.replace(".map.json", "")
    return m.with_name(name + (".vi.txt" if name[0] == "T" else ".out.json"))


def open_maps(d, letter="?"):
    return [m for m in sorted(d.glob(f"{letter}_*.map.json")) if not m.with_name(m.name.replace(".map.json", ".merged")).exists()]


def split(entries, limit, size):
    out, cur, n = [], [], 0
    for e in entries:
        if cur and n + size(e) > limit:
            out.append(cur)
            cur, n = [], 0
        cur.append(e)
        n += size(e)
    return out + ([cur] if cur else [])


def one_line(s):
    return re.sub(r"\s*\n\s*", " ", s).strip()


def collect_translate(book, taken):
    todo = []
    for jd in jobs(book):
        tm, seen = read_json(jd / "tasks" / "tm.json", {}), set()
        title = tc.chapter_context(jd, book).split("chương ")[-1]
        for p in chunks(jd):
            if vi_path(p).exists():
                continue
            for it in read_json(p)["items"]:
                uid = f"{jd.name}:{it['id']}"
                if uid in taken or it["text"] in seen or (it["text"] in tm and tc.check_item(it, tm[it["text"]]) is None):
                    continue
                seen.add(it["text"])
                todo.append({"id": uid, "title": title, "role": it["role"], "text": it["text"]})
    return todo


def collect_review(book, taken):
    todo = []
    for jd in jobs(book):
        if jd.name in ("front", "parts", "index"):
            continue
        seen = set(read_json(jd / "review" / "reviewed.json", []))
        fixed = {i["fix"] for i in read_json(jd / "review" / "issues.json", []) if i.get("status") == "applied"}
        for it, vi in rj.pairs(jd / "tasks"):
            uid, k = f"{jd.name}:{it['id']}", rj.key(it["text"], vi)
            if uid in taken or k in seen or vi in fixed or it["text"].startswith("Source:"):
                continue
            seen.add(k)
            todo.append({"id": uid, "title": jd.name, "role": it["role"], "text": it["text"], "vi": vi})
    return todo


def collect_tables(book, taken):
    cache, todo = read_json(JOBS_DIR / book["id"] / "table_cache.json", {}), {}
    for p in sorted((JOBS_DIR / book["id"]).glob("ch_*/tables.json")):
        for t in read_json(p, []):
            if t["key"] not in cache and t["key"] not in taken:
                todo[t["key"]] = {**t, "id": t["key"]}
    return list(todo.values())


def render(stage, items, gloss):
    if stage == "tables":
        data = "\n".join(json.dumps({k: t[k] for k in ("key", "caption", "rules", "segments")}, ensure_ascii=False, separators=(",", ":")) for t in items)
        return st.PROMPT.format(data=data).replace("Do NOT use tools, do NOT read or write files; answer with text only.", "Work out the grid yourself.")
    lines, last = [], None
    if stage == "translate":
        lines += ["GLOSSARY"] + [f"{k} = {v}" for k, v in match_glossary("\n".join(e["text"] for e in items), gloss).items()] + [""]
    for e in items:
        if e["title"] != last:
            last = e["title"]
            lines.append(f"## {last}")
        lines.append(f"### {e['id']} {e['role']}")
        lines.append(one_line(e["text"]))
        if stage == "review":
            lines.append("=> " + one_line(e["vi"]))
    return "\n".join(lines) + "\n"


def make(book, stage, chars):
    d, letter = pack_dir(book), STAGES[stage]
    taken = {e["id"] for m in open_maps(d, letter) for e in read_json(m)}
    todo = {"translate": collect_translate, "review": collect_review, "tables": collect_tables}[stage](book, taken)
    size = (lambda t: len(json.dumps(t["segments"], ensure_ascii=False))) if stage == "tables" else (lambda e: len(e["text"]) + 25)
    gloss = load_glossary(book_glossaries(book))
    start = max([int(m.name[2:5]) for m in d.glob(f"{letter}_*.map.json")], default=0)
    packs = split(todo, chars or SIZES[stage], size)
    for i, items in enumerate(packs, start + 1):
        (d / f"{letter}_{i:03d}.src.txt").write_text(render(stage, items, gloss), encoding="utf-8")
        write_json(d / f"{letter}_{i:03d}.map.json", items)
    print(f"{book['id']} {stage}: {len(todo)} items, {len(packs)} new packs")


def parse_vi(path):
    got, cur = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"### (\S+)", line)
        if m:
            cur = m[1]
            got[cur] = ""
        elif cur and line.strip():
            got[cur] = (got[cur] + " " + line.strip()).strip()
    return got


DECADE = re.compile(r"\b(?:first|second|third|fourth|fifth|sixth|seventh|eighth|ninth)\b(?:\W+\w+){0,3}?\W+decades?\b", re.I)


def item_problem(e, vi):
    p = tc.check_item(e, vi)
    if not p and DECADE.search(e["text"]) and not re.search(r"thập (?:niên|kỷ|kỉ)", vi or ""):
        return "'nth decade' must be 'thập niên thứ n', never 'độ tuổi n mươi'"
    return p


def problems(m):
    src, ans = read_json(m), answer_path(m)
    if not ans.exists():
        return {"*": "no answer file"}, {}
    if m.name[0] == "T":
        got = parse_vi(ans)
        return {e["id"]: p for e in src if (p := item_problem(e, got.get(e["id"])))}, got
    try:
        data = json.loads(ans.read_text(encoding="utf-8"))
    except ValueError as e:
        return {"*": f"invalid JSON: {e}"}, {}
    if m.name[0] == "R":
        bad = {}
        by = {e["id"]: e for e in src}
        if data.get("checked") != len(src):
            bad["*"] = f"checked {data.get('checked')} of {len(src)}"
        hard = {h.get("id") for h in data.get("hard", []) if h.get("id") in by and len(h.get("why", "")) > 15}
        if len(data.get("issues", [])) < 3 and len(hard) < min(10, len(src) // 4):
            bad["*"] = f"hard lists only {len(hard)} items with a reason"
        for i in data.get("issues", []):
            if i.get("id") not in by or not i.get("fix"):
                bad[str(i.get("id"))] = "unknown id or no fix"
            elif (p := item_problem(by[i["id"]], i["fix"])):
                bad[i["id"]] = p
        return bad, data
    bad, got, by = {}, {}, {g.get("key"): g for g in data.get("tables", [])}
    for t in src:
        try:
            got[t["key"]] = st.check(t, by[t["key"]])
        except Exception as e:
            bad[t["key"]] = repr(e)[:200]
    return bad, got


def check(files):
    worst = 0
    for f in files:
        m = Path(f).with_name(Path(f).name.split(".")[0] + ".map.json")
        bad, _ = problems(m)
        worst |= bool(bad)
        print(f"{'BAD' if bad else 'OK'} {m.name[:5]}", *[f"\n  {k}: {v}" for k, v in list(bad.items())[:40]])
    return worst


def fill(book):
    for jd in jobs(book):
        tm = read_json(jd / "tasks" / "tm.json", {})
        for p in chunks(jd):
            c = read_json(p)
            if not vi_path(p).exists() and all(tm.get(i["text"]) for i in c["items"]):
                write_json(vi_path(p), {"chunk": c["chunk"], "model": "subagent", "items": [{"id": i["id"], "vi": tm[i["text"]]} for i in c["items"]]})


def merge(book):
    d, gloss = pack_dir(book), load_glossary(book_glossaries(book))
    tms, reviews, grids, flagged = {}, {}, {}, []
    for m in open_maps(d):
        if not answer_path(m).exists():
            continue
        src = read_json(m)
        bad, got = problems(m)
        kind = m.name[0]
        if "*" in bad:
            flagged.append((m.name[:5], bad["*"]))
            continue
        flagged += [(m.name[:5], k, v) for k, v in bad.items()]
        if kind == "T":
            for e in src:
                if got.get(e["id"]) and bad.get(e["id"]) not in ("missing", "empty"):
                    tms.setdefault(e["id"].split(":")[0], {})[e["text"]] = got[e["id"]]
        elif kind == "G":
            grids.update(got)
        else:
            by = {e["id"]: e for e in src}
            for e in src:
                reviews.setdefault(e["id"].split(":")[0], ([], []))[1].append(rj.key(e["text"], e["vi"]))
            for i in got["issues"]:
                if i.get("id") in by and i.get("fix"):
                    s = by[i["id"]]
                    reviews[i["id"].split(":")[0]][0].append({"id": i["id"].split(":")[1], "type": i.get("type"), "why": i.get("why"), "en": s["text"], "vi": s["vi"], "fix": i["fix"], "model": "subagent"})
        m.with_name(m.name.replace(".map.json", ".merged")).touch()
    root = JOBS_DIR / book["id"]
    if grids:
        write_json(root / "table_cache.json", {**read_json(root / "table_cache.json", {}), **grids})
        print("tables merged", len(grids))
    for job, new in tms.items():
        tasks = root / job / "tasks"
        write_json(tasks / "tm.json", {**read_json(tasks / "tm.json", {}), **new})
    fill(book)
    for job, (iss, keys) in reviews.items():
        rd = root / job / "review"
        rd.mkdir(exist_ok=True)
        write_json(rd / "issues.json", read_json(rd / "issues.json", []) + iss)
        write_json(rd / "reviewed.json", sorted(set(read_json(rd / "reviewed.json", [])) | set(keys)))
        print(job, len(iss), "issues; applied/rejected", *rj.apply_fixes(root / job, gloss))
    print("flagged", len(flagged), flagged[:20])
    status(book)


def status(book):
    d = pack_dir(book)
    total = left = 0
    for jd in jobs(book):
        for p in chunks(jd):
            total += 1
            left += not vi_path(p).exists()
    waiting = [m.name[:5] for m in open_maps(d) if not answer_path(m).exists()]
    print(f"{book['id']}: chunks {total - left}/{total}; packs without answer {len(waiting)}: {' '.join(waiting)}")


def run(script, *args):
    r = subprocess.run([sys.executable, str(SCRIPTS_DIR / script), *args], cwd=ROOT, text=True, capture_output=True)
    tail = (r.stdout + r.stderr).strip().splitlines()[-1:] or [""]
    print(script, *args, f"rc={r.returncode}", tail[0][:200], flush=True)
    return r.returncode == 0


def reprepare(book):
    cache = read_json(JOBS_DIR / book["id"] / "table_cache.json", {})
    todo = []
    for c in book["chapters"]:
        jd = JOBS_DIR / book["id"] / f"ch_{c['chapter']:02d}"
        have = {t["key"] for t in read_json(jd / "tables.json", [])} & set(cache)
        if have and not have <= set(read_json(jd / "tables_used.json", [])):
            todo.append((c["chapter"], jd, sorted(have)))

    def one(x):
        if run("prepare_columns.py", "--book", book["id"], "--chapter", str(x[0])):
            write_json(x[1] / "tables_used.json", x[2])

    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one, todo))
    fill(book)


def finish(book):
    ready = [jd for jd in jobs(book) if jd.name.startswith("ch_") and chunks(jd) and all(vi_path(p).exists() for p in chunks(jd))]

    def one(jd):
        newest = max(vi_path(p).stat().st_mtime for p in chunks(jd))
        pdf = jd / "output.vi.pdf"
        if pdf.exists() and pdf.stat().st_mtime > newest:
            return True
        return run("build_job.py", "--book", book["id"], "--job", jd.name)

    with ThreadPoolExecutor(3) as ex:
        ok = list(ex.map(one, ready))
    if (JOBS_DIR / book["id"] / "front" / "structure.json").exists():
        run("build_job.py", "--book", book["id"], "--job", "front")
    want = len(book["chapters"])
    print(f"built {sum(ok)}/{want}")
    if sum(ok) == want:
        run("book_extras.py", "merge", "--book", book["id"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["make", "check", "merge", "status", "reprepare", "finish"])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--book")
    ap.add_argument("--stage", choices=list(STAGES), default="translate")
    ap.add_argument("--chars", type=int)
    ap.add_argument("--jobs", help="comma-separated job names, for a pilot page range")
    a = ap.parse_args()
    if a.action == "check":
        raise SystemExit(check(a.files))
    book = load_book(a.book)
    book["_jobs"] = a.jobs.split(",") if a.jobs else None
    if a.action == "make":
        if a.stage == "translate" and not a.jobs:
            run("book_extras.py", "prepare", "--book", book["id"])
        make(book, a.stage, a.chars)
    else:
        {"merge": merge, "status": status, "reprepare": reprepare, "finish": finish}[a.action](book)


if __name__ == "__main__":
    main()
