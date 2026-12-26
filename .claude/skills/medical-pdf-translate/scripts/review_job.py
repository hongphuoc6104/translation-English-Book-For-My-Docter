#!/usr/bin/env python3
import argparse
import difflib
import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    book_glossaries, job_dir as get_job_dir, load_book, load_glossary, match_glossary, read_json, write_json,
)
import translate_chunks as tc

def key(en, vi):
    return hashlib.sha1(f"{en}\x00{vi}".encode()).hexdigest()[:16]


def pairs(tasks: Path):
    for p in sorted(tasks.glob("text_chunk_*.json")):
        if not re.fullmatch(r"text_chunk_\d+\.json", p.name):
            continue
        vi = {i["id"]: i.get("vi") for i in read_json(p.with_name(p.stem + "_vi.json"), {}).get("items", [])}
        for it in read_json(p)["items"]:
            if vi.get(it["id"]):
                yield it, vi[it["id"]]


NO_ISSUE = re.compile(r"không (?:có |phải )?lỗi|không cần sửa|không báo|chấp nhận được|không đáng kể", re.I)
REAL = re.compile(r"lỗi (?:thật|chính|duy nhất)[^.]{0,25}(?: là|:)|chỉ sửa", re.I)


def reject_reason(src: dict, i: dict, glossary) -> str | None:
    if i["fix"] == i["vi"]:
        return "no change"
    if NO_ISSUE.search(i.get("why") or "") and not REAL.search(i.get("why") or ""):
        return "reviewer says no real error"
    if (p := tc.check_item(src, i["fix"])) and not tc.check_item(src, i["vi"]):
        return p
    for en, vi in match_glossary(src["text"], glossary).items():
        core = re.sub(r"\s*\([^)]*\)", "", vi).strip().lower()
        if core and core in i["vi"].lower() and core not in i["fix"].lower():
            return f"drops glossary term {en} → {core}"
    return None


def apply_fixes(jd: Path, glossary) -> tuple[int, int]:
    issues = read_json(jd / "review" / "issues.json", [])
    fixes = {(i["en"], i["vi"]): i for i in issues if i.get("fix")}
    by_en = {}
    for i in issues:
        if i.get("fix"):
            by_en.setdefault(i["en"], []).append(i)
    done = rejected = 0
    for p in sorted((jd / "tasks").glob("text_chunk_*.json")):
        if not re.fullmatch(r"text_chunk_\d+\.json", p.name):
            continue
        vp = p.with_name(p.stem + "_vi.json")
        data = read_json(vp)
        if not data:
            continue
        src = {i["id"]: i for i in read_json(p)["items"]}
        changed = False
        for it in data["items"]:
            s = src.get(it["id"])
            f = s and fixes.get((s["text"], it["vi"]))
            if s and not f:
                f = next((x for x in by_en.get(s["text"], []) if not x.get("status") and
                          difflib.SequenceMatcher(None, x["vi"], it["vi"], autojunk=False).ratio() > 0.97), None)
            if not f:
                continue
            prob = reject_reason(s, f, glossary)
            if prob:
                f["status"] = f"rejected: {prob}"
                rejected += 1
                continue
            it["vi"], f["status"], changed = f["fix"], "applied", True
            done += 1
        if changed:
            write_json(vp, data)
    write_json(jd / "review" / "issues.json", issues)
    return done, rejected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--book", default=None)
    ap.add_argument("--job", required=True)
    a = ap.parse_args()
    book = load_book(a.book)
    print(a.job, "applied/rejected", *apply_fixes(get_job_dir(book, a.job), load_glossary(book_glossaries(book))))


if __name__ == "__main__":
    main()
