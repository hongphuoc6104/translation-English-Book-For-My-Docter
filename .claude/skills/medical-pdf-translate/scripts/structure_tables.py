#!/usr/bin/env python3
import argparse
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import translate_chunks as tc
from common import JOBS_DIR, load_book, read_json, write_json

LOCK = threading.Lock()
PROMPT = """You rebuild tables extracted from a medical textbook PDF. Do NOT use tools, do NOT read or write files; answer with text only.
Each table is a list of text segments with position: i = segment id, x0/x1 = left/right edge, y = baseline (points, grows downward), b = 1 if bold, t = text.
"rules" are y positions of horizontal lines (they usually separate rows or header from body, but some tables have none, and some have lines only around the header).

Decide the logical grid: columns, header rows, body rows, merged cells. Rules:
- A logical cell often spans several lines: put all its segments in the SAME cell, in reading order. Do not create a new row for wrapped lines.
- A new body row starts when the first column (or the row's key column) starts a new entry, or at a rule.
- A sub-heading that spans the table (often bold) is one row with one cell: c = 0, cs = number of columns.
- Header cells spanning several columns use cs; cells spanning several rows use rs.
- If a cell contains a list or several separate statements, use several parts; each part is one item. bullet = 1 for bulleted items, 2 for sub-items, 0 otherwise.
- Superscript markers or symbols on their own segment belong to the neighbouring cell.
- Footnotes, abbreviations and sources printed below the grid go to "notes" (one id list per note), not to rows.
- A segment that wrongly contains text of two columns: put it in the column where it starts.
- EVERY segment id must be used exactly once. Never output text, only ids.

Answer with one JSON object only:
{{"tables":[{{"key":"<key>","ncols":3,"header_rows":1,"rows":[[{{"c":0,"p":[{{"b":0,"i":[0,1]}}]}},{{"c":1,"cs":2,"p":[{{"b":0,"i":[2]}}]}}]],"notes":[[40,41]]}}]}}

TABLES:
{data}
"""


def check(t, g):
    n = int(g["ncols"])
    used, busy, rows = [], {}, []
    if not 1 <= n <= 16 or not g["rows"]:
        raise ValueError("bad shape")
    for r, row in enumerate(g["rows"]):
        out = []
        for c in row:
            c0, cs, rs = int(c["c"]), int(c.get("cs", 1) or 1), int(c.get("rs", 1) or 1)
            rs = min(rs, len(g["rows"]) - r)
            if c0 < 0 or c0 + cs > n:
                raise ValueError(f"cell outside grid r{r} c{c0}+{cs}/{n}")
            for y in range(r, r + rs):
                for x in range(c0, c0 + cs):
                    if (y, x) in busy:
                        raise ValueError(f"overlap r{y} c{x}")
                    busy[(y, x)] = 1
            parts = [{"ids": [int(i) for i in q["i"]], "bullet": int(q.get("b", 0) or 0)} for q in c.get("p", []) if q.get("i")]
            for q in parts:
                used += q["ids"]
            out.append({"c": c0, "cs": cs, "rs": rs, "parts": parts})
        rows.append(out)
    for r in range(len(rows)):
        for x in range(n):
            if (r, x) not in busy:
                rows[r].append({"c": x, "cs": 1, "rs": 1, "parts": []})
        rows[r].sort(key=lambda c: c["c"])
    notes = [[int(i) for i in q] for q in g.get("notes", []) if q]
    used += [i for q in notes for i in q]
    want = [q["i"] for q in t["segments"]]
    if sorted(used) != want:
        miss, twice = sorted(set(want) - set(used)), sorted({i for i in used if used.count(i) > 1})
        raise ValueError(f"ids missing {miss[:8]} twice {twice[:8]} unknown {sorted(set(used) - set(want))[:5]}")
    return {"ncols": n, "header_rows": max(0, min(int(g.get("header_rows", 0)), len(rows) - 1)), "rows": rows, "notes": notes}


def ask(prompt, model, timeout, logf):
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="mpt_") as cwd:
        res = subprocess.run(["agy", "-p", prompt, "--model", model, "--print-timeout", f"{timeout}s", "--disable-slash-commands"], cwd=cwd, text=True, capture_output=True, timeout=timeout + 60)
    with LOCK, logf.open("a", encoding="utf-8") as f:
        f.write(f"\n===== {model} rc={res.returncode}\n{res.stdout[-6000:]}\n{res.stderr[-1500:]}")
    if "{" not in res.stdout:
        if tc.QUOTA_RE.search(res.stdout + res.stderr):
            tc.EXHAUSTED.add(model)
        raise RuntimeError((res.stderr or res.stdout).strip()[-200:])
    return tc.extract_json(res.stdout)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", required=True)
    ap.add_argument("--model", default=tc.DEFAULT_MODEL)
    ap.add_argument("--fallback", default="gemini-4-neon-high")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    book = load_book(a.book)
    root = JOBS_DIR / book["id"]
    path = root / "table_cache.json"
    cache = read_json(path, {})
    todo = {}
    for p in sorted(root.glob("ch_*/tables.json")):
        for t in read_json(p, []):
            if t["key"] not in cache:
                todo[t["key"]] = t
    batches, cur, n = [], [], 0
    for t in todo.values():
        size = len(json.dumps(t["segments"], ensure_ascii=False))
        if cur and n + size > 14000:
            batches.append(cur)
            cur, n = [], 0
        cur.append(t)
        n += size
    if cur:
        batches.append(cur)

    def work(batch):
        left = {t["key"]: t for t in batch}
        for model in (a.model, a.model, a.fallback, a.model):
            if not left or model in tc.EXHAUSTED:
                continue
            data = "\n".join(json.dumps({k: t[k] for k in ("key", "caption", "rules", "segments")}, ensure_ascii=False, separators=(",", ":")) for t in left.values())
            try:
                got = ask(PROMPT.format(data=data), model, a.timeout, root / "tables.log")
            except Exception as e:
                tc.log(f"tables {model}: {str(e)[:150]}")
                continue
            for g in got.get("tables", []):
                t = left.get(g.get("key"))
                if not t:
                    continue
                try:
                    ok = check(t, g)
                except Exception as e:
                    tc.log(f"  {t['key']} p{t['page']} {t['caption'][:30]!r}: {str(e)[:150]}")
                    continue
                with LOCK:
                    cache[t["key"]] = ok
                    write_json(path, cache)
                left.pop(t["key"])
        return len(left)

    with ThreadPoolExecutor(a.workers) as ex:
        bad = sum(ex.map(work, batches))
    tc.log(f"{book['id']}: tables {len(todo)} asked, {bad} unresolved, cache {len(cache)}")
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
