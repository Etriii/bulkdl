"""Interactive Rich + Questionary CLI dashboard for bulkdl."""

from __future__ import annotations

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

from bulkdl.config import WorkspacePaths, get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.inspector import inspect_browser, inspect_http, save_inspection_artifacts
from bulkdl.models import DownloadRecord, JobRecord, Recipe
from bulkdl.recipes import (
    RecipeError,
    load_all_recipes,
    load_recipe_file,
    match_recipe_for_url,
    save_recipe,
)
from bulkdl.runner import JobRunner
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

        grid = Table.grid(expand=True)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_column(ratio=1)
        grid.add_row(
            f"[bold cyan]Downloads[/bold cyan]\n[white]{stats['downloads_count']}[/white] files ({format_bytes(stats['downloads_bytes'])})",
            f"[bold cyan]Queue[/bold cyan]\n[cyan]{stats['jobs_pending']}[/cyan] pending • [green]{stats['jobs_completed']}[/green] done • [red]{stats['jobs_failed']}[/red] failed",
            f"[bold cyan]Recipes[/bold cyan]\n[white]{len(recipes)}[/white] installed",
            f"[bold cyan]Workspace[/bold cyan]\n[dim]{self.paths.root}[/dim]",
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
                    Choice(f"🎯  Select a queued URL to manage / download ({stats['jobs_total']} total)", value="manage_queue"),
                    Choice(f"🚀  Run all queued jobs{pending_badge}", value="run_all"),
                    Choice("📥  Batch-add URLs from a text file", value="add_file"),
                    Separator("── LIBRARY & HISTORY ──────────────────────────────────────"),
                    Choice(f"📜  Browse all downloads — paginated ({stats['downloads_count']} files)", value="browse_downloads"),
                    Separator("── AI FLOW & RECIPES ──────────────────────────────────────"),
                    Choice("🧠  Inspect a site's download flow (Codex Plus / Gemini Pro)", value="inspect"),
                    Choice("🧩  Recipes manager (view, import, paste from clipboard)", value="recipes"),
                    Separator("── WORKSPACE & CONTROLS ───────────────────────────────────"),
                    Choice("🛠   Workspace folders, Playwright setup & maintenance", value="tools"),
                    Choice("🚪  Exit bulkdl", value="exit"),
                ],
            )

            if choice in (None, "exit"):
                console.print("\n[cyan]Goodbye! Happy downloading.[/cyan]\n")
                return
            elif choice == "add_url":
                self.flow_add_url()
            elif choice == "manage_queue":
                self.flow_manage_queue()
            elif choice == "run_all":
                self.flow_run_all()
            elif choice == "add_file":
                self.flow_add_from_file()
            elif choice == "browse_downloads":
                self.flow_browse_downloads()
            elif choice == "inspect":
                self.flow_inspect_site()
            elif choice == "recipes":
                self.flow_recipes_manager()
            elif choice == "tools":
                self.flow_tools_menu()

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
            try:
                auto_recipe = match_recipe_for_url(url, recipes)
                auto_label = f"Auto-detect (matched: {auto_recipe.name} [{auto_recipe.mode}])"
            except RecipeError:
                auto_label = "Auto-detect (no exact match yet)"

            recipe_choices = [Choice(auto_label, value="auto")]
            for name, (rec, _) in sorted(recipes.items()):
                recipe_choices.append(Choice(f"{name}  ({rec.mode} / {rec.discovery_type})", value=name))
            selected_recipe = _ask_select("Select site recipe:", recipe_choices)
            if selected_recipe is None:
                return

            limit_raw = _ask_text(
                "How many NEW resources to download? (already-downloaded are skipped; blank = all):",
                default="15",
                validate=_validate_optional_pos_int,
            )
            if limit_raw is None:
                return
            limit_count = _parse_optional_int(limit_raw)

            default_out = str((self.paths.downloads_dir / url_to_slug(url)).resolve())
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

        limit_raw = _ask_text("Max NEW downloads per URL (blank = all):", default="20", validate=_validate_optional_pos_int)
        if limit_raw is None:
            return
        limit_count = _parse_optional_int(limit_raw)

        base_out_raw = _ask_text("Base output directory:", default=str(self.paths.downloads_dir))
        if base_out_raw is None:
            return
        base_out = Path(base_out_raw.strip() or str(self.paths.downloads_dir)).expanduser().resolve()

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
            self.render_header("Recipes Manager")
            recipes = load_all_recipes(self.paths.recipes_dir)

            table = Table(box=box.SIMPLE_HEAVY, expand=True)
            table.add_column("Name", style="bold cyan", no_wrap=True)
            table.add_column("Mode", no_wrap=True)
            table.add_column("Discovery", no_wrap=True)
            table.add_column("Download", no_wrap=True)
            table.add_column("Domains", overflow="fold")
            table.add_column("Description", overflow="fold")
            for name, (rec, _) in sorted(recipes.items()):
                table.add_row(name, rec.mode, rec.discovery_type, rec.download.method, ", ".join(rec.domains) or "*", rec.description)
            console.print(table)
            console.print()

            action = _ask_select(
                "Recipe controls:",
                [
                    Choice("📋 Import AI-generated recipe JSON from clipboard", value="import_clip"),
                    Choice("📂 Import recipe from a .json file", value="import_file"),
                    Choice("👀 View a recipe's JSON configuration", value="view"),
                    Choice("🧪 Test which recipe matches a URL", value="test_match"),
                    Choice("📁 Open recipes/ folder in File Explorer", value="open_dir"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )

            if action in (None, "back"):
                return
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
                if not recipes:
                    continue
                picked = _ask_select("Select recipe to view:", [Choice(n, value=n) for n in sorted(recipes)] + [Choice("← Cancel", value="cancel")])
                if picked and picked != "cancel":
                    _, path = recipes[picked]
                    console.print()
                    console.print(Syntax(path.read_text(encoding="utf-8"), "json", theme="monokai", line_numbers=True))
                    _pause()
            elif action == "test_match":
                test_url = _ask_text("Enter URL to test recipe matching:", validate=_validate_url)
                if test_url:
                    try:
                        matched = match_recipe_for_url(test_url.strip(), recipes)
                        console.print(f"  [green]Matched recipe:[/green] [bold]{matched.name}[/bold] (mode={matched.mode}, discovery={matched.discovery_type})")
                    except RecipeError as exc:
                        console.print(f"  [yellow]{exc}[/yellow]")
                    _pause()
            elif action == "open_dir":
                _open_in_os(self.paths.recipes_dir)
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
    # 7. Workspace, Folders & Maintenance Controls
    # ------------------------------------------------------------------
    def flow_tools_menu(self) -> None:
        while True:
            self.render_header("Workspace & Controls")
            action = _ask_select(
                "Workspace controls:",
                [
                    Separator("── OPEN FOLDERS ───────────────────────────────────────────"),
                    Choice(f"📁 Open Downloads folder ({self.paths.downloads_dir})", value="open_downloads"),
                    Choice(f"📁 Open Recipes folder ({self.paths.recipes_dir})", value="open_recipes"),
                    Choice(f"📁 Open Inspections folder ({self.paths.inspections_dir})", value="open_inspections"),
                    Separator("── QUEUE MAINTENANCE ──────────────────────────────────────"),
                    Choice("🔄 Reset failed & partial jobs back to pending", value="retry_failed"),
                    Choice("🧹 Clear completed jobs from queue (keeps download history)", value="clear_done"),
                    Choice("🗑  Clear ALL queued jobs (keeps download history)", value="clear_all"),
                    Separator("── BROWSER ENGINE ─────────────────────────────────────────"),
                    Choice("🌐 Install / update Playwright Chromium browser", value="install_playwright"),
                    Choice("←  Back to Main Dashboard", value="back"),
                ],
            )
            if action in (None, "back"):
                return
            elif action == "open_downloads":
                _open_in_os(self.paths.downloads_dir)
                _pause()
            elif action == "open_recipes":
                _open_in_os(self.paths.recipes_dir)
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
            elif action == "install_playwright":
                console.print("\n  [cyan]Running `python -m playwright install chromium`...[/cyan]\n")
                try:
                    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)
                    console.print("\n  [bold green]Playwright Chromium is installed and ready![/bold green]")
                except Exception as exc:
                    console.print(f"\n  [red]Playwright install failed:[/red] {exc}")
                _pause()


def launch_interactive_cli(root: Optional[Path] = None) -> None:
    InteractiveCLI(root=root).run()
