# Medical textbook translation (EN → VI)

- Use the project skill **medical-pdf-translate** (`.claude/skills/medical-pdf-translate/SKILL.md`) for any
  request to translate a book, chapter or page range. It is also exposed to Antigravity/agy via the
  `.agents/skills/medical-pdf-translate` symlink.
- Books: `books/<id>/book.json` (`sherlock14`, `handbook_gastro5`). Work products go to `jobs/` and
  `output/` (git-ignored — copyrighted content, never commit or publish them).
- Python: always `.venv/bin/python` (create with `scripts/setup_env.sh` inside the skill).
- Translation, table grids and review are done by `medical-translator` subagents (`.claude/agents/`, Sonnet) on packs from
  `agent_packs.py`. `agy` (`translate_chunks.py`, `queue_books.py`) is only used when the user asks for it. Do not translate
  by hand in the main conversation.
- Glossaries: `glossaries/hepatology_vi_glossary.csv` (liver/biliary), `glossaries/gastro_vi_glossary.csv`.
- Legacy R&D code from the first pipeline (BabelDOC runs, benchmark) lives in top-level `scripts/`, `prompts/`,
  `benchmark/` and is not used by the skill.
