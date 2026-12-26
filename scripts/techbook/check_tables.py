import html
import json
import re
import sys
from collections import Counter
from pathlib import Path


def nums(t):
    return Counter(x.strip(".,") for x in re.findall(r"\d[\d.,]*", t))


for b in sys.argv[1:]:
    root = Path("jobs/techbook") / b / "work"
    crops = {x["file"]: x for x in json.loads((root / "blocks.json").read_text())["blocks"] if x["t"] == "crop"}
    bad = 0
    for f in sorted((root / "tables").glob("*.html")):
        c = crops.get(f.name[:-5])
        if not c:
            print(b, f.name, "NO CROP")
            continue
        raw = f.read_text()
        t = html.unescape(re.sub(r"<[^>]+>", " ", raw))
        s, v = nums(c["text"]), nums(t)
        lost, new = [k for k in s if k not in v], [k for k in v if k not in s]
        ws, wv = len(re.findall(r"[A-Za-z]{2,}", c["text"])), len(re.findall(r"[^\W\d_]{2,}", t))
        if lost or new or wv < 0.8 * ws:
            bad += 1
            print(b, f.name, "lost", lost[:9], "new", new[:9], ws, wv)
    print("##", b, "flagged", bad)
