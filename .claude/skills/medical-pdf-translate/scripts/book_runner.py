#!/usr/bin/env python3
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, OUTPUT_DIR, ROOT, SCRIPTS_DIR, job_dir, load_book, read_json, strip_tags

PY = sys.executable


def chapter_state(book, ch: int) -> tuple[str, str]:
    jd = job_dir(book, f"ch_{ch:02d}")
    qa = read_json(jd / "qa_report.json")
    if qa is not None:
        if qa.get("status") == "OK" and (jd / "output.vi.pdf").exists():
            return "DONE", f"{qa.get('pages')} trang VI, glossary {qa.get('glossary_compliance_pct')}%"
        return "FAILED", f"missing={qa.get('missing_count', len(qa.get('missing', [])))}"
    tasks = jd / "tasks"
    if (jd / "structure.json").exists():
        src = [p for p in tasks.glob("text_chunk_*.json") if re.fullmatch(r"text_chunk_\d+\.json", p.name)]
        vi = [p for p in tasks.glob("text_chunk_*_vi.json")]
        return "TRANSLATING", f"{len(vi)}/{len(src)} chunks"
    return "PENDING", ""


def select(book, spec: str | None) -> list[int]:
    nums = [c["chapter"] for c in book["chapters"]]
    if not spec:
        return nums
    out = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        out.update(range(int(a), int(b or a) + 1))
    return [n for n in nums if n in out]


def log(book, msg: str):
    line = f"{time.strftime('%F %T')} {msg}"
    print(line, flush=True)
    p = JOBS_DIR / book["id"] / "runner.log"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def step(book, name: str, cmd: list[str]) -> bool:
    res = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
    tail = (res.stdout + res.stderr).strip().splitlines()[-3:]
    log(book, f"  [{name}] rc={res.returncode} {' | '.join(tail)[:600]}")
    return res.returncode == 0


def cmd_status(book, args):
    chs = {c["chapter"]: c for c in book["chapters"]}
    done_pages = total = 0
    counts = {}
    for n in select(book, args.chapters):
        c = chs[n]
        st, info = chapter_state(book, n)
        counts[st] = counts.get(st, 0) + 1
        total += c["pages"]
        done_pages += c["pages"] if st == "DONE" else 0
        print(f"Ch {n:>2}  p.{c['start_page']:>4}-{c['end_page']:<4} {c['pages']:>4}p  {st:<11} {info:<34} {c['title'][:60]}")
    print(f"\n{counts}  —  {done_pages}/{total} trang nguồn đã xong")


def cmd_run(book, args):
    S = SCRIPTS_DIR
    for n in select(book, args.chapters):
        st, _ = chapter_state(book, n)
        if st == "DONE" and not args.force:
            continue
        job = f"ch_{n:02d}"
        jd = job_dir(book, job)
        log(book, f"Ch {n:02d} ({st}) start")
        if args.force or not (jd / "structure.json").exists():
            if not step(book, "prepare", [PY, str(S / ("prepare_columns.py" if book.get("extractor") == "columns" else "prepare_job.py")), "--book", book["id"], "--chapter", str(n)]
                        + (["--force"] if args.force else [])):
                continue
        (jd / "qa_report.json").unlink(missing_ok=True)
        tcmd = [PY, str(S / "translate_chunks.py"), "--book", book["id"], "--job", job, "--workers", str(args.workers)]
        if args.model:
            tcmd += ["--model", args.model]
        if args.fallback is not None:
            tcmd += ["--fallback", args.fallback]
        if not step(book, "translate", tcmd):
            log(book, f"Ch {n:02d} translate incomplete — re-run later to finish the remaining chunks")
            continue
        if step(book, "build", [PY, str(S / "build_job.py"), "--book", book["id"], "--job", job]):
            log(book, f"Ch {n:02d} DONE → {jd / 'output.vi.pdf'}")
        else:
            log(book, f"Ch {n:02d} build FAILED — see {jd / 'qa_report.json'}")
    cmd_status(book, args)


def cmd_build(book, args):
    from concurrent.futures import ThreadPoolExecutor
    nums = [n for n in select(book, args.chapters) if (job_dir(book, f"ch_{n:02d}") / "structure.json").exists()]
    with ThreadPoolExecutor(min(args.workers, 6)) as ex:
        ok = list(ex.map(lambda n: step(book, f"build ch_{n:02d}", [
            PY, str(SCRIPTS_DIR / "build_job.py"), "--book", book["id"], "--job", f"ch_{n:02d}"]), nums))
    failed = [n for n, r in zip(nums, ok) if not r]
    log(book, f"Rebuilt {len(nums) - len(failed)}/{len(nums)} chapters" + (f"; FAILED: {failed}" if failed else ""))
    if failed:
        raise SystemExit(1)


def vi_title(book, n: int, fallback: str) -> str:
    jd = job_dir(book, f"ch_{n:02d}")
    st = read_json(jd / "structure.json", {})
    tid = next((b.get("id") for b in st.get("blocks", []) if b["type"] == "chapter_title"), None)
    if tid:
        for p in sorted((jd / "tasks").glob("text_chunk_*_vi.json")):
            for it in read_json(p, {}).get("items", []):
                if it["id"] == tid:
                    return f"Chương {n}. {strip_tags(it['vi']).strip()}"
    return f"Chương {n}. {fallback}"


def stamp_number(page, n):
    import pymupdf
    old = [w for w in page.get_text("words") if w[1] > page.rect.height - 50 and w[4].isdigit()]
    if not old:
        return
    w = max(old, key=lambda x: x[2])
    page.add_redact_annot(pymupdf.Rect(w[:4]), fill=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
    t = str(n)
    page.insert_text((w[2] - pymupdf.get_text_length(t, "helv", 8.5), w[3] - 3), t, fontname="helv", fontsize=8.5, color=(0.22, 0.25, 0.32))


def add_with_links(merged, path, extra):
    import pymupdf
    from extras_build import GOTO
    sub = pymupdf.open(path)
    base, keep = len(merged), len(sub) - len(extra)
    links = []
    for pg in sub:
        if pg.number >= keep:
            break
        for l in pg.get_links():
            if l.get("uri", "").startswith(GOTO):
                links.append((base + pg.number, l["from"], ("body", int(l["uri"][len(GOTO):].strip("/")))))
            elif l.get("page", -1) >= 0:
                links.append((base + pg.number, l["from"], ("own", base + l["page"])))
    merged.insert_pdf(sub, to_page=keep - 1, links=False)
    sub.close()
    return links


def cmd_merge(book, args):
    import pymupdf
    from extras_build import build as build_extras
    chs = {c["chapter"]: c for c in book["chapters"]}
    done = [n for n in select(book, args.chapters) if chapter_state(book, n)[0] == "DONE"]
    if not done:
        raise SystemExit("No DONE chapters to merge.")
    out = Path(args.out) if args.out else OUTPUT_DIR / book["id"] / f"{book['id']}.vi.pdf"
    paths = {n: job_dir(book, f"ch_{n:02d}") / "output.vi.pdf" for n in done}
    starts, total = {}, 0
    for n in done:
        starts[n] = total + 1
        with pymupdf.open(paths[n]) as d:
            total += len(d)
    whole = len(done) == len(chs) and (job_dir(book, "extras") / "extras.json").exists()
    ex = build_extras(book, starts, total) if whole else None
    merged, toc, links = pymupdf.open(), [], []
    if ex:
        links += add_with_links(merged, *ex["front"])
        toc += [[1, "Bìa", 1]] + [[1, t, p] for t, p in ex["front_marks"]]
    front = len(merged)
    subs = {}
    for lv, n, t, p in (ex["chapter_marks"] if ex else []):
        if lv == 2:
            subs.setdefault(n, []).append([2, t, front + p])
    for n in done:
        toc.append([1, vi_title(book, n, chs[n]["title"]), front + starts[n]])
        toc += sorted(subs.get(n, []), key=lambda x: x[2])
        with pymupdf.open(paths[n]) as sub:
            merged.insert_pdf(sub)
    if ex:
        back = len(merged)
        links += add_with_links(merged, *ex["back"])
        toc += [[lv, t, back + p] for lv, t, p in ex["back_marks"]]
    for i in range(front, len(merged)):
        stamp_number(merged[i], i - front + 1)
    by_page = {}
    for pg, rect, (kind, p) in links:
        by_page.setdefault(pg, []).append((rect, front + p - 1 if kind == "body" else p))
    for pg, items in by_page.items():
        page = merged[pg]
        for rect, target in items:
            page.insert_link({"kind": pymupdf.LINK_GOTO, "from": rect, "page": target, "to": pymupdf.Point(0, 0)})
    merged.set_toc(toc)
    if front:
        merged.set_page_labels([{"startpage": 0, "style": "r", "firstpagenum": 1}, {"startpage": front, "style": "D", "firstpagenum": 1}])
    merged.set_metadata({"title": book.get("title_vi", book["title"])})
    out.parent.mkdir(parents=True, exist_ok=True)
    merged.save(out, garbage=4, deflate=True)
    missing = [n for n in select(book, args.chapters) if n not in done]
    print(f"MERGED {len(done)} chapters ({len(merged)} pages, {front} front, {len(links)} links) -> {out}" + (f"; not yet done: {missing}" if missing else ""))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "run", "build", "merge"])
    ap.add_argument("--book", default=None)
    ap.add_argument("--chapters", default=None, help="e.g. 1-5,9")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--model", default=None)
    ap.add_argument("--fallback", default=None)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    book = load_book(args.book)
    {"status": cmd_status, "run": cmd_run, "build": cmd_build, "merge": cmd_merge}[args.cmd](book, args)


if __name__ == "__main__":
    main()
