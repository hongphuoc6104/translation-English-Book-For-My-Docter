import json
import re
from collections import Counter
from pathlib import Path
import fitz

ROOT = Path("/Users/nguyennhatanh/Desktop/Translation-Book-to-My-Docter")
SRC_PDF = ROOT / "Handbook_of_Gastroenterologic_Procedures,_5th_Edition_2021_ALGRAWANY.pdf"
SAMPLE_PDF = ROOT / "benchmark" / "sample_20pages.pdf"
OUT_TERMS = ROOT / "glossaries" / "book_extracted_terms.json"

# 1-indexed pages: 18-22 (5p), 38-42 (5p), 101-110 (10p) -> 0-indexed: 17..21, 37..41, 100..109
SAMPLE_PAGES_1IDX = list(range(18, 23)) + list(range(38, 43)) + list(range(101, 111))
SAMPLE_PAGES_0IDX = [p - 1 for p in SAMPLE_PAGES_1IDX]


def find_toc_and_index_pages(doc: fitz.Document):
    toc_pages = []
    index_pages = []
    total = len(doc)
    # Inspect front pages (1..25) for Contents
    for i in range(min(25, total)):
        txt = doc[i].get_text("text")
        if re.search(r"\bContents\b|\bI\.\s*PREPARATION|\bII\.\s*|\bXI\.\s*Tests of Gastrointestinal", txt, re.I):
            toc_pages.append(i)
    if toc_pages:
        start = min(toc_pages)
        end = max(max(toc_pages), min(16, total - 1))
        toc_pages = list(range(start, end + 1))
    else:
        toc_pages = list(range(9, min(16, total)))

    # Inspect back pages for Index
    index_start = None
    for i in range(max(0, total - 45), total):
        txt = doc[i].get_text("text").strip()
        if re.match(r"^Index\b", txt, re.I) or "\nIndex\n" in txt[:200] or txt.startswith("A\n") and "Abdominal" in txt:
            if re.search(r"\bIndex\b", txt[:300], re.I):
                index_start = i
                break
    if index_start is None:
        index_start = max(0, total - 28)
    index_pages = list(range(index_start, total))
    return toc_pages, index_pages


def extract_abbreviations(text: str) -> Counter:
    # Capture uppercase medical abbreviations (2-8 chars, optional digits/hyphens like PEG-ELS, CHA2DS2-VASc, aPTT, EUS-FNA)
    patterns = [
        r"\bCHA2?DS2?-?VASc\b",
        r"\bHAS-BLED\b",
        r"\baPTT\b",
        r"\bpH\b",
        r"\bPEG-ELS\b",
        r"\bEUS-FNA\b",
        r"\bEUS-FNB\b",
        r"\b[A-Z]{2,}(?:-[A-Z0-9]{2,})*\b",
    ]
    c = Counter()
    stop = {
        "THE", "AND", "FOR", "WITH", "NOT", "ALL", "TABLE", "FIGURE", "FIG",
        "PART", "NOTE", "FROM", "THAT", "THIS", "ARE", "BUT", "CAN", "MAY",
        "WILL", "HAS", "HAVE", "HAD", "WAS", "WERE", "INTO", "OVER", "THAN",
        "THEN", "WHEN", "WHO", "USE", "USED", "USING", "MOST", "MORE", "LESS",
        "LOW", "HIGH", "RISK", "CLASS", "GRADE", "TYPE", "SEE", "ONE", "TWO",
        "YES", "PDF", "DOI", "PMID", "EPUB", "Copyright", "USA", "INC", "MD",
        "PHD", "MPH", "MS", "BS", "DO", "MSCI", "JR", "II", "III", "IV", "VI",
        "VII", "VIII", "IX", "XI", "XII", "ASGE", "ACG", "AGA", "ESGE", "FDA",
        "APAGE", "APSDE", "ASA", "ULN", "N/A", "JAN", "FEB", "MAR", "APR",
        "JUN", "JUL", "AUG", "SEP", "SEPT", "OCT", "NOV", "DEC", "CONTENTS",
        "PREPARATION", "PATIENT", "PROCEDURES", "INDEX", "OF", "IN", "TO",
    }
    for pat in patterns:
        for m in re.findall(pat, text):
            if m in stop or len(m) < 2:
                continue
            if re.fullmatch(r"[IVX]+", m):
                continue
            c[m] += 1
    return c


def extract_index_headterms(text: str) -> list[str]:
    terms = []
    for line in text.splitlines():
        s = line.strip()
        if not s or len(s) < 3 or len(s) > 85:
            continue
        if re.fullmatch(r"[A-Z]", s) or s.lower() == "index":
            continue
        # Remove page references at end e.g. "123, 124f, 125t"
        cleaned = re.sub(r",?\s+\d+(?:[–-]\d+)?[ft]?(?:,\s*\d+(?:[–-]\d+)?[ft]?)*\s*$", "", s).strip()
        cleaned = re.sub(r"\s+", " ", cleaned)
        if not cleaned or len(cleaned) < 3 or cleaned[0].isdigit():
            continue
        if re.search(r"^(see|see also)\b", cleaned, re.I):
            continue
        if re.fullmatch(r"[\d\s,–\-fFtT\.]+", cleaned):
            continue
        terms.append(cleaned)
    return terms


def main():
    doc = fitz.open(SRC_PDF)
    print(f"Source PDF pages: {len(doc)}")

    # 1. Extract 20-page benchmark sample
    out_doc = fitz.open()
    for idx in SAMPLE_PAGES_0IDX:
        out_doc.insert_pdf(doc, from_page=idx, to_page=idx)
    out_doc.save(SAMPLE_PDF, garbage=4, deflate=True)
    out_doc.close()

    # Verify sample PDF
    sdoc = fitz.open(SAMPLE_PDF)
    sample_texts = []
    total_chars = 0
    total_words = 0
    images_per_page = {}
    for i, page in enumerate(sdoc):
        txt = page.get_text("text")
        sample_texts.append({"sample_page": i + 1, "source_page": SAMPLE_PAGES_1IDX[i], "chars": len(txt), "words": len(txt.split()), "images": len(page.get_images()), "text": txt})
        total_chars += len(txt)
        total_words += len(txt.split())
        images_per_page[SAMPLE_PAGES_1IDX[i]] = len(page.get_images())
    sdoc.close()

    print(f"Saved sample PDF: {SAMPLE_PDF} ({len(SAMPLE_PAGES_1IDX)} pages, {SAMPLE_PDF.stat().st_size / 1024:.1f} KB)")
    print(f"Sample stats: {total_words} words, {total_chars} chars, images per source page: {images_per_page}")

    # 2. Extract TOC & Index
    toc_pages, index_pages = find_toc_and_index_pages(doc)
    print(f"TOC pages (1-idx): {[p+1 for p in toc_pages]}")
    print(f"Index pages (1-idx): {index_pages[0]+1}..{index_pages[-1]+1} ({len(index_pages)} pages)")

    toc_text = "\n".join(doc[p].get_text("text") for p in toc_pages)
    index_text = "\n".join(doc[p].get_text("text") for p in index_pages)
    sample_full_text = "\n".join(x["text"] for x in sample_texts)

    # 3. Extract chapter titles from TOC
    toc_lines = [re.sub(r"\s+", " ", ln.strip()) for ln in toc_text.splitlines() if ln.strip()]

    # 4. Abbreviations from sample & TOC
    sample_abbr = extract_abbreviations(sample_full_text)
    toc_abbr = extract_abbreviations(toc_text)

    # 5. Parenthetical definitions like "full term (ABBR)"
    paren_defs = re.findall(r"([A-Za-z][A-Za-z0-9\-–/, ]{3,70}?)\s*\(([A-Z][A-Za-z0-9\-]{1,10})\)", sample_full_text)
    paren_clean = []
    seen_pd = set()
    for term, abbr in paren_defs:
        term = re.sub(r"\s+", " ", term).strip(" ,.;:")
        # Take last 1-6 words if too long
        words = term.split()
        if len(words) > 7:
            term = " ".join(words[-6:])
        key = (term.lower(), abbr)
        if key not in seen_pd:
            seen_pd.add(key)
            paren_clean.append({"term": term, "abbr": abbr})

    # 6. Index headterms
    index_terms = extract_index_headterms(index_text)
    index_term_counts = Counter(index_terms)

    # 7. Save extracted JSON
    payload = {
        "source_pdf": str(SRC_PDF),
        "source_page_count": len(doc),
        "sample_pages_1idx": SAMPLE_PAGES_1IDX,
        "sample_total_words": total_words,
        "sample_total_chars": total_chars,
        "sample_images_per_page": images_per_page,
        "toc_pages_1idx": [p + 1 for p in toc_pages],
        "index_pages_1idx": [p + 1 for p in index_pages],
        "sample_abbreviations": dict(sample_abbr.most_common(120)),
        "toc_abbreviations": dict(toc_abbr.most_common(50)),
        "sample_parenthetical_defs": paren_clean,
        "toc_lines": toc_lines,
        "index_sample_headterms": [t for t, _ in index_term_counts.most_common(400)],
        "sample_pages_text": [
            {"sample_page": x["sample_page"], "source_page": x["source_page"], "chars": x["chars"], "words": x["words"], "images": x["images"]}
            for x in sample_texts
        ],
    }
    OUT_TERMS.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    # Also save plain sample text for easy reading while curating glossary
    (ROOT / "glossaries" / "sample_20pages_text.txt").write_text(
        "\n\n".join(f"=== SAMPLE PAGE {x['sample_page']} (SOURCE PAGE {x['source_page']}) ===\n{x['text']}" for x in sample_texts),
        encoding="utf-8",
    )

    print(f"Saved extracted terms to {OUT_TERMS}")
    print(f"Top sample abbreviations: {sample_abbr.most_common(30)}")
    print(f"Found {len(paren_clean)} parenthetical defs, {len(toc_lines)} TOC lines, {len(index_terms)} raw index lines")
    doc.close()


if __name__ == "__main__":
    main()
