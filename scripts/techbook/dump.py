import json
import sys
for b in json.load(open(sys.argv[1]))["blocks"]:
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 160
    if b["t"] == "page":
        print("=====", b["n"])
    elif b["t"] == "crop":
        print("CROP", b["file"], b["w"], b["h"], b["text"][:90])
    elif b["t"] == "code":
        print("CODE", b["lines"][:2], len(b["lines"]))
    else:
        h = b["html"]
        print(b["kind"], b["lvl"], b["notes"] or "", h if len(h) <= 2 * n else h[:n] + " ... " + h[-n:])
