# First-time setup (instructions for Claude)

Goal: a Windows 10 or 11 computer (64-bit) that can translate medical PDF books with Claude Code Desktop only. Do the steps yourself, tell the
user in simple Vietnamese what happens, and stop only where the user must act.

## 1. Check the folder
The project folder must contain `setup.ps1` and `mpt.py`. A ZIP from GitHub often unpacks into a folder inside a folder: if these files are one
level deeper, ask the user to open that inner folder in Claude Code Desktop and start again there.
Good place: `C:\medbooks`. Avoid OneDrive folders (Desktop and Documents are often synced) and very long paths. If the folder is in OneDrive, advise
the user to move it before setup; a moved folder needs setup again.

## 2. Run setup
Windows (PowerShell tool), timeout 10 minutes:
```
.\setup.ps1
```
If only the Bash tool is available: `powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1`

Linux or macOS: `bash .claude/skills/medical-pdf-translate/scripts/setup_env.sh`

It downloads about 300 MB and installs everything inside the project folder: uv and Python 3.12 (`.tools/`), libraries (`.venv/`). Fonts and the word
list are already in the project. It needs no administrator rights, with one exception: when the Microsoft Visual C++ runtime is missing, Windows
shows a permission window. Tell the user beforehand to choose **Yes** if it appears.

It is safe to run again at any time.

## 3. Check the result
The last line must be `READY`. The test makes a small PDF, extracts it, builds the Vietnamese PDF and checks the text, fonts and figure label. Repeat it with:
```
.venv/bin/python mpt.py doctor
```

| Message | What to do |
|---|---|
| `SETUP FAILED: ... internet connection` | Check the network, proxy or firewall, run setup again |
| `[FAIL] browser` | Install Google Chrome or Microsoft Edge |
| `[FAIL] libraries` with `DLL load failed` | Run setup again and accept the Windows permission window; then restart Windows |
| `[FAIL] free disk space` | Free some space; a large book needs about 1–2 GB |
| `uv.exe was not found` | An antivirus program removed it: ask the user to allow the project folder |
| `[FAIL] end-to-end test` | Read the error, look it up in `.claude/skills/medical-pdf-translate/references/known_issues.md` |

Do not switch off the antivirus program, the firewall or other Windows protection. Do not report success without `READY`.

## 4. Finish
1. Ask the user to start a new session in this folder, so that the skill and the `medical-translator` agent are loaded.
2. Tell the user: put the PDF in `source_books`, then write for example "Dịch cuốn sách trong source_books sang tiếng Việt".
3. Mention: the computer must stay awake (Windows Settings > System > Power & sleep) and Claude must stay open while a book is translated; a large book
   can use up the usage limit of the Claude plan several times, and the work continues after each reset.
