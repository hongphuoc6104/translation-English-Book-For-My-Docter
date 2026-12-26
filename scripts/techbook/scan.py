import json
import re
import sys
sys.path.insert(0, "scripts/techbook")
import translate as t
from pathlib import Path

ALIEN = re.compile(r"[\u0400-\u04ff\u0590-\u06ff\u0900-\u0eff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")
EN = re.compile(r"(?<![\w/.-])(and|or|for example|which|because|however|therefore|that|with|from|when|where|while|also|such as|instead|but|are|is|was|have|has|the|of|in|to|by|as)(?![\w/.-])")
for b in sys.argv[1:]:
    root = Path("jobs/techbook") / b
    tm = json.loads((root / "work/tm.json").read_text())
    alien, mix = [], []
    for i in t.load_items(root):
        s, v = i["text"], tm.get(i["text"], "")
        if not v or s == v:
            continue
        a = set(ALIEN.findall(v)) - set(ALIEN.findall(s))
        if a:
            alien.append((i["id"], "".join(sorted(a))[:12]))
        c = re.sub(r"<code>.*?</code>|<i>.*?</i>|\([^()]*\)|“[^”]*”|\"[^\"]*\"|https?://\S+|et al\.|\S+ and \S+ \(?\d{4}|[A-Z]\w*( (and|of|the|for|in|to|with) [A-Z]\w*)+", " ", v)
        m = EN.findall(c)
        if len(m) >= 1 and t.DIA.search(c):
            mix.append((i["id"], m[:4], re.search(r".{0,25}" + EN.pattern + r".{0,25}", c).group()))
    print("##", b, "alien", len(alien), alien[:20], "| mix", len(mix))
    for x in mix[:: max(1, len(mix) // 9)][:9]:
        print("   ", x)
    (root / "work/scan.json").write_text(json.dumps({"alien": alien, "mix": mix}, ensure_ascii=False))
