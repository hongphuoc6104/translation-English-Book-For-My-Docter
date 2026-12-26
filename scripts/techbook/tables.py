import json
import re
import sys
from pathlib import Path

from PIL import Image


def find(book):
    root = Path("jobs/techbook") / book
    B = json.loads((root / "work/blocks.json").read_text())["blocks"]
    out = []
    for i, b in enumerate(B):
        if b["t"] != "crop":
            continue
        words = re.findall(r"[a-z]{3,}", b["text"])
        near = [x for x in B[max(0, i - 2):i + 3] if x["t"] == "text" and x["kind"] == "cap"]
        tab = any(x["text"].startswith("Table") for x in near)
        uniq = len(set(words))
        if (tab and uniq >= 10) or uniq >= 45:
            out.append((b["file"], b["page"], b["w"], b["h"], uniq, tab, near[0]["text"][:60] if near else ""))
    return root, out


def sheet(book, start):
    root, c = find(book)
    c = c[start:start + 24]
    m = Image.new("RGB", (6 * 330, 4 * 330), "gray")
    for k, x in enumerate(c):
        im = Image.open(root / "work/media" / x[0]).convert("RGB")
        im.thumbnail((322, 322))
        m.paste(im, (k % 6 * 330 + 4, k // 6 * 330 + 4))
    m.save(sys.argv[4])


if __name__ == "__main__":
    if sys.argv[1] == "list":
        for b in sys.argv[2:]:
            _, c = find(b)
            print("##", b, len(c))
            for x in c:
                print("  ", *x)
    else:
        sheet(sys.argv[2], int(sys.argv[3]))
