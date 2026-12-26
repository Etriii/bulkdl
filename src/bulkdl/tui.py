"""Interactive Rich + Questionary CLI dashboard for bulkdl."""

from __future__ import annotations

import gc
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import questionary
from questionary import Choice, Separator, Style
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from bulkdl.adapters import load_all_adapters, match_adapter_for_url
from bulkdl.config import WorkspacePaths, get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.filters import (
    FilterSet,
    add_terms_to_filter_set,
    expand_filter_set,
    load_filter_store,
    parse_categorized_filter_lines,
    parse_filter_terms,
    remove_from_filter_set,
    save_filter_store,
    validate_url_template,
)
from bulkdl.inspector import inspect_browser, inspect_http, save_inspection_artifacts
from bulkdl.models import DownloadRecord, JobRecord, Recipe
from bulkdl.portability import default_export_path, export_setup_bundle, import_setup_bundle
from bulkdl.preflight import check_url_feasibility
from bulkdl.providers import CliProvider, detect_providers, run_provider_setup
from bulkdl.recipes import (
    RecipeError,
    load_all_recipes,
    load_recipe_file,
    match_recipe_for_url,
    save_recipe,
)
from bulkdl.runner import JobRunner
from bulkdl.settings import UserSettings, load_settings, resolve_downloads_root, save_settings
from bulkdl.uninstall import UninstallMode, build_uninstall_plan, execute_uninstall
from bulkdl.utils import format_bytes, url_to_slug

console = Console()

MENU_STYLE = Style(
    [
        ("qmark", "fg:#00d7ff bold"),
        ("question", "fg:#ffffff bold"),
        ("answer", "fg:#00ffaf bold"),
        ("pointer", "fg:#00d7ff bold"),
        ("highlighted", "fg:#00d7ff bold"),
        ("selected", "fg:#00ffaf bold"),
        ("separator", "fg:#6c7086"),
        ("instruction", "fg:#89b4fa"),
        ("text", "fg:#cdd6f4"),
        ("disabled", "fg:#585b70 italic"),
    ]
)

STATUS_BADGE = {
    "pending": "[cyan]PENDING[/cyan]",
    "running": "[blue]RUNNING[/blue]",
    "partial": "[yellow]PARTIAL[/yellow]",
    "completed": "[green]DONE[/green]",
    "failed": "[red]FAILED[/red]",
}


def _ask_select(message: str, choices: list) -> Optional[str]:
    try:
        return questionary.select(
            message,
            choices=choices,
            style=MENU_STYLE,
            qmark="❯",
            pointer="▸",
            instruction="(↑/↓ arrows, Enter to select, Ctrl+C to go back)",
        ).ask()
    except KeyboardInterrupt:
        return None


def _ask_text(message: str, default: str = "", validate=None) -> Optional[str]:
    try:
        return questionary.text(
            message,
            default=default,
            validate=validate,
            style=MENU_STYLE,
            qmark="❯",
        ).ask()
    except KeyboardInterrupt:
        return None


def _ask_confirm(message: str, default: bool = False) -> bool:
    try:
        ans = questionary.confirm(message, default=default, style=MENU_STYLE, qmark="❯").ask()
        return bool(ans)
    except KeyboardInterrupt:
        return False


def _ask_checkbox(message: str, choices: list) -> Optional[list[str]]:
    try:
        return questionary.checkbox(
            message,
            choices=choices,
            style=MENU_STYLE,
            qmark="❯",
            pointer="▸",
            instruction="(↑/↓ arrows, Space to toggle, 'a' all, Enter to confirm)",
        ).ask()
    except KeyboardInterrupt:
        return None


def _pause(message: str = "Press Enter to continue...") -> None:
    console.print()
    try:
        input(f"  {message}")
    except (EOFError, KeyboardInterrupt):
        pass


def _open_in_os(path: Path) -> None:
    target = path.resolve()
    if not target.exists():
        target.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        console.print(f"  [green]Opened:[/green] {target}")
    except Exception as exc:
        console.print(f"  [red]Could not open {target}:[/red] {exc}")


def _copy_to_clipboard(text: str) -> bool:
    try:
        if sys.platform.startswith("win"):
            subprocess.run(["clip"], input=text.encode("utf-16-le"), check=True)
            return True
        if sys.platform == "darwin":
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            return True
        subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode("utf-8"), check=True)
        return True
    except Exception:
        return False


def _read_from_clipboard() -> Optional[str]:
    try:
        if sys.platform.startswith("win"):
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-Clipboard -Raw"],
                capture_output=True,
                text=True,
                check=True,
            )
            return proc.stdout
        if sys.platform == "darwin":
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, check=True)
            return proc.stdout
        proc = subprocess.run(["xclip", "-selection", "clipboard", "-o"], capture_output=True, text=True, check=True)
        return proc.stdout
    except Exception:
        return None


def _parse_optional_int(raw: str) -> Optional[int]:
    cleaned = raw.strip()
    if not cleaned:
        return None
    val = int(cleaned)
    return val if val > 0 else None


def _validate_url(value: str) -> bool | str:
    v = value.strip()
    if v.startswith(("http://", "https://")) and len(v) > 10:
        return True
    return "Enter a valid URL starting with http:// or https://"


def _validate_optional_pos_int(value: str) -> bool | str:
    v = value.strip()
    if not v:
        return True
    if v.isdigit() and int(v) > 0:
        return True
    return "Enter a positive integer, or leave blank for no limit"


class InteractiveCLI:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.paths: WorkspacePaths = get_workspace_paths(root)
        self.paths.ensure_dirs(seed_recipes=True)
        self.db = StateDB(self.paths.db_path)
        self.runner = JobRunner(self.paths, self.db)

    def render_header(self, section: str = "Main Dashboard") -> None:
        console.clear()
        stats = self.db.summary_stats()
        recipes = load_all_recipes(self.paths.recipes_dir)
        adapters = load_all_adapters(self.paths.adapters_dir)
        settings = load_settings(self.paths.state_dir)
        dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)

        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_row(
            f"[bold cyan]Downloads[/bold cyan]\n[white]{stats['downloads_count']}[/white] files ({format_bytes(stats['downloads_bytes'])})",
            f"[bold cyan]Queue[/bold cyan]\n[cyan]{stats['jobs_pending']}[/cyan] pending • [green]{stats['jobs_completed']}[/green] done • [red]{stats['jobs_failed']}[/red] failed",
            f"[bold cyan]Recipes / Adapters[/bold cyan]\n[white]{len(recipes)}[/white] JSON • [white]{len(adapters)}[/white] Python",
            f"[bold cyan]Saves To[/bold cyan]\n[dim]{dl_root}[/dim]",
        )

        title_text = Text.assemble(
            (" BULKDL ", "bold black on bright_cyan"),
            ("  Scalable Resource Downloader  ", "bold white"),
            (f"•  {section} ", "bold cyan"),
        )
        console.print(Panel(grid, title=title_text, border_style="bright_cyan", box=box.ROUNDED, padding=(0, 2)))
        console.print()

    def run(self) -> None:
        while True:
            self.render_header("Main Dashboard")
            stats = self.db.summary_stats()
            pending_badge = f" ({stats['jobs_pending'] + stats['jobs_partial']} ready)" if (stats["jobs_pending"] + stats["jobs_partial"]) else ""

            choice = _ask_select(
                "Choose an action:",
                [
                    Separator("── DOWNLOADS & QUEUE ──────────────────────────────────────"),
                    Choice("➕  Add a new URL (and download or queue it)", value="add_url"),
                    Choice("🏷   Configurable Filter Searches (categories, batch filter queue & run)", value="filter_searches"),
                    Choice(f"🎯  Select a queued URL to manage / download ({stats['jobs_total']} total)", value="manage_queue"),
                    Choice(f"🚀  Run all queued jobs{pending_badge}", value="run_all"),
                    Choice("📥  Batch-add URLs from a text file", value="add_file"),
                    Separator("── LIBRARY & HISTORY ──────────────────────────────────────"),
                    Choice(f"📜  Browse all downloads — paginated ({stats['downloads_count']} files)", value="browse_downloads"),
                    Choice("🩺  Verify downloaded files on disk (find missing / pruned)", value="verify_files"),
                    Separator("── AI FLOW & RECIPES ──────────────────────────────────────"),
                    Choice("🔎  Check if a URL can be bulk-downloaded (pre-flight heads-up)", value="check_url"),
                    Choice("🤖  Setup a URL with AI CLI (Antigravity / Codex / Claude)", value="ai_setup"),
                    Choice("🧠  Inspect a site's download flow (capture prompt.md)", value="inspect"),
                    Choice("🧩  Recipes & Adapters manager (view, import, clipboard)", value="recipes"),
                    Separator("── SETUP DATA, SETTINGS & CONTROLS ────────────────────────"),
                    Choice("📦  Export / Import setup data (recipes, adapters, queue, settings)", value="portability"),
                    Choice("⚙   Settings (default download folder, limit, AI provider)", value="settings"),
                    Choice("🛠   Workspace folders, Playwright setup, maintenance & uninstall", value="tools"),
                    Choice("🚪  Exit bulkdl", value="exit"),
                ],
            )

            if choice in (None, "exit"):
                console.print("\n[cyan]Goodbye! Happy downloading.[/cyan]\n")
                return
            elif choice == "add_url":
                self.flow_add_url()
            elif choice == "filter_searches":
                self.flow_filter_searches()
            elif choice == "manage_queue":
                self.flow_manage_queue()
            elif choice == "run_all":
                self.flow_run_all()
            elif choice == "add_file":
                self.flow_add_from_file()
            elif choice == "browse_downloads":
                self.flow_browse_downloads()
            elif choice == "verify_files":
                self.flow_verify_files()
            elif choice == "check_url":
                self.flow_check_url()
            elif choice == "ai_setup":
                self.flow_ai_setup()
            elif choice == "inspect":
                self.flow_inspect_site()
            elif choice == "recipes":
                self.flow_recipes_manager()
            elif choice == "portability":
                self.flow_portability()
            elif choice == "settings":
                self.flow_settings()
            elif choice == "tools":
                if self.flow_tools_menu():
                    return

    def _run_preflight_gate(
        self,
        url: str,
        *,
        matched_name: Optional[str] = None,
        matched_headers: Optional[dict[str, str]] = None,
    ) -> bool:
        """Check URL feasibility and warn the user in plain English before proceeding.

        Returns True to continue, False if the user chooses to stop.
        """
        from bulkdl.cli import _render_preflight_panel

        console.print("\n  [cyan]Checking if this URL supports automated downloading...[/cyan]")
        report = check_url_feasibility(url, matched_handler=matched_name, extra_headers=matched_headers)
        console.print()
        console.print(_render_preflight_panel(report))
        console.print()

        if report.verdict == "ready":
            return True
        if report.verdict == "caution":
            return _ask_confirm("Continue with this URL?", default=True)
        return _ask_confirm(
            "This site looks blocked or unreachable for automated downloading. Continue anyway?",
            default=False,
        )

    def flow_check_url(self) -> None:
        self.render_header("Pre-Flight URL Check")
        url = _ask_text("Enter URL to check before setting up or downloading:", validate=_validate_url)
        if not url:
            return
        url = url.strip()
        matched_name: Optional[str] = None
        matched_headers: Optional[dict[str, str]] = None
        try:
            _, matched = self.runner.resolve_handler(url)
            matched_name = matched.name
            matched_headers = getattr(matched, "headers", None)
        except RecipeError:
            matched_name = None

        from bulkdl.cli import _render_preflight_panel

        console.print(f"\n  [cyan]Checking[/cyan] {url}...")
        report = check_url_feasibility(url, matched_handler=matched_name, extra_headers=matched_headers)
        console.print()
        console.print(_render_preflight_panel(report))
        _pause()

    # ------------------------------------------------------------------
    # 1. Add New URL + Immediate Action Picker
    # ------------------------------------------------------------------
    def flow_add_url(self) -> None:
        while True:
            self.render_header("Add New URL")
            url = _ask_text("Enter URL path to download from (e.g. https://pixabay.com/sound-effects/search/ai/):", validate=_validate_url)
            if not url:
                return
            url = url.strip()

            recipes = load_all_recipes(self.paths.recipes_dir)
            adapters = load_all_adapters(self.paths.adapters_dir)
            matched_adapter = match_adapter_for_url(url, adapters)
            matched_name: Optional[str] = None
            matched_headers: Optional[dict[str, str]] = None
            if matched_adapter is not None:
                matched_name = matched_adapter.name
                auto_label = f"Auto-detect (matched Python adapter: {matched_adapter.name})"
            else:
                try:
                    auto_recipe = match_recipe_for_url(url, recipes)
                    matched_name = auto_recipe.name
                    matched_headers = auto_recipe.headers
                    auto_label = f"Auto-detect (matched recipe: {auto_recipe.name} [{auto_recipe.mode}])"
                except RecipeError:
                    auto_label = "Auto-detect (no dedicated recipe yet)"

            if not self._run_preflight_gate(url, matched_name=matched_name, matched_headers=matched_headers):
                return

            recipe_choices = [
                Choice("🤖 Let an AI CLI set up / program the downloader (Antigravity / Codex / Claude)", value="__ai_setup__"),
                Separator("── EXISTING RECIPES & ADAPTERS ────────────────────────────"),
                Choice(auto_label, value="auto"),
            ]
            for name, (adp, _) in sorted(adapters.items()):
                recipe_choices.append(Choice(f"[Python] {name}  — {adp.description[:50]}", value=name))
            for name, (rec, _) in sorted(recipes.items()):
                recipe_choices.append(Choice(f"[Recipe] {name}  ({rec.mode} / {rec.discovery_type})", value=name))

            selected_recipe = _ask_select("How should bulkdl download from this URL?", recipe_choices)
            if selected_recipe is None:
                return

            if selected_recipe == "__ai_setup__":
                built_name = self._run_ai_provider_setup_for_url(url)
                selected_recipe = built_name or "auto"
                recipes = load_all_recipes(self.paths.recipes_dir)
                adapters = load_all_adapters(self.paths.adapters_dir)
                if selected_recipe == "auto":
                    ma = match_adapter_for_url(url, adapters)
                    if ma is not None:
                        auto_label = f"Auto-detect (matched Python adapter: {ma.name})"
                    else:
                        try:
                            ar = match_recipe_for_url(url, recipes)
                            auto_label = f"Auto-detect (matched recipe: {ar.name} [{ar.mode}])"
                        except RecipeError:
                            pass

            settings = load_settings(self.paths.state_dir)
            default_lim_str = str(settings.default_limit) if settings.default_limit is not None else ""
            limit_raw = _ask_text(
                "How many NEW resources to download? (already-downloaded are skipped; blank = all):",
                default=default_lim_str,
                validate=_validate_optional_pos_int,
            )
            if limit_raw is None:
                return
            limit_count = _parse_optional_int(limit_raw)

            dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)
            default_out = str((dl_root / url_to_slug(url)).resolve())
            out_raw = _ask_text("Output folder:", default=default_out)
            if out_raw is None:
                return
            out_dir = str(Path(out_raw.strip() or default_out).expanduser().resolve())

            job, created = self.db.add_job(
                url=url,
                output_dir=out_dir,
                limit_count=limit_count,
                recipe_name=None if selected_recipe == "auto" else selected_recipe,
            )

            console.print()
            console.print(
                Panel.fit(
                    f"[bold green]{'Added new job' if created else 'Updated existing queued job'} #{job.id}[/bold green]\n"
                    f"[bold]URL:[/bold]    {job.url}\n"
                    f"[bold]Recipe:[/bold] {job.recipe_name or auto_label}\n"
                    f"[bold]Limit:[/bold]  {job.limit_count or 'all'} NEW items\n"
                    f"[bold]Folder:[/bold] {job.output_dir}",
                    border_style="green",
                )
            )

            next_action = _ask_select(
                f"What do you want to do with Job #{job.id} now?",
                [
                    Choice("▶  Download now", value="download"),
                    Choice("🔍 Dry-run preview (check NEW vs SKIPPED without saving files)", value="dry_run"),
                    Choice("⚙  Open full control panel for this URL", value="panel"),
                    Choice("➕ Add another URL", value="add_another"),
                    Choice("←  Keep in queue & return to Main Dashboard", value="back"),
                ],
            )
            if next_action == "download":
                self._execute_single_job(job, dry_run=False)
                return
            elif next_action == "dry_run":
                self._execute_single_job(job, dry_run=True)
                self.flow_job_control_panel(job.id)
                return
            elif next_action == "panel":
                self.flow_job_control_panel(job.id)
                return
            elif next_action == "add_another":
                continue
            else:
                return

    # ------------------------------------------------------------------
    # 1b. Configurable Category & Filter Searches
    # ------------------------------------------------------------------
    def flow_filter_searches(self) -> None:
        while True:
            self.render_header("Configurable Filter Searches")
            store = load_filter_store(self.paths.state_dir)

            if store.sets:
                table = Table(box=box.SIMPLE_HEAVY, expand=True)
                table.add_column("Filter Set", style="bold cyan", no_wrap=True)
                table.add_column("Categories", justify="right", no_wrap=True)
                table.add_column("Filters", justify="right", no_wrap=True)
                table.add_column("Default Limit", justify="right", no_wrap=True)
                table.add_column("URL Template", overflow="fold")
                for name, fset in sorted(store.sets.items()):
                    table.add_row(
                        name,
                        str(len(fset.categories)),
                        str(fset.total_filters()),
                        str(fset.default_limit) if fset.default_limit is not None else "all",
                        fset.url_template,
                    )
                console.print(table)
                console.print()
            else:
                console.print(
                    Panel(
                        "No filter sets configured yet.\n"
                        "Create a reusable filter set with your own categories & search terms "
                        "(e.g. comma-separated lists or `Category: term1, term2` files), or run a quick filter search.",
                        border_style="blue",
                    )
                )
                console.print()

            choices = [
                Choice("➕  Create a new configurable filter set", value="__create__"),
                Choice("⚡  Quick filter search (paste comma-separated filters + URL template)", value="__quick__"),
            ]
            if store.sets:
                choices.append(Separator("── SAVED FILTER SETS ──────────────────────────────────────"))
                for name, fset in sorted(store.sets.items()):
                    choices.append(
                        Choice(
                            f"📂  {name}  ({len(fset.categories)} categories • {fset.total_filters()} filters)",
                            value=f"set:{name}",
                        )
                    )
            choices.append(Separator("───────────────────────────────────────────────────────────"))
            choices.append(Choice("←   Back to Main Dashboard", value="__back__"))

            picked = _ask_select("Filter Searches:", choices)
            if picked in (None, "__back__"):
                return
            elif picked == "__create__":
                created_name = self._create_filter_set_interactive()
                if created_name:
                    self.flow_filter_set_panel(created_name)
            elif picked == "__quick__":
                self._quick_filter_search_interactive()
            elif picked.startswith("set:"):
                self.flow_filter_set_panel(picked.split(":", 1)[1])

    def _create_filter_set_interactive(self) -> Optional[str]:
        self.render_header("Create Filter Set")
        name_raw = _ask_text("Filter set name (e.g. my-sfx, wallpapers, datasets):")
        if not name_raw or not name_raw.strip():
            return None
        name = name_raw.strip()

        console.print(
            Panel(
                "Enter a search URL template using one of these placeholders:\n"
                "  • [bold cyan]{query}[/bold cyan]       URL-encoded (e.g. rain%20on%20window)\n"
                "  • [bold cyan]{query_plus}[/bold cyan]  Plus-encoded (e.g. rain+on+window)\n"
                "  • [bold cyan]{query_slug}[/bold cyan]  Hyphen slug (e.g. rain-on-window)",
                border_style="blue",
            )
        )
        tpl_raw = _ask_text("Search URL template:")
        if not tpl_raw:
            return None
        try:
            valid_tpl = validate_url_template(tpl_raw)
        except ValueError as exc:
            console.print(f"  [red]{exc}[/red]")
            _pause()
            return None

        limit_raw = _ask_text(
            "Default max NEW downloads per filter term (blank = all):",
            default="3",
            validate=_validate_optional_pos_int,
        )
        if limit_raw is None:
            return None
        default_limit = _parse_optional_int(limit_raw)

        fset = FilterSet(name=name, url_template=valid_tpl, default_limit=default_limit)

        initial_terms = _ask_text("Optional initial comma-separated filters (leave blank to add later):")
        if initial_terms and initial_terms.strip():
            cat_raw = _ask_text("Category name for these filters:", default="General")
            add_terms_to_filter_set(fset, parse_filter_terms(initial_terms), category=(cat_raw or "General"))

        store = load_filter_store(self.paths.state_dir)
        store.sets[fset.name] = fset
        save_filter_store(self.paths.state_dir, store)
        console.print(f"\n  [green]Saved filter set '{fset.name}' ({fset.total_filters()} filters).[/green]")
        _pause()
        return fset.name

    def _quick_filter_search_interactive(self) -> None:
        self.render_header("Quick Filter Search")
        tpl_raw = _ask_text("Search URL template (with {query}, {query_plus}, or {query_slug}):")
        if not tpl_raw:
            return
        try:
            valid_tpl = validate_url_template(tpl_raw)
        except ValueError as exc:
            console.print(f"  [red]{exc}[/red]")
            _pause()
            return

        terms_raw = _ask_text("Paste comma-separated filter terms (e.g. rain on window, distant thunder):")
        if not terms_raw or not terms_raw.strip():
            return
        terms = parse_filter_terms(terms_raw)
        if not terms:
            console.print("  [yellow]No valid filter terms parsed.[/yellow]")
            _pause()
            return

        cat_raw = _ask_text("Category folder name:", default="General")
        temp_set = FilterSet(name="quick-search", url_template=valid_tpl)
        add_terms_to_filter_set(temp_set, terms, category=(cat_raw or "General"))
        targets = expand_filter_set(temp_set)
        self._queue_or_run_filter_targets(temp_set, targets)

    def flow_filter_set_panel(self, set_name: str) -> None:
        while True:
            store = load_filter_store(self.paths.state_dir)
            fset = store.sets.get(set_name)
            if fset is None:
                return

            self.render_header(f"Filter Set — {fset.name}")
            info = Table.grid(padding=(0, 2))
            info.add_column(style="bold cyan")
            info.add_column()
            info.add_row("Name:", fset.name)
            info.add_row("URL Template:", fset.url_template)
            info.add_row("Recipe:", fset.recipe_name or "auto")
            info.add_row("Default Limit:", str(fset.default_limit) if fset.default_limit else "all")
            info.add_row("Categories:", f"{len(fset.categories)} ({fset.total_filters()} total filter terms)")
            console.print(Panel(info, border_style="cyan", box=box.ROUNDED))

            if fset.categories:
                ctable = Table(box=box.SIMPLE, expand=True)
                ctable.add_column("Category", style="bold cyan", no_wrap=True)
                ctable.add_column("Count", justify="right", no_wrap=True)
                ctable.add_column("Sample Filters", overflow="fold")
                for cat, terms in fset.categories.items():
                    preview = ", ".join(terms[:6]) + (f" ... (+{len(terms) - 6} more)" if len(terms) > 6 else "")
                    ctable.add_row(cat, str(len(terms)), preview)
                console.print(ctable)
            console.print()

            action = _ask_select(
                f"Actions for '{fset.name}':",
                [
                    Choice("🎯  Select categories / filters to queue or download", value="select_run"),
                    Choice("🔎  Search inside this filter set & queue matching terms", value="keyword_run"),
                    Separator("── CONFIGURE FILTERS ──────────────────────────────────────"),
                    Choice("➕  Add comma-separated filters to a category", value="add_terms"),
                    Choice("📂  Import categorized filters from a text file", value="import_file"),
                    Choice("✏   Edit URL template or default limit", value="edit_meta"),
                    Choice("🗑   Remove a filter term, category, or this filter set", value="remove"),
                    Choice("←   Back to Filter Searches", value="back"),
                ],
            )
            if action in (None, "back"):
                return
            elif action == "add_terms":
                cat = _ask_text("Category name:", default="General")
                if not cat:
                    continue
                raw = _ask_text("Paste comma-separated filter terms:")
                if not raw:
                    continue
                added = add_terms_to_filter_set(fset, parse_filter_terms(raw), category=cat)
                save_filter_store(self.paths.state_dir, store)
                console.print(f"  [green]Added {added} new filter(s) under '{cat.strip()}'.[/green]")
                _pause()
            elif action == "import_file":
                raw_path = _ask_text("Path to text file (`Category: term1, term2` or one term per line):")
                if not raw_path:
                    continue
                fpath = Path(raw_path.strip().strip('"')).expanduser()
                if not fpath.exists():
                    console.print(f"  [red]File not found:[/red] {fpath}")
                    _pause()
                    continue
                grouped = parse_categorized_filter_lines(fpath.read_text(encoding="utf-8"))
                added = 0
                for cat, tlist in grouped.items():
                    added += add_terms_to_filter_set(fset, tlist, category=cat)
                save_filter_store(self.paths.state_dir, store)
                console.print(f"  [green]Imported {added} new filter(s) across {len(grouped)} category(ies).[/green]")
                _pause()
            elif action == "edit_meta":
                tpl_raw = _ask_text("Search URL template:", default=fset.url_template)
                if not tpl_raw:
                    continue
                try:
                    fset.url_template = validate_url_template(tpl_raw)
                except ValueError as exc:
                    console.print(f"  [red]{exc}[/red]")
                    _pause()
                    continue
                lim_raw = _ask_text(
                    "Default NEW limit per filter (blank = all):",
                    default=str(fset.default_limit) if fset.default_limit else "",
                    validate=_validate_optional_pos_int,
                )
                if lim_raw is not None:
                    fset.default_limit = _parse_optional_int(lim_raw)
                save_filter_store(self.paths.state_dir, store)
                console.print("  [green]Updated filter set settings.[/green]")
                _pause()
            elif action == "select_run":
                if not fset.categories:
                    console.print("  [yellow]Add some filters first![/yellow]")
                    _pause()
                    continue
                pick_mode = _ask_select(
                    "Select by:",
                    [
                        Choice("Pick categories (checkboxes)", value="categories"),
                        Choice("Pick individual filter terms (checkboxes)", value="terms"),
                        Choice("Use ALL filters in this set", value="all"),
                        Choice("← Cancel", value="cancel"),
                    ],
                )
                if pick_mode in (None, "cancel"):
                    continue
                if pick_mode == "categories":
                    picked_cats = _ask_checkbox(
                        "Select categories to include:",
                        [Choice(f"{cat} ({len(terms)} filters)", value=cat) for cat, terms in fset.categories.items()],
                    )
                    if not picked_cats:
                        continue
                    targets = expand_filter_set(fset, categories=picked_cats)
                elif pick_mode == "terms":
                    term_choices = []
                    for cat, terms in fset.categories.items():
                        term_choices.append(Separator(f"── {cat} ──"))
                        for t in terms:
                            term_choices.append(Choice(t, value=t))
                    picked_terms = _ask_checkbox("Select specific filters:", term_choices)
                    if not picked_terms:
                        continue
                    targets = expand_filter_set(fset, terms_filter=picked_terms)
                else:
                    targets = expand_filter_set(fset)
                self._queue_or_run_filter_targets(fset, targets)
            elif action == "keyword_run":
                kw = _ask_text("Search keyword (matches category or filter name):")
                if not kw or not kw.strip():
                    continue
                targets = expand_filter_set(fset, search_keyword=kw)
                if not targets:
                    console.print(f"  [yellow]No filters matched '{kw}'.[/yellow]")
                    _pause()
                    continue
                self._queue_or_run_filter_targets(fset, targets)
            elif action == "remove":
                rm_choice = _ask_select(
                    "What do you want to remove?",
                    [
                        Choice("Remove a specific filter term", value="term"),
                        Choice("Remove an entire category", value="category"),
                        Choice(f"Delete entire filter set '{fset.name}'", value="set"),
                        Choice("← Cancel", value="cancel"),
                    ],
                )
                if rm_choice == "set":
                    if _ask_confirm(f"Delete filter set '{fset.name}'?", default=False):
                        del store.sets[set_name]
                        save_filter_store(self.paths.state_dir, store)
                        console.print(f"  [yellow]Deleted filter set '{set_name}'.[/yellow]")
                        _pause()
                        return
                elif rm_choice == "category" and fset.categories:
                    cat_pick = _ask_select("Select category to delete:", [Choice(c, value=c) for c in fset.categories] + [Choice("← Cancel", value="__cancel__")])
                    if cat_pick and cat_pick != "__cancel__":
                        cnt = remove_from_filter_set(fset, category=cat_pick)
                        save_filter_store(self.paths.state_dir, store)
                        console.print(f"  [yellow]Removed category '{cat_pick}' ({cnt} filters).[/yellow]")
                        _pause()
                elif rm_choice == "term":
                    term_raw = _ask_text("Exact filter term to remove:")
                    if term_raw and term_raw.strip():
                        cnt = remove_from_filter_set(fset, term=term_raw)
                        save_filter_store(self.paths.state_dir, store)
                        console.print(f"  [yellow]Removed {cnt} matching term(s).[/yellow]")
                        _pause()

    def _queue_or_run_filter_targets(self, fset: FilterSet, targets: list) -> None:
        if not targets:
            console.print("  [yellow]No filter targets selected.[/yellow]")
            _pause()
            return

        console.print()
        preview = Table(title=f"Selected Filters ({len(targets)})", box=box.SIMPLE_HEAVY, expand=True)
        preview.add_column("Category", style="cyan", no_wrap=True)
        preview.add_column("Filter", style="bold")
        preview.add_column("Generated URL", overflow="fold")
        for t in targets[:20]:
            preview.add_row(t.category, t.term, t.url)
        if len(targets) > 20:
            preview.add_row("...", f"+{len(targets) - 20} more", "")
        console.print(preview)
        console.print()

        # Run a quick pre-flight check on the first generated URL so the user gets an early heads-up
        if not self._run_preflight_gate(targets[0].url, matched_name=fset.recipe_name):
            return

        settings = load_settings(self.paths.state_dir)
        default_lim = fset.default_limit if fset.default_limit is not None else settings.default_limit
        lim_raw = _ask_text(
            "Max NEW downloads per filter term (blank = all):",
            default=str(default_lim) if default_lim is not None else "",
            validate=_validate_optional_pos_int,
        )
        if lim_raw is None:
            return
        limit_count = _parse_optional_int(lim_raw)

        dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)
        out_raw = _ask_text("Base output folder (subfolders created per category/filter):", default=str(dl_root))
        if out_raw is None:
            return
        base_out = Path((out_raw.strip() or str(dl_root))).expanduser().resolve()

        act = _ask_select(
            f"What do you want to do with these {len(targets)} filtered search URLs?",
            [
                Choice("🚀  Queue all & start downloading now", value="run"),
                Choice("🔍  Queue all & dry-run preview", value="dry_run"),
                Choice("📥  Queue all only (download later)", value="queue_only"),
                Choice("←   Cancel", value="cancel"),
            ],
        )
        if act in (None, "cancel"):
            return

        jobs = []
        for t in targets:
            job, _ = self.db.add_job(
                url=t.url,
                output_dir=str((base_out / t.relative_subdir).resolve()),
                limit_count=limit_count,
                recipe_name=fset.recipe_name,
            )
            jobs.append(job)

        console.print(f"\n  [green]Queued {len(jobs)} filtered search job(s) under {base_out}.[/green]")
        if act == "queue_only":
            _pause()
            return

        is_dry = act == "dry_run"
        for job in jobs:
            console.rule(f"[bold cyan]{'DRY RUN' if is_dry else 'DOWNLOADING'} — Job #{job.id}[/bold cyan]")
            try:
                summary = self.runner.run_job(
                    job,
                    limit_override=limit_count,
                    dry_run=is_dry,
                    on_log=lambda msg: console.print(f"  {msg}"),
                )
                r = summary.result
                console.print(
                    f"  [green]New: {r.downloaded}[/green] | [yellow]Skipped: {r.skipped}[/yellow] | "
                    f"[red]Failed: {r.failed}[/red] ({r.stopped_reason})"
                )
            except Exception as exc:
                console.print(f"  [bold red]Error:[/bold red] {exc}")
        _pause()

    # ------------------------------------------------------------------
    # 2. Select & Manage Any Queued URL
    # ------------------------------------------------------------------
    def flow_manage_queue(self) -> None:
        while True:
            self.render_header("Queued URLs")
            jobs = self.db.list_jobs()
            if not jobs:
                console.print(Panel("[yellow]Your queue is empty. Add a URL first![/yellow]", border_style="yellow"))
                action = _ask_select(
                    "Next step:",
                    [
                        Choice("➕ Add a new URL now", value="add"),
                        Choice("←  Back to Main Dashboard", value="back"),
                    ],
                )
                if action == "add":
                    self.flow_add_url()
                    continue
                return

            table = Table(box=box.SIMPLE_HEAVY, expand=True)
            table.add_column("ID", justify="right", no_wrap=True)
            table.add_column("Status", no_wrap=True)
            table.add_column("Recipe", no_wrap=True)
            table.add_column("Limit", justify="right", no_wrap=True)
            table.add_column("New", justify="right", style="green", no_wrap=True)
            table.add_column("Skip", justify="right", style="yellow", no_wrap=True)
            table.add_column("Fail", justify="right", style="red", no_wrap=True)
            table.add_column("URL", overflow="fold")
            for j in jobs:
                table.add_row(
                    str(j.id),
                    STATUS_BADGE.get(j.status, j.status),
                    j.recipe_name or "auto",
                    str(j.limit_count) if j.limit_count is not None else "all",
                    str(j.downloaded_total),
                    str(j.skipped_total),
                    str(j.failed_total),
                    j.url,
                )
            console.print(table)
            console.print()

            choices = []
            for j in jobs:
                short_url = j.url if len(j.url) <= 58 else j.url[:55] + "..."
                lim = str(j.limit_count) if j.limit_count is not None else "all"
                label = f"#{j.id:<3} [{j.status.upper():<9}] limit:{lim:<4} ↓{j.downloaded_total} ⏭{j.skipped_total} — {short_url}"
                choices.append(Choice(label, value=f"job:{j.id}"))
            choices.append(Separator("───────────────────────────────────────────────────────────"))
            choices.append(Choice("➕ Add a new URL", value="add"))
            choices.append(Choice("←  Back to Main Dashboard", value="back"))

            selected = _ask_select("Select a URL to open its controls:", choices)
            if selected in (None, "back"):
                return
            if selected == "add":
                self.flow_add_url()
                continue
            if selected.startswith("job:"):
                self.flow_job_control_panel(int(selected.split(":", 1)[1]))

    def flow_job_control_panel(self, job_id: int) -> None:
        while True:
            job = self.db.get_job(job_id)
            if job is None:
                return
            self.render_header(f"URL Controls — Job #{job.id}")

            info = Table.grid(padding=(0, 2))
            info.add_column(style="bold cyan")
            info.add_column()
            info.add_row("Job ID:", f"#{job.id}  ({STATUS_BADGE.get(job.status, job.status)})")
            info.add_row("URL:", job.url)
            info.add_row("Recipe:", job.recipe_name or "auto")
            info.add_row("New Limit:", f"{job.limit_count} NEW items per run" if job.limit_count else "All items")
            info.add_row("Output Folder:", job.output_dir)
            info.add_row(
                "Lifetime Totals:",
                f"[green]{job.downloaded_total} downloaded[/green]  •  [yellow]{job.skipped_total} skipped[/yellow]  •  [red]{job.failed_total} failed[/red]",
            )
            if job.last_error:
                info.add_row("Last Error:", f"[red]{job.last_error}[/red]")

            console.print(Panel(info, border_style="cyan", box=box.ROUNDED))
            console.print()

            action = _ask_select(
                f"Controls for Job #{job.id}:",
                [
                    Choice("▶  Download now (skip already downloaded)", value="run"),
                    Choice("⚡ Download with custom options (limit, browser mode, delay, verify files)", value="run_custom"),
                    Choice("🔍 Dry-run preview (see NEW vs SKIPPED)", value="dry_run"),
                    Separator("── EDIT & MANAGE ──────────────────────────────────────────"),
                    Choice("✏  Edit limit, recipe, or output folder", value="edit"),
                    Choice("📁 Open output folder in File Explorer", value="open_dir"),
                    Choice("🔄 Reset status to pending", value="reset"),
                    Choice("🗑  Remove job from queue (keeps downloaded files & history)", value="remove"),
                    Choice("←  Back to Queue", value="back"),
                ],
            )

            if action in (None, "back"):
                return
            elif action == "run":
                self._execute_single_job(job, dry_run=False)
            elif action == "dry_run":
                self._execute_single_job(job, dry_run=True)
            elif action == "run_custom":
                self._run_job_with_custom_options(job)
            elif action == "edit":
                self._edit_job_interactive(job)
            elif action == "open_dir":
                _open_in_os(Path(job.output_dir))
                _pause()
            elif action == "reset":
                self.db.update_job(job.id, status="pending", clear_error=True)
                console.print("  [green]Job reset to pending.[/green]")
                _pause()
            elif action == "remove":
                if _ask_confirm(f"Remove Job #{job.id} from queue?", default=False):
                    self.db.remove_job(job.id)
                    console.print(f"  [yellow]Removed Job #{job.id}.[/yellow]")
                    _pause()
                    return

    def _run_job_with_custom_options(self, job: JobRecord) -> None:
        limit_raw = _ask_text(
            "Override NEW download limit for this run (blank = use job default):",
            default=str(job.limit_count) if job.limit_count is not None else "",
            validate=_validate_optional_pos_int,
        )
        if limit_raw is None:
            return
        max_pages_raw = _ask_text("Max pages to scan (blank = recipe default):", default="", validate=_validate_optional_pos_int)
        if max_pages_raw is None:
            return
        delay_raw = _ask_text("Delay seconds between downloads (blank = recipe default):", default="")
        if delay_raw is None:
            return
        delay_override: Optional[float] = None
        if delay_raw.strip():
            try:
                delay_override = max(0.0, float(delay_raw.strip()))
            except ValueError:
                console.print("  [yellow]Invalid delay; using recipe default.[/yellow]")

        browser_mode = _ask_select(
            "Browser visibility (for browser-mode recipes):",
            [
                Choice("Use recipe default (headed for protected sites)", value="default"),
                Choice("Visible browser window (--headed)", value="headed"),
                Choice("Headless background browser (--headless)", value="headless"),
            ],
        )
        if browser_mode is None:
            return
        headless_override = None if browser_mode == "default" else (browser_mode == "headless")
        verify_files = _ask_confirm("Re-download items whose local file was deleted from disk?", default=False)
        dry_run = _ask_confirm("Dry-run only (preview without saving files)?", default=False)

        self._execute_single_job(
            job,
            limit_override=_parse_optional_int(limit_raw),
            max_pages=_parse_optional_int(max_pages_raw),
            delay_override=delay_override,
            headless_override=headless_override,
            verify_files=verify_files,
            dry_run=dry_run,
        )

    def _edit_job_interactive(self, job: JobRecord) -> None:
        recipes = load_all_recipes(self.paths.recipes_dir)
        recipe_choices = [Choice("Auto-detect", value="auto")]
        for name, (rec, _) in sorted(recipes.items()):
            recipe_choices.append(Choice(f"{name} ({rec.mode})", value=name))
        new_recipe = _ask_select("Recipe:", recipe_choices)
        if new_recipe is None:
            return

        limit_raw = _ask_text(
            "New download limit (blank = all):",
            default=str(job.limit_count) if job.limit_count is not None else "",
            validate=_validate_optional_pos_int,
        )
        if limit_raw is None:
            return
        out_raw = _ask_text("Output folder:", default=job.output_dir)
        if out_raw is None:
            return

        self.db.edit_job(
            job.id,
            limit_count=_parse_optional_int(limit_raw),
            recipe_name=None if new_recipe == "auto" else new_recipe,
            output_dir=str(Path(out_raw.strip() or job.output_dir).expanduser().resolve()),
        )
        console.print("  [green]Job updated![/green]")
        _pause()

    def _execute_single_job(
        self,
        job: JobRecord,
        *,
        limit_override: Optional[int] = None,
        max_pages: Optional[int] = None,
        delay_override: Optional[float] = None,
        headless_override: Optional[bool] = None,
        verify_files: bool = False,
        dry_run: bool = False,
    ) -> None:
        console.print()
        console.rule(f"[bold cyan]{'DRY RUN' if dry_run else 'DOWNLOADING'} — Job #{job.id}[/bold cyan]")
        console.print(f"  [dim]{job.url}[/dim]\n")
        try:
            summary = self.runner.run_job(
                job,
                limit_override=limit_override,
                max_pages=max_pages,
                delay_override=delay_override,
                headless_override=headless_override,
                dry_run=dry_run,
                verify_existing_files=verify_files,
                on_log=lambda msg: console.print(f"  {msg}"),
            )
            res = summary.result
            console.print()
            console.print(
                Panel.fit(
                    f"[bold]Recipe:[/bold] {summary.recipe_name}\n"
                    f"[bold]Folder:[/bold] {job.output_dir}\n"
                    f"Pages scanned: {res.pages_scanned}  |  "
                    f"[green]New: {res.downloaded}[/green]  |  "
                    f"[yellow]Skipped: {res.skipped}[/yellow]  |  "
                    f"[red]Failed: {res.failed}[/red]\n"
                    f"Status: {res.stopped_reason}" + (f" ({res.error})" if res.error else ""),
                    title="Dry Run Summary" if dry_run else "Download Summary",
                    border_style="green" if res.failed == 0 and not res.error else "yellow",
                )
            )
        except Exception as exc:
            console.print(f"\n  [bold red]Error:[/bold red] {exc}")
        _pause()

    # ------------------------------------------------------------------
    # 3. Batch Add & Batch Run
    # ------------------------------------------------------------------
    def flow_add_from_file(self) -> None:
        self.render_header("Batch Add URLs from File")
        path_raw = _ask_text("Path to text file (one URL per line):")
        if not path_raw:
            return
        file_path = Path(path_raw.strip().strip('"')).expanduser()
        if not file_path.exists():
            console.print(f"  [red]File not found:[/red] {file_path}")
            _pause()
            return

        urls = [
            line.strip()
            for line in file_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if not urls:
            console.print("  [yellow]No URLs found in that file.[/yellow]")
            _pause()
            return

        settings = load_settings(self.paths.state_dir)
        limit_raw = _ask_text(
            "Max NEW downloads per URL (blank = all):",
            default=str(settings.default_limit) if settings.default_limit is not None else "",
            validate=_validate_optional_pos_int,
        )
        if limit_raw is None:
            return
        limit_count = _parse_optional_int(limit_raw)

        dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)
        base_out_raw = _ask_text("Base output directory:", default=str(dl_root))
        if base_out_raw is None:
            return
        base_out = Path(base_out_raw.strip() or str(dl_root)).expanduser().resolve()

        added = 0
        updated = 0
        for u in urls:
            _, created = self.db.add_job(u, str(base_out / url_to_slug(u)), limit_count=limit_count)
            if created:
                added += 1
            else:
                updated += 1
        console.print(f"\n  [green]Queued {len(urls)} URL(s): {added} added, {updated} updated.[/green]")
        _pause()

    def flow_run_all(self) -> None:
        self.render_header("Run Queued Jobs (Batch)")
        scope = _ask_select(
            "Which jobs do you want to run?",
            [
                Choice("Run pending, partial, and failed jobs", value="runnable"),
                Choice("Run ALL jobs (including completed — fetches additional NEW items)", value="all"),
                Choice("←  Cancel", value="cancel"),
            ],
        )
        if scope in (None, "cancel"):
            return

        jobs = self.db.get_runnable_jobs(include_completed=(scope == "all"))
        if not jobs:
            console.print("  [yellow]No matching jobs to run.[/yellow]")
            _pause()
            return

        limit_raw = _ask_text("Optional NEW download limit override per job (blank = keep each job's limit):", default="", validate=_validate_optional_pos_int)
        if limit_raw is None:
            return
        dry_run = _ask_confirm("Dry-run only (preview without saving files)?", default=False)
        limit_override = _parse_optional_int(limit_raw)

        summary_table = Table(title="Batch Run Results", box=box.SIMPLE_HEAVY, expand=True)
        summary_table.add_column("Job", justify="right")
        summary_table.add_column("Recipe")
        summary_table.add_column("New", justify="right", style="green")
        summary_table.add_column("Skipped", justify="right", style="yellow")
        summary_table.add_column("Failed", justify="right", style="red")
        summary_table.add_column("Status")

        for job in jobs:
            console.rule(f"[bold cyan]Job #{job.id}[/bold cyan] {job.url}")
            try:
                summary = self.runner.run_job(
                    job,
                    limit_override=limit_override,
                    dry_run=dry_run,
                    on_log=lambda msg: console.print(f"  {msg}"),
                )
                r = summary.result
                summary_table.add_row(str(job.id), summary.recipe_name, str(r.downloaded), str(r.skipped), str(r.failed), r.stopped_reason)
            except Exception as exc:
                summary_table.add_row(str(job.id), "-", "0", "0", "0", f"error: {exc}")

        console.print()
        console.print(summary_table)
        _pause()

    # ------------------------------------------------------------------
    # 4. Paginated Downloads Browser (with Search, Filter & Item Controls)
    # ------------------------------------------------------------------
    def flow_browse_downloads(self) -> None:
        page = 1
        page_size = 12
        recipe_filter: Optional[str] = None
        search_query: Optional[str] = None

        while True:
            records, total = self.db.list_downloads_paginated(
                page=page,
                page_size=page_size,
                recipe_name=recipe_filter,
                search=search_query,
            )
            total_pages = max(1, math.ceil(total / page_size))
            if page > total_pages:
                page = total_pages
                records, total = self.db.list_downloads_paginated(
                    page=page,
                    page_size=page_size,
                    recipe_name=recipe_filter,
                    search=search_query,
                )

            self.render_header(f"Downloads Browser — Page {page}/{total_pages}")

            start_idx = ((page - 1) * page_size) + 1 if total > 0 else 0
            end_idx = min(page * page_size, total)
            filter_bar = (
                f"[bold]Showing:[/bold] {start_idx}–{end_idx} of {total}  •  "
                f"[bold]Page:[/bold] {page}/{total_pages}  •  "
                f"[bold]Recipe:[/bold] {recipe_filter or 'All'}  •  "
                f"[bold]Search:[/bold] {search_query or '(none)'}"
            )
            console.print(Panel(filter_bar, border_style="blue", box=box.ROUNDED, padding=(0, 2)))

            if not records:
                console.print("\n  [yellow]No downloaded files match the current filter.[/yellow]\n")
            else:
                table = Table(box=box.SIMPLE_HEAVY, expand=True)
                table.add_column("#", justify="right", no_wrap=True)
                table.add_column("Recipe", no_wrap=True, style="cyan")
                table.add_column("Title", overflow="fold")
                table.add_column("Size", justify="right", no_wrap=True)
                table.add_column("Disk", justify="center", no_wrap=True)
                table.add_column("Downloaded (UTC)", no_wrap=True, style="dim")
                table.add_column("Filename", overflow="fold")

                for idx, rec in enumerate(records, start=start_idx):
                    exists = Path(rec.file_path).exists()
                    table.add_row(
                        str(idx),
                        rec.recipe_name,
                        rec.title[:40],
                        format_bytes(rec.size_bytes),
                        "[green]✓[/green]" if exists else "[red]missing[/red]",
                        rec.downloaded_at,
                        Path(rec.file_path).name,
                    )
                console.print(table)

            nav_choices = []
            if page < total_pages:
                nav_choices.append(Choice(f"➡  Next page (Page {page + 1}/{total_pages})", value="next"))
            if page > 1:
                nav_choices.append(Choice(f"⬅  Previous page (Page {page - 1}/{total_pages})", value="prev"))
            if total_pages > 2:
                nav_choices.append(Choice("🔢 Jump to page number...", value="jump"))

            nav_choices.append(Separator("── FILTER & INSPECT ───────────────────────────────────────"))
            if records:
                nav_choices.append(Choice("📄 Inspect / Open a file from this page", value="inspect_item"))
            nav_choices.append(Choice("🔎 Search by title, ID, URL, or filename", value="search"))
            nav_choices.append(Choice("🏷  Filter by recipe", value="filter_recipe"))
            nav_choices.append(Choice(f"📏 Page size (currently {page_size})", value="page_size"))
            if recipe_filter or search_query:
                nav_choices.append(Choice("✖  Clear search & filters", value="clear_filters"))
            nav_choices.append(Choice("←  Back to Main Dashboard", value="back"))

            action = _ask_select("Downloads navigation:", nav_choices)
            if action in (None, "back"):
                return
            elif action == "next":
                page += 1
            elif action == "prev":
                page -= 1
            elif action == "jump":
                raw = _ask_text(f"Jump to page (1–{total_pages}):", default=str(page), validate=_validate_optional_pos_int)
                if raw and raw.strip().isdigit():
                    page = max(1, min(total_pages, int(raw.strip())))
            elif action == "search":
                q = _ask_text("Search text (leave blank to clear):", default=search_query or "")
                if q is not None:
                    search_query = q.strip() or None
                    page = 1
            elif action == "filter_recipe":
                known = self.db.list_download_recipes()
                r_choices = [Choice("All recipes", value="__all__")] + [Choice(r, value=r) for r in known]
                picked = _ask_select("Filter by recipe:", r_choices)
                if picked is not None:
                    recipe_filter = None if picked == "__all__" else picked
                    page = 1
            elif action == "page_size":
                picked_size = _ask_select(
                    "Items per page:",
                    [Choice("10", value="10"), Choice("12", value="12"), Choice("20", value="20"), Choice("50", value="50")],
                )
                if picked_size:
                    page_size = int(picked_size)
                    page = 1
            elif action == "clear_filters":
                recipe_filter = None
                search_query = None
                page = 1
            elif action == "inspect_item":
                self._inspect_download_item(records)

    def _inspect_download_item(self, records: list[DownloadRecord]) -> None:
        item_choices = [
            Choice(f"[{r.recipe_name}] {r.title[:45]} ({format_bytes(r.size_bytes)}) — {Path(r.file_path).name}", value=str(i))
            for i, r in enumerate(records)
        ]
        item_choices.append(Choice("←  Cancel", value="cancel"))
        picked = _ask_select("Choose a download to inspect:", item_choices)
        if picked in (None, "cancel"):
            return

        rec = records[int(picked)]
        file_path = Path(rec.file_path)
        exists = file_path.exists()

        detail = Table.grid(padding=(0, 2))
        detail.add_column(style="bold cyan")
        detail.add_column()
        detail.add_row("Title:", rec.title)
        detail.add_row("Recipe:", rec.recipe_name)
        detail.add_row("Item ID:", rec.item_id)
        detail.add_row("File Path:", f"{file_path}  ({'[green]exists[/green]' if exists else '[red]missing[/red]'})")
        detail.add_row("Size:", format_bytes(rec.size_bytes))
        detail.add_row("SHA-256:", rec.sha256)
        detail.add_row("Source Page:", rec.source_url)
        detail.add_row("Download URL:", rec.download_url or "(browser click download)")
        detail.add_row("Downloaded:", rec.downloaded_at)

        console.print()
        console.print(Panel(detail, title="Download Details", border_style="cyan", box=box.ROUNDED))

        act = _ask_select(
            "File action:",
            [
                Choice("▶  Open file with default app", value="open_file"),
                Choice("📁 Open containing folder in File Explorer", value="open_folder"),
                Choice("📋 Copy file path to clipboard", value="copy_path"),
                Choice("←  Back to list", value="back"),
            ],
        )
        if act == "open_file":
            if exists:
                _open_in_os(file_path)
            else:
                console.print("  [red]File no longer exists on disk.[/red]")
            _pause()
        elif act == "open_folder":
            _open_in_os(file_path.parent)
            _pause()
        elif act == "copy_path":
            ok = _copy_to_clipboard(str(file_path))
            console.print("  [green]Copied path to clipboard![/green]" if ok else "  [yellow]Clipboard unavailable.[/yellow]")
            _pause()

    # ------------------------------------------------------------------
    # 5a. AI CLI Provider Setup (Antigravity / Codex / Claude / Gemini)
    # ------------------------------------------------------------------
    def flow_ai_setup(self) -> None:
        self.render_header("AI CLI Downloader Setup")
        url = _ask_text("Enter the URL path you want an AI CLI to build a downloader for:", validate=_validate_url)
        if not url:
            return
        url = url.strip()
        matched_name: Optional[str] = None
        matched_headers: Optional[dict[str, str]] = None
        try:
            _, matched = self.runner.resolve_handler(url)
            matched_name = matched.name
            matched_headers = getattr(matched, "headers", None)
        except RecipeError:
            matched_name = None
        if not self._run_preflight_gate(url, matched_name=matched_name, matched_headers=matched_headers):
            return
        built_name = self._run_ai_provider_setup_for_url(url)
        if _ask_confirm("Add this URL to your queue now?", default=True):
            settings = load_settings(self.paths.state_dir)
            limit_raw = _ask_text(
                "How many NEW items to download? (blank = all):",
                default=str(settings.default_limit) if settings.default_limit is not None else "",
                validate=_validate_optional_pos_int,
            )
            limit_count = _parse_optional_int(limit_raw or "")
            dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)
            default_out = str((dl_root / url_to_slug(url)).resolve())
            out_raw = _ask_text("Output folder:", default=default_out)
            out_dir = str(Path((out_raw or default_out).strip()).expanduser().resolve())
            job, _ = self.db.add_job(url=url, output_dir=out_dir, limit_count=limit_count, recipe_name=built_name)
            self.flow_job_control_panel(job.id)

    def _run_ai_provider_setup_for_url(self, url: str) -> Optional[str]:
        providers = detect_providers()
        provider_choices = []
        for prov in providers:
            badge = "✓ installed" if prov.installed else "✗ not found on PATH"
            provider_choices.append(
                Choice(
                    f"{prov.display_name:<28} [{badge}]",
                    value=prov.key,
                    disabled=None if prov.installed else "Not found on PATH",
                )
            )
        provider_choices.append(Separator("───────────────────────────────────────────────────────────"))
        provider_choices.append(Choice("📋 Manual mode (capture flow & copy prompt.md to clipboard)", value="__manual__"))
        provider_choices.append(Choice("←  Cancel", value="__cancel__"))

        picked = _ask_select("Which AI CLI provider should research & build the downloader?", provider_choices)
        if picked in (None, "__cancel__"):
            return None

        if picked == "__manual__":
            capture = inspect_browser(url, self.paths.browser_profile_dir, interactive=True, wait_seconds=3.0, headless=False)
            artifacts = save_inspection_artifacts(capture, self.paths.inspections_dir)
            _copy_to_clipboard(artifacts.prompt_md_path.read_text(encoding="utf-8"))
            console.print(f"  [green]Saved and copied prompt to clipboard:[/green] {artifacts.prompt_md_path}")
            _pause()
            return None

        provider: Optional[CliProvider] = next((p for p in providers if p.key == picked), None)
        if provider is None:
            return None

        capture_mode = _ask_select(
            "Pre-capture the live page flow before launching the AI CLI?",
            [
                Choice("🌐 Yes — open browser once to capture real DOM/network/clicks first (Recommended)", value="browser"),
                Choice("⚡ Yes — quick HTTP capture", value="http"),
                Choice("⏭  Skip capture — let the AI CLI inspect/open the site itself", value="skip"),
            ],
        )
        if capture_mode is None:
            return None

        bundle_path: Optional[Path] = None
        if capture_mode == "browser":
            try:
                capture = inspect_browser(url, self.paths.browser_profile_dir, interactive=True, wait_seconds=3.0, headless=False)
                artifacts = save_inspection_artifacts(capture, self.paths.inspections_dir)
                bundle_path = artifacts.bundle_md_path
                console.print(f"  [green]Captured flow bundle:[/green] {bundle_path}")
            except Exception as exc:
                console.print(f"  [yellow]Browser pre-capture skipped due to error:[/yellow] {exc}")
        elif capture_mode == "http":
            try:
                capture = inspect_http(url)
                artifacts = save_inspection_artifacts(capture, self.paths.inspections_dir)
                bundle_path = artifacts.bundle_md_path
                console.print(f"  [green]Captured HTTP bundle:[/green] {bundle_path}")
            except Exception as exc:
                console.print(f"  [yellow]HTTP pre-capture skipped due to error:[/yellow] {exc}")

        run_mode = _ask_select(
            f"How should {provider.display_name} run?",
            [
                Choice("💬 Interactive session (recommended — watch, guide, or approve browser/code steps)", value="interactive"),
                Choice("⚡ Automated single-shot run (non-interactive print/exec mode)", value="auto"),
            ],
        )
        if run_mode is None:
            return None

        before_recipes = set(load_all_recipes(self.paths.recipes_dir).keys())
        before_adapters = set(load_all_adapters(self.paths.adapters_dir).keys())
        slug = url_to_slug(url, max_len=36)

        console.print()
        console.rule(f"[bold cyan]Launching {provider.display_name}[/bold cyan]")
        console.print(f"  [dim]Target URL: {url}[/dim]")
        console.print(f"  [dim]Workspace:  {self.paths.root}[/dim]\n")

        try:
            rc, prompt_file, cmd = run_provider_setup(
                provider,
                url=url,
                paths=self.paths,
                inspection_bundle_path=bundle_path,
                suggested_name=slug,
                interactive=(run_mode == "interactive"),
            )
            console.print()
            console.print(
                Panel.fit(
                    f"[bold]{provider.display_name} finished[/bold] (exit code {rc})\n"
                    f"Setup brief saved at: {prompt_file}\n"
                    f"Command: {' '.join(cmd)}",
                    border_style="green" if rc == 0 else "yellow",
                )
            )
        except Exception as exc:
            console.print(f"\n  [bold red]Failed to run {provider.display_name}:[/bold red] {exc}")
            _pause()
            return None

        after_recipes = load_all_recipes(self.paths.recipes_dir)
        after_adapters = load_all_adapters(self.paths.adapters_dir)
        new_adapters = sorted(set(after_adapters.keys()) - before_adapters)
        new_recipes = sorted(set(after_recipes.keys()) - before_recipes)

        chosen_name: Optional[str] = None
        if new_adapters:
            chosen_name = new_adapters[0]
            console.print(f"  [bold green]Detected new Python adapter:[/bold green] {chosen_name}")
        elif new_recipes:
            chosen_name = new_recipes[0]
            console.print(f"  [bold green]Detected new JSON recipe:[/bold green] {chosen_name}")
        elif slug in after_adapters or slug in after_recipes:
            chosen_name = slug
            console.print(f"  [bold green]Detected updated downloader:[/bold green] {chosen_name}")

        _pause()
        return chosen_name

    # ------------------------------------------------------------------
    # 5. AI Flow Inspector (Zero-API-Cost for Codex Plus / Gemini Pro)
    # ------------------------------------------------------------------
    def flow_inspect_site(self) -> None:
        self.render_header("AI Flow Inspector (Zero API Cost)")
        console.print(
            Panel(
                "Inspect any website's download flow once to produce a ready-to-paste [bold]prompt.md[/bold].\n"
                "Paste it into [bold cyan]Codex Plus[/bold cyan], [bold cyan]Gemini Pro[/bold cyan], or [bold cyan]Antigravity[/bold cyan] "
                "to get a reusable JSON recipe — then import it right from your clipboard!",
                border_style="blue",
            )
        )
        url = _ask_text("URL path to inspect:", validate=_validate_url)
        if not url:
            return
        mode = _ask_select(
            "Capture mode:",
            [
                Choice("🌐 Playwright Browser (interactive — best for JS sites like Pixabay)", value="browser"),
                Choice("⚡ Fast HTTP HTML capture (best for simple static pages)", value="http"),
                Choice("←  Cancel", value="cancel"),
            ],
        )
        if mode in (None, "cancel"):
            return

        console.print(f"\n  [cyan]Capturing flow for[/cyan] {url}...")
        try:
            if mode == "http":
                capture = inspect_http(url.strip())
            else:
                capture = inspect_browser(
                    url.strip(),
                    self.paths.browser_profile_dir,
                    interactive=True,
                    wait_seconds=3.0,
                    headless=False,
                )
            artifacts = save_inspection_artifacts(capture, self.paths.inspections_dir)
        except Exception as exc:
            console.print(f"\n  [bold red]Inspection failed:[/bold red] {exc}")
            _pause()
            return

        console.print(
            Panel.fit(
                f"[bold green]Flow captured![/bold green]\n"
                f"AI Prompt: {artifacts.prompt_md_path}\n"
                f"Summary:   {artifacts.bundle_md_path}\n"
                f"Found: {len(capture.get('download_candidates', []))} DOM candidates • "
                f"{len(capture.get('captured_media_requests', []))} media URLs • "
                f"{len(capture.get('captured_json_requests', []))} JSON APIs • "
                f"{len(capture.get('captured_downloads', []))} download events",
                border_style="green",
            )
        )

        while True:
            act = _ask_select(
                "Next step with this inspection bundle:",
                [
                    Choice("📋 Copy prompt.md to clipboard (paste straight into Codex Plus / Gemini Pro)", value="copy"),
                    Choice("📝 Open prompt.md in default editor", value="open_prompt"),
                    Choice("📁 Open inspection folder in File Explorer", value="open_folder"),
                    Choice("🧩 Import AI-generated recipe JSON from clipboard", value="import_clip"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )
            if act in (None, "back"):
                return
            elif act == "copy":
                ok = _copy_to_clipboard(artifacts.prompt_md_path.read_text(encoding="utf-8"))
                console.print(
                    "  [green]Copied full prompt.md to clipboard! Paste into Codex Plus or Gemini Pro.[/green]"
                    if ok
                    else "  [yellow]Could not access clipboard; open prompt.md manually.[/yellow]"
                )
            elif act == "open_prompt":
                _open_in_os(artifacts.prompt_md_path)
            elif act == "open_folder":
                _open_in_os(artifacts.folder)
            elif act == "import_clip":
                self._import_recipe_from_clipboard()

    # ------------------------------------------------------------------
    # 6. Recipes Manager
    # ------------------------------------------------------------------
    def flow_recipes_manager(self) -> None:
        while True:
            self.render_header("Recipes & Python Adapters Manager")
            recipes = load_all_recipes(self.paths.recipes_dir)
            adapters = load_all_adapters(self.paths.adapters_dir)

            table = Table(box=box.SIMPLE_HEAVY, expand=True)
            table.add_column("Type", no_wrap=True)
            table.add_column("Name", style="bold cyan", no_wrap=True)
            table.add_column("Mode", no_wrap=True)
            table.add_column("Discovery", no_wrap=True)
            table.add_column("Download", no_wrap=True)
            table.add_column("Domains", overflow="fold")
            table.add_column("Description", overflow="fold")
            for name, (adp, _) in sorted(adapters.items()):
                table.add_row("[magenta]Python[/magenta]", name, adp.mode, "custom", "custom", ", ".join(adp.domains) or "*", adp.description)
            for name, (rec, _) in sorted(recipes.items()):
                table.add_row("[green]JSON[/green]", name, rec.mode, rec.discovery_type, rec.download.method, ", ".join(rec.domains) or "*", rec.description)
            console.print(table)
            console.print()

            action = _ask_select(
                "Recipe & Adapter controls:",
                [
                    Choice("🤖 Build a new recipe/adapter with AI CLI (Antigravity / Codex / Claude)", value="ai_setup"),
                    Choice("📋 Import AI-generated recipe JSON from clipboard", value="import_clip"),
                    Choice("📂 Import recipe from a .json file", value="import_file"),
                    Choice("👀 View a recipe or adapter source file", value="view"),
                    Choice("🧪 Test which recipe/adapter matches a URL", value="test_match"),
                    Choice("📁 Open recipes/ folder in File Explorer", value="open_dir"),
                    Choice("📁 Open adapters/ folder in File Explorer", value="open_adapters"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )

            if action in (None, "back"):
                return
            elif action == "ai_setup":
                self.flow_ai_setup()
            elif action == "import_clip":
                self._import_recipe_from_clipboard()
            elif action == "import_file":
                raw_path = _ask_text("Path to recipe JSON file:")
                if raw_path:
                    try:
                        rec = load_recipe_file(Path(raw_path.strip().strip('"')).expanduser())
                        saved = save_recipe(rec, self.paths.recipes_dir)
                        console.print(f"  [green]Installed recipe '{rec.name}' -> {saved}[/green]")
                    except RecipeError as exc:
                        console.print(f"  [red]Invalid recipe:[/red] {exc}")
                    _pause()
            elif action == "view":
                all_items = [(f"[Python] {n}", p, "python") for n, (_, p) in sorted(adapters.items())] + [
                    (f"[JSON]   {n}", p, "json") for n, (_, p) in sorted(recipes.items())
                ]
                if not all_items:
                    continue
                picked = _ask_select(
                    "Select file to view:",
                    [Choice(label, value=str(i)) for i, (label, _, _) in enumerate(all_items)] + [Choice("← Cancel", value="cancel")],
                )
                if picked and picked != "cancel":
                    _, path, lexer = all_items[int(picked)]
                    console.print()
                    console.print(Syntax(path.read_text(encoding="utf-8"), lexer, theme="monokai", line_numbers=True))
                    _pause()
            elif action == "test_match":
                test_url = _ask_text("Enter URL to test matching:", validate=_validate_url)
                if test_url:
                    try:
                        kind, matched = self.runner.resolve_handler(test_url.strip())
                        console.print(f"  [green]Matched ({kind}):[/green] [bold]{matched.name}[/bold]")
                    except RecipeError as exc:
                        console.print(f"  [yellow]{exc}[/yellow]")
                    _pause()
            elif action == "open_dir":
                _open_in_os(self.paths.recipes_dir)
                _pause()
            elif action == "open_adapters":
                _open_in_os(self.paths.adapters_dir)
                _pause()

    def _import_recipe_from_clipboard(self) -> None:
        raw = _read_from_clipboard()
        if not raw or not raw.strip():
            console.print("  [yellow]Clipboard is empty. Copy the JSON output from Codex Plus or Gemini Pro first.[/yellow]")
            _pause()
            return

        text = raw.strip()
        # Strip optional ```json ... ``` markdown fences
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        try:
            data = json.loads(text)
            rec = Recipe.model_validate(data)
            saved = save_recipe(rec, self.paths.recipes_dir)
            console.print(f"  [bold green]Validated & installed recipe '{rec.name}' -> {saved}[/bold green]")
        except Exception as exc:
            console.print(f"  [bold red]Clipboard content is not a valid bulkdl recipe JSON:[/bold red]\n  {exc}")
        _pause()

    # ------------------------------------------------------------------
    # 7. Verify Disk Files, Settings, and Export / Import Setup Data
    # ------------------------------------------------------------------
    def flow_verify_files(self) -> None:
        self.render_header("Verify Downloaded Files on Disk")
        present, missing = self.db.verify_downloaded_files()
        console.print(
            Panel.fit(
                f"[green]Present on disk:[/green] {len(present)} file(s)\n"
                f"[{'red' if missing else 'green'}]Missing from disk:[/{'red' if missing else 'green'}] {len(missing)} file(s)",
                border_style="green" if not missing else "yellow",
            )
        )
        if missing:
            table = Table(box=box.SIMPLE_HEAVY, expand=True)
            table.add_column("ID", justify="right", no_wrap=True)
            table.add_column("Handler", no_wrap=True)
            table.add_column("Title", overflow="fold")
            table.add_column("Expected Path", overflow="fold")
            for rec in missing[:25]:
                table.add_row(str(rec.id), rec.recipe_name, rec.title[:40], rec.file_path)
            console.print(table)
            if _ask_confirm("Prune missing entries from SQLite so future runs will re-download them?", default=False):
                removed = self.db.delete_download_records([r.id for r in missing])
                console.print(f"  [green]Pruned {removed} missing record(s).[/green]")
        _pause()

    def flow_portability(self) -> None:
        while True:
            self.render_header("Export & Import Setup Data")
            action = _ask_select(
                "Choose a setup data action:",
                [
                    Choice("📤 Export setup data to a portable .zip bundle", value="export"),
                    Choice("📥 Import setup data from a .zip bundle", value="import"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )
            if action in (None, "back"):
                return
            elif action == "export":
                default_zip = str(default_export_path(self.paths.root))
                out_raw = _ask_text("Save export ZIP to:", default=default_zip)
                if not out_raw:
                    continue
                include_hist = _ask_confirm("Include downloaded-items skip history in the export?", default=False)
                summary = export_setup_bundle(
                    self.paths,
                    self.db,
                    Path(out_raw.strip().strip('"')),
                    include_history=include_hist,
                )
                console.print(
                    Panel.fit(
                        f"[bold green]Setup exported![/bold green]\n"
                        f"Archive:          [cyan]{summary.archive_path}[/cyan]\n"
                        f"JSON recipes:     {summary.recipes_count}\n"
                        f"Python adapters:  {summary.adapters_count}\n"
                        f"Queued jobs:      {summary.jobs_count}\n"
                        f"Download history: {summary.downloads_count}",
                        border_style="green",
                    )
                )
                _pause()
            elif action == "import":
                in_raw = _ask_text("Path to bulkdl-setup-*.zip file:")
                if not in_raw:
                    continue
                overwrite = _ask_confirm("Overwrite existing recipes, adapters, and settings if they already exist?", default=False)
                import_hist = _ask_confirm("Import download skip-history if present in the bundle?", default=True)
                try:
                    summary = import_setup_bundle(
                        self.paths,
                        self.db,
                        Path(in_raw.strip().strip('"')),
                        overwrite=overwrite,
                        import_history=import_hist,
                    )
                    console.print(
                        Panel.fit(
                            f"[bold green]Setup imported![/bold green]\n"
                            f"JSON recipes:     [green]{summary.recipes_imported} imported[/green], [yellow]{summary.recipes_skipped} skipped[/yellow]\n"
                            f"Python adapters:  [green]{summary.adapters_imported} imported[/green], [yellow]{summary.adapters_skipped} skipped[/yellow]\n"
                            f"Queued jobs:      [green]{summary.jobs_imported} imported[/green], [yellow]{summary.jobs_skipped} skipped[/yellow]\n"
                            f"Download history: [green]{summary.downloads_imported} imported[/green], [yellow]{summary.downloads_skipped} skipped[/yellow]\n"
                            f"Settings updated: {'yes' if summary.settings_imported else 'no'}",
                            border_style="green",
                        )
                    )
                except Exception as exc:
                    console.print(f"  [bold red]Import failed:[/bold red] {exc}")
                _pause()

    def flow_settings(self) -> None:
        while True:
            self.render_header("Settings")
            settings = load_settings(self.paths.state_dir)
            dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)

            table = Table(box=box.SIMPLE_HEAVY, expand=True)
            table.add_column("Setting", style="bold cyan", no_wrap=True)
            table.add_column("Current Value", overflow="fold")
            table.add_row("Default Downloads Folder", str(dl_root))
            table.add_row("Default NEW Limit", str(settings.default_limit) if settings.default_limit is not None else "all")
            table.add_row("Default AI CLI Provider", settings.default_provider)
            table.add_row("Default Delay (seconds)", str(settings.default_delay) if settings.default_delay is not None else "(recipe default)")
            table.add_row("Re-download Missing Files", str(settings.verify_files_by_default))
            console.print(table)
            console.print()

            action = _ask_select(
                "Edit a setting:",
                [
                    Choice("📁 Change default downloads folder", value="download_dir"),
                    Choice("🔢 Change default NEW download limit", value="limit"),
                    Choice("🤖 Change default AI CLI provider", value="provider"),
                    Choice("⏱  Change default delay between downloads", value="delay"),
                    Choice("🩺 Toggle verify missing files by default", value="verify"),
                    Choice("🔄 Reset all settings to defaults", value="reset"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )
            if action in (None, "back"):
                return
            elif action == "download_dir":
                raw = _ask_text("New default downloads folder (leave blank to use workspace default):", default=str(dl_root))
                if raw is not None:
                    cleaned = raw.strip().strip('"')
                    if cleaned:
                        target = Path(cleaned).expanduser().resolve()
                        target.mkdir(parents=True, exist_ok=True)
                        settings.default_download_dir = str(target)
                    else:
                        settings.default_download_dir = None
                    save_settings(self.paths.state_dir, settings)
            elif action == "limit":
                raw = _ask_text("Default NEW limit (blank = all):", default=str(settings.default_limit or ""), validate=_validate_optional_pos_int)
                if raw is not None:
                    settings.default_limit = _parse_optional_int(raw)
                    save_settings(self.paths.state_dir, settings)
            elif action == "provider":
                picked = _ask_select(
                    "Default AI CLI provider:",
                    [Choice(p.display_name, value=p.key) for p in detect_providers()],
                )
                if picked:
                    settings.default_provider = picked
                    save_settings(self.paths.state_dir, settings)
            elif action == "delay":
                raw = _ask_text("Default delay in seconds (blank = use recipe default):", default=str(settings.default_delay or ""))
                if raw is not None:
                    cleaned = raw.strip()
                    settings.default_delay = float(cleaned) if cleaned else None
                    save_settings(self.paths.state_dir, settings)
            elif action == "verify":
                settings.verify_files_by_default = not settings.verify_files_by_default
                save_settings(self.paths.state_dir, settings)
            elif action == "reset":
                save_settings(self.paths.state_dir, UserSettings())

    # ------------------------------------------------------------------
    # 8. Workspace, Folders & Maintenance Controls
    # ------------------------------------------------------------------
    def flow_tools_menu(self) -> bool:
        while True:
            self.render_header("Workspace & Controls")
            settings = load_settings(self.paths.state_dir)
            dl_root = resolve_downloads_root(self.paths.downloads_dir, settings)
            action = _ask_select(
                "Workspace controls:",
                [
                    Separator("── OPEN FOLDERS ───────────────────────────────────────────"),
                    Choice(f"📁 Open Downloads folder ({dl_root})", value="open_downloads"),
                    Choice(f"📁 Open Recipes folder ({self.paths.recipes_dir})", value="open_recipes"),
                    Choice(f"📁 Open Python Adapters folder ({self.paths.adapters_dir})", value="open_adapters"),
                    Choice(f"📁 Open Inspections folder ({self.paths.inspections_dir})", value="open_inspections"),
                    Separator("── QUEUE MAINTENANCE ──────────────────────────────────────"),
                    Choice("🔄 Reset failed & partial jobs back to pending", value="retry_failed"),
                    Choice("🧹 Clear completed jobs from queue (keeps download history)", value="clear_done"),
                    Choice("🗑  Clear ALL queued jobs (keeps download history)", value="clear_all"),
                    Separator("── DIAGNOSTICS & BROWSER ENGINE ───────────────────────────"),
                    Choice("🩺 Run System Doctor (Python, Playwright, DB, Recipes, AI CLIs)", value="doctor"),
                    Choice("🌐 Install / update Playwright Chromium browser", value="install_playwright"),
                    Separator("── UNINSTALL ──────────────────────────────────────────────"),
                    Choice("💣 Uninstall bulkdl (keep files or delete all data)", value="uninstall"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )
            if action in (None, "back"):
                return False
            elif action == "open_downloads":
                _open_in_os(dl_root)
                _pause()
            elif action == "open_recipes":
                _open_in_os(self.paths.recipes_dir)
                _pause()
            elif action == "open_adapters":
                _open_in_os(self.paths.adapters_dir)
                _pause()
            elif action == "open_inspections":
                _open_in_os(self.paths.inspections_dir)
                _pause()
            elif action == "retry_failed":
                cnt = self.db.reset_jobs(statuses=("failed", "partial"))
                console.print(f"  [green]Reset {cnt} job(s) back to pending.[/green]")
                _pause()
            elif action == "clear_done":
                cnt = self.db.clear_jobs(status="completed")
                console.print(f"  [green]Cleared {cnt} completed job(s).[/green]")
                _pause()
            elif action == "clear_all":
                if _ask_confirm("Clear ALL queued jobs? (Downloaded files and skip-history stay safe.)", default=False):
                    cnt = self.db.clear_jobs()
                    console.print(f"  [yellow]Cleared {cnt} job(s).[/yellow]")
                    _pause()
            elif action == "doctor":
                self._run_doctor_interactive()
            elif action == "install_playwright":
                console.print("\n  [cyan]Running `python -m playwright install chromium`...[/cyan]\n")
                try:
                    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
                    console.print("\n  [bold green]Playwright Chromium is installed and ready![/bold green]")
                except Exception as exc:
                    console.print(f"\n  [red]Playwright install failed:[/red] {exc}")
                _pause()
            elif action == "uninstall":
                if self.flow_uninstall():
                    return True

    def flow_uninstall(self) -> bool:
        self.render_header("Uninstall bulkdl")
        picked = _ask_select(
            "Choose how you want to uninstall bulkdl:",
            [
                Choice("📦 Uninstall bulkdl only — KEEP all files (downloads, recipes, adapters, history)", value="keep-files"),
                Choice("🧹 Uninstall bulkdl & delete workspace data — KEEP downloaded files", value="delete-app-data"),
                Choice("🗑  Uninstall bulkdl & DELETE ALL files (workspace data + downloaded files)", value="delete-all"),
                Choice("←  Cancel", value="cancel"),
            ],
        )
        if picked in (None, "cancel"):
            return False

        mode: UninstallMode = picked  # type: ignore[assignment]
        plan = build_uninstall_plan(self.paths, mode=mode)

        from bulkdl.cli import _format_uninstall_plan_lines

        console.print()
        console.print(Panel.fit(_format_uninstall_plan_lines(plan), title="Uninstall Plan", border_style="yellow"))
        console.print()

        confirm_prompt = (
            "Permanently delete ALL workspace data & downloaded files and uninstall bulkdl?"
            if mode == "delete-all"
            else "Proceed with uninstalling bulkdl?"
        )
        if not _ask_confirm(confirm_prompt, default=False):
            console.print("  [yellow]Uninstall cancelled.[/yellow]")
            _pause()
            return False

        # Release DB/runner references before removing .bulkdl/state.db on Windows
        self.runner = None  # type: ignore[assignment]
        self.db = None  # type: ignore[assignment]
        gc.collect()

        result = execute_uninstall(plan, dry_run=False, uninstall_package=True)

        summary_lines = [
            f"[bold]Package:[/bold] {result.package_message}",
            f"[bold]Deleted:[/bold] {len(result.deleted_paths)} path(s)",
            f"[bold]Kept:[/bold]    {len(result.kept_paths)} folder(s)",
        ]
        for kept in result.kept_paths:
            summary_lines.append(f"  • Kept: {kept}")
        if plan.editable_source_dir:
            summary_lines.append(f"  • Preserved source repo: {plan.editable_source_dir}")
        for warn in result.warnings:
            summary_lines.append(f"[yellow]Warning:[/yellow] {warn}")

        console.print()
        console.print(
            Panel.fit(
                "\n".join(summary_lines),
                title="Uninstall Complete" if result.package_uninstalled else "Uninstall Finished With Warnings",
                border_style="green" if result.package_uninstalled else "yellow",
            )
        )
        console.print()
        return True

    def _run_doctor_interactive(self) -> None:
        from bulkdl.cli import doctor as cli_doctor

        self.render_header("System Doctor")
        cli_doctor()
        _pause()


def launch_interactive_cli(root: Optional[Path] = None) -> None:
    InteractiveCLI(root=root).run()
