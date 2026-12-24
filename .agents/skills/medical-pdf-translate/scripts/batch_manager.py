#!/usr/bin/env python3
"""Fault-isolated, resumable batch & checkpoint manager for full-book translation.

Single source of truth is disk state under `jobs/ch_XX/`:
- DONE        : output.vi.pdf exists and qa_report.json has status == "OK"
- FAILED      : qa_report.json exists with status != "OK"
- IN_PROGRESS : structure.json exists (reports vi_chunks/total_chunks)
- PENDING     : not prepared yet
"""
import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
CHAPTERS_JSON = SKILL_DIR / "references" / "book_chapters.json"
SCRIPTS_DIR = Path(__file__).resolve().parent
PREPARE_SCRIPT = SCRIPTS_DIR / "prepare_job.py"
BUILD_SCRIPT = SCRIPTS_DIR / "build_job.py"
MERGE_SCRIPT = SCRIPTS_DIR / "merge_pdfs.py"


def load_metadata() -> dict:
    return json.loads(CHAPTERS_JSON.read_text(encoding="utf-8"))


def get_chapter_state(root: Path, ch_num: int) -> tuple[str, dict]:
    job_dir = root / "jobs" / f"ch_{ch_num:02d}"
    qa_path = job_dir / "qa_report.json"
    out_pdf = job_dir / "output.vi.pdf"
    struct_path = job_dir / "structure.json"
    tasks_dir = job_dir / "tasks"

    if qa_path.exists():
        try:
            qa = json.loads(qa_path.read_text(encoding="utf-8"))
        except Exception:
            qa = {"status": "INVALID_JSON"}
        if qa.get("status") == "OK" and out_pdf.exists():
            return "DONE", {
                "pages": qa.get("pages"),
                "size_kb": qa.get("size_kb"),
                "glossary_pct": qa.get("glossary_compliance_pct"),
            }
        return "FAILED", {"status": qa.get("status", "FAILED")}

    if struct_path.exists():
        src_chunks = [
            p for p in tasks_dir.glob("text_chunk_*.json")
            if re.fullmatch(r"text_chunk_\d+\.json", p.name)
        ] if tasks_dir.exists() else []
        vi_chunks = [
            p for p in tasks_dir.glob("text_chunk_*_vi.json")
            if re.fullmatch(r"text_chunk_\d+_vi\.json", p.name)
        ] if tasks_dir.exists() else []
        img_task = tasks_dir / "image_labels.json"
        diagrams = 0
        if img_task.exists():
            try:
                diagrams = len(json.loads(img_task.read_text(encoding="utf-8")))
            except Exception:
                diagrams = 0
        return "IN_PROGRESS", {
            "vi_chunks": len(vi_chunks),
            "total_chunks": len(src_chunks),
            "diagrams": diagrams,
        }

    return "PENDING", {}


def extract_vi_chapter_title(job_dir: Path, ch_num: int, fallback_title: str) -> str:
    struct_path = job_dir / "structure.json"
    tasks_dir = job_dir / "tasks"
    if struct_path.exists() and tasks_dir.exists():
        try:
            struct = json.loads(struct_path.read_text(encoding="utf-8"))
            h1_id = None
            for blk in struct.get("blocks", []):
                if blk.get("role") in ("chapter_title", "h1") or blk.get("type") in ("chapter_title", "h1"):
                    h1_id = blk.get("id")
                    if h1_id:
                        break
            if h1_id:
                for vi_file in sorted(tasks_dir.glob("text_chunk_*_vi.json")):
                    data = json.loads(vi_file.read_text(encoding="utf-8"))
                    for it in data.get("items", []):
                        if it.get("id") == h1_id and it.get("vi"):
                            clean_vi = html.unescape(re.sub(r"<[^>]+>", "", it["vi"]))
                            clean_vi = re.sub(r"\s+", " ", clean_vi).strip()
                            if clean_vi:
                                return f"Chương {ch_num}. {clean_vi}"
        except Exception:
            pass
    return f"Chương {ch_num}. {fallback_title}"


def resolve_selection(meta: dict, batch_num: int | None, chapters_spec: str | None) -> tuple[list[int], str]:
    ch_map = {c["chapter"]: c for c in meta["chapters"]}
    if batch_num is not None:
        b_map = {b["batch"]: b for b in meta["batches"]}
        if batch_num not in b_map:
            raise SystemExit(f"Unknown batch {batch_num}. Valid: 1..{len(meta['batches'])}")
        b = b_map[batch_num]
        chs = list(b["chapters"])
        out_name = f"batch_{batch_num:02d}_ch_{chs[0]:02d}_{chs[-1]:02d}.vi.pdf"
        return chs, out_name
    if chapters_spec:
        if "-" in chapters_spec:
            a, b = [int(x.strip()) for x in chapters_spec.split("-", 1)]
            chs = [c for c in range(a, b + 1) if c in ch_map]
        else:
            chs = [int(x.strip()) for x in chapters_spec.split(",") if x.strip() and int(x.strip()) in ch_map]
        chs = sorted(set(chs))
        if not chs:
            raise SystemExit(f"No valid chapters matched '{chapters_spec}'.")
        out_name = f"ch_{chs[0]:02d}_{chs[-1]:02d}.vi.pdf"
        return chs, out_name
    raise SystemExit("Provide --batch <N> or --chapters <A-B>.")


def cmd_status(args, root: Path, meta: dict):
    ch_map = {c["chapter"]: c for c in meta["chapters"]}
    total_chs = len(meta["chapters"])
    total_pages = sum(c["pages"] for c in meta["chapters"])
    done_chs = 0
    done_pages = 0
    next_batch = None

    print(f"{'Batch':<6} {'Chapters':<10} {'Pages':>5} {'Done':>7} {'State':<12} Label")
    print("-" * 100)
    for b in meta["batches"]:
        chs = b["chapters"]
        states = [get_chapter_state(root, c)[0] for c in chs]
        b_done = sum(1 for s in states if s == "DONE")
        b_failed = sum(1 for s in states if s == "FAILED")
        b_prog = sum(1 for s in states if s == "IN_PROGRESS")
        for c, s in zip(chs, states):
            if s == "DONE":
                done_chs += 1
                done_pages += ch_map[c]["pages"]

        if b_done == len(chs):
            b_state = "DONE"
        elif b_failed > 0:
            b_state = "FAILED"
        elif b_done > 0 or b_prog > 0:
            b_state = "IN_PROGRESS"
        else:
            b_state = "PENDING"

        if next_batch is None and b_state != "DONE":
            next_batch = b["batch"]

        ch_range = f"{chs[0]}–{chs[-1]}"
        print(f"{b['batch']:<6} {ch_range:<10} {b['pages']:>5} {b_done:>2}/{len(chs):<4} {b_state:<12} {b['label']}")

    print("-" * 100)
    print(f"Total: {done_chs}/{total_chs} chapters DONE ({done_pages}/{total_pages} source pages)")
    if next_batch is not None:
        print(f"Next recommended batch: Batch {next_batch}")
    else:
        print("All batches DONE! Run `merge-all` to create the full book PDF.")

    if args.batch is not None:
        b_map = {b["batch"]: b for b in meta["batches"]}
        if args.batch not in b_map:
            raise SystemExit(f"Unknown batch {args.batch}.")
        b = b_map[args.batch]
        print(f"\nBatch {b['batch']} details ({b['label']}):")
        for c in b["chapters"]:
            info = ch_map[c]
            state, details = get_chapter_state(root, c)
            extra = ""
            if state == "IN_PROGRESS":
                extra = f"chunks {details['vi_chunks']}/{details['total_chunks']}, diagrams={details['diagrams']}"
            elif state == "DONE":
                extra = f"vi_pages={details['pages']}, {details['size_kb']} KB, glossary={details['glossary_pct']}%"
            elif state == "FAILED":
                extra = f"qa={details['status']}"
            print(f"  Ch {c:02d} (p.{info['start_page']}–{info['end_page']}, {info['pages']}p): {state:<12} {info['title']}  {extra}")


def cmd_prepare(args, root: Path, meta: dict):
    chs, _ = resolve_selection(meta, args.batch, args.chapters)
    prepared, skipped, failed = [], [], []
    for c in chs:
        state, _ = get_chapter_state(root, c)
        if state == "DONE" and not args.force:
            print(f"[SKIP] Ch {c:02d}: already DONE (pass --force to re-prepare)")
            skipped.append(c)
            continue
        cmd = [sys.executable, str(PREPARE_SCRIPT), "--chapter", str(c)]
        if args.force:
            cmd.append("--force")
        print(f"[PREP] Ch {c:02d}...")
        res = subprocess.run(cmd, cwd=root, text=True, capture_output=True)
        if res.returncode == 0:
            print("  " + res.stdout.strip().splitlines()[-1] if res.stdout.strip() else "  OK")
            prepared.append(c)
        else:
            print(f"  ERROR Ch {c:02d}: {(res.stderr or res.stdout).strip()[-400:]}")
            failed.append(c)

    print(f"\nPrepare summary: prepared={len(prepared)} {prepared}, skipped={len(skipped)} {skipped}, failed={len(failed)} {failed}")
    for c in prepared:
        _, details = get_chapter_state(root, c)
        if details:
            print(f"  jobs/ch_{c:02d}/tasks/: chunks={details.get('total_chunks', 0)} (vi={details.get('vi_chunks', 0)}), diagrams={details.get('diagrams', 0)}")
    if failed:
        raise SystemExit(1)


def cmd_build(args, root: Path, meta: dict):
    ch_map = {c["chapter"]: c for c in meta["chapters"]}
    chs, merge_filename = resolve_selection(meta, args.batch, args.chapters)
    built, skipped, failed = [], [], []

    for c in chs:
        state, _ = get_chapter_state(root, c)
        if state == "DONE" and not args.force:
            print(f"[SKIP] Ch {c:02d}: already DONE")
            skipped.append(c)
            continue
        cmd = [sys.executable, str(BUILD_SCRIPT), "--job", f"ch_{c:02d}"]
        print(f"[BUILD] Ch {c:02d}...")
        res = subprocess.run(cmd, cwd=root, text=True, capture_output=True)
        if res.returncode == 0:
            try:
                qa = json.loads((root / "jobs" / f"ch_{c:02d}" / "qa_report.json").read_text(encoding="utf-8"))
                print(f"  OK: {qa.get('pages')} pages, {qa.get('size_kb')} KB, glossary={qa.get('glossary_compliance_pct')}%")
            except Exception:
                print("  OK")
            built.append(c)
        else:
            msg = (res.stdout + "\n" + res.stderr).strip()
            print(f"  FAILED Ch {c:02d}: {msg[-400:]}")
            failed.append(c)

    print(f"\nBuild summary: built={len(built)} {built}, skipped={len(skipped)} {skipped}, failed={len(failed)} {failed}")

    all_done = all(get_chapter_state(root, c)[0] == "DONE" for c in chs)
    if all_done and not args.no_merge:
        out_path = root / "output" / "batches" / merge_filename
        inputs = [str(root / "jobs" / f"ch_{c:02d}" / "output.vi.pdf") for c in chs]
        titles = [extract_vi_chapter_title(root / "jobs" / f"ch_{c:02d}", c, ch_map[c]["title"]) for c in chs]
        cmd = [sys.executable, str(MERGE_SCRIPT), "--inputs", *inputs, "--titles", *titles, "--out", str(out_path)]
        res = subprocess.run(cmd, cwd=root, text=True, capture_output=True)
        if res.returncode == 0:
            print(res.stdout.strip())
        else:
            print(f"MERGE FAILED: {(res.stderr or res.stdout).strip()[-400:]}")
            raise SystemExit(1)
    elif not all_done:
        incomplete = [c for c in chs if get_chapter_state(root, c)[0] != "DONE"]
        print(f"Batch merge skipped (incomplete chapters: {incomplete}).")

    if failed:
        raise SystemExit(1)


def cmd_merge_all(args, root: Path, meta: dict):
    ch_map = {c["chapter"]: c for c in meta["chapters"]}
    done_chs = [c["chapter"] for c in meta["chapters"] if get_chapter_state(root, c["chapter"])[0] == "DONE"]
    missing = [c["chapter"] for c in meta["chapters"] if c["chapter"] not in done_chs]
    if not done_chs:
        print("No completed (DONE) chapters found to merge.")
        raise SystemExit(1)
    if missing:
        print(f"Note: merging {len(done_chs)}/{len(meta['chapters'])} DONE chapters (missing: {missing})")
    else:
        print(f"All {len(done_chs)}/{len(meta['chapters'])} chapters DONE. Merging full book...")

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = root / out_path
    inputs = [str(root / "jobs" / f"ch_{c:02d}" / "output.vi.pdf") for c in done_chs]
    titles = [extract_vi_chapter_title(root / "jobs" / f"ch_{c:02d}", c, ch_map[c]["title"]) for c in done_chs]
    cmd = [sys.executable, str(MERGE_SCRIPT), "--inputs", *inputs, "--titles", *titles, "--out", str(out_path)]
    res = subprocess.run(cmd, cwd=root, text=True, capture_output=True)
    if res.returncode != 0:
        print(f"MERGE FAILED: {(res.stderr or res.stdout).strip()[-400:]}")
        raise SystemExit(1)
    print(res.stdout.strip())


def main():
    ap = argparse.ArgumentParser(description="Batch & checkpoint manager for medical-pdf-translate.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="Show batch/chapter translation progress.")
    p_st.add_argument("--batch", type=int, default=None)

    p_pr = sub.add_parser("prepare", help="Prepare chapters one-by-one (skips DONE unless --force).")
    g_pr = p_pr.add_mutually_exclusive_group(required=True)
    g_pr.add_argument("--batch", type=int)
    g_pr.add_argument("--chapters", type=str, help="e.g. 1-4 or 1,3,5")
    p_pr.add_argument("--force", action="store_true")

    p_bd = sub.add_parser("build", help="Build chapters one-by-one and merge batch PDF if all DONE.")
    g_bd = p_bd.add_mutually_exclusive_group(required=True)
    g_bd.add_argument("--batch", type=int)
    g_bd.add_argument("--chapters", type=str, help="e.g. 1-4 or 1,3,5")
    p_bd.add_argument("--force", action="store_true")
    p_bd.add_argument("--no-merge", action="store_true")

    p_mg = sub.add_parser("merge-all", help="Merge all DONE chapters in order with bookmarks.")
    p_mg.add_argument("--out", default="output/Handbook_Gastro_VI.pdf")

    args = ap.parse_args()
    root = Path.cwd()
    meta = load_metadata()

    if args.cmd == "status":
        cmd_status(args, root, meta)
    elif args.cmd == "prepare":
        cmd_prepare(args, root, meta)
    elif args.cmd == "build":
        cmd_build(args, root, meta)
    elif args.cmd == "merge-all":
        cmd_merge_all(args, root, meta)


if __name__ == "__main__":
    main()
