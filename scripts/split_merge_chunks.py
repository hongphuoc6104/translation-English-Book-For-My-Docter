#!/usr/bin/env python3
"""Split extracted BabelDOC segments into chunks for parallel subagents, and merge back."""
import argparse
import json
import math
from pathlib import Path


def cmd_split(args):
    items = json.loads(args.input.read_text(encoding="utf-8"))
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove old chunk files
    for old in out_dir.glob("chunk_*.json"):
        old.unlink()

    n = len(items)
    if n == 0:
        print("No segments to split!")
        return

    num_chunks = min(args.num_chunks, max(1, math.ceil(n / 15)))
    chunk_size = math.ceil(n / num_chunks)
    manifest = []
    for i in range(num_chunks):
        part = items[i * chunk_size : (i + 1) * chunk_size]
        if not part:
            continue
        slim = []
        for x in part:
            # Keep system snippet if it includes glossary matches!
            sys_txt = x.get("system", "")
            glossary_note = ""
            for marker in ["glossary", "Glossary", "terminology", "Terminology", "term", "reference"]:
                if marker in sys_txt:
                    glossary_note = sys_txt
                    break
            slim.append({
                "index": x["index"],
                "key": x["key"],
                "norm_key": x["norm_key"],
                "user": x["user"],
                "system_has_glossary": bool(glossary_note),
                "system_preview": glossary_note[:1200] if glossary_note else "",
            })
        fname = out_dir / f"chunk_{i+1:02d}.json"
        fname.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest.append({"chunk": fname.name, "count": len(slim), "start_idx": slim[0]["index"], "end_idx": slim[-1]["index"]})
    print(f"Split {n} segments into {len(manifest)} chunks:")
    for m in manifest:
        print(f"  {m['chunk']}: {m['count']} segments (index {m['start_idx']}..{m['end_idx']})")


def cmd_merge(args):
    orig = json.loads(args.orig.read_text(encoding="utf-8"))
    by_key = {}
    for p in sorted(args.chunks_dir.glob("chunk_*_vi.json")):
        part = json.loads(p.read_text(encoding="utf-8"))
        for item in part:
            k = item.get("key")
            t = item.get("translation")
            if k is not None and t is not None:
                by_key[k] = t
        print(f"Loaded {len(part)} translations from {p.name}")

    merged = []
    missing = []
    for x in orig:
        k = x["key"]
        if k in by_key:
            merged.append({
                "index": x["index"],
                "key": k,
                "norm_key": x["norm_key"],
                "user": x["user"],
                "translation": by_key[k],
            })
        else:
            missing.append(x["index"])
    args.out.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Merged {len(merged)}/{len(orig)} segments -> {args.out}")
    if missing:
        print(f"MISSING INDICES: {missing}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("split")
    sp.add_argument("--input", type=Path, required=True)
    sp.add_argument("--out-dir", type=Path, required=True)
    sp.add_argument("--num-chunks", type=int, default=6)
    sp.set_defaults(func=cmd_split)

    mp = sub.add_parser("merge")
    mp.add_argument("--orig", type=Path, required=True)
    mp.add_argument("--chunks-dir", type=Path, required=True)
    mp.add_argument("--out", type=Path, required=True)
    mp.set_defaults(func=cmd_merge)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
