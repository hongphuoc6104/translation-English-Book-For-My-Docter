#!/usr/bin/env python3
"""Extract unique paragraphs from BabelDOC JSON batch requests into ordered chunks for parallel translation."""
import hashlib
import json
import math
import re
from pathlib import Path

ROOT = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
SRC = ROOT / "benchmark" / "segments_extracted.json"
OUT_UNIQUE = ROOT / "benchmark" / "unique_paragraphs.json"
CHUNKS_DIR = ROOT / "benchmark" / "chunks"
JSON_MARKER = "## Here is the input:"


def make_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def main():
    reqs = json.loads(SRC.read_text(encoding="utf-8"))
    seen = {}
    ordered = []

    for r in reqs:
        u = r["user"]
        if JSON_MARKER not in u:
            continue
        pos = u.rfind(JSON_MARKER)
        arr = json.loads(u[pos + len(JSON_MARKER) :].strip())
        # Extract matched glossary terms table from this request for contextual hint
        gloss_hint = ""
        gpos = u.find("## Glossary Tables")
        if gpos != -1:
            gloss_hint = u[gpos:pos].strip()
        for el in arr:
            inp = el["input"]
            k = make_key(inp)
            if k not in seen:
                rec = {
                    "index": len(ordered) + 1,
                    "key": k,
                    "layout_label": el.get("layout_label", ""),
                    "input": inp,
                    "first_req": r["index"],
                    "req_glossary": gloss_hint,
                }
                seen[k] = rec
                ordered.append(rec)

    OUT_UNIQUE.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Extracted {len(ordered)} unique paragraphs -> {OUT_UNIQUE}")

    CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
    for old in CHUNKS_DIR.glob("chunk_*.json"):
        old.unlink()

    num_chunks = 4
    size = math.ceil(len(ordered) / num_chunks)
    for i in range(num_chunks):
        part = ordered[i * size : (i + 1) * size]
        if not part:
            continue
        slim = [
            {
                "index": x["index"],
                "key": x["key"],
                "layout_label": x["layout_label"],
                "input": x["input"],
            }
            for x in part
        ]
        out_p = CHUNKS_DIR / f"chunk_{i+1:02d}.json"
        out_p.write_text(json.dumps(slim, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  {out_p.name}: {len(slim)} items (index {slim[0]['index']}..{slim[-1]['index']}, chars={sum(len(x['input']) for x in slim)})")


if __name__ == "__main__":
    main()
