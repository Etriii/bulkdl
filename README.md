# bulkdl — Interactive & Scalable Bulk Resource Downloader

Install once on your machine, then type `bulkdl` from **any terminal** to launch the interactive CLI dashboard — or run categorized subcommands for scripting.

---

## Installation

### Prerequisites
- **Python 3.11+** (ensure `python` and `pip` are on your `PATH`)
- **Git** (for installing directly from GitHub)

### Option A: Install directly from GitHub (recommended)
```powershell
pip install git+https://github.com/Etriii/bulkdl.git
python -m playwright install chromium
```

### Option B: Clone & install in editable (dev) mode
```powershell
git clone https://github.com/Etriii/bulkdl.git
cd bulkdl
pip install -e .
python -m playwright install chromium
```

### Verify Installation
```powershell
bulkdl doctor
```
Then run `bulkdl` from any terminal to open the interactive dashboard, or `bulkdl --help` for all commands.

### Updating to the Latest Version
- If installed directly from GitHub:
  ```powershell
  pip install --upgrade --force-reinstall --no-deps git+https://github.com/Etriii/bulkdl.git
  ```
- If installed in editable mode from a local clone:
  ```powershell
  git pull
  ```

---

## Where Downloads & Workspace Files Go
- **Single global workspace:**
  - `bulkdl` always uses `~/bulkdl-workspace/` from **any folder** on your machine, so your recipes, Python adapters, queue, settings, and download history stay consistent everywhere.
  - Optional override: set the `BULKDL_HOME` environment variable if you intentionally want a separate workspace.
- **Workspace layout:**
  - `.bulkdl/` — SQLite deduplication & queue database (`state.db`), `settings.json`, and browser profile
  - `recipes/` — JSON site recipes
  - `adapters/` — custom Python/Playwright adapters
  - `inspections/` — captured flow bundles & AI prompts
  - `downloads/` — default download destination (`<workspace>/downloads/<url-slug>/`)
- **Set your own permanent download folder once:**
  ```powershell
  bulkdl config set --download-dir "D:\Downloads\bulkdl"
  ```
- Or override per URL with `--out <folder>` (or when prompted inside `bulkdl`).

---

## Uninstallation

`bulkdl` includes a built-in uninstaller in **both the CLI and the interactive TUI** with explicit choices to **keep all files**, **keep downloaded files only**, or **delete everything**.

### Interactive CLI prompt (lets you choose keep vs. delete)
```powershell
bulkdl uninstall
```

### Direct CLI flags
```powershell
# 1. Uninstall bulkdl only — KEEP all downloaded files, recipes, adapters & history
bulkdl uninstall --keep-files

# 2. Uninstall bulkdl & delete workspace data (.bulkdl, recipes, adapters, inspections) — KEEP downloaded files
bulkdl uninstall --delete-app-data

# 3. Uninstall bulkdl & DELETE ALL workspace data AND downloaded files
bulkdl uninstall --delete-all

# Preview what would be deleted or kept without making any changes
bulkdl uninstall --delete-all --dry-run

# Skip confirmation prompt (for scripts)
bulkdl uninstall --keep-files --yes
```

### From the Interactive TUI
Run `bulkdl` → **Workspace folders, Playwright setup, maintenance & uninstall** → **Uninstall bulkdl (keep files or delete all data)**.

> **Safety notes:**
> - If you installed in editable mode (`pip install -e .`), your local Git source repository is **never** deleted automatically; `bulkdl uninstall` prints its path in case you want to remove it manually.
> - Shared OS folders (such as your home directory or `~/Downloads`) are never wiped; in `--delete-all` mode, only `bulkdl`'s workspace folders and individually tracked downloaded files are removed.

### Manual fallback
```powershell
# Uninstall package only (keeps all files)
pip uninstall bulkdl

# Optionally remove the default workspace folder afterward
Remove-Item -Recurse -Force "$HOME\bulkdl-workspace"
```

---

## Categorized CLI Commands (`bulkdl --help`)

### 1. Interactive
| Command | Description |
| --- | --- |
| `bulkdl` or `bulkdl ui` | Launch the interactive arrow-key CLI dashboard |

### 2. Downloading & Queue
| Command | Description |
| --- | --- |
| `bulkdl download <url> [-n N] [-o dir] [--dry-run]` | One-shot: download up to `N` **NEW** resources (skipping already-downloaded) |
| `bulkdl add <urls...> [--file urls.txt] [-n N] [-o dir]` | Queue one or many URLs for batch downloading |
| `bulkdl run [--job-id ID] [-n N] [--include-completed] [--dry-run]` | Run queued jobs (skips already-downloaded items) |
| `bulkdl queue list \| edit <id> \| remove <id> \| clear \| retry` | Manage queued URLs |
| `bulkdl filter list \| show \| create \| add \| remove \| queue \| quick` | Configure reusable category & filter search sets (with `{query}`, `{query_plus}`, `{query_slug}` URL templates) and batch-queue/download matching filters |

### 3. AI Setup & Recipes
| Command | Description |
| --- | --- |
| `bulkdl check <url>` | Pre-flight heads-up: check in plain English if a URL supports automated downloading (warns about Turnstile, CAPTCHAs, login walls, or JS-only pages before you start) |
| `bulkdl setup <url> [--provider agy\|codex\|claude\|gemini]` | Launch a local AI CLI to inspect `<url>` and build a JSON recipe or Python/Playwright click-adapter (runs pre-flight check first) |
| `bulkdl inspect <url> [--http]` | Capture DOM + network + browser clicks into `prompt.md` + `bundle.md` |
| `bulkdl providers` | List detected local AI CLI providers on `PATH` |
| `bulkdl recipe list \| validate \| import \| test <url> \| remove \| schema` | Manage JSON recipes & custom Python adapters |

### 4. Library & History
| Command | Description |
| --- | --- |
| `bulkdl history [--page P] [--page-size N] [--recipe R] [--search S]` | Paginated download history from SQLite |
| `bulkdl verify [--prune-missing]` | Check recorded files on disk; optionally prune deleted files to re-download |
| `bulkdl open [downloads\|recipes\|adapters\|inspections\|workspace]` | Open folder in File Explorer |
| `bulkdl status` | Show download destination, storage used, queue counts, recipes & adapters |

### 5. Setup Data & Settings
| Command | Description |
| --- | --- |
| `bulkdl config show \| set \| reset` | Configure default download folder, default limit, default AI provider, delay |
| `bulkdl data export [file.zip] [--include-history]` | Export recipes, Python adapters, queued URLs, settings, and optional skip-history |
| `bulkdl data import <file.zip> [--overwrite]` | Import a portable setup ZIP into your workspace |
| `bulkdl doctor` | Check Python, Playwright Chromium, SQLite DB, recipes, adapters & AI CLIs |
| `bulkdl init` | Initialize workspace directories |
| `bulkdl uninstall [--keep-files \| --delete-app-data \| --delete-all] [--dry-run] [--yes]` | Uninstall `bulkdl` with options to keep or delete workspace data & downloaded files |
