# bulkdl — Interactive & Scalable Bulk Resource Downloader

Install once on your machine, then type `bulkdl` from **any terminal** to launch the interactive CLI dashboard — or run categorized subcommands for scripting.

## Where Downloads Go
- By default:
  - Inside a workspace folder (containing `.bulkdl/` or `recipes/`): `<workspace>/downloads/<url-slug>/`
  - From anywhere else on your machine: `~/bulkdl-workspace/downloads/<url-slug>/`
- Set your own permanent download folder once:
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

### 3. AI Setup & Recipes
| Command | Description |
| --- | --- |
| `bulkdl setup <url> [--provider agy\|codex\|claude\|gemini]` | Launch a local AI CLI to inspect `<url>` and build a JSON recipe or Python/Playwright click-adapter |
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
