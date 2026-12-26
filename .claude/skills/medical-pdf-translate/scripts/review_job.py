#!/usr/bin/env python3
import argparse
import difflib
import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (
    book_glossaries, job_dir as get_job_dir, load_book, load_glossary, match_glossary, read_json, write_json,
)
import translate_chunks as tc

PROMPT = """Bạn là bác sĩ chuyên khoa, người hiệu đính bản dịch y khoa Anh–Việt. KHÔNG dùng công cụ, KHÔNG đọc/ghi file.
Ngữ cảnh: {context}

So từng cặp en/vi dưới đây. CHỈ báo các mục có LỖI THẬT:
- "omission": bỏ sót ý, mệnh đề, vế liệt kê, số liệu, hoặc tóm tắt
- "meaning": sai nghĩa, sai quan hệ nhân quả/so sánh, sai thuật ngữ y khoa làm đổi nghĩa
- "negation": sai phủ định, tăng/giảm, cao/thấp, trước/sau
- "number": sai số, đơn vị, dấu so sánh
- "addition": thêm nội dung không có trong bản gốc
- "untranslated": còn để tiếng Anh phần đáng lẽ phải dịch
KHÔNG báo khác biệt văn phong, từ đồng nghĩa, viết tắt giữ nguyên, tên riêng/thuốc/gene/trích dẫn tiếng Anh.
Bản gốc có thể bị cắt cụt giữa câu do ngắt trang: đó không phải lỗi, đừng tự bịa phần thiếu.
"fix" là bản dịch HOÀN CHỈNH đã sửa của cả mục (sửa tối thiểu), giữ nguyên các thẻ <sup> <sub> <strong> <em>.

Trả về CHỈ một JSON, không markdown: {{"checked":<số mục đã so>,"issues":[{{"id":"...","type":"...","why":"<ngắn gọn>","fix":"..."}}]}}
Không có lỗi thì issues là [].

DỮ LIỆU ({n} mục):
{payload}
"""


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


def call(prompt, model, timeout, logf):
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="mpt_") as cwd:
        r = subprocess.run(["agy", "-p", prompt, "--model", model, "--print-timeout", f"{timeout}s", "--disable-slash-commands"],
                           cwd=cwd, text=True, capture_output=True, timeout=timeout + 60)
    with tc.LOCK, logf.open("a", encoding="utf-8") as f:
        f.write(f"\n===== {time.strftime('%F %T')} {model} rc={r.returncode}\n{r.stdout[-20000:]}\n{r.stderr[-2000:]}")
    if "{" not in r.stdout and tc.QUOTA_RE.search(r.stdout + r.stderr):
        tc.EXHAUSTED.add(model)
        raise RuntimeError(f"quota exhausted for {model}")
    return tc.extract_json(r.stdout)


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
    ap.add_argument("--model", default=tc.DEFAULT_MODEL)
    ap.add_argument("--fallback", default=tc.DEFAULT_FALLBACK)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--chars", type=int, default=12000)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--skip-roles", default="", help="comma-separated roles to leave out")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--apply-only", action="store_true")
    a = ap.parse_args()
    book = load_book(a.book)
    jd = get_job_dir(book, a.job)
    rd = jd / "review"
    rd.mkdir(exist_ok=True)
    if a.apply_only:
        print(a.job, "applied/rejected", *apply_fixes(jd, load_glossary(book_glossaries(book))))
        return
    seen = set(read_json(rd / "reviewed.json", []))
    skip = set(a.skip_roles.split(","))
    todo = [(it, vi) for it, vi in pairs(jd / "tasks") if it["role"] not in skip and key(it["text"], vi) not in seen]
    batches, cur, n = [], [], 0
    for it, vi in todo:
        if cur and n + len(it["text"]) > a.chars:
            batches.append(cur)
            cur, n = [], 0
        cur.append((it, vi))
        n += len(it["text"])
    if cur:
        batches.append(cur)
    ctx = tc.chapter_context(jd, book)
    chain = [m for m in [a.model, *a.fallback.split(",")] if m]
    issues = read_json(rd / "issues.json", [])
    failed = 0

    def work(bi):
        batch = batches[bi]
        by = {it["id"]: (it, vi) for it, vi in batch}
        payload = json.dumps([{"id": it["id"], "en": it["text"], "vi": vi} for it, vi in batch], ensure_ascii=False, indent=0)
        prompt = PROMPT.format(context=ctx, n=len(batch), payload=payload)
        for k, model in enumerate([chain[0], chain[0], *chain[1:]]):
            if model in tc.EXHAUSTED:
                continue
            try:
                got = call(prompt, model, a.timeout, rd / "review.log")
                if abs(int(got.get("checked", 0)) - len(batch)) > 0.1 * len(batch) + 1:
                    raise ValueError(f"checked {got.get('checked')}/{len(batch)}")
                out = [{"id": i["id"], "type": i.get("type"), "why": i.get("why"), "en": by[i["id"]][0]["text"],
                        "vi": by[i["id"]][1], "fix": i.get("fix"), "model": model}
                       for i in got["issues"] if i.get("id") in by and not by[i["id"]][0]["text"].startswith("Source:")]
                with tc.LOCK:
                    issues.extend(out)
                    seen.update(key(it["text"], vi) for it, vi in batch)
                    write_json(rd / "issues.json", issues)
                    write_json(rd / "reviewed.json", sorted(seen))
                return True
            except Exception as e:
                tc.log(f"  {a.job} batch {bi} {model}: {str(e)[:160]}")
                time.sleep(5 * (k + 1))
        return False

    with ThreadPoolExecutor(a.workers) as ex:
        failed = sum(not ok for ok in ex.map(work, range(len(batches))))
    tc.log(f"{a.job}: reviewed {len(todo)} pairs in {len(batches)} batches, issues total {len(issues)}, failed batches {failed}")
    if a.apply:
        print("applied/rejected", *apply_fixes(jd, load_glossary(book_glossaries(book))))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
