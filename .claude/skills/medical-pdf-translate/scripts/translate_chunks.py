#!/usr/bin/env python3
import argparse
import html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    VI_DIACRITICS, job_dir as get_job_dir, load_book, read_json, strip_tags, write_json,
)

FORBIDDEN = re.compile(r"(?:bản dịch|ghi chú của|here is|translation:|```|lưu ý:)", re.I)
SHORT_ROLES = {"figure_label", "table_cell", "table_cell_cut", "abbr", "h2", "h3", "h4"}


def pending_chunks(tasks: Path) -> list[Path]:
    out = []
    for p in sorted(tasks.glob("text_chunk_*.json")):
        if re.fullmatch(r"text_chunk_\d+\.json", p.name) and not p.with_name(p.stem + "_vi.json").exists():
            out.append(p)
    return out


def numbers(s: str) -> list[str]:
    return [n.replace(",", ".") for n in re.findall(r"\d+(?:[.,]\d+)?", re.sub(r"<[^>]+>", " ", html.unescape(s)))]


def check_item(src: dict, vi: str | None) -> str | None:
    if vi is None:
        return "missing"
    plain_vi = strip_tags(vi).strip()
    if not plain_vi:
        return "empty"
    s = src["text"]
    for tag in ("sup", "sub"):
        if s.count(f"<{tag}>") != vi.count(f"<{tag}>"):
            return f"<{tag}> count {s.count(f'<{tag}>')}→{vi.count(f'<{tag}>')}"
    words = re.findall(r"[A-Za-z]{3,}", strip_tags(s))
    if len(words) >= 6 and not VI_DIACRITICS.search(vi):
        return "not translated"
    if FORBIDDEN.search(plain_vi) and not FORBIDDEN.search(strip_tags(s)) and not re.search(r"\bnotes?\b|remember|caution|attention", s, re.I):
        return "extra commentary"
    src_nums = numbers(s)
    if src_nums:
        vi_nums = numbers(vi)
        lost = [n for n in set(src_nums) if n not in vi_nums]
        if len(lost) > max(1, len(set(src_nums)) // 5):
            return f"numbers lost {lost[:5]}"
    if (src["role"] not in SHORT_ROLES or (src["role"] == "table_cell" and len(strip_tags(s)) > 150)) and len(plain_vi) < (0.6 if len(strip_tags(s)) > 150 else 0.45) * len(strip_tags(s)):
        return "too short (content dropped?)"
    return None


def prefill(path: Path) -> bool:
    chunk, tm = read_json(path), read_json(path.parent / "tm.json", {})
    if not all(tm.get(it["text"]) for it in chunk["items"]):
        return False
    write_json(path.with_name(path.stem + "_vi.json"),
               {"chunk": chunk["chunk"], "model": "tm", "items": [{"id": it["id"], "vi": tm[it["text"]]} for it in chunk["items"]]})
    return True


def chapter_context(jd: Path, book: dict) -> str:
    st = read_json(jd / "structure.json", {})
    title = next((strip_tags(b["text"]) for b in st.get("blocks", []) if b["type"] == "chapter_title"), "")
    return f"Sách \"{book.get('title')}\"" + (f", chương \"{title}\"" if title else "")


def cmd_check(tasks: Path) -> int:
    bad = 0
    for p in sorted(tasks.glob("text_chunk_*.json")):
        if not re.fullmatch(r"text_chunk_\d+\.json", p.name):
            continue
        src = read_json(p)
        vi_p = p.with_name(p.stem + "_vi.json")
        if not vi_p.exists():
            print(f"PENDING {p.name}")
            bad += 1
            continue
        vi = {it["id"]: it.get("vi") for it in read_json(vi_p, {}).get("items", [])}
        probs = {it["id"]: pr for it in src["items"] if (pr := check_item(it, vi.get(it["id"])))}
        if probs:
            bad += 1
            print(f"BAD {vi_p.name}: {len(probs)} items, e.g. {list(probs.items())[:5]}")
        else:
            print(f"OK {vi_p.name}")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["prefill", "list", "check"],
                    help="prefill: write the chunks fully covered by tasks/tm.json; list: chunks still to translate; check: validate the translations")
    ap.add_argument("--book", default=None)
    ap.add_argument("--job", required=True)
    args = ap.parse_args()
    tasks = get_job_dir(load_book(args.book), args.job) / "tasks"
    if not tasks.exists():
        raise SystemExit(f"{tasks} missing: prepare the chapter first")
    if args.action == "check":
        raise SystemExit(cmd_check(tasks))
    pend = pending_chunks(tasks)
    if args.action == "list":
        print("\n".join(str(p) for p in pend) or "nothing pending")
        return
    done = sum(prefill(p) for p in pend)
    print(f"{args.job}: {done} chunks filled from the translation memory, {len(pend) - done} left for the subagents")


if __name__ == "__main__":
    main()
