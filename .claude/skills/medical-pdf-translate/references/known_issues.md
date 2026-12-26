# Known issues (from translating Sherlock 14e, 2819 pages)

Read the matching row when a problem shows up or before changing a script. "Handled" = the scripts already do it.

## Completeness
| Symptom | Cause | What to do |
|---|---|---|
| A body paragraph stays in English although QA says OK | It contains "et al" and was taken for a reference | Tightened in `is_citation` (`prepare_columns.py`); still search the output for long English passages |
| A short heading in capitals (TIMING, TUMORS) stays in English | Up to 6 capitals look like an abbreviation | Add the word to `SHORT_WORDS` in `prepare_job.py`, prepare again |
| Book looks finished but has no contents, prefaces, contributors or index | Chapters come from the PDF outline; the rest is not a chapter | Set `extras` in `book.json` (SKILL.md section 5). Never report a book complete without it |
| Text ends in `[…]` in wide tables | The source PDF itself is cut off at the right edge (about 15 tables) | Cannot be recovered from this PDF. Do not guess. Tell the user; only a complete EPUB/PDF restores it |
| Numbers look inconsistent (p. 90: 4.57% with range 4.91–4.96%) | Error in the original | Keep as printed, tell the user |
| QA says OK but a figure is damaged | `qa_report.json` counts pictures, it does not look at them | View every labelled figure with `view_figures.py` |
| Gene, species or journal names upright instead of italic | The PDF slants glyphs artificially; font flags do not show it | Handled: `italics.py` finds slanted glyphs, `prepare_job.py` marks them `<em>`. Books prepared before this: SKILL.md section 4 |

| Captions or sentences visible on the page but missing from MuPDF text | Broken ActualText tags (PDF Shaper files) | Handled: `TEXT_IGNORE_ACTUALTEXT` in `prepare_columns.py`; checked against `pdftotext` |
| `>` read as `.`, `<` as `,`, `=` as `5`, `≥` as `$` | Elsevier MathematicalPi fonts | `glyphs` map in `book.json`; render the glyphs before mapping a new font |
| One sentence broken into many one-word paragraphs | Wide word gaps in justified lines | Handled by `whole_rows`; count paragraphs that start in lower case after every extractor change |

## Figures (`build_job.py`)
| Symptom | What to do |
|---|---|
| English left under or beside the Vietnamese label | `erase_all: true`, or `set` the label with a larger `bbox` |
| OCR joined several labels, or read noise as a label | `drop` the bad label, `add` the right ones with `bbox` |
| Lines, arrows or coloured boxes erased with the text | Handled by `graphics_mask`; if it returns, compare all figures after changing it |
| Bullets covered or list lines shifted | `left_all: true` |
| Flow chart text too long for its box | Shorter wording in `set`, or `lines` with the pipe character as line break |
| `audit_figures.py` lists missing numbers | Usually OCR misreads; compare with `view_figures.py --find` before editing |

`books/<id>/figure_overrides.json` (coordinates are pixels of the picture in `images_orig`):
```json
{"img_p0776_x11612.jpeg": {
  "drop": ["exact OCR text"],
  "set": {"exact OCR text": "nhãn", "other text": {"vi": "nhãn", "bbox": [460, 942, 614, 968]}},
  "add": [{"vi": "Hơi mất | cân đối", "bbox": [1180, 874, 1270, 914], "lines": 2, "left": true}],
  "left_all": true, "erase_all": true}}
```
Changing the renderer affects every figure: one fix broke three others. Prefer an override for a single figure. After a renderer
change, look at all figures again.

## Translation
| Symptom | What to do |
|---|---|
| Subagent stopped or app closed midway | Finished files are kept. Merge them, `agent_packs make` again, only the rest is redone |
| Same term translated two ways between chapters | Add it to the glossary first, then correct the affected `_vi.json` and `tasks/tm.json` together, otherwise prefill brings the old wording back |
| "acinus" became "nang gan" (means hepatic cyst) | In the glossary: keep "acinus" |
| Sentences broken across pages or columns | Handled by `prepare_job.py`; `audit_source.py` checks for lost words |

| Prefill leaves a chunk untranslated although every item is in `tm.json` | Handled: prefill accepts approved translations that the automatic filter would reject |
| Subagents overwrite each other's helper script | They share one scratch folder: give every subagent its own file names |

## Layout and merge
| Symptom | What to do |
|---|---|
| User wants another font size | Edit `resources/print_template.css`, then `book_runner build`, merge, `check_output`. Body is 12pt; references 8.2pt and tables with 7 or more columns 7.4pt stay small so they fit |
| Bullets missing in lists outside boxes | Handled in `print_template.css`. After any CSS change compare character counts of the old and new PDFs and look at each kind of difference; repeated table headers at page breaks are normal |
| Contents or index point to wrong pages | Chapters were rebuilt after the last merge: merge again. Page numbers come from `anchors.json` |
| Index page off by one | Expected for some terms: the index follows the original's page, located by block. About 91% exact or ±1 in a sample of 441 |
| Merge takes minutes | Look-ups must stay binary search (`Locator`); a linear scan took over 110 s instead of 30 s |

## Windows
| Symptom | What to do |
|---|---|
| `DLL load failed` for onnxruntime, cv2 or pymupdf | Visual C++ runtime missing: run `setup.ps1` again and let the user accept the Windows prompt |
| `.venv/bin/python` not found although `.venv` exists | The project folder was moved or copied: delete `.venv` and run `setup.ps1` again |
| `… is open in another program` | The PDF is open in a viewer: close it and repeat the command |
| Builds are slow or files disappear | Folder synced by OneDrive or scanned by an antivirus: move the project to `C:\medbooks` |
| Vietnamese shown as `?` in the terminal | Display only; files are UTF-8. Start scripts through `mpt.py`, which turns on UTF-8 |

## Reporting to the user
- Say what was checked and what was not. "Nothing lost" was claimed too early twice (damaged figures, missing front matter).
- The book is copyrighted: keep `jobs/`, `output/` and the source PDF out of git and off the web.

## Lỗi trích xuất đã có cơ chế xử lý
- Cột chữ bị đan xen khi trang ít chữ: `prepare_columns.recentre` tự dò lại khe giữa hai cột; xem `wide_lines` trong `prepare_report.json`.
- Hai ô bảng dính nhau trong một dòng: `unglue` tách theo mép trái của cột kế tiếp; xem `unglued` trong báo cáo.
- Danh sách nhiều dòng bị gộp thành một đoạn: khai báo `columns_cfg.breaks` theo trang trong `book.json`.
- Tiêu đề nằm trong lưu đồ bị nhận thành đề mục: khai báo `columns_cfg.force_art`.
- Nhãn màu trên ảnh siêu âm: `tinted_ink`/`erase_tinted` trong `build_job.py`, chỉ áp dụng cho nền tối.
- Rà soát quá nhanh: gói `R_NNN` phải có danh sách `hard` kèm chi tiết đã đối chiếu, `check` từ chối nếu thiếu.
