#!/usr/bin/env python3
import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    RULES_PATH, VI_DIACRITICS, job_dir as get_job_dir, load_book, read_json, strip_tags, write_json,
)

DEFAULT_MODEL = os.environ.get("MPT_MODEL", "gemini-helium-high")
DEFAULT_FALLBACK = os.environ.get("MPT_FALLBACK_MODEL", "claude-sonnet-5-5-medium,gemini-4-neon-medium")
LOCK = threading.Lock()
EXHAUSTED: set[str] = set()
QUOTA_RE = re.compile(r"quota|rate.?limit|resource.?exhausted|\b429\b|limit (?:reached|exceeded)|usage limit", re.I)
FORBIDDEN = re.compile(r"(?:bản dịch|ghi chú của|here is|translation:|```|lưu ý:)", re.I)
SHORT_ROLES = {"figure_label", "table_cell", "table_cell_cut", "abbr", "h2", "h3", "h4"}


def log(msg: str):
    with LOCK:
        print(time.strftime("%H:%M:%S"), msg, flush=True)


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


def build_prompt(items: list[dict], glossary: dict, context: str, specialty: str = "Gan mật – Tiêu hóa") -> str:
    rules = RULES_PATH.read_text(encoding="utf-8")
    gl = "\n".join(f"- {k} → {v}" for k, v in glossary.items()) or "(không có)"
    payload = json.dumps([{"id": it["id"], "role": it["role"], "text": it["text"]} for it in items], ensure_ascii=False, indent=0)
    return f"""Bạn là bác sĩ chuyên khoa {specialty} kiêm biên dịch viên y khoa Anh–Việt.
Nhiệm vụ: dịch từng mục JSON dưới đây sang tiếng Việt y khoa chuẩn. KHÔNG dùng bất kỳ công cụ nào, KHÔNG đọc/ghi file — chỉ trả lời bằng văn bản.
Ngữ cảnh: {context}

{rules}

THUẬT NGỮ BẮT BUỘC (từ điển dự án):
{gl}

ĐỊNH DẠNG TRẢ VỀ — CHỈ MỘT đối tượng JSON hợp lệ, không markdown, không lời dẫn:
{{"items":[{{"id":"<id giữ nguyên>","vi":"<bản dịch, giữ nguyên thẻ <sup> <sub> <strong> <em>>"}}, ...]}}
Phải có đủ {len(items)} mục, đúng thứ tự, đúng id.

DỮ LIỆU:
{payload}
"""


def extract_json(out: str) -> dict:
    out = re.sub(r"^```(?:json)?\s*|\s*```$", "", out.strip(), flags=re.M)
    start, end = out.find("{"), out.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in output")
    return json.loads(out[start:end + 1])


def run_agy(prompt: str, model: str, timeout: int, logf: Path) -> dict[str, str]:
    with tempfile.TemporaryDirectory(prefix="mpt_") as cwd:
        cmd = ["agy", "-p", prompt, "--model", model, "--print-timeout", f"{timeout}s", "--disable-slash-commands"]
        t0 = time.time()
        res = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout + 60)
    with LOCK:
        with logf.open("a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%F %T')} model={model} rc={res.returncode} {time.time() - t0:.0f}s\n")
            f.write(res.stdout[-20000:])
            if res.stderr:
                f.write("\n--- stderr ---\n" + res.stderr[-4000:])
    if "{" not in res.stdout and QUOTA_RE.search(res.stdout + res.stderr):
        with LOCK:
            EXHAUSTED.add(model)
        raise RuntimeError(f"quota exhausted for {model}")
    if res.returncode != 0 and "{" not in res.stdout:
        raise RuntimeError(f"agy rc={res.returncode}: {(res.stderr or res.stdout).strip()[-300:]}")
    data = extract_json(res.stdout)
    return {str(it.get("id")): it.get("vi") for it in data.get("items", []) if isinstance(it, dict)}


def translate_chunk(path: Path, args, context: str) -> tuple[str, bool, str]:
    chunk = read_json(path)
    items = chunk["items"]
    gloss = chunk.get("matched_glossary", {})
    logf = path.parent.parent / "logs" / f"{path.stem}.log"
    logf.parent.mkdir(exist_ok=True)
    result: dict[str, str] = {}
    tm = read_json(path.parent / "tm.json", {})
    for it in items:
        if tm.get(it["text"]) and (args.engine == "prefill" or check_item(it, tm[it["text"]]) is None):
            result[it["id"]] = tm[it["text"]]
    todo = [it for it in items if it["id"] not in result]
    chain = [m for m in [args.model, *(args.fallback.split(",") if args.fallback else [])] if m]
    plan = [chain[0]] * (args.retries + 1) + [m for m in chain[1:] for _ in range(2)]
    problems = {}
    if not todo or args.engine == "prefill":
        plan = []
    for attempt, model in enumerate(plan, 1):
        if model in EXHAUSTED:
            alive = [m for m in chain if m not in EXHAUSTED]
            if not alive:
                break
            model = alive[0]
        try:
            got = run_agy(build_prompt(todo, gloss, context, args.specialty), model, args.timeout, logf)
        except Exception as e:
            log(f"  {path.name} attempt {attempt} ({model}) error: {str(e)[:200]}")
            time.sleep(min(60, 5 * attempt))
            continue
        problems = {}
        for it in todo:
            vi = got.get(it["id"])
            prob = check_item(it, vi)
            if prob is None:
                result[it["id"]] = vi
            else:
                problems[it["id"]] = prob
                if vi and it["id"] not in result:
                    result[it["id"]] = vi
        todo = [it for it in items if it["id"] in problems]
        if not todo:
            break
        log(f"  {path.name} attempt {attempt} ({model}): {len(todo)} items need retry, e.g. {list(problems.items())[:2]}")
    hard = {k: v for k, v in problems.items() if v in ("missing", "empty")}
    if hard or any(it["id"] not in result for it in items):
        return path.name, False, f"unresolved {len(hard)}: {list(hard.items())[:3]}"
    out = {"chunk": chunk["chunk"], "model": args.model,
           "soft_issues": problems or None,
           "items": [{"id": it["id"], "vi": result[it["id"]]} for it in items]}
    write_json(path.with_name(path.stem + "_vi.json"), out)
    return path.name, True, f"{len(items)} items" + (f", soft issues {len(problems)}" if problems else "")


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
    ap.add_argument("--book", default=None)
    ap.add_argument("--job", required=True)
    ap.add_argument("--engine", choices=["agy", "prefill", "list", "check"], default="agy",
                    help="prefill: only write chunks fully covered by tasks/tm.json (no model calls)")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--fallback", default=DEFAULT_FALLBACK,
                    help="comma-separated fallback models tried in order (also used when a model's quota runs out); '' to disable")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("MPT_WORKERS", "8")))
    ap.add_argument("--retries", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args()

    book = load_book(args.book)
    jd = get_job_dir(book, args.job)
    tasks = jd / "tasks"
    if not tasks.exists():
        raise SystemExit(f"{tasks} missing — run prepare_job.py first")

    if args.engine == "check":
        raise SystemExit(cmd_check(tasks))
    pend = pending_chunks(tasks)
    if args.engine == "list":
        for p in pend:
            print(p)
        return
    if not pend:
        log(f"{jd.name}: all chunks already translated")
        return

    ctx = chapter_context(jd, book)
    args.specialty = book.get("specialty", "Gan mật – Tiêu hóa")
    log(f"{jd.name}: translating {len(pend)} chunks with {args.model} (fallback {args.fallback or '-'}) x{args.workers}")
    failed = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(translate_chunk, p, args, ctx): p for p in pend}
        for f in as_completed(futs):
            try:
                name, ok, msg = f.result()
            except Exception as e:
                name, ok, msg = futs[f].name, False, str(e)[:300]
            log(f"  {'OK  ' if ok else 'FAIL'} {name}: {msg}")
            if not ok:
                failed.append(name)
    if failed:
        log(f"{jd.name}: {len(failed)} chunks failed: {failed}")
        raise SystemExit(1)
    log(f"{jd.name}: all chunks translated")


if __name__ == "__main__":
    main()
