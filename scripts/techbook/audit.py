import re
import sys
from collections import Counter

import pymupdf

for k in sys.argv[1:]:
    import json
    j = json.load(open(f"scripts/techbook/books/{k}.json"))
    s, v = pymupdf.open(f"jobs/techbook/{k}/source.pdf"), pymupdf.open(f"jobs/techbook/{k}/{k}.vi.pdf")
    B = json.load(open(f"jobs/techbook/{k}/work/blocks.json"))["blocks"]
    got = Counter()
    for b in B:
        t = b.get("text") or " ".join(l[1] for l in b.get("lines", []))
        t += " " + " ".join(b.get("notes", []))
        got.update(re.findall(r"[a-z]{5,}", t.lower()))
    src = Counter()
    for i in range(j["first"] - 1, j["last"]):
        p = s[i]
        r = pymupdf.Rect(0, j["top"], p.rect.width, j["bottom"])
        src.update(re.findall(r"[a-z]{5,}", p.get_text(clip=r).lower()))
    miss = sum((src - got).values())
    tx = "".join(p.get_text() for p in v)
    blank = [i + 1 for i, p in enumerate(v) if len(p.get_text().strip()) < 12 and not p.get_images()]
    print(k, "source words", sum(src.values()), "not found verbatim", miss, f"{100 * miss / max(1, sum(src.values())):.2f}%", "| leftover tokens", len(re.findall("⟦", tx)), "bad glyphs", tx.count("\ufffd"), "blank", blank[:8])
