---
name: medical-pdf-translate
description: >-
  Use this skill when the user asks to translate one or more chapters, parts, or page ranges
  of the medical gastroenterology PDF book into Vietnamese with minimal clean black-and-white
  layout, glossary consistency, and OCR translation of embedded diagram labels.
---

# Medical PDF Translate Workflow

All repetitive work (page slicing, table/text/image extraction, diagram OCR, image rendering,
minimal black-and-white HTML/CSS typesetting, Chrome PDF export, and QA checks) is automated in
`./scripts/`. **The agent ONLY translates text chunks and diagram labels, runs the build script,
verifies briefly, and STOPS.**

## Strict Rules
- Read [translation_rules.md](./references/translation_rules.md) before translating.
- **NEVER** add banners, headers, footers, background colors, excerpt tags, model notes, or any text absent from the source book.
- **NEVER** write custom HTML/CSS or image-editing scripts per job; always run `prepare_job.py` and `build_job.py`.
- **NEVER** invoke `/usr/bin/python3`; always use `.venv/bin/python`.
- **Atomic unit = 1 chapter (`jobs/ch_XX/`)**: When translating the full book, never bundle multiple chapters into one `prepare_job.py` call; process 1 batch (3–6 chapters, ~25–50 pages) per turn/session so one error never corrupts completed chapters.
- Stop immediately once the requested chapter/batch/pages PDF is built and verified.

## Stage 0 — Environment Check (only if `.venv` or fonts are missing)
```bash
bash .agents/skills/medical-pdf-translate/scripts/setup_env.sh
```

## Stage 1 — Prepare Job (Automated Script)
Lookup chapter page ranges in [book_chapters.json](./references/book_chapters.json) if needed, then run:
```bash
.venv/bin/python .agents/skills/medical-pdf-translate/scripts/prepare_job.py --chapter <N>
# or: --chapters <A-B>   or: --pages <18-22>   optional: --job <name>
```
This outputs `jobs/<job>/tasks/text_chunk_XX.json`, `jobs/<job>/tasks/image_labels.json`,
and `jobs/<job>/new_terms_candidates.json`.

## Stage 2 — Agent Translation (ONLY part requiring the agent)
1. Briefly scan `jobs/<job>/new_terms_candidates.json`. Append genuinely new domain terms to
   `glossaries/gastro_vi_glossary.csv` (`source,target,tgt_lng`) when needed for consistency.
2. Translate every `jobs/<job>/tasks/text_chunk_XX.json` into `jobs/<job>/tasks/text_chunk_XX_vi.json`
   (launch parallel subagents if there are ≥2 chunks). Each output file must keep the same `items`
   array structure with `"vi"` holding the Vietnamese translation (preserving exact `id`, `<sup>`,
   `<sub>`, numbers, units, and English citations/CPT numbers).
3. If `jobs/<job>/tasks/image_labels.json` is non-empty, write `jobs/<job>/tasks/image_labels_vi.json`
   with `"vi"` for each label (set `"translate": false` for noise or unchanged codes).

## Stage 3 — Build PDF & QA (Automated Script)
```bash
.venv/bin/python .agents/skills/medical-pdf-translate/scripts/build_job.py --job <job>
```
The script validates 100% coverage, blocks forbidden non-book notes, renders diagram labels,
exports minimal white-background black-text PDF (`jobs/<job>/output.vi.pdf`), and saves
`jobs/<job>/qa_report.json`.

## Stage 4 — Quick Visual Check & Stop
1. Confirm `qa_report.json` shows `"status": "OK"` (`missing_count: 0`, `forbidden_hits: 0`, `ufffd_count: 0`).
2. Inspect rendered images in `jobs/<job>/images_vi/` (only if diagrams were edited) and 1–2 table pages of `jobs/<job>/output.vi.pdf` with `read_file`. Fix only real overlap errors and re-run `build_job.py`.
3. Reply concisely with the clickable link to `jobs/<job>/output.vi.pdf` and **STOP**.

## Merging Completed Chapters (Optional, on user request)
```bash
.venv/bin/python .agents/skills/medical-pdf-translate/scripts/merge_pdfs.py \
  --glob "jobs/ch_*/output.vi.pdf" --out output/Handbook_Gastro_VI.pdf
```

## Full-Book Batch Strategy (Dịch toàn sách theo đợt)
Divide all 56 chapters (531 content pages, 11 parts) into the **14 balanced batches** defined in [book_chapters.json](./references/book_chapters.json) (3–6 chapters, ~25–50 pages per batch). Disk state under `jobs/ch_XX/` is the single source of truth (`DONE` = `output.vi.pdf` + `qa_report.json` with `"status": "OK"`).

1. **Check progress** (find the next incomplete batch):
   ```bash
   .venv/bin/python .agents/skills/medical-pdf-translate/scripts/batch_manager.py status
   ```
2. **Prepare 1 batch atomically** (runs `prepare_job.py --chapter <c>` per chapter; auto-skips `DONE` chapters unless `--force`):
   ```bash
   .venv/bin/python .agents/skills/medical-pdf-translate/scripts/batch_manager.py prepare --batch <N>
   ```
3. **Translate per chapter** (`jobs/ch_XX/tasks/`): run parallel subagents across chunks/chapters to write `text_chunk_XX_vi.json` and (if non-empty) `image_labels_vi.json`. Append genuinely new domain terms to `glossaries/gastro_vi_glossary.csv` before starting the next batch.
4. **Build & checkpoint 1 batch** (runs `build_job.py` per chapter without aborting sibling chapters on error; auto-merges `output/batches/batch_XX_ch_AA_BB.vi.pdf` when all chapters in the batch are `DONE`):
   ```bash
   .venv/bin/python .agents/skills/medical-pdf-translate/scripts/batch_manager.py build --batch <N>
   ```
5. **Spot-check & stop**: verify `status` shows the batch `DONE`, visually check any edited diagrams and 1–2 table pages, report progress (`X/56 chương`) with clickable links, and **STOP** for user confirmation before the next batch (recommend `/compact` or a fresh session between batches).
6. **Final or partial full-book merge**:
   ```bash
   .venv/bin/python .agents/skills/medical-pdf-translate/scripts/batch_manager.py merge-all
   ```
