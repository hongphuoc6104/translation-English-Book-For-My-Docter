import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import translate as t


def main():
    cmd, book = sys.argv[1:3]
    root = Path("jobs/techbook") / book
    items = t.load_items(root)
    tmp = root / "work/tm.json"
    tm = json.loads(tmp.read_text())
    rv = root / "work/review"
    rv.mkdir(exist_ok=True)
    if cmd == "pack":
        name, a, b = sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
        lines = [f"[{i['id']}] {i['role']}\nEN: {i['text']}\nVI: {tm[i['text']]}\n" for i in items if a <= i["page"] <= b and i["text"] in tm and i["role"] != "note" and len(i["text"]) > 60]
        (rv / f"{name}.txt").write_text("\n".join(lines))
        print(rv / f"{name}.txt", len(lines), sum(map(len, lines)))
    else:
        by = {i["id"]: i for i in items}
        ok = bad = 0
        for f in sorted(rv.glob("*.fix.json")):
            if (rv / (f.name + ".done")).exists():
                continue
            for x in json.loads(f.read_text()):
                i = by.get(x["id"])
                p = t.check(i, x.get("vi")) if i else "no id"
                if p and p not in ("left in English", "long English run"):
                    bad += 1
                    print("skip", f.name, x["id"], p)
                else:
                    tm[i["text"]] = x["vi"]
                    ok += 1
            (rv / (f.name + ".done")).touch()
        t.save(root, tm)
        print("applied", ok, "rejected", bad)


if __name__ == "__main__":
    main()
