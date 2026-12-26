#!/usr/bin/env python3
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import JOBS_DIR, book_glossaries, load_book, load_glossary, match_glossary, read_json, write_json
import review_job as rj
import translate_chunks as tc


def jobs(book):
    return sorted(p for p in (JOBS_DIR / book["id"]).glob("ch_*") if (p / "structure.json").exists())


def chunk_files(tasks):
    return [p for p in sorted(tasks.glob("text_chunk_*.json")) if re.fullmatch(r"text_chunk_\d+\.json", p.name)]


def pack(entries, limit, size):
    out, cur, n = [], [], 0
    for e in entries:
        if cur and n + size(e) > limit:
            out.append(cur)
            cur, n = [], 0
        cur.append(e)
        n += size(e)
    return out + ([cur] if cur else [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book")
    ap.add_argument("action", choices=["make-translate", "make-review", "merge-translate", "merge-review"])
    ap.add_argument("--chars", type=int)
    a = ap.parse_args()
    book = load_book(a.book)
    bd = JOBS_DIR / book["id"] / "bundles"
    bd.mkdir(parents=True, exist_ok=True)
    gloss = load_glossary(book_glossaries(book))
    if a.action == "make-translate":
        for p in bd.glob("T_*.json"):
            p.unlink()
        todo = []
        for jd in jobs(book):
            tm, seen = read_json(jd / "tasks" / "tm.json", {}), set()
            title = tc.chapter_context(jd, book).split("chương ")[-1]
            for p in chunk_files(jd / "tasks"):
                if p.with_name(p.stem + "_vi.json").exists():
                    continue
                for it in read_json(p)["items"]:
                    if it["text"] in seen or (it["text"] in tm and tc.check_item(it, tm[it["text"]]) is None):
                        continue
                    seen.add(it["text"])
                    todo.append({"id": f"{jd.name}:{it['id']}", "chapter": title, "role": it["role"], "text": it["text"]})
        packs = pack(todo, a.chars or 14000, lambda e: len(e["text"]) + 25)
        for i, items in enumerate(packs, 1):
            gl = match_glossary("\n".join(e["text"] for e in items), gloss)
            write_json(bd / f"T_{i:02d}.json", {"matched_glossary": gl, "chapters": sorted({e.pop("chapter") for e in items}), "items": items})
        print(len(todo), "items", sum(len(e["text"]) for e in todo), "chars", len(packs), "bundles")
    elif a.action == "merge-translate":
        got, bad = {}, []
        for p in sorted(bd.glob("T_??.json")):
            ans = {i["id"]: i.get("vi") for i in (read_json(p.with_name(p.stem + "_vi.json"), {}) or {}).get("items", [])}
            for it in read_json(p)["items"]:
                prob = tc.check_item(it, ans.get(it["id"]))
                if prob in ("missing", "empty"):
                    bad.append((p.name, it["id"], prob))
                    continue
                if prob:
                    bad.append((p.name, it["id"], prob))
                got.setdefault(it["id"].split(":")[0], {})[it["text"]] = ans[it["id"]]
        for job, m in got.items():
            tasks = JOBS_DIR / book["id"] / job / "tasks"
            tm = {**read_json(tasks / "tm.json", {}), **m}
            write_json(tasks / "tm.json", tm)
            for p in chunk_files(tasks):
                vp, c = p.with_name(p.stem + "_vi.json"), read_json(p)
                if not vp.exists() and all(i["text"] in tm for i in c["items"]):
                    write_json(vp, {"chunk": c["chunk"], "model": "subagent", "items": [{"id": i["id"], "vi": tm[i["text"]]} for i in c["items"]]})
        left = sum(1 for jd in jobs(book) for p in chunk_files(jd / "tasks") if not p.with_name(p.stem + "_vi.json").exists())
        print("chunks still pending", left, "| flagged", len(bad), bad[:20])
    elif a.action == "make-review":
        for p in bd.glob("R_*.json"):
            p.unlink()
        todo = []
        for jd in jobs(book):
            seen = set(read_json(jd / "review" / "reviewed.json", []))
            fixed = {i["fix"] for i in read_json(jd / "review" / "issues.json", []) if i.get("status") == "applied"}
            for it, vi in rj.pairs(jd / "tasks"):
                if rj.key(it["text"], vi) in seen or vi in fixed or it["text"].startswith("Source:"):
                    continue
                seen.add(rj.key(it["text"], vi))
                todo.append({"id": f"{jd.name}:{it['id']}", "role": it["role"], "en": it["text"], "vi": vi})
        packs = pack(todo, a.chars or 30000, lambda e: len(e["en"]))
        for i, items in enumerate(packs, 1):
            write_json(bd / f"R_{i:02d}.json", {"items": items})
        print(len(todo), "pairs", sum(len(e["en"]) for e in todo), "chars", len(packs), "bundles")
    else:
        new, missing = {}, []
        for p in sorted(bd.glob("R_??.json")):
            ans = read_json(p.with_name(p.stem + "_out.json"))
            if ans is None:
                missing.append(p.name)
                continue
            by = {i["id"]: i for i in read_json(p)["items"]}
            for i in by.values():
                new.setdefault(i["id"].split(":")[0], ([], []))[1].append(rj.key(i["en"], i["vi"]))
            for x in ans.get("issues", []):
                if x.get("id") in by and x.get("fix"):
                    s = by[x["id"]]
                    new[x["id"].split(":")[0]][0].append({"id": x["id"].split(":")[1], "type": x.get("type"), "why": x.get("why"),
                                                          "en": s["en"], "vi": s["vi"], "fix": x["fix"], "model": "subagent"})
        for job, (iss, keys) in new.items():
            rd = JOBS_DIR / book["id"] / job / "review"
            write_json(rd / "issues.json", read_json(rd / "issues.json", []) + iss)
            write_json(rd / "reviewed.json", sorted(set(read_json(rd / "reviewed.json", [])) | set(keys)))
            print(job, len(iss), "issues; applied/rejected", *rj.apply_fixes(rd.parent, gloss))
        print("missing answers:", missing)


if __name__ == "__main__":
    main()
