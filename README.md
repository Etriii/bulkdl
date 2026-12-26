# bulkdl — Interactive & Scalable Bulk Resource Downloader

**`bulkdl`** is a local, recipe-driven bulk resource downloader for collecting media and files (audio, sound effects, images, videos, PDFs, archives, and more) from almost any website — **repeatably, politely, and without duplicates**.

Instead of writing throwaway scraping scripts or manually clicking *Download* dozens of times and losing track of what you already saved, `bulkdl` gives you one unified terminal tool that:
- **Downloads `N` *new* items at a time** — tracked in a local SQLite database so re-running a URL later skips everything you already have and paginates forward to grab only fresh files.
- **Handles both simple and complex sites** — uses a fast HTTP/JSON API engine when possible, and falls back to a persistent Playwright Chromium browser for JS-heavy pages, network sniffing, or click-to-download flows.
- **Lets you teach it any new site once** — via lightweight declarative **JSON recipes** or custom **Python/Playwright adapters**, with built-in AI CLI setup (`agy`, `codex`, `claude`, `gemini`) and zero-API-cost flow inspection.
- **Runs interactively or in scripts** — type `bulkdl` from **any terminal** for an arrow-key dashboard, or use categorized CLI subcommands for batch automation.

---

## What Makes `bulkdl` Different

- **True "N New Items" Deduplication (SQLite):** Every downloaded resource is indexed by stable item ID, canonical URL, file path, and SHA-256 hash. Running `bulkdl download <url> -n 20` today and again next week skips the first 20 items and automatically advances through pagination until 20 *new* files are saved.
- **Dual Extraction Engines (HTTP + Persistent Browser):**
  - **HTTP & JSON API Engine (`httpx` + `BeautifulSoup`):** Fast, zero-browser extraction for HTML directories, CSS-selectable listings, and paginated/cursor-based JSON APIs.
  - **Browser Engine (`Playwright` Chromium):** Uses a persistent local browser profile for JS-rendered pages, network-response sniffing, and click-to-download buttons. It **never** tries to bypass CAPTCHAs or anti-bot gates — if a login or human check appears, it pauses gracefully so you can handle it in the visible browser window.
- **Extensible Site Support — Recipes & Custom Adapters:**
  - **JSON Recipes (`recipes/*.json`):** Declarative configs describing CSS selectors, JSON API endpoints, or network regexes, plus pagination, rate limits, and filename templates.
  - **Python Adapters (`adapters/*.py`):** Full `SiteAdapter` classes for sites with tricky modals, infinite scroll, or multi-step flows — automatically plugged into `bulkdl`'s deduplication, queue, and history database.
- **Pre-Flight Feasibility Check & AI-Assisted Setup:**
  - `bulkdl check <url>` gives a fast, plain-English heads-up before you start — warning early about Cloudflare Turnstile, CAPTCHAs, login walls, or JS-only pages.
  - `bulkdl setup <url>` invokes your locally installed AI CLI (`agy`, `codex`, `claude`, or `gemini`) to inspect a site and create + validate a reusable recipe or Python adapter.
  - `bulkdl inspect <url>` captures DOM structure, network traffic, and download clicks into an AI-ready `prompt.md` + `bundle.md` you can paste into any AI chat (no extra API keys needed).
- **Configurable Category & Filter Search Sets:** Define reusable search URL templates (`{query}`, `{query_plus}`, `{query_slug}`, `{raw}`) grouped by category (e.g., sound effect moods or topics) and expand them into queued or immediate batch downloads organized into matching subfolders.
- **Portable Workspace & Safe Maintenance:** One consistent global workspace across all terminals, ZIP export/import of your entire setup (recipes, adapters, filter sets, queue, settings, and optional skip-history), disk verification (`verify --prune-missing`), and a safe built-in uninstaller.

---

## How It Works

1. **Check a URL (optional):** Run `bulkdl check <url>` to verify whether the site supports automated downloading or is gated by anti-bot verification.
2. **Match or Teach the Site:**
   - `bulkdl` automatically matches a custom adapter in `adapters/` or a JSON recipe in `recipes/` (falling back to `generic-media` for direct media links).
   - For an unsupported site, run `bulkdl setup <url>` (using your local AI CLI) or `bulkdl inspect <url>` to create a reusable recipe/adapter once.
3. **Download or Queue:**
   - One-shot download: `bulkdl download <url> -n 10`
   - Batch queue: `bulkdl add <url1> <url2>` → `bulkdl run`
   - Categorized filter searches: `bulkdl filter create ...` → `bulkdl filter queue <name> --run`
4. **Resume Anytime:** Re-run the same URL or job later to pull the next batch of *new* resources without re-downloading existing files.

### Quick Start Examples
```powershell
# Launch the interactive arrow-key dashboard
bulkdl

# Check if a URL is ready for bulk downloading
bulkdl check "https://commons.wikimedia.org/wiki/Special:Search/thunder"

# Preview what would be downloaded without writing files
bulkdl download "https://commons.wikimedia.org/wiki/Special:Search/thunder" -n 5 --dry-run

# Download 10 NEW items (re-run later to fetch the next 10 new items)
bulkdl download "https://commons.wikimedia.org/wiki/Special:Search/thunder" -n 10

# Teach bulkdl a new website using your local AI CLI (agy / codex / claude / gemini)
bulkdl setup "https://example.com/library/audio"

# Create and run a categorized filter search set
bulkdl filter create my-commons `
  --url-template "https://commons.wikimedia.org/wiki/Special:Search/{query}" `
  --category Weather --filters "rain, thunder, wind" --limit 5
bulkdl filter queue my-commons --run
```

### Built-in Starter Recipes
New workspaces are automatically seeded with three starter recipes to work out of the box and serve as templates:
- **`generic-media`** — Fallback HTTP recipe for plain HTML pages/directories linking directly to audio, video, images, PDFs, or archives.
- **`wikimedia-commons-api`** — Fast zero-browser JSON API recipe with cursor pagination for Wikimedia Commons searches.
- **`pixabay-sound-effects`** — Playwright browser recipe template demonstrating persistent sessions, CSS discovery, query-param pagination, and click-to-download flows.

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
  - `.bulkdl/` — SQLite deduplication & queue database (`state.db`), `settings.json`, `filter_sets.json`, and persistent Playwright `browser-profile/`
  - `recipes/` — JSON site recipes
  - `adapters/` — custom Python/Playwright adapters
  - `inspections/` — captured flow bundles (`bundle.md`, `prompt.md`, raw JSON)
  - `downloads/` — default download destination (`<workspace>/downloads/<url-slug>/`)
- **Set your own permanent download folder once:**
  ```powershell
  bulkdl config set --download-dir "D:\Downloads\bulkdl"
  ```
- Or override per URL with `--out <folder>` (or when prompted inside `bulkdl`).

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
| `bulkdl filter list \| show \| create \| add \| remove \| queue \| quick` | Configure reusable category & filter search sets (with `{query}`, `{query_plus}`, `{query_slug}`, `{raw}` URL templates) and batch-queue/download matching filters |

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
| `bulkdl data export [file.zip] [--include-history]` | Export recipes, Python adapters, filter sets, queued URLs, settings, and optional skip-history |
| `bulkdl data import <file.zip> [--overwrite]` | Import a portable setup ZIP into your workspace |
| `bulkdl doctor` | Check Python, Playwright Chromium, SQLite DB, recipes, adapters & AI CLIs |
| `bulkdl init` | Initialize workspace directories |
| `bulkdl uninstall [--keep-files \| --delete-app-data \| --delete-all] [--dry-run] [--yes]` | Uninstall `bulkdl` with options to keep or delete workspace data & downloaded files |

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
