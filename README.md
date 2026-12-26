# bulkdl — Interactive & Scalable Bulk Resource Downloader

Install once on your machine, then type `bulkdl` from **any terminal** to launch the interactive CLI dashboard — or run direct subcommands for automation.

## Launch Interactive CLI

```powershell
bulkdl
```

The interactive dashboard gives you arrow-key navigation with clearly separated sections:
- **Add a new URL** (asks URL, auto-matches or lets you pick a recipe, sets NEW-item limit & output folder, then immediately lets you **Download now**, **Dry-run preview**, or **Add another**)
- **Select a queued URL to manage / download** (run now, run with custom options, dry-run, edit limit/recipe/folder, open folder in Explorer, reset, or remove)
- **Batch-add URLs from a file** and **Run all queued jobs**
- **Browse all downloads (paginated)** with Next/Previous/Jump page controls, search, recipe filter, page size selector, file existence status, and 1-click open file/folder
- **AI Flow Inspector (Zero API Cost)** — inspect any website, copy `prompt.md` to your clipboard for **Codex Plus / Gemini Pro**, then import the resulting recipe JSON straight from your clipboard!
- **Recipes Manager & Workspace Tools** — view/test/import recipes, open folders, and manage Playwright Chromium.

---

## Direct CLI Subcommands (Scripting / Fast Mode)

```powershell
# One-shot download (downloads up to 15 NEW items, skipping already-downloaded)
bulkdl download "https://pixabay.com/sound-effects/search/ai/" --limit 15

# Queue multiple URLs & batch run
bulkdl add "https://pixabay.com/sound-effects/search/ai/" "https://pixabay.com/sound-effects/search/robot/" --limit 20
bulkdl run --dry-run
bulkdl run

# Paginated download history from the command line
bulkdl history --page 1 --page-size 15 --search "ai"

# Capture download flow for Codex Plus / Gemini Pro (no API keys needed)
bulkdl inspect "https://example.com/assets/"
bulkdl recipe import my-site.json
```

---

## Global Workspace Behavior
- When run inside a folder containing `.bulkdl/` or `recipes/`, `bulkdl` uses that local workspace.
- When run from anywhere else on your machine, `bulkdl` automatically uses `~/bulkdl-workspace` (overridable via `BULKDL_HOME`) and auto-seeds starter recipes.
