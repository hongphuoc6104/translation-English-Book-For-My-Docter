---
name: medical-pdf-translate
description: >-
  Translate an English medical textbook PDF (whole book, chapters, or page ranges) into Vietnamese
  as clean black-and-white PDFs, chapter by chapter, with glossary consistency, translated diagram
  labels and automatic QA. Use when the user asks to translate a medical book/PDF/chapter/pages
  into Vietnamese (e.g. Sherlock's Diseases of the Liver, Handbook of Gastroenterologic Procedures).
---

# Medical PDF Translate

Everything mechanical is scripted: extraction, chunking, packs for translation by `medical-translator`
subagents (section 3; `agy` only on request), validation/retry, typesetting, PDF export,
QA, resume and merge. **Your job is only to run the right command, read its summary, and act on
failures.** Do not translate chunks yourself, read chunk files, or hand-write HTML/CSS.

All commands run from the repo root. `S=.claude/skills/medical-pdf-translate/scripts`, Python is
always `.venv/bin/python`.

## 0. Once per machine
```bash
bash .claude/skills/medical-pdf-translate/scripts/setup_env.sh      # prints READY ...
```

## 1. Register a book (once per book)
Books live in `books/<id>/book.json` (chapters auto-derived from the PDF outline). Existing:
`sherlock14` (Sherlock's Diseases of the Liver and Biliary System, 14th ed., 41 chapters),
`handbook_gastro5`. New book:
```bash
.venv/bin/python $S/init_book.py --id <id> --pdf "<path.pdf>" --title-vi "<tên tiếng Việt>" \
  --glossary glossaries/hepatology_vi_glossary.csv --glossary glossaries/gastro_vi_glossary.csv
```

## 2. Pilot on a page range (first time on a book)
```bash
.venv/bin/python $S/prepare_job.py   --book <id> --pages 86-105 --job test_20p
.venv/bin/python $S/agent_packs.py make  --book <id> --jobs test_20p   # -> medical-translator subagents
.venv/bin/python $S/agent_packs.py merge --book <id> --jobs test_20p
.venv/bin/python $S/build_job.py     --book <id> --job test_20p
```
Look at 2–3 pages of `jobs/<id>/test_20p/output.vi.pdf` (Read with `pages`) — headings, a table,
a figure. Only if the structure is wrong, adjust `profile` regexes in `book.json` (see keys in
`DEFAULT_PROFILE` of `prepare_job.py`) rather than editing translations.

## 3. Translate — Claude subagents first (default engine)
`agy` is NOT called unless the user asks for it or agrees when the Claude quota is out. For every book, in this order:
```bash
A="$S/agent_packs.py"
.venv/bin/python $A make --book <id> --stage tables       # G packs: table grids
#   -> medical-translator subagents, then:
.venv/bin/python $A merge --book <id> && .venv/bin/python $A reprepare --book <id>
.venv/bin/python $A make --book <id>                      # T packs: chapters, front matter, part names, index
#   -> subagents, then merge; run make again until it prints 0 items
.venv/bin/python $A make --book <id> --stage review       # R packs: bilingual review
#   -> subagents, then merge (applies the fixes)
.venv/bin/python $A finish --book <id>                    # builds changed chapters and merges the book
.venv/bin/python $A status --book <id>                    # progress and packs still without an answer
```
- Spawn `medical-translator` agents (Sonnet) in the background, 4 packs each, at most 4 agents at a time; the prompt only
  needs the repo root and the pack paths. Never give one pack to two agents.
- Read the plan usage before each wave (`mcp__ccd_session_mgmt__get_usage`): start no new wave above 85% of the 5-hour limit
  or 90% of the weekly one; wait for the reset and continue. Merged packs are kept, nothing is translated twice.
- Prepare chapters first: `book_runner.py`/`prepare_job.py`, or `prepare_columns.py --book <id> --chapter N` for two-column books.

### Alternative engine: agy, chapter by chapter (only on request)
```bash
.venv/bin/python $S/book_runner.py run --book <id> --chapters 1-41 --workers 8   # run_in_background
.venv/bin/python $S/book_runner.py status --book <id>
.venv/bin/python $S/book_runner.py build --book <id>      # rebuild PDFs only, in parallel (after CSS, override or text fixes)
.venv/bin/python $S/book_runner.py merge --book <id>      # output/<id>/<id>.vi.pdf with bookmarks
```
- Each chapter is its own job (`jobs/<id>/ch_XX/`); DONE chapters are skipped, translated chunks
  are kept, so re-running after a crash/quota stop continues where it stopped.
- Run `run` in the background and wait for it to finish; do not poll in a loop. Progress is in
  `jobs/<id>/runner.log`.
- Models: `--model gemini-helium-high` (default) / `--fallback claude-sonnet-5-5-medium`; any model
  from `agy models` works. Raise `--workers` freely if quota allows.

### Two-column publisher books and the agy queue (only on request)
`book.json` with `"extractor": "columns"` uses `prepare_columns.py` (Springer, Wiley, Elsevier layouts; settings in `columns_cfg`:
`styles` maps `Font|size|colour` to a role, `glyphs` repairs symbol fonts, `force_art`, `tab_as_fig`). Source PDFs are in `source_books/`.
```bash
bash $S/start_queue.sh                  # systemd user unit "medbooks": all 8 books, or pass "id1,id2"
cat jobs/queue_state.json; tail jobs/queue.log
touch jobs/queue.stop                   # stop cleanly; start_queue.sh continues where it stopped
```
- The queue reads `agy usage --json` before each chapter, pauses under 12% (5 h) or 4% (week) and resumes at the reset time.
  It does not survive a reboot: run `start_queue.sh` again, finished work is kept.
- Steps per book: prepare, `structure_tables.py` (table grids, every segment id checked), translate, `review_job.py --apply`, build,
  `book_extras.py` (cover, contents, prefaces, bilingual index), merge to `output/<id>/<id>.vi.pdf`.
- After an extractor or `book.json` change: stop the queue, run `prepare_columns.py --book <id> --chapter N`, then
  `structure_tables.py`, prepare again, start the queue. Translations are reused by text.
- Read `jobs/<id>/ch_XX/prepare_report.json`: `lost_lines` compares with `pdftotext`; only running heads and copyright lines may be there.

## 4. Fidelity checks (before calling a book finished)
```bash
.venv/bin/python $S/audit_source.py --book <id>                    # source PDF vs extraction: every picture and word
.venv/bin/python $S/agent_packs.py make --book <id> --stage review  # bilingual review -> subagents -> merge
```
- `view_figures.py --book <id> [--chapters 1-5]` makes contact sheets of all translated figures in `jobs/<id>/figure_view/`: Read
  every sheet. `--find p0776,p1898` puts original and translation side by side and prints label texts and boxes; add `--render` to
  redraw after an override without building the PDF.
- `audit_figures.py --book <id>` re-reads every translated figure and lists numbers missing compared with
  the original. Most hits are OCR misreads: compare the two pictures before acting.
- A figure that still looks wrong is corrected in `books/<id>/figure_overrides.json` (key = image file name;
  `drop`, `set`, `add`, `left_all`, `erase_all`; format in [known_issues.md](references/known_issues.md)), then `build_job.py` again. No retranslation needed.
- After `merge`, `check_output.py --book <id>` must print `RESULT: OK` (margins, page numbers, bookmarks, table/figure links).
- `audit_source.py` must print OK for every chapter. "source PDF cut off at right edge" means the text is
  absent from the PDF itself: it is marked `[…]` in the output, never guessed. Tell the user.
- `qa_report.json` counts pictures and untranslated items, not picture quality: look at rendered
  figures and complex tables before claiming nothing was lost.
- After an extractor change: `prepare_job.py --force` keeps finished work in `tasks/tm.json`,
  `translate_chunks.py --engine prefill` reuses it without AI, and only new text needs translating.
- Italics after re-preparing translated chapters: tags are carried into the Vietnamese automatically where the words are the same.
  For the rest: `italics.py export --book <id> --parts 4` -> subagents write `part_N_vi.tsv` (`key<TAB>exact Vietnamese substring`, `-` = none)
  -> `italics.py apply --book <id>` -> `book_runner.py build`, `merge`, `check_output.py`.
- `bundles.py --book <id> make-translate|merge-translate|make-review|merge-review` packs the remaining
  items of all chapters into a few files for `medical-translator` subagents.

## 5. Front matter, contents and index
Chapters alone are not the whole book. Add an `extras` map to `books/<id>/book.json` (PDF page ranges of `cover`, `contents`,
`title`, `copyright`, `contributors`, `prefaces`, `index`, `end`; see `sherlock14`), then:
```bash
.venv/bin/python $S/extras_extract.py --book <id>       # -> jobs/<id>/extras/extras.json
```
- Translate index terms and prefaces as `id<TAB>vi` lines into `jobs/<id>/extras/tasks/*_vi*.tsv` (subagents; `=` keeps the term).
- `book_runner.py merge` then builds the Vietnamese contents, table list, figure list and bilingual index with page numbers of
  the Vietnamese edition, clickable links, bookmarks and continuous page numbers (roman for the front matter).
- `extras_report.json` must show 0 untranslated entries, 0 unlocated references and no unmatched contents lines.
- `build_job.py` writes `anchors.json` (output page of every block); rebuild a chapter before merging after any change.

## 6. When something fails (the only real decisions)
First look the symptom up in [known_issues.md](references/known_issues.md): causes and fixes met so far.
- `translate incomplete`: re-run the same `run` command (it only redoes missing chunks). If one chunk
  keeps failing, see `jobs/<id>/ch_XX/logs/text_chunk_NN.log`; or hand it to the
  `medical-translator` subagent (Sonnet), then `translate_chunks.py --engine check`.
- A pack fails its check: send the ids back to the same subagent, or `make` again after `merge`; only missing items are packed.
- `build FAILED`: open `qa_report.json` — `missing` ids mean a chunk file is incomplete (delete
  that `_vi.json` and re-run); `untranslated` means items came back in English.
- Wrong structure (heading as paragraph, table missed): fix `profile` in `book.json` or the
  extractor, then `run --chapters N --force`.

## 7. Glossary
`glossaries/*.csv` (`source,target,tgt_lng`). After a chapter, skim
`jobs/<id>/ch_XX/new_terms_candidates.json` and append only genuinely recurring terms whose
translation was inconsistent; later chapters pick them up automatically.

Translation rules sent to every model: [translation_rules.md](references/translation_rules.md).
Reply to the user with chapter progress (`X/41 chương`) and clickable PDF links, plus anything that is missing,
unchecked or cut off in the source. When a new kind of problem is solved, add a row to `known_issues.md`.
