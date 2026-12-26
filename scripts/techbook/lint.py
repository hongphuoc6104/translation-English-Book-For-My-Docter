import json
import re
import sys
for k in sys.argv[1:]:
    B = json.load(open(f"jobs/techbook/{k}/work/blocks.json"))["blocks"]
    T = [b for b in B if b["t"] == "text"]
    print("##", k, sum(len(b["html"]) for b in T))
    low = [(b["page"], b["html"][:50]) for b in T if b["kind"] == "p" and not b["lvl"] and re.match("[a-z]", b["text"])]
    print(" lower-start", len(low), low[::max(1, len(low) // 10)][:10])
    c = [(b["page"], b["text"][:45]) for b in B if b["t"] == "crop" and b["h"] < 16 and len(re.findall("[A-Za-z]{3,}", b["text"])) > 2]
    print(" small wordy crops", len(c), c[::max(1, len(c) // 10)][:10])
    c = [(b["page"], b["html"][:60]) for b in T if re.search(r"[{};]\s*$|\) =&gt;", b["text"])]
    print(" codey text", len(c), c[:8])
    c = [(b["page"], b["file"], len(b["text"])) for b in B if b["t"] == "crop" and len(re.findall("[a-z]{3,}", b["text"])) > 60]
    print(" texty crops", len(c), c[::max(1, len(c) // 14)][:14])
    h = [(b["page"], b["lvl"], b["text"][:36]) for b in T if b["lvl"]]
    print(" heads", len(h), h[::max(1, len(h) // 14)][:14])
