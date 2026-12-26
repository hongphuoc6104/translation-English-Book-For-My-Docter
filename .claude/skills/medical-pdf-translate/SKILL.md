---
name: medical-pdf-translate
description: >-
  Translate an English medical textbook PDF (whole book, chapters, or page ranges) into Vietnamese
  as clean black-and-white PDFs, chapter by chapter, with glossary consistency, translated diagram
  labels and automatic QA. Use when the user asks to translate a medical book/PDF/chapter/pages
  into Vietnamese (e.g. Sherlock's Diseases of the Liver, Handbook of Gastroenterologic Procedures).
---

# Medical PDF Translate

Everything mechanical is scripted: extraction, packs, validation, typesetting, PDF export, QA, resume and merge.
Translation, table grids and review are done by `medical-translator` subagents of Claude Code. No other AI program,
API key or account is needed. **Your job is to run the right command, start the subagents, read the summaries and act on
failures.** Do not translate in the main conversation, read pack files, or hand-write HTML/CSS.

Every command has the same form on Windows (PowerShell or Git Bash), Linux and macOS, from the project folder:
```
.venv/bin/python mpt.py <command> [options]
```
Below, `mpt` is short for `.venv/bin/python mpt.py`; always type the full form. Write every command on one line and do not use shell
variables, `&&`, `tail` or `touch`: Windows PowerShell 5.1 does not have them. Use Read, Grep and Glob to look at files.

## 0. Before the first book on a computer
`.venv/bin/python` missing, or `mpt doctor` does not end with `READY`: follow [SETUP.md](../../../SETUP.md) first.

## 1. Register a book (once per book)
Ask the user for the PDF, copy it to `source_books/`, then:
```
mpt init_book --id <id> --pdf "source_books/<file>.pdf" --title-vi "<tên tiếng Việt>" --glossary glossaries/gastro_vi_glossary.csv --glossary glossaries/hepatology_vi_glossary.csv
```
- Writes `books/<id>/book.json`; chapters come from the PDF outline. No outline: write `chapters` by hand (`chapter`, `title`,
  `start_page`, `end_page`, `pages`; PDF page numbers from 1).
- Glossaries: `gastro`, `hepatology`, `endosonography`, `cardiology` in `glossaries/`; the first one wins on duplicates. For another
  specialty make a new CSV (`source,target,tgt_lng`) and set `"specialty"` in `book.json`.
- Two extractors. `prepare_job` (default): one-column books. `"extractor": "columns"` in `book.json`: publisher layouts (Springer, Wiley,
  Elsevier; one or two columns), settings in `columns_cfg`: `styles` maps `Font|size|colour` to a role, `glyphs` repairs symbol fonts,
  `force_art`, `tab_as_fig`, `breaks`. Copy the settings from the most similar book: `gerd_endo26` and `hepatology_cases22` (Springer),
  `atlas_eus2` (Wiley), `endosono5`, `eus4`, `ercp4` (Elsevier).

## 2. Pilot on one short chapter (first time on a book)
```
mpt book_runner prepare --book <id> --chapters 3
mpt agent_packs make  --book <id> --jobs ch_03
```
Subagents answer the packs (section 3), then:
```
mpt agent_packs merge --book <id> --jobs ch_03
mpt book_runner build --book <id> --chapters 3
```
Read 2–3 pages of `jobs/<id>/ch_03/output.vi.pdf`: headings, a table, a figure. Wrong structure: fix `columns_cfg` (columns) or `profile`
(keys in `DEFAULT_PROFILE` of `prepare_job.py`) in `book.json`, then `prepare --force`. Never edit translations for that.
In `jobs/<id>/ch_XX/prepare_report.json`, `lost_lines` may hold only running heads and copyright lines, and `unknown_styles` no body text.

## 3. Whole book
```
mpt book_runner prepare   --book <id>
mpt agent_packs make      --book <id> --stage tables
mpt agent_packs merge     --book <id>
mpt agent_packs reprepare --book <id>
mpt agent_packs make      --book <id>
mpt agent_packs merge     --book <id>
mpt agent_packs make      --book <id> --stage review
mpt agent_packs merge     --book <id>
mpt agent_packs finish    --book <id>
mpt agent_packs status    --book <id>
```
Between every `make` and `merge`, subagents answer the packs in `jobs/<id>/packs/`: `G_` table grids, `T_` translation, `R_` bilingual review.
Repeat `make` and `merge` of a stage until `make` prints 0 items. The tables stage makes packs only for the `columns` extractor.
`finish` builds the changed chapters and merges the book to `output/<id>/<id>.vi.pdf`.

- Start `medical-translator` agents in the background, 4 packs each, at most 4 agents at a time. The prompt needs only the project folder
  and the pack paths. Never give one pack to two agents.
- Read the plan usage before each wave when the tool exists (`mcp__ccd_session_mgmt__get_usage`): start no new wave above 85% of the 5-hour
  limit or 90% of the weekly one. Tell the user when the limit resets, and continue after that.
- Everything is resumable. After a crash, a limit or a restart of the computer: `status`, then `merge`, then `make` again. Merged packs are
  kept and nothing is translated twice.
- Tell the user to keep the computer awake and Claude open while agents run.

## 4. Fidelity checks (before calling a book finished)
```
mpt audit_source  --book <id>
mpt view_figures  --book <id>
mpt audit_figures --book <id>
mpt check_output  --book <id>
```
- `audit_source` compares the PDF with the extraction, every picture and word. Default extractor: it must print OK for every chapter.
  `columns` books always print BAD, because running heads, publisher badges and split or joined figures count as differences: there, check
  `lost_lines` in every `prepare_report.json` and that every numbered figure and table of the source is in the output.
- "source PDF cut off at right edge" means the text is absent from the PDF itself: it is marked `[…]` in the output, never guessed. Tell the
  user.
- `view_figures` writes contact sheets of all translated figures to `jobs/<id>/figure_view/`: Read every sheet. `--find p0776,p1898` puts
  original and translation side by side; add `--render` to redraw after an override without building the PDF.
- `audit_figures` lists numbers missing in translated figures. Most hits are OCR misreads: compare the two pictures before acting.
- A wrong figure is corrected in `books/<id>/figure_overrides.json` (key = image file name; `drop`, `set`, `add`, `left_all`, `erase_all`;
  format in [known_issues.md](references/known_issues.md)), then `book_runner build` and merge. No retranslation needed.
- `check_output` must print `RESULT: OK` (margins, page numbers, bookmarks, table and figure links).
- `qa_report.json` counts pictures and untranslated items, not picture quality: look at rendered figures and complex tables before
  claiming nothing was lost. Search the output for passages left in English: a paragraph taken for a reference is not translated.
- After an extractor change, `prepare --force` keeps finished work in `tasks/tm.json`; `translate_chunks prefill --book <id> --job ch_XX`
  reuses it and only new text goes into packs.
- Italics after preparing translated chapters again: `italics export --book <id> --parts 4`, subagents write `part_N_vi.tsv`
  (`key<TAB>exact Vietnamese substring`, `-` = none), `italics apply --book <id>`, then build and merge.

## 5. Front matter, contents and index
Chapters alone are not the whole book.
- `columns` books: set `parts`, `front` and `index` in `book.json` as in `ercp4` or `endosono5`; `agent_packs make` prepares front matter, part
  names and index with the chapters, and `finish` merges them.
- Other books: add an `extras` map (`cover`, `contents`, `title`, `copyright`, `contributors`, `prefaces`, `index`, `end`; see `sherlock14`), run
  `extras_extract --book <id>`, have subagents translate into `jobs/<id>/extras/tasks/*_vi*.tsv` (`id<TAB>vi`; `=` keeps the term), then
  `book_runner merge --book <id>`. `extras_report.json` must show 0 untranslated entries and 0 unlocated references.
- Rebuild a chapter before merging after any change: page numbers come from its `anchors.json`.

## 6. When something fails
Look the symptom up in [known_issues.md](references/known_issues.md) first.
- A pack fails its check: send the ids back to the same subagent, or `make` again after `merge`; only missing items are packed.
- `build FAILED`: open `qa_report.json`. `missing` ids: that chunk is incomplete, delete its `_vi.json` and `make` again.
  `untranslated`: items came back in English.
- `… is open in another program`: the user has the PDF open; ask them to close it and run the command again.
- `BROWSER FAILED`: `mpt doctor --quick`; set `MPT_CHROME` to the full path of Chrome or Edge.

## 7. Glossary
After a chapter, skim `jobs/<id>/ch_XX/new_terms_candidates.json` and append only recurring terms whose translation was inconsistent;
later packs pick them up.

Translation rules for the subagents: [translation_rules.md](references/translation_rules.md).
Reply to the user in Vietnamese with chapter progress (`X/41 chương`) and clickable PDF links, plus anything missing, unchecked or cut off in the
source. When a new kind of problem is solved, add a row to `known_issues.md`.
