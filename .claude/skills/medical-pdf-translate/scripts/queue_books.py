#!/usr/bin/env python3
import argparse
import fcntl
import json
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, ROOT, SCRIPTS_DIR, job_dir, load_book, read_json, write_json

PY = sys.executable
LOG, STOP, STATE = JOBS_DIR / "queue.log", JOBS_DIR / "queue.stop", JOBS_DIR / "queue_state.json"
LOCK, GATE = threading.Lock(), threading.Lock()
LAST = {"t": 0.0, "ok": False}


def log(msg):
    line = f"{time.strftime('%F %T')} {msg}"
    with LOCK:
        print(line, flush=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")


def usage():
    res = subprocess.run(["agy", "usage", "--json"], text=True, capture_output=True, timeout=120)
    groups = json.loads(res.stdout)["command"]["data"]["groups"]
    return {b["id"]: (b["remaining_fraction"], b.get("reset_time")) for g in groups for b in g["buckets"]}


def state(**kw):
    with LOCK:
        write_json(STATE, {**read_json(STATE, {}), **kw, "updated": time.strftime("%F %T")})


def gate(a):
    with GATE:
        while True:
            if STOP.exists():
                raise SystemExit("stopped by jobs/queue.stop")
            if LAST["ok"] and time.time() - LAST["t"] < 45:
                return
            try:
                u = usage()
            except Exception as e:
                log(f"quota unreadable ({str(e)[:80]}), retry in 1 min")
                time.sleep(60)
                continue
            low = [(k, u[k]) for k, lim in (("gemini-5h", a.min5h), ("gemini-weekly", a.minweek)) if k in u and u[k][0] < lim]
            if not low:
                if LAST.pop("paused", False):
                    log("RESUME quota available")
                LAST.update(t=time.time(), ok=True)
                state(status="running", quota={k: round(v[0], 3) for k, v in u.items()})
                return
            LAST["ok"] = False
            ends = [datetime.fromisoformat(v[1].replace("Z", "+00:00")) for _, v in low if v[1]]
            wait = max([(e - datetime.now(timezone.utc)).total_seconds() for e in ends], default=1800) + 60
            back = time.strftime("%F %H:%M", time.localtime(time.time() + wait))
            if not LAST.get("paused"):
                log(f"PAUSE quota low {[(k, round(v[0], 3)) for k, v in low]}, resets about {back}, checking every 2 min")
            LAST["paused"] = True
            state(status="paused", resume=back, quota={k: round(v[0], 3) for k, v in u.items()})
            for _ in range(12):
                if STOP.exists():
                    break
                time.sleep(10)


def run(name, script, *args):
    res = subprocess.run([PY, str(SCRIPTS_DIR / script), *args], cwd=ROOT, text=True, capture_output=True)
    tail = (res.stdout + res.stderr).strip().splitlines()[-1:] or [""]
    log(f"  {name} rc={res.returncode} {tail[0][:220]}")
    return res.returncode == 0


def prepared(book, n):
    return (job_dir(book, f"ch_{n:02d}") / "structure.json").exists()


def prepare(book, nums, force=False):
    with ThreadPoolExecutor(3) as ex:
        list(ex.map(lambda n: run(f"{book['id']} ch{n:02d} prepare", "prepare_columns.py", "--book", book["id"], "--chapter", str(n)), [n for n in nums if force or not prepared(book, n)]))


def pending(jd):
    return [p for p in (jd / "tasks").glob("text_chunk_*.json") if re.fullmatch(r"text_chunk_\d+\.json", p.name) and not p.with_name(p.stem + "_vi.json").exists()]


def chapter(book, n, a):
    job, jd = f"ch_{n:02d}", job_dir(book, f"ch_{n:02d}")
    done = jd / "queue_done.json"
    if done.exists() and not pending(jd):
        return True
    tag = f"{book['id']} {job}"
    for _ in range(8):
        if not pending(jd):
            break
        gate(a)
        run(f"{tag} translate", "translate_chunks.py", "--book", book["id"], "--job", job, "--workers", str(a.workers), "--model", a.model, "--fallback", a.fallback)
        LAST["ok"] = False
    if pending(jd):
        log(f"  {tag} UNFINISHED")
        return False
    ok = False
    for _ in range(5):
        gate(a)
        ok = run(f"{tag} review", "review_job.py", "--book", book["id"], "--job", job, "--workers", str(a.workers), "--model", a.model, "--fallback", a.fallback, "--apply")
        LAST["ok"] = False
        if ok:
            break
    built = run(f"{tag} build", "build_job.py", "--book", book["id"], "--job", job)
    if built and ok:
        write_json(done, {"done": time.strftime("%F %T")})
    return built and ok


def extras(book, a):
    bid = book["id"]
    run(f"{bid} extras prepare", "book_extras.py", "prepare", "--book", bid)
    for job in ("parts", "front", "index"):
        jd = job_dir(book, job)
        for _ in range(5):
            if not (jd / "tasks").exists() or not pending(jd):
                break
            gate(a)
            run(f"{bid} {job} translate", "translate_chunks.py", "--book", bid, "--job", job, "--workers", str(a.workers), "--model", a.model, "--fallback", a.fallback)
            LAST["ok"] = False
    if (job_dir(book, "front") / "structure.json").exists():
        run(f"{bid} front build", "build_job.py", "--book", bid, "--job", "front")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--books", required=True)
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--model", default="gemini-helium-high")
    ap.add_argument("--fallback", default="gemini-4-neon-high")
    ap.add_argument("--min5h", type=float, default=0.12)
    ap.add_argument("--minweek", type=float, default=0.04)
    a = ap.parse_args()
    lock = (JOBS_DIR / "queue.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("queue already running")
    left = []
    for bid in a.books.split(","):
        book = load_book(bid)
        nums = [c["chapter"] for c in book["chapters"]]
        log(f"BOOK {bid} start, {len(nums)} chapters")
        state(book=bid)
        fresh = [n for n in nums if not prepared(book, n)]
        prepare(book, fresh)
        cache = read_json(JOBS_DIR / bid / "table_cache.json", {})
        open_tables = [n for n in nums if any(t["key"] not in cache for t in read_json(job_dir(book, f"ch_{n:02d}") / "tables.json", []))]
        if open_tables:
            for _ in range(3):
                gate(a)
                LAST["ok"] = False
                if run(f"{bid} tables", "structure_tables.py", "--book", bid):
                    break
            for n in open_tables:
                (job_dir(book, f"ch_{n:02d}") / "queue_done.json").unlink(missing_ok=True)
            prepare(book, open_tables, True)
        with ThreadPoolExecutor(a.parallel) as ex:
            res = list(ex.map(lambda n: chapter(book, n, a), nums))
        extras(book, a)
        run(f"{bid} merge", "book_extras.py", "merge", "--book", bid)
        bad = [n for n, r in zip(nums, res) if not r]
        left += [f"{bid}:{n}" for n in bad]
        log(f"BOOK {bid} {'COMPLETE' if not bad else f'INCOMPLETE {bad}'}")
        state(**{f"result_{bid}": "complete" if not bad else bad})
    state(status="finished", left=left)
    log(f"QUEUE FINISHED, left {left}")


if __name__ == "__main__":
    main()
