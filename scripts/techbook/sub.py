import fcntl
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import translate as t


def load(book):
    root = Path("jobs/techbook") / book
    prof = json.loads((t.HERE / "books" / f"{book}.json").read_text())
    tmp = root / "work/tm.json"
    return root, prof, t.load_items(root), json.loads(tmp.read_text()) if tmp.exists() else {}


def source(f):
    parts = re.split(r"^### (\w+) (\w+)\n", f.read_text().split("=== DỮ LIỆU ===")[1], flags=re.M)
    return [{"id": a, "role": b, "text": c.strip()} for a, b, c in zip(parts[1::3], parts[2::3], parts[3::3])]


def pack(book, limit, maxn):
    root, prof, items, tm = load(book)
    d = root / "work/sub"
    d.mkdir(exist_ok=True)
    busy = set()
    for f in d.glob("*.src.txt"):
        if not f.with_name(f.name.replace(".src.txt", ".done")).exists():
            busy |= {x["text"] for x in source(f)}
    g = t.glossary(prof)
    free = [i for i in items if i["text"] not in busy]
    chunks = t.make_chunks(free, tm, limit, 10 ** 6)
    start = len(list(d.glob("*.src.txt")))
    for n, c in enumerate(chunks[:maxn]):
        its = [free[i] for i in c]
        gl = "\n".join(f"{k} → {v}" for k, v in t.gloss_for(" ".join(i["text"] for i in its), g).items())
        body = "\n\n".join(f"### {i['id']} {i['role']}\n{i['text']}" for i in its)
        p = d / f"{start + n:03d}.src.txt"
        p.write_text(f"SÁCH: {prof['title']}\nTHUẬT NGỮ:\n{gl}\n\n=== DỮ LIỆU ===\n\n{body}\n")
        print(p, len(its), sum(len(i["text"]) for i in its))
    print("chunks total", len(chunks))


def check(book, name):
    d = Path("jobs/techbook") / book / "work/sub"
    src = source(d / f"{name}.src.txt")
    parts = re.split(r"^### (\w+)[^\n]*\n", (d / f"{name}.vi.txt").read_text(), flags=re.M)
    got = {a: b.strip() for a, b in zip(parts[1::2], parts[2::2])}
    bad, good = [], {}
    for i in src:
        p = t.check(i, got.get(i["id"]))
        if p and not (p in ("left in English", "long English run") and "keep" in sys.argv):
            bad.append((i["id"], p))
        else:
            good[i["text"]] = re.sub(r"\s*\n\s*", " ", got[i["id"]])
    return None, src, bad, good


def main():
    cmd, book = sys.argv[1:3]
    if cmd == "pack":
        pack(book, int(sys.argv[3]), int(sys.argv[4]))
    elif cmd == "check":
        _, src, bad, _ = check(book, sys.argv[3])
        print(f"{len(src) - len(bad)}/{len(src)} OK")
        for b in bad:
            print(*b)
    elif cmd == "import":
        root = Path("jobs/techbook") / book
        lock = open(root / "work/lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX)
        tot = 0
        for f in sorted((root / "work/sub").glob("*.vi.txt")):
            name = f.name.split(".")[0]
            done = f.with_name(name + ".done")
            if done.exists():
                continue
            _, src, bad, good = check(book, name)
            _, _, _, tm = load(book)
            tm.update(good)
            t.save(root, tm)
            tot += len(good)
            done.touch()
            print(name, len(good), "bad", bad[:5])
        print("imported", tot)


if __name__ == "__main__":
    main()
