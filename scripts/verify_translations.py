#!/usr/bin/env python3
"""Verify unique paragraph translations: 100% coverage, exact {vN} and <style id='N'> tags, English leaks, glossary."""
import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path


def extract_v_placeholders(text: str) -> Counter:
    return Counter(re.findall(r"\{v\d+\}|\{[a-zA-Z_][a-zA-Z0-9_]*\}", text))


def extract_style_tags(text: str) -> Counter:
    return Counter(re.findall(r"<style\s+id='\d+'>|</style>|<b>|</b>|<code>|</code>", text))


def looks_like_reference(text: str) -> bool:
    return bool(re.search(
        r"\b(doi:|PMID:|Copyright ©|Reprinted from|Reprinted by permission|Adapted from|Data from ASGE|Gastrointest Endosc\.|Am J Gastroenterol\.|N Engl J Med\.|Curr Treat Options|Chest\.|Gut\.|Endoscopy\.|VideoGIE\.|Gastroenterology\.|et al\.|10\.\d{4}/|Elsevier|Springer|Georg Thieme|Schaumburg|Redwood City|Lexington|Gastroenterol Clin N Am)\b",
        text,
        re.I,
    ))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--unique", type=Path, required=True)
    ap.add_argument("--translated", type=Path, required=True)
    ap.add_argument("--glossary", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()

    uniq = json.loads(args.unique.read_text(encoding="utf-8"))
    trn = json.loads(args.translated.read_text(encoding="utf-8"))
    trn_map = {x["key"]: x.get("translation", x.get("output")) for x in trn}

    glossary = []
    with args.glossary.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            src, tgt = row["source"].strip(), row["target"].strip()
            if src and tgt and (not row.get("tgt_lng") or row["tgt_lng"].strip().lower().startswith("vi")):
                glossary.append((src, tgt))
    glossary.sort(key=lambda x: len(x[0]), reverse=True)

    missing, empty = [], []
    v_mismatches, tag_mismatches, suspects = [], [], []
    g_hits, g_total = 0, 0
    g_misses = []
    en_stop = {"the", "and", "with", "that", "from", "this", "which", "should", "patients", "procedure", "risk", "during", "when", "have", "been", "most", "into", "between", "without", "may", "are", "for"}

    for item in uniq:
        k, idx, u = item["key"], item["index"], item["input"]
        if k not in trn_map:
            missing.append(idx)
            continue
        t = trn_map[k]
        if t is None or not str(t).strip():
            empty.append(idx)
            continue
        t = str(t)

        sv, tv = extract_v_placeholders(u), extract_v_placeholders(t)
        if sv != tv:
            v_mismatches.append({"index": idx, "key": k, "src": dict(sv), "tgt": dict(tv), "input": u[:160], "translation": t[:160]})

        st, tt = extract_style_tags(u), extract_style_tags(t)
        if st != tt:
            tag_mismatches.append({"index": idx, "key": k, "src": dict(st), "tgt": dict(tt), "input": u[:160], "translation": t[:160]})

        if not looks_like_reference(u) and len(re.sub(r"<[^>]+>|\{v\d+\}", "", t)) > 55:
            plain_t = re.sub(r"<[^>]+>|\{v\d+\}", " ", t)
            words = re.findall(r"[A-Za-z]+", plain_t.lower())
            if len(words) >= 10:
                sw = sum(1 for w in words if w in en_stop) / len(words)
                vi_c = len(re.findall(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", plain_t.lower()))
                if sw > 0.15 and vi_c < 3:
                    suspects.append({"index": idx, "key": k, "sw": round(sw, 3), "translation": t[:180]})

        if not looks_like_reference(u):
            plain_u = re.sub(r"<[^>]+>|\{v\d+\}", " ", u).lower()
            plain_t = re.sub(r"<[^>]+>|\{v\d+\}", " ", t).lower()
            matched_spans = []
            for src, tgt in glossary:
                if re.search(r"\b" + re.escape(src.lower()) + r"\b", plain_u):
                    if any(src.lower() in prev for prev in matched_spans):
                        continue
                    matched_spans.append(src.lower())
                    g_total += 1
                    tgt_core = re.sub(r"\s*\([^)]*\)\s*", " ", tgt.lower()).strip()
                    if tgt.lower() in plain_t or (len(tgt_core) >= 4 and tgt_core in plain_t):
                        g_hits += 1
                    elif len(g_misses) < 40:
                        g_misses.append({"index": idx, "source": src, "expected": tgt, "tgt_preview": plain_t[:160]})

    pct = (g_hits / g_total * 100.0) if g_total else 100.0
    rep = {
        "total_unique": len(uniq),
        "total_translated": len(trn),
        "missing_indices": missing,
        "empty_indices": empty,
        "placeholder_v_mismatches_count": len(v_mismatches),
        "placeholder_v_mismatches": v_mismatches[:40],
        "style_tag_mismatches_count": len(tag_mismatches),
        "style_tag_mismatches": tag_mismatches[:40],
        "untranslated_suspects_count": len(suspects),
        "untranslated_suspects": suspects[:30],
        "glossary_checks_total": g_total,
        "glossary_hits": g_hits,
        "glossary_compliance_pct": round(pct, 1),
        "glossary_misses_sample": g_misses,
    }
    args.report.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Coverage: {len(trn)}/{len(uniq)} (missing={len(missing)}, empty={len(empty)})")
    print(f"{{vN}} mismatches: {len(v_mismatches)}")
    print(f"<style> tag mismatches: {len(tag_mismatches)}")
    print(f"Untranslated suspects: {len(suspects)}")
    print(f"Glossary compliance: {g_hits}/{g_total} ({pct:.1f}%)")


if __name__ == "__main__":
    main()
