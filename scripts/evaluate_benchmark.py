#!/usr/bin/env python3
"""Evaluate benchmark PDFs: page counts, file sizes, text expansion, glyph errors, glossary compliance, extrapolation."""
import argparse
import csv
import json
import re
from pathlib import Path
import pymupdf


KEY_TERMS_CHECK = [
    ("esophagogastroduodenoscopy", "nội soi thực quản – dạ dày – tá tràng"),
    ("endoscopic retrograde cholangiopancreatography", "nội soi mật tụy ngược dòng"),
    ("endoscopic ultrasound", "siêu âm nội soi"),
    ("endoscopic mucosal resection", "cắt niêm mạc qua nội soi"),
    ("endoscopic submucosal dissection", "cắt tách dưới niêm mạc qua nội soi"),
    ("per-oral endoscopic myotomy", "cắt cơ thực quản qua nội soi đường miệng"),
    ("polypectomy", "cắt polyp"),
    ("sphincterotomy", "cắt cơ vòng"),
    ("argon plasma coagulation", "đông máu bằng plasma argon"),
    ("fine needle aspiration", "chọc hút kim nhỏ"),
    ("prophylactic antibiotics", "kháng sinh dự phòng"),
    ("informed consent", "giấy đồng ý"),
    ("team pause", "tạm dừng kiểm tra nhóm"),
    ("priority indicator", "chỉ số ưu tiên"),
    ("adverse events", "biến cố bất lợi"),
    ("antithrombotics", "thuốc chống huyết khối"),
    ("anticoagulants", "thuốc chống đông"),
    ("antiplatelets", "thuốc kháng kết tập tiểu cầu"),
    ("dual antiplatelet therapy", "kháng kết tập tiểu cầu kép"),
    ("direct-acting oral anticoagulant", "chống đông đường uống tác dụng trực tiếp"),
    ("low-molecular-weight heparin", "heparin trọng lượng phân tử thấp"),
    ("bridging", "liệu pháp bắc cầu"),
    ("soft palate", "khẩu cái mềm"),
    ("hard palate", "khẩu cái cứng"),
    ("uvula", "lưỡi gà"),
    ("fauces", "eo họng"),
    ("atrial fibrillation", "rung nhĩ"),
    ("cerebrovascular accident", "tai biến mạch máu não"),
    ("transient ischemic attack", "thiếu máu não thoáng qua"),
    ("high-grade dysplasia", "loạn sản độ cao"),
    ("intramucosal adenocarcinoma", "ung thư biểu mô tuyến trong niêm mạc"),
    ("submucosa", "dưới niêm mạc"),
    ("muscularis propria", "lớp cơ riêng"),
    ("piecemeal", "cắt từng mảnh"),
    ("en bloc", "cắt nguyên khối"),
    ("stricture", "hẹp"),
    ("perforation", "thủng"),
]


def inspect_pdf(path: Path) -> dict:
    doc = pymupdf.open(path)
    full_text = []
    repl_chars = 0
    vi_chars = 0
    total_chars = 0
    total_words = 0
    pages_dims = []
    for i, page in enumerate(doc):
        txt = page.get_text("text")
        full_text.append(txt)
        repl_chars += txt.count("\ufffd")
        vi_chars += len(re.findall(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]", txt))
        total_chars += len(txt)
        total_words += len(txt.split())
        pages_dims.append((round(page.rect.width, 1), round(page.rect.height, 1)))
    doc.close()
    joined = "\n".join(full_text)
    term_hits = {}
    for en, vi in KEY_TERMS_CHECK:
        term_hits[en] = {
            "vi_expected": vi,
            "vi_count": len(re.findall(re.escape(vi), joined, re.I)),
            "en_remaining_count": len(re.findall(r"\b" + re.escape(en) + r"\b", joined, re.I)),
        }
    return {
        "path": str(path),
        "pages": len(pages_dims),
        "size_kb": round(path.stat().st_size / 1024, 1),
        "total_chars": total_chars,
        "total_words": total_words,
        "vi_diacritic_chars": vi_chars,
        "replacement_chars_ufffd": repl_chars,
        "unique_page_sizes": sorted(set(pages_dims)),
        "term_hits": term_hits,
    }


def find_pdfs(folder: Path):
    mono, dual = None, None
    for p in sorted(folder.glob("*.pdf")):
        name = p.name.lower()
        if "mono" in name:
            mono = p
        elif "dual" in name:
            dual = p
    return mono, dual


def main():
    root = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
    src = root / "benchmark" / "sample_20pages.pdf"
    run_a_dir = root / "benchmark" / "run_a_google_baseline"
    run_b_dir = root / "benchmark" / "run_b_agent_glossary"

    src_info = inspect_pdf(src)
    a_mono, a_dual = find_pdfs(run_a_dir)
    b_mono, b_dual = find_pdfs(run_b_dir)

    result = {
        "source": src_info,
        "run_a": {"mono": inspect_pdf(a_mono) if a_mono else None, "dual": inspect_pdf(a_dual) if a_dual else None},
        "run_b": {"mono": inspect_pdf(b_mono) if b_mono else None, "dual": inspect_pdf(b_dual) if b_dual else None},
    }

    if result["run_a"]["mono"]:
        ra = result["run_a"]["mono"]
        ra["char_ratio_vs_src"] = round(ra["total_chars"] / max(1, src_info["total_chars"]), 3)
        ra["word_ratio_vs_src"] = round(ra["total_words"] / max(1, src_info["total_words"]), 3)
        ra["key_terms_matched"] = sum(1 for v in ra["term_hits"].values() if v["vi_count"] > 0)
    if result["run_b"]["mono"]:
        rb = result["run_b"]["mono"]
        rb["char_ratio_vs_src"] = round(rb["total_chars"] / max(1, src_info["total_chars"]), 3)
        rb["word_ratio_vs_src"] = round(rb["total_words"] / max(1, src_info["total_words"]), 3)
        rb["key_terms_matched"] = sum(1 for v in rb["term_hits"].values() if v["vi_count"] > 0)

    # Load timing metrics if present
    for name, mfile in [("run_a_metrics", root / "benchmark" / "run_a_metrics.json"),
                        ("run_b_pass1_metrics", root / "benchmark" / "run_b_pass1_metrics.json"),
                        ("run_b_pass3_metrics", root / "benchmark" / "run_b_pass3_metrics.json"),
                        ("replay_stats", root / "benchmark" / "replay_stats.json"),
                        ("verify_report", root / "benchmark" / "verify_report.json")]:
        if mfile.exists():
            result[name] = json.loads(mfile.read_text(encoding="utf-8"))

    out_path = root / "benchmark" / "benchmark_evaluation.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved evaluation -> {out_path}")
    print(f"Source: {src_info['pages']}p, {src_info['total_words']}w, {src_info['total_chars']}c, {src_info['size_kb']} KB")
    if result["run_a"]["mono"]:
        ra = result["run_a"]["mono"]
        print(f"Run A mono: {ra['pages']}p, {ra['total_words']}w ({ra['word_ratio_vs_src']}x), {ra['total_chars']}c ({ra['char_ratio_vs_src']}x), {ra['size_kb']} KB, vi_chars={ra['vi_diacritic_chars']}, ufffd={ra['replacement_chars_ufffd']}, key_terms={ra['key_terms_matched']}/{len(KEY_TERMS_CHECK)}")
    if result["run_b"]["mono"]:
        rb = result["run_b"]["mono"]
        print(f"Run B mono: {rb['pages']}p, {rb['total_words']}w ({rb['word_ratio_vs_src']}x), {rb['total_chars']}c ({rb['char_ratio_vs_src']}x), {rb['size_kb']} KB, vi_chars={rb['vi_diacritic_chars']}, ufffd={rb['replacement_chars_ufffd']}, key_terms={rb['key_terms_matched']}/{len(KEY_TERMS_CHECK)}")


if __name__ == "__main__":
    main()
