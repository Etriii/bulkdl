"""AI CLI provider detection and execution (Codex CLI, Claude Code, Antigravity CLI, Gemini CLI).

Lets the user pick a locally installed subscription AI CLI during URL creation to research the site,
inspect APIs or browser click flows, and build a reusable JSON recipe (`recipes/*.json`) or
custom Python/Playwright adapter (`adapters/*.py`).
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from bulkdl.adapters import ADAPTER_CONTRACT_DOC
from bulkdl.config import WorkspacePaths
from bulkdl.recipes import recipe_json_schema
from bulkdl.utils import url_to_slug


@dataclass(frozen=True)
class CliProvider:
    key: str
    display_name: str
    binary: str
    executable_path: Optional[str]
    supports_interactive: bool = True
    supports_print: bool = True

    @property
    def installed(self) -> bool:
        return self.executable_path is not None


PROVIDER_SPECS: list[tuple[str, str, str]] = [
    ("agy", "Antigravity CLI (agy)", "agy"),
    ("codex", "OpenAI Codex CLI (codex)", "codex"),
    ("claude", "Claude Code CLI (claude)", "claude"),
    ("gemini", "Gemini CLI (gemini)", "gemini"),
]


def _find_binary(binary: str) -> Optional[str]:
    resolved = shutil.which(binary)
    if resolved:
        return resolved
    # Fallback for Windows AppExecutionAlias / protected PATH entries where shutil.which returns None
    try:
        proc = subprocess.run(["where.exe", binary], capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                candidate = line.strip()
                if candidate:
                    return candidate
    except Exception:
        pass
    return None


def detect_providers() -> list[CliProvider]:
    """Detect which supported AI CLI providers are available on PATH."""
    found: list[CliProvider] = []
    for key, display_name, binary in PROVIDER_SPECS:
        resolved = _find_binary(binary)
        found.append(
            CliProvider(
                key=key,
                display_name=display_name,
                binary=binary,
                executable_path=resolved,
            )
        )
    return found


def get_provider(key: str) -> Optional[CliProvider]:
    key_lower = key.strip().lower()
    aliases = {
        "antigravity": "agy",
        "agy": "agy",
        "codex": "codex",
        "openai": "codex",
        "claude": "claude",
        "claude-code": "claude",
        "gemini": "gemini",
    }
    normalized = aliases.get(key_lower, key_lower)
    for p in detect_providers():
        if p.key == normalized:
            return p
    return None


def build_agent_setup_prompt(
    *,
    url: str,
    paths: WorkspacePaths,
    inspection_bundle_path: Optional[Path] = None,
    suggested_name: Optional[str] = None,
) -> str:
    """Build a thorough setup task prompt for Codex / Claude / Antigravity CLI."""
    slug = suggested_name or url_to_slug(url, max_len=36)
    recipe_target = paths.recipes_dir / f"{slug}.json"
    adapter_target = paths.adapters_dir / f"{slug.replace('-', '_')}.py"

    inspection_note = (
        f"- A live inspection bundle was already captured at: `{inspection_bundle_path}` (read it first!)."
        if inspection_bundle_path and inspection_bundle_path.exists()
        else "- No pre-capture was run yet; feel free to inspect the site with Python `httpx` or Playwright (headed Chromium) to discover its real download flow."
    )

    return f"""You are setting up a reusable, scalable resource downloader in `bulkdl` for this URL path:
URL: {url}

Workspace paths:
- Workspace root: `{paths.root}`
- JSON Recipes folder: `{paths.recipes_dir}`
- Custom Python Adapters folder: `{paths.adapters_dir}`
- Browser persistent profile: `{paths.browser_profile_dir}`
{inspection_note}

Your goal:
Investigate how resources on `{url}` are listed, paginated, and downloaded, then implement a clean, reusable downloader so `bulkdl` can download N new items at a time while skipping already-downloaded items.

Choose the BEST approach for this website:

### Option A — Declarative JSON Recipe (preferred when clean HTML, JSON API, or simple CSS click works)
Create or update `{recipe_target}` matching the `bulkdl` Recipe schema (you can also check `bulkdl recipe schema`).
Validate it with:
`bulkdl recipe validate "{recipe_target}"`

### Option B — Custom Python + Playwright Adapter (use when no public API exists, or when the site needs real browser clicking, dynamic JS loading, modals, scrolling, or network response interception)
Create `{adapter_target}` implementing `SiteAdapter`:
{ADAPTER_CONTRACT_DOC}

Requirements & Rules:
1. Extract a **stable unique `item_id`** per resource so `bulkdl` accurately skips already-downloaded items across runs.
2. Support **pagination** (next button, query param like `?pagi=2`, infinite scroll, or API cursor) so `--limit N` downloads up to N *new* resources even if the first page is already downloaded.
3. Use polite rate-limiting delays between downloads (use `ctx.sleep_with_browser(page, delay)` when Playwright is open instead of raw `time.sleep()`).
4. **Never attempt to solve or bypass CAPTCHAs, Cloudflare Turnstile, or anti-bot challenges.** If a human verification or login gate appears in Playwright, run headed (`headless=False`) with the persistent profile `{paths.browser_profile_dir}` and pause with `ctx.wait_for_user(page, "...")` — **NEVER call raw `input()` directly while a Playwright browser is open**, because blocking Python's main thread stalls Playwright's driver pipe and freezes new browser tabs/pages on Windows.
5. Before finishing, test your solution with a safe dry run:
   `bulkdl download "{url}" --recipe "{slug}" --limit 3 --dry-run`
   (or test a 1-item real download if appropriate) and confirm it discovers items cleanly without errors.

Compact Recipe JSON Schema (if choosing Option A):
```json
{recipe_json_schema()}
```
"""


def build_provider_command(
    provider: CliProvider,
    prompt_file: Path,
    *,
    workspace_root: Path,
    interactive: bool = True,
) -> list[str]:
    """Construct the exact CLI command to invoke the selected AI CLI provider."""
    exe = provider.executable_path or provider.binary
    short_prompt = (
        f"Read the full setup instructions in {prompt_file} and implement + verify the bulkdl downloader for the target URL."
    )

    if provider.key == "agy":
        if interactive:
            return [exe, "-i", short_prompt]
        return [exe, "-p", short_prompt, "--mode", "accept-edits"]

    if provider.key == "claude":
        if interactive:
            return [exe, short_prompt]
        return [exe, "-p", short_prompt]

    if provider.key == "codex":
        if interactive:
            return [exe, "-C", str(workspace_root), short_prompt]
        return [exe, "exec", "-C", str(workspace_root), short_prompt]

    if provider.key == "gemini":
        if interactive:
            return [exe, "-i", short_prompt]
        return [exe, "-p", short_prompt]

    return [exe, short_prompt]


def run_provider_setup(
    provider: CliProvider,
    *,
    url: str,
    paths: WorkspacePaths,
    inspection_bundle_path: Optional[Path] = None,
    suggested_name: Optional[str] = None,
    interactive: bool = True,
) -> tuple[int, Path, list[str]]:
    """Write the agent brief to `inspections/` and launch the chosen AI CLI provider."""
    slug = suggested_name or url_to_slug(url, max_len=36)
    brief_dir = paths.inspections_dir / f"agent_setup_{slug}"
    brief_dir.mkdir(parents=True, exist_ok=True)
    prompt_file = brief_dir / "setup_task.md"

    prompt_text = build_agent_setup_prompt(
        url=url,
        paths=paths,
        inspection_bundle_path=inspection_bundle_path,
        suggested_name=slug,
    )
    prompt_file.write_text(prompt_text, encoding="utf-8")

    cmd = build_provider_command(
        provider,
        prompt_file,
        workspace_root=paths.root,
        interactive=interactive,
    )
    completed = subprocess.run(cmd, cwd=str(paths.root))
    return completed.returncode, prompt_file, cmd
