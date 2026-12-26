# Medical textbook translation (EN → VI)

- **First use on a computer**: if `.venv/bin/python` does not exist, or the user asks to install or set up, follow [SETUP.md](SETUP.md)
  before anything else. The user may not be a programmer: reply in simple Vietnamese and do the technical steps yourself.
- Use the project skill **medical-pdf-translate** (`.claude/skills/medical-pdf-translate/SKILL.md`) for any request to translate a book,
  chapter or page range.
- Commands on every system: `.venv/bin/python mpt.py <command> [options]` from the project folder. On Windows use PowerShell; one command per
  line, no `&&`.
- Translation, table grids and review are done only by `medical-translator` subagents (`.claude/agents/`, Sonnet) on packs from
  `agent_packs`. Claude Code is the only AI needed: no other AI program, API key or account. Do not translate in the main conversation.
- Books: source PDFs in `source_books/`, settings in `books/<id>/book.json`, work in `jobs/`, results in `output/<id>/<id>.vi.pdf`.
- `source_books/`, `jobs/`, `output/` and every PDF are git-ignored: copyrighted content, never commit, upload or publish it.
- Glossaries: `glossaries/*_vi_glossary.csv` (gastro, hepatology, endosonography, cardiology).
- Not used by the skill: `scripts/` and `prompts/` (first experiments; their sample data in `benchmark/` is local only) and `scripts/techbook/` (technical books).
