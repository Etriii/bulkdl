# bulkdl — Interactive & Scalable Bulk Resource Downloader

Install once on your machine, then type `bulkdl` from **any terminal** to launch the interactive CLI dashboard — or run direct subcommands for automation.

## Launch Interactive CLI

```powershell
bulkdl
```

Inside the interactive dashboard:
- **Add a new URL**: asks for the URL, then lets you pick either an existing recipe/adapter **OR launch a local AI CLI provider (`Antigravity CLI`, `Codex CLI`, `Claude Code`, `Gemini CLI`)** to inspect the website, build a reusable JSON recipe (`recipes/*.json`) or custom Python + Playwright click-downloader (`adapters/*.py`), and immediately download or preview.
- **Select a queued URL to manage / download**: run now, run with custom options (override limit, delay, max pages, headed/headless browser, re-download missing files), dry-run, edit settings, open output folder, reset, or remove.
- **Browse all downloads (paginated)**: Next/Previous/Jump page, configurable page size, search, filter by recipe, on-disk status, and 1-click open file/folder.
- **AI Flow Inspector & Recipes/Adapters Manager**: capture live DOM/network/click flow into `prompt.md`, copy/import recipes via clipboard, view source files, or test URL matching.

---

## All CLI Commands

| Command | What it does |
| --- | --- |
| `bulkdl` or `bulkdl ui` | Opens the interactive arrow-key CLI dashboard |
| `bulkdl setup <url> [--provider agy\|codex\|claude\|gemini] [--capture/--no-capture] [--auto]` | Launches a local AI CLI to inspect `<url>` and program a reusable recipe or Python/Playwright click adapter |
| `bulkdl providers` | Shows which local AI CLI providers (`agy`, `codex`, `claude`, `gemini`) are detected on `PATH` |
| `bulkdl download <url> [--limit N] [--out dir] [--recipe name] [--dry-run]` | One-shot: queues `<url>` and downloads up to `N` **NEW** resources (skipping already-downloaded) |
| `bulkdl add <url...> [--file urls.txt] [--limit N] [--out dir] [--recipe auto]` | Adds one or many URLs to the persistent SQLite download queue |
| `bulkdl run [--job-id ID] [--limit N] [--include-completed] [--dry-run] [--headed/--headless]` | Runs queued jobs (skipping already-downloaded items) |
| `bulkdl queue list \| remove <id> \| clear \| retry` | Inspects and manages queued URL jobs |
| `bulkdl history [--page P] [--page-size N] [--recipe name] [--search text]` | Paginated download history from SQLite |
| `bulkdl status` | Shows total downloaded files, disk size, queue summary, recipes, and Python adapters |
| `bulkdl inspect <url> [--http]` | Captures DOM + network + browser clicks into `inspections/.../prompt.md` |
| `bulkdl recipe list \| validate <file> \| import <file> \| schema` | Lists, validates, and imports JSON recipes and Python adapters |
| `bulkdl init` | Initializes `.bulkdl/`, `recipes/`, `adapters/`, `downloads/`, `inspections/` |
