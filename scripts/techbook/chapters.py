import json
import re
import sys
from pathlib import Path

import pymupdf

for k in sys.argv[1:]:
    p = Path(f"scripts/techbook/books/{k}.json")
    j = json.loads(p.read_text())
    d = pymupdf.open(f"jobs/techbook/{k}/source.pdf")
    out = []
    for lv, t, pg in d.get_toc():
        t = " ".join(t.split())
        if lv != 1 or not j["first"] <= pg <= j["last"]:
            continue
        m = re.match(r"(?i)^(?:chapter\s+)?(\d+)\s*[.:]?\s+(.*)$", t) or re.match(r"(?i)^appendix\s+([A-G])\s*[.:—-]+\s*(.*)$", t)
        c = {"page": pg, "title": m.group(2) if m else t}
        if m:
            c["no"] = m.group(1)
            if m.group(1).isalpha():
                c["label"] = "PHỤ LỤC"
        out.append(c)
    j["chapters"] = out
    p.write_text(json.dumps(j, ensure_ascii=False, indent=1))
    ex = Path(f"jobs/techbook/{k}/work")
    ex.mkdir(parents=True, exist_ok=True)
    (ex / "extra_items.json").write_text(json.dumps([{"id": f"x{i}", "role": "heading", "text": c["title"], "page": c["page"]} for i, c in enumerate(out)], ensure_ascii=False))
    print(k, [(c.get("no"), c["page"], c["title"][:25]) for c in out])
