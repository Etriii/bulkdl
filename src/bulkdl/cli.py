"""Typer + Rich command-line interface for bulkdl with categorized command panels."""

from __future__ import annotations

import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from bulkdl.adapters import load_all_adapters
from bulkdl.browser_session import has_blocking_playwright_input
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
from bulkdl.portability import export_setup_bundle, import_setup_bundle
from bulkdl.preflight import PreflightReport, check_url_feasibility
from bulkdl.providers import detect_providers, get_provider, run_provider_setup
from bulkdl.recipes import (
    RecipeError,
    load_all_recipes,
    load_recipe_file,
    match_recipe_for_url,
    recipe_json_schema,
    save_recipe,
)
from bulkdl.runner import JobRunner
from bulkdl.settings import UserSettings, load_settings, resolve_downloads_root, save_settings
from bulkdl.uninstall import (
    UninstallMode,
    UninstallPlan,
    build_uninstall_plan,
    execute_uninstall,
)
from bulkdl.utils import format_bytes, url_to_slug

console = Console()

PANEL_INTERACTIVE = "1. Interactive"
PANEL_DOWNLOAD = "2. Downloading & Queue"
PANEL_AI_RECIPES = "3. AI Setup & Recipes"
PANEL_LIBRARY = "4. Library & History"
PANEL_SETTINGS = "5. Setup Data & Settings"

app = typer.Typer(
    name="bulkdl",
    help="Scalable recipe-driven bulk resource downloader with interactive CLI, AI provider setup, and SQLite deduplication.",
    invoke_without_command=True,
    rich_markup_mode="rich",
)
queue_app = typer.Typer(help="Inspect, edit, retry, or clear queued download URLs.", no_args_is_help=True)
filter_app = typer.Typer(help="Configure reusable category & filter search sets, then batch-queue or download matching filters.", no_args_is_help=True)
recipe_app = typer.Typer(help="List, validate, import, test, or remove JSON recipes & Python adapters.", no_args_is_help=True)
config_app = typer.Typer(help="View or change persistent settings (default download folder, limit, AI provider).", no_args_is_help=True)
data_app = typer.Typer(help="Export or import portable setup bundles (recipes, adapters, queue, settings, optional history).", no_args_is_help=True)

app.add_typer(queue_app, name="queue", rich_help_panel=PANEL_DOWNLOAD)
app.add_typer(filter_app, name="filter", rich_help_panel=PANEL_DOWNLOAD)
app.add_typer(recipe_app, name="recipe", rich_help_panel=PANEL_AI_RECIPES)
app.add_typer(config_app, name="config", rich_help_panel=PANEL_SETTINGS)
app.add_typer(data_app, name="data", rich_help_panel=PANEL_SETTINGS)


def _workspace(root: Optional[Path] = None) -> tuple[WorkspacePaths, StateDB, UserSettings]:
    paths = get_workspace_paths(root)
    paths.ensure_dirs()
    db = StateDB(paths.db_path)
    settings = load_settings(paths.state_dir)
    return paths, db, settings


def _default_output_for_url(paths: WorkspacePaths, settings: UserSettings, url: str, out: Optional[Path]) -> Path:
    if out is not None:
        return out.expanduser().resolve()
    base = resolve_downloads_root(paths.downloads_dir, settings)
    return (base / url_to_slug(url)).resolve()


def _open_folder_in_os(target: Path) -> None:
    resolved = target.expanduser().resolve()
    resolved.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved)])


# =====================================================================
# 1. Interactive
# =====================================================================
@app.callback()
def _root_callback(ctx: typer.Context) -> None:
    """Launch the interactive CLI dashboard when called with no subcommand."""
    if ctx.invoked_subcommand is None:
        from bulkdl.tui import launch_interactive_cli

        launch_interactive_cli()


@app.command("ui", rich_help_panel=PANEL_INTERACTIVE)
def ui_command() -> None:
    """Launch the interactive arrow-key CLI dashboard (same as running `bulkdl`)."""
    from bulkdl.tui import launch_interactive_cli

    launch_interactive_cli()


# =====================================================================
# 2. Downloading & Queue
# =====================================================================
@app.command(rich_help_panel=PANEL_DOWNLOAD)
def download(
    url: str = typer.Argument(..., help="URL path to download resources from."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW resources to download (skips already-downloaded)."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output directory (defaults to configured downloads folder / <url-slug>)."),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe/adapter name or 'auto'."),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", min=1, help="Max pages to scan."),
    delay: Optional[float] = typer.Option(None, "--delay", min=0.0, help="Delay in seconds between downloads."),
    headed: Optional[bool] = typer.Option(None, "--headed/--headless", help="Override browser visibility."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview NEW vs SKIPPED items without downloading."),
    verify_files: Optional[bool] = typer.Option(None, "--verify-files/--no-verify-files", help="Re-download if the previously saved file is missing on disk."),
) -> None:
    """One-shot shortcut: queue a URL and immediately download up to N NEW resources."""
    paths, db, settings = _workspace()
    job_out = _default_output_for_url(paths, settings, url, out)
    job, _ = db.add_job(
        url=url,
        output_dir=str(job_out),
        limit_count=limit,
        recipe_name=None if recipe == "auto" else recipe,
    )
    runner = JobRunner(paths, db)
    headless_override = None if headed is None else (not headed)
    eff_delay = delay if delay is not None else settings.default_delay
    eff_verify = settings.verify_files_by_default if verify_files is None else verify_files

    console.rule(f"[bold cyan]Downloading[/bold cyan] {url}")
    try:
        summary = runner.run_job(
            job,
            limit_override=limit,
            max_pages=max_pages,
            delay_override=eff_delay,
            headless_override=headless_override,
            dry_run=dry_run,
            verify_existing_files=eff_verify,
            on_log=lambda msg: console.print(f"  {msg}"),
        )
    except RecipeError as exc:
        console.print(f"[bold red]Recipe error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    res = summary.result
    console.print(
        Panel.fit(
            f"Handler: [bold]{summary.recipe_name}[/bold]\n"
            f"Saved to: [cyan]{job.output_dir}[/cyan]\n"
            f"Pages scanned: {res.pages_scanned} | "
            f"[green]New downloaded: {res.downloaded}[/green] | "
            f"[yellow]Skipped (already downloaded): {res.skipped}[/yellow] | "
            f"[red]Failed: {res.failed}[/red]\n"
            f"Result: {res.stopped_reason}" + (f" ({res.error})" if res.error else ""),
            title="Download Complete" if not dry_run else "Dry Run Complete",
        )
    )


@app.command(rich_help_panel=PANEL_DOWNLOAD)
def add(
    urls: list[str] = typer.Argument(None, help="One or more URLs to queue for downloading."),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file with one URL per line (# comments ignored)."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW resources to download per URL (skips already-downloaded)."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output directory (defaults to configured downloads folder / <url-slug>)."),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe or Python adapter name, or 'auto'."),
    allow_duplicate: bool = typer.Option(False, "--allow-duplicate", help="Queue even if this URL is already pending."),
) -> None:
    """Queue one or many URLs for scalable batch downloading."""
    paths, db, settings = _workspace()
    target_urls: list[str] = list(urls or [])
    if file is not None:
        if not file.exists():
            console.print(f"[bold red]URL file not found:[/bold red] {file}")
            raise typer.Exit(code=1)
        for line in file.read_text(encoding="utf-8").splitlines():
            cleaned = line.strip()
            if cleaned and not cleaned.startswith("#"):
                target_urls.append(cleaned)

    if not target_urls:
        console.print("[yellow]No URLs provided. Pass URLs as arguments or use --file urls.txt.[/yellow]")
        raise typer.Exit(code=1)

    runner = JobRunner(paths, db)
    table = Table(title="Queued URLs")
    table.add_column("Job ID", justify="right", no_wrap=True)
    table.add_column("Action", no_wrap=True)
    table.add_column("Handler", no_wrap=True)
    table.add_column("New Limit", justify="right", no_wrap=True)
    table.add_column("Output Dir", overflow="fold")
    table.add_column("URL", overflow="fold")

    for url in target_urls:
        matched_name: Optional[str] = None
        try:
            _, matched = runner.resolve_handler(url, preferred_name=recipe)
            matched_name = matched.name
        except RecipeError:
            matched_name = None if recipe == "auto" else recipe

        if out is not None and len(target_urls) > 1:
            job_out = (out.expanduser() / url_to_slug(url)).resolve()
        else:
            job_out = _default_output_for_url(paths, settings, url, out)

        job, created = db.add_job(
            url=url,
            output_dir=str(job_out),
            limit_count=limit,
            recipe_name=matched_name if recipe != "auto" else None,
            allow_duplicate=allow_duplicate,
        )
        table.add_row(
            str(job.id),
            "[green]Added[/green]" if created else "[yellow]Updated[/yellow]",
            matched_name or "[red]unmatched[/red]",
            str(job.limit_count) if job.limit_count is not None else "all",
            str(job.output_dir),
            job.url,
        )

    console.print(table)


@app.command(rich_help_panel=PANEL_DOWNLOAD)
def run(
    job_id: Optional[int] = typer.Option(None, "--job-id", help="Run only a specific job ID."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Override max NEW downloads per job for this run."),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", min=1, help="Safety cap on pages scanned per job."),
    delay: Optional[float] = typer.Option(None, "--delay", min=0.0, help="Override delay (seconds) between downloads."),
    headed: Optional[bool] = typer.Option(None, "--headed/--headless", help="Override browser visibility for browser recipes."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Discover and show NEW vs SKIPPED items without downloading."),
    include_completed: bool = typer.Option(False, "--include-completed", "--all", help="Also re-run completed jobs to fetch additional NEW items."),
    verify_files: Optional[bool] = typer.Option(None, "--verify-files/--no-verify-files", help="Re-download items whose local file was deleted from disk."),
) -> None:
    """Execute queued download jobs, skipping already-downloaded resources."""
    paths, db, settings = _workspace()
    runner = JobRunner(paths, db)

    if job_id is not None:
        job = db.get_job(job_id)
        if job is None:
            console.print(f"[bold red]Job #{job_id} not found.[/bold red]")
            raise typer.Exit(code=1)
        jobs = [job]
    else:
        jobs = db.get_runnable_jobs(include_completed=include_completed)

    if not jobs:
        console.print("[yellow]No runnable jobs in the queue. Add URLs with `bulkdl add <url>` or pass `--include-completed`.[/yellow]")
        return

    headless_override = None if headed is None else (not headed)
    eff_delay = delay if delay is not None else settings.default_delay
    eff_verify = settings.verify_files_by_default if verify_files is None else verify_files

    summary_table = Table(title="Run Summary" + (" (DRY RUN)" if dry_run else ""))
    summary_table.add_column("Job", justify="right", no_wrap=True)
    summary_table.add_column("Handler", no_wrap=True)
    summary_table.add_column("Pages", justify="right", no_wrap=True)
    summary_table.add_column("New", justify="right", style="green", no_wrap=True)
    summary_table.add_column("Skipped", justify="right", style="yellow", no_wrap=True)
    summary_table.add_column("Failed", justify="right", style="red", no_wrap=True)
    summary_table.add_column("Status", overflow="fold")

    for job in jobs:
        console.rule(f"[bold cyan]Job #{job.id}[/bold cyan] {job.url}")
        try:
            summary = runner.run_job(
                job,
                limit_override=limit,
                max_pages=max_pages,
                delay_override=eff_delay,
                headless_override=headless_override,
                dry_run=dry_run,
                verify_existing_files=eff_verify,
                on_log=lambda msg: console.print(f"  {msg}"),
            )
            res = summary.result
            status_text = res.stopped_reason if not res.error else f"{res.stopped_reason}: {res.error}"
            summary_table.add_row(
                str(job.id),
                summary.recipe_name,
                str(res.pages_scanned),
                str(res.downloaded),
                str(res.skipped),
                str(res.failed),
                status_text,
            )
        except RecipeError as exc:
            console.print(f"  [bold red]Recipe error:[/bold red] {exc}")
            if not dry_run:
                db.update_job(job.id, status="failed", last_error=str(exc))
            summary_table.add_row(str(job.id), "-", "0", "0", "0", "0", f"error: {exc}")

    console.print()
    console.print(summary_table)


@queue_app.command("list")
def queue_list(
    status: Optional[str] = typer.Option(None, "--status", help="Filter by status (pending, running, partial, completed, failed)."),
) -> None:
    """Show all queued URL jobs."""
    _, db, _ = _workspace()
    jobs = db.list_jobs(status=status)
    if not jobs:
        console.print("[yellow]Queue is empty.[/yellow]")
        return

    table = Table(title="Download Queue")
    table.add_column("ID", justify="right", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Handler", no_wrap=True)
    table.add_column("Limit", justify="right", no_wrap=True)
    table.add_column("New", justify="right", style="green", no_wrap=True)
    table.add_column("Skipped", justify="right", style="yellow", no_wrap=True)
    table.add_column("Failed", justify="right", style="red", no_wrap=True)
    table.add_column("URL", overflow="fold")

    for j in jobs:
        table.add_row(
            str(j.id),
            j.status,
            j.recipe_name or "auto",
            str(j.limit_count) if j.limit_count is not None else "all",
            str(j.downloaded_total),
            str(j.skipped_total),
            str(j.failed_total),
            j.url,
        )
    console.print(table)


@queue_app.command("edit")
def queue_edit(
    job_id: int = typer.Argument(..., help="Job ID to edit."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="New download limit."),
    clear_limit: bool = typer.Option(False, "--no-limit", help="Remove download limit (download all)."),
    recipe: Optional[str] = typer.Option(None, "--recipe", "-r", help="Recipe/adapter name, or 'auto'."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="New output directory."),
) -> None:
    """Update limit, recipe/adapter, or output folder for a queued job."""
    _, db, _ = _workspace()
    job = db.get_job(job_id)
    if job is None:
        console.print(f"[red]Job #{job_id} not found.[/red]")
        raise typer.Exit(code=1)

    new_limit = None if clear_limit else (limit if limit is not None else job.limit_count)
    new_recipe = None if recipe == "auto" else (recipe if recipe is not None else job.recipe_name)
    new_out = str(out.expanduser().resolve()) if out is not None else job.output_dir
    updated = db.edit_job(job_id, limit_count=new_limit, recipe_name=new_recipe, output_dir=new_out)
    assert updated is not None
    console.print(
        f"[green]Updated Job #{updated.id}:[/green] handler={updated.recipe_name or 'auto'}, "
        f"limit={updated.limit_count or 'all'}, out={updated.output_dir}"
    )


@queue_app.command("remove")
def queue_remove(job_id: int = typer.Argument(..., help="Job ID to remove from the queue.")) -> None:
    """Remove a specific job from the queue (keeps downloaded files & skip-history)."""
    _, db, _ = _workspace()
    if db.remove_job(job_id):
        console.print(f"[green]Removed job #{job_id}.[/green]")
    else:
        console.print(f"[red]Job #{job_id} not found.[/red]")
        raise typer.Exit(code=1)


@queue_app.command("clear")
def queue_clear(
    status: Optional[str] = typer.Option(None, "--status", help="Only clear jobs with this status (e.g. completed)."),
) -> None:
    """Clear queued jobs (keeps download deduplication history intact)."""
    _, db, _ = _workspace()
    removed = db.clear_jobs(status=status)
    console.print(f"[green]Cleared {removed} job(s).[/green]")


@queue_app.command("retry")
def queue_retry(
    include_completed: bool = typer.Option(False, "--include-completed", help="Also reset completed jobs back to pending."),
) -> None:
    """Reset failed/partial jobs back to pending so the next `bulkdl run` retries them."""
    _, db, _ = _workspace()
    statuses = ("failed", "partial", "completed") if include_completed else ("failed", "partial")
    count = db.reset_jobs(statuses=statuses)
    console.print(f"[green]Reset {count} job(s) to pending.[/green]")


# =====================================================================
# 2b. Configurable Category & Filter Searches (`bulkdl filter ...`)
# =====================================================================
def _queue_expanded_filters(
    paths: WorkspacePaths,
    db: StateDB,
    settings: UserSettings,
    *,
    targets: list,
    limit: Optional[int],
    out: Optional[Path],
    recipe_name: Optional[str],
    run_now: bool,
    dry_run: bool,
) -> None:
    if not targets:
        console.print("[yellow]No matching filter terms found.[/yellow]")
        return

    base_out = out.expanduser().resolve() if out is not None else resolve_downloads_root(paths.downloads_dir, settings)
    eff_recipe = None if not recipe_name or recipe_name == "auto" else recipe_name
    runner = JobRunner(paths, db)

    table = Table(title=f"Filter Search Targets ({len(targets)})")
    table.add_column("Job ID", justify="right", no_wrap=True)
    table.add_column("Category", no_wrap=True, style="cyan")
    table.add_column("Filter", style="bold")
    table.add_column("Limit", justify="right", no_wrap=True)
    table.add_column("URL", overflow="fold")

    queued_jobs = []
    for target in targets:
        job_out = (base_out / target.relative_subdir).resolve()
        if dry_run and not run_now:
            table.add_row("-", target.category, target.term, str(limit) if limit is not None else "all", target.url)
            continue
        job, _ = db.add_job(
            url=target.url,
            output_dir=str(job_out),
            limit_count=limit,
            recipe_name=eff_recipe,
        )
        queued_jobs.append(job)
        table.add_row(
            str(job.id),
            target.category,
            target.term,
            str(job.limit_count) if job.limit_count is not None else "all",
            job.url,
        )

    console.print(table)

    if dry_run and not run_now:
        console.print("[cyan]Dry run — no jobs were queued.[/cyan]")
        return

    if not run_now:
        console.print(f"[green]Queued {len(queued_jobs)} filtered search job(s). Run `bulkdl run` to start downloading.[/green]")
        return

    for job in queued_jobs:
        console.rule(f"[bold cyan]Job #{job.id}[/bold cyan] {job.url}")
        try:
            summary = runner.run_job(
                job,
                limit_override=limit,
                delay_override=settings.default_delay,
                dry_run=dry_run,
                verify_existing_files=settings.verify_files_by_default,
                on_log=lambda msg: console.print(f"  {msg}"),
            )
            r = summary.result
            console.print(
                f"  [green]New: {r.downloaded}[/green] | [yellow]Skipped: {r.skipped}[/yellow] | "
                f"[red]Failed: {r.failed}[/red] ({r.stopped_reason})"
            )
        except Exception as exc:
            console.print(f"  [bold red]Error:[/bold red] {exc}")


@filter_app.command("list")
def filter_list() -> None:
    """List all user-configured filter search sets."""
    paths, _, _ = _workspace()
    store = load_filter_store(paths.state_dir)
    if not store.sets:
        console.print(
            "[yellow]No filter sets configured yet. Create one with "
            "`bulkdl filter create <name> --url-template \"https://site.com/search?q={query}\"`.[/yellow]"
        )
        return

    table = Table(title="Configured Filter Search Sets")
    table.add_column("Name", style="bold cyan", no_wrap=True)
    table.add_column("Categories", justify="right", no_wrap=True)
    table.add_column("Filters", justify="right", no_wrap=True)
    table.add_column("Default Limit", justify="right", no_wrap=True)
    table.add_column("Recipe", no_wrap=True)
    table.add_column("URL Template", overflow="fold")
    for name, fset in sorted(store.sets.items()):
        table.add_row(
            name,
            str(len(fset.categories)),
            str(fset.total_filters()),
            str(fset.default_limit) if fset.default_limit is not None else "all",
            fset.recipe_name or "auto",
            fset.url_template,
        )
    console.print(table)


@filter_app.command("show")
def filter_show(
    name: str = typer.Argument(..., help="Filter set name."),
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Filter displayed categories/terms by keyword."),
) -> None:
    """Show categories and filter terms inside a configured filter set."""
    paths, _, _ = _workspace()
    store = load_filter_store(paths.state_dir)
    fset = store.sets.get(name)
    if fset is None:
        console.print(f"[red]Filter set '{name}' not found.[/red]")
        raise typer.Exit(code=1)

    targets = expand_filter_set(fset, search_keyword=search)
    console.print(
        Panel.fit(
            f"[bold]Name:[/bold]          {fset.name}\n"
            f"[bold]URL Template:[/bold]  [cyan]{fset.url_template}[/cyan]\n"
            f"[bold]Recipe:[/bold]        {fset.recipe_name or 'auto'}\n"
            f"[bold]Default Limit:[/bold] {fset.default_limit or 'all'}\n"
            f"[bold]Categories:[/bold]    {len(fset.categories)} ({fset.total_filters()} total filters)",
            title=f"Filter Set: {fset.name}",
        )
    )
    if not targets:
        console.print("[yellow]No filter terms match.[/yellow]")
        return

    table = Table()
    table.add_column("Category", style="cyan", no_wrap=True)
    table.add_column("Filter Term", style="bold")
    table.add_column("Expanded URL", overflow="fold")
    for t in targets:
        table.add_row(t.category, t.term, t.url)
    console.print(table)


@filter_app.command("create")
def filter_create(
    name: str = typer.Argument(..., help="Unique name for the filter set (e.g. my-sfx)."),
    url_template: str = typer.Option(
        ...,
        "--url-template",
        "-u",
        help="Search URL template containing {query}, {query_plus}, {query_slug}, or {raw}.",
    ),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe/adapter name or 'auto'."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Default max NEW downloads per filter."),
    category: str = typer.Option("General", "--category", "-c", help="Default category for initial --filters."),
    filters: Optional[str] = typer.Option(None, "--filters", help="Optional comma-separated initial filter terms."),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Optional text file of filters (`Category: term1, term2` or one term per line)."),
) -> None:
    """Create or update a configurable filter search set."""
    paths, _, _ = _workspace()
    try:
        valid_tpl = validate_url_template(url_template)
    except ValueError as exc:
        console.print(f"[bold red]Invalid URL template:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    store = load_filter_store(paths.state_dir)
    existing = store.sets.get(name)
    fset = FilterSet(
        name=name.strip(),
        url_template=valid_tpl,
        recipe_name=None if recipe == "auto" else recipe,
        default_limit=limit,
        categories=dict(existing.categories) if existing else {},
    )

    added = 0
    if filters:
        added += add_terms_to_filter_set(fset, parse_filter_terms(filters), category=category)
    if file is not None:
        if not file.exists():
            console.print(f"[bold red]Filter file not found:[/bold red] {file}")
            raise typer.Exit(code=1)
        grouped = parse_categorized_filter_lines(file.read_text(encoding="utf-8"), default_category=category)
        for cat, terms in grouped.items():
            added += add_terms_to_filter_set(fset, terms, category=cat)

    store.sets[fset.name] = fset
    saved = save_filter_store(paths.state_dir, store)
    console.print(
        f"[bold green]Saved filter set '{fset.name}'[/bold green] "
        f"({len(fset.categories)} categories, {fset.total_filters()} filters; +{added} added) -> {saved}"
    )


@filter_app.command("add")
def filter_add(
    name: str = typer.Argument(..., help="Existing filter set name."),
    terms: Optional[str] = typer.Argument(None, help="Comma-separated filter terms (e.g. 'rain on window, distant thunder')."),
    category: str = typer.Option("General", "--category", "-c", help="Category name for these filters."),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file of filters (`Category: term1, term2` or one per line)."),
) -> None:
    """Add filter terms or categorized filter lines to an existing filter set."""
    paths, _, _ = _workspace()
    store = load_filter_store(paths.state_dir)
    fset = store.sets.get(name)
    if fset is None:
        console.print(f"[red]Filter set '{name}' not found. Create it first with `bulkdl filter create`.[/red]")
        raise typer.Exit(code=1)

    added = 0
    if terms:
        if ":" in terms and "\n" in terms:
            grouped = parse_categorized_filter_lines(terms, default_category=category)
            for cat, tlist in grouped.items():
                added += add_terms_to_filter_set(fset, tlist, category=cat)
        else:
            added += add_terms_to_filter_set(fset, parse_filter_terms(terms), category=category)

    if file is not None:
        if not file.exists():
            console.print(f"[bold red]Filter file not found:[/bold red] {file}")
            raise typer.Exit(code=1)
        grouped = parse_categorized_filter_lines(file.read_text(encoding="utf-8"), default_category=category)
        for cat, tlist in grouped.items():
            added += add_terms_to_filter_set(fset, tlist, category=cat)

    if added == 0 and not terms and file is None:
        console.print("[yellow]Provide comma-separated terms or --file <path>.[/yellow]")
        raise typer.Exit(code=1)

    save_filter_store(paths.state_dir, store)
    console.print(
        f"[green]Added {added} new filter(s) to '{fset.name}'[/green] "
        f"({len(fset.categories)} categories, {fset.total_filters()} total filters)."
    )


@filter_app.command("remove")
def filter_remove(
    name: str = typer.Argument(..., help="Filter set name."),
    category: Optional[str] = typer.Option(None, "--category", "-c", help="Category to remove (or scope for --term)."),
    term: Optional[str] = typer.Option(None, "--term", "-t", help="Specific filter term to remove."),
) -> None:
    """Remove a filter term, a category, or an entire filter set."""
    paths, _, _ = _workspace()
    store = load_filter_store(paths.state_dir)
    fset = store.sets.get(name)
    if fset is None:
        console.print(f"[red]Filter set '{name}' not found.[/red]")
        raise typer.Exit(code=1)

    if not category and not term:
        del store.sets[name]
        save_filter_store(paths.state_dir, store)
        console.print(f"[green]Deleted filter set '{name}'.[/green]")
        return

    removed = remove_from_filter_set(fset, category=category, term=term)
    save_filter_store(paths.state_dir, store)
    console.print(f"[green]Removed {removed} filter term(s) from '{name}'.[/green]")


@filter_app.command("queue")
def filter_queue(
    name: str = typer.Argument(..., help="Saved filter set name to expand & queue."),
    category: Optional[list[str]] = typer.Option(None, "--category", "-c", help="Only include specific category (repeatable)."),
    terms: Optional[str] = typer.Option(None, "--terms", "-t", help="Only include specific comma-separated filter terms."),
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Only include categories/terms matching this keyword."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW downloads per filter term."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Base output folder (subfolders created per category/filter)."),
    run_now: bool = typer.Option(False, "--run", help="Immediately download all queued filter jobs."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview expanded URLs (or dry-run downloads with --run)."),
) -> None:
    """Expand selected categories/filters from a saved set into queued download jobs."""
    paths, db, settings = _workspace()
    store = load_filter_store(paths.state_dir)
    fset = store.sets.get(name)
    if fset is None:
        console.print(f"[red]Filter set '{name}' not found.[/red]")
        raise typer.Exit(code=1)

    parsed_terms = parse_filter_terms(terms) if terms else None
    targets = expand_filter_set(
        fset,
        categories=category,
        terms_filter=parsed_terms,
        search_keyword=search,
    )
    eff_limit = limit if limit is not None else fset.default_limit
    _queue_expanded_filters(
        paths,
        db,
        settings,
        targets=targets,
        limit=eff_limit,
        out=out,
        recipe_name=fset.recipe_name,
        run_now=run_now,
        dry_run=dry_run,
    )


@filter_app.command("quick")
def filter_quick(
    url_template: str = typer.Option(
        ...,
        "--url-template",
        "-u",
        help="Search URL template with {query}, {query_plus}, {query_slug}, or {raw}.",
    ),
    filters: Optional[str] = typer.Option(None, "--filters", help="Comma-separated filter terms."),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file of filters (`Category: term1, term2` or one per line)."),
    category: str = typer.Option("General", "--category", "-c", help="Category folder name for plain --filters."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW downloads per filter."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Base output folder."),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe/adapter name or 'auto'."),
    run_now: bool = typer.Option(False, "--run", help="Immediately run queued filter jobs."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview generated URLs without saving."),
) -> None:
    """One-shot configurable filter search without saving a filter set first."""
    paths, db, settings = _workspace()
    try:
        valid_tpl = validate_url_template(url_template)
    except ValueError as exc:
        console.print(f"[bold red]Invalid URL template:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    temp_set = FilterSet(
        name="quick-search",
        url_template=valid_tpl,
        recipe_name=None if recipe == "auto" else recipe,
        default_limit=limit,
    )
    if filters:
        add_terms_to_filter_set(temp_set, parse_filter_terms(filters), category=category)
    if file is not None:
        if not file.exists():
            console.print(f"[bold red]Filter file not found:[/bold red] {file}")
            raise typer.Exit(code=1)
        grouped = parse_categorized_filter_lines(file.read_text(encoding="utf-8"), default_category=category)
        for cat, tlist in grouped.items():
            add_terms_to_filter_set(temp_set, tlist, category=cat)

    targets = expand_filter_set(temp_set)
    _queue_expanded_filters(
        paths,
        db,
        settings,
        targets=targets,
        limit=limit,
        out=out,
        recipe_name=temp_set.recipe_name,
        run_now=run_now,
        dry_run=dry_run,
    )


def _render_preflight_panel(report: PreflightReport) -> Panel:
    style_map = {
        "ready": ("green", "✓ READY"),
        "caution": ("yellow", "⚠ HEADS UP"),
        "likely_blocked": ("red", "✖ LIKELY BLOCKED"),
        "unreachable": ("red", "✖ UNREACHABLE"),
    }
    border_style, badge = style_map[report.verdict]
    lines = [
        f"[bold {border_style}]{badge} — {report.headline}[/bold {border_style}]",
        f"[dim]{report.url}[/dim]",
        "",
        f"[bold]What this means:[/bold] {report.explanation}",
        f"[bold]Next step:[/bold]       {report.recommendation}",
    ]
    if report.signals:
        lines.append("")
        lines.append("[bold]Details checked:[/bold]")
        for sig in report.signals[:6]:
            lines.append(f"  • {sig}")
    return Panel.fit("\n".join(lines), title="URL Feasibility Check", border_style=border_style)


# =====================================================================
# 3. AI Setup & Recipes
# =====================================================================
@app.command(rich_help_panel=PANEL_AI_RECIPES)
def check(
    url: str = typer.Argument(..., help="Target URL to check before setting up or downloading."),
    timeout: float = typer.Option(10.0, "--timeout", min=1.0, help="HTTP probe timeout in seconds."),
) -> None:
    """Check in plain English whether a URL can be bulk-downloaded before you spend time setting it up."""
    paths, db, _ = _workspace()
    runner = JobRunner(paths, db)
    matched_name: Optional[str] = None
    matched_headers: Optional[dict[str, str]] = None
    try:
        _, matched = runner.resolve_handler(url)
        matched_name = matched.name
        matched_headers = getattr(matched, "headers", None)
    except RecipeError:
        matched_name = None

    console.print(f"[cyan]Checking[/cyan] {url}...")
    report = check_url_feasibility(url, matched_handler=matched_name, extra_headers=matched_headers, timeout=timeout)
    console.print(_render_preflight_panel(report))
    if report.verdict in ("likely_blocked", "unreachable"):
        raise typer.Exit(code=2)


@app.command(rich_help_panel=PANEL_AI_RECIPES)
def setup(
    url: str = typer.Argument(..., help="Target URL path for an AI CLI provider to research & build a downloader for."),
    provider: Optional[str] = typer.Option(None, "--provider", "-p", help="AI CLI provider: agy (Antigravity), codex, claude, or gemini."),
    capture: bool = typer.Option(True, "--capture/--no-capture", help="Pre-capture live DOM/network flow with Playwright before launching the AI CLI."),
    http_capture: bool = typer.Option(False, "--http-capture", help="Use fast HTTP capture instead of browser capture."),
    auto: bool = typer.Option(False, "--auto", help="Run provider non-interactively instead of an interactive session."),
    preflight: bool = typer.Option(True, "--check/--no-check", help="Run a quick feasibility heads-up check before launching AI setup."),
) -> None:
    """Ask a local AI CLI (Antigravity / Codex / Claude / Gemini) to inspect a URL and build a recipe or Python click-adapter."""
    paths, db, settings = _workspace()
    if preflight:
        runner = JobRunner(paths, db)
        matched_name: Optional[str] = None
        matched_headers: Optional[dict[str, str]] = None
        try:
            _, matched = runner.resolve_handler(url)
            matched_name = matched.name
            matched_headers = getattr(matched, "headers", None)
        except RecipeError:
            matched_name = None
        report = check_url_feasibility(url, matched_handler=matched_name, extra_headers=matched_headers)
        console.print(_render_preflight_panel(report))
        if report.verdict in ("likely_blocked", "unreachable") and not auto and sys.stdin.isatty():
            if not typer.confirm("This URL may not support automated bulk downloading. Continue anyway?", default=False):
                console.print("[yellow]Setup cancelled.[/yellow]")
                return

    chosen_key = provider or settings.default_provider
    prov = get_provider(chosen_key)
    if prov is None or not prov.installed:
        installed = [p.key for p in detect_providers() if p.installed]
        console.print(
            f"[bold red]Provider '{chosen_key}' is not installed on PATH.[/bold red] "
            f"Detected providers: {', '.join(installed) or '(none)'}"
        )
        raise typer.Exit(code=1)

    bundle_path: Optional[Path] = None
    if capture:
        console.print(f"[cyan]Pre-capturing flow for[/cyan] {url}...")
        try:
            cap = (
                inspect_http(url)
                if http_capture
                else inspect_browser(url, paths.browser_profile_dir, interactive=not auto, wait_seconds=3.0, headless=auto)
            )
            artifacts = save_inspection_artifacts(cap, paths.inspections_dir)
            bundle_path = artifacts.bundle_md_path
            console.print(f"[green]Captured flow bundle:[/green] {bundle_path}")
        except Exception as exc:
            console.print(f"[yellow]Pre-capture skipped ({exc}); handing URL directly to {prov.display_name}.[/yellow]")

    console.rule(f"[bold cyan]Launching {prov.display_name}[/bold cyan]")
    rc, prompt_file, _ = run_provider_setup(
        prov,
        url=url,
        paths=paths,
        inspection_bundle_path=bundle_path,
        interactive=not auto,
    )
    console.print(f"[green]{prov.display_name} exited with code {rc}.[/green] Brief: {prompt_file}")


@app.command(rich_help_panel=PANEL_AI_RECIPES)
def inspect(
    url: str = typer.Argument(..., help="Target URL path to inspect (e.g. https://pixabay.com/sound-effects/search/ai/)."),
    http: bool = typer.Option(False, "--http", help="Use fast HTTP HTML capture instead of opening a Playwright browser."),
    headless: bool = typer.Option(False, "--headless", help="Run browser inspection headlessly (non-interactive)."),
    wait_seconds: float = typer.Option(3.0, "--wait", help="Seconds to wait after page load before capturing."),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="Skip waiting for ENTER during browser capture."),
) -> None:
    """Capture a site's download flow into `prompt.md` + `bundle.md` (zero API cost)."""
    paths, _, _ = _workspace()
    console.print(f"[cyan]Inspecting[/cyan] {url} using {'HTTP' if http else 'Playwright browser'} mode...")
    try:
        if http:
            capture = inspect_http(url)
        else:
            capture = inspect_browser(
                url,
                paths.browser_profile_dir,
                interactive=(not non_interactive and not headless),
                wait_seconds=wait_seconds,
                headless=headless,
            )
    except Exception as exc:
        console.print(f"[bold red]Inspection failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    artifacts = save_inspection_artifacts(capture, paths.inspections_dir)
    console.print(
        Panel.fit(
            f"[bold green]Inspection bundle created[/bold green]\n"
            f"AI Prompt:  [bold]{artifacts.prompt_md_path}[/bold]\n"
            f"Summary:    {artifacts.bundle_md_path}\n"
            f"Raw JSON:   {artifacts.raw_json_path}\n\n"
            f"Counts: {len(capture.get('download_candidates', []))} DOM candidates, "
            f"{len(capture.get('captured_media_requests', []))} media requests, "
            f"{len(capture.get('captured_json_requests', []))} JSON APIs, "
            f"{len(capture.get('captured_downloads', []))} download events.",
            title="Flow Captured",
        )
    )


@app.command(rich_help_panel=PANEL_AI_RECIPES)
def providers() -> None:
    """List supported local AI CLI providers and whether they are installed on PATH."""
    table = Table(title="AI CLI Providers")
    table.add_column("Key", style="bold cyan", no_wrap=True)
    table.add_column("Provider", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Executable", overflow="fold")
    for prov in detect_providers():
        table.add_row(
            prov.key,
            prov.display_name,
            "[green]installed[/green]" if prov.installed else "[dim]not found[/dim]",
            prov.executable_path or "-",
        )
    console.print(table)


@recipe_app.command("list")
def recipe_list() -> None:
    """List all available JSON recipes and custom Python adapters."""
    paths, _, _ = _workspace()
    recipes = load_all_recipes(paths.recipes_dir)
    adapters = load_all_adapters(paths.adapters_dir)
    if not recipes and not adapters:
        console.print(f"[yellow]No recipes or adapters found in {paths.root}.[/yellow]")
        return

    table = Table(title=f"Recipes & Python Adapters ({paths.root})")
    table.add_column("Type", no_wrap=True)
    table.add_column("Name", style="bold", no_wrap=True)
    table.add_column("Mode", no_wrap=True)
    table.add_column("Discovery", no_wrap=True)
    table.add_column("Download", no_wrap=True)
    table.add_column("Domains", overflow="fold")
    table.add_column("Description", overflow="fold")

    for name, (adp, _) in sorted(adapters.items()):
        table.add_row("[magenta]Python[/magenta]", name, adp.mode, "custom", "custom", ", ".join(adp.domains) or "*", adp.description)
    for name, (rec, _) in sorted(recipes.items()):
        table.add_row(
            "[green]JSON[/green]",
            name,
            rec.mode,
            rec.discovery_type,
            rec.download.method,
            ", ".join(rec.domains) or "*",
            rec.description,
        )
    console.print(table)


@recipe_app.command("validate")
def recipe_validate(path: Path = typer.Argument(..., help="Path to a recipe JSON file.")) -> None:
    """Validate a recipe JSON file against the bulkdl schema."""
    try:
        rec = load_recipe_file(path)
    except RecipeError as exc:
        console.print(f"[bold red]Invalid recipe:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc
    console.print(f"[bold green]Valid recipe:[/bold green] {rec.name} (mode={rec.mode}, discovery={rec.discovery_type}, download={rec.download.method})")


@recipe_app.command("import")
def recipe_import(
    path: Path = typer.Argument(..., help="Path to an AI-generated recipe JSON file."),
    name: Optional[str] = typer.Option(None, "--name", help="Optional override for recipe filename."),
) -> None:
    """Validate and install a recipe JSON file into the workspace `recipes/` folder."""
    paths, _, _ = _workspace()
    try:
        rec = load_recipe_file(path)
    except RecipeError as exc:
        console.print(f"[bold red]Cannot import invalid recipe:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc
    filename = f"{name}.json" if name else f"{rec.name}.json"
    saved = save_recipe(rec, paths.recipes_dir, filename=filename)
    console.print(f"[bold green]Installed recipe '{rec.name}' -> {saved}[/bold green]")


@recipe_app.command("test")
def recipe_test(url: str = typer.Argument(..., help="URL to check which recipe or Python adapter matches.")) -> None:
    """Check which installed JSON recipe or Python adapter matches a URL."""
    paths, db, _ = _workspace()
    runner = JobRunner(paths, db)
    try:
        kind, handler = runner.resolve_handler(url)
        console.print(f"[green]Matched ({kind}):[/green] [bold]{handler.name}[/bold] — {handler.description}")
    except RecipeError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise typer.Exit(code=1) from exc


@recipe_app.command("remove")
def recipe_remove(name: str = typer.Argument(..., help="Name of the JSON recipe or Python adapter to delete.")) -> None:
    """Delete a recipe (`recipes/<name>.json`) or custom Python adapter (`adapters/<name>.py`)."""
    paths, _, _ = _workspace()
    recipes = load_all_recipes(paths.recipes_dir)
    adapters = load_all_adapters(paths.adapters_dir)
    if name in adapters:
        _, path = adapters[name]
        path.unlink()
        console.print(f"[green]Deleted Python adapter '{name}' ({path}).[/green]")
        return
    if name in recipes:
        _, path = recipes[name]
        path.unlink()
        console.print(f"[green]Deleted recipe '{name}' ({path}).[/green]")
        return
    console.print(f"[red]No recipe or adapter named '{name}' found.[/red]")
    raise typer.Exit(code=1)


@recipe_app.command("schema")
def recipe_schema() -> None:
    """Print the Recipe JSON schema (useful for AI prompts)."""
    typer.echo(recipe_json_schema())


# =====================================================================
# 4. Library & History
# =====================================================================
@app.command(rich_help_panel=PANEL_LIBRARY)
def history(
    page: int = typer.Option(1, "--page", "-p", min=1, help="Page number to view."),
    page_size: int = typer.Option(20, "--page-size", "--limit", "-n", min=1, help="Number of downloads per page."),
    recipe: Optional[str] = typer.Option(None, "--recipe", "-r", help="Filter history by recipe/adapter name."),
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Search by title, item ID, URL, or filename."),
) -> None:
    """Show paginated download history recorded in SQLite."""
    _, db, _ = _workspace()
    records, total = db.list_downloads_paginated(
        page=page,
        page_size=page_size,
        recipe_name=recipe,
        search=search,
    )
    if total == 0:
        console.print("[yellow]No downloaded files recorded yet.[/yellow]")
        return

    total_pages = max(1, math.ceil(total / page_size))
    table = Table(title=f"Downloads — Page {page}/{total_pages} ({total} total)")
    table.add_column("ID", justify="right", no_wrap=True)
    table.add_column("Handler", no_wrap=True)
    table.add_column("Item ID", no_wrap=True)
    table.add_column("Title", overflow="fold")
    table.add_column("Size", justify="right", no_wrap=True)
    table.add_column("Disk", justify="center", no_wrap=True)
    table.add_column("Downloaded At", no_wrap=True)
    table.add_column("File", overflow="fold")

    for rec in records:
        exists = Path(rec.file_path).exists()
        table.add_row(
            str(rec.id),
            rec.recipe_name,
            rec.item_id[:20],
            rec.title[:36],
            format_bytes(rec.size_bytes),
            "[green]✓[/green]" if exists else "[red]missing[/red]",
            rec.downloaded_at,
            Path(rec.file_path).name,
        )
    console.print(table)


@app.command(rich_help_panel=PANEL_LIBRARY)
def verify(
    prune_missing: bool = typer.Option(False, "--prune-missing", help="Remove missing-file entries from SQLite so future runs re-download them."),
) -> None:
    """Check whether all recorded downloads still exist on disk."""
    _, db, _ = _workspace()
    present, missing = db.verify_downloaded_files()
    console.print(
        Panel.fit(
            f"[green]Present on disk:[/green] {len(present)} file(s)\n"
            f"[{'red' if missing else 'green'}]Missing from disk:[/{'red' if missing else 'green'}] {len(missing)} file(s)",
            title="Download Disk Verification",
        )
    )
    if missing:
        table = Table(title="Missing Files")
        table.add_column("ID", justify="right", no_wrap=True)
        table.add_column("Handler", no_wrap=True)
        table.add_column("Title", overflow="fold")
        table.add_column("Expected Path", overflow="fold")
        for rec in missing[:30]:
            table.add_row(str(rec.id), rec.recipe_name, rec.title[:40], rec.file_path)
        console.print(table)
        if prune_missing:
            deleted = db.delete_download_records([r.id for r in missing])
            console.print(f"[green]Pruned {deleted} missing record(s) from SQLite so they can be re-downloaded.[/green]")
        else:
            console.print("[dim]Tip: run `bulkdl verify --prune-missing` to allow re-downloading deleted files.[/dim]")


@app.command("open", rich_help_panel=PANEL_LIBRARY)
def open_folder(
    target: str = typer.Argument(
        "downloads",
        help="Folder to open in File Explorer: downloads, recipes, adapters, inspections, or workspace.",
    ),
) -> None:
    """Open your downloads, recipes, adapters, inspections, or workspace folder in File Explorer."""
    paths, _, settings = _workspace()
    mapping = {
        "downloads": resolve_downloads_root(paths.downloads_dir, settings),
        "recipes": paths.recipes_dir,
        "adapters": paths.adapters_dir,
        "inspections": paths.inspections_dir,
        "workspace": paths.root,
    }
    key = target.strip().lower()
    if key not in mapping:
        console.print(f"[red]Unknown folder '{target}'. Choose from: {', '.join(mapping)}[/red]")
        raise typer.Exit(code=1)
    folder = mapping[key]
    _open_folder_in_os(folder)
    console.print(f"[green]Opened {key}:[/green] {folder}")


@app.command(rich_help_panel=PANEL_LIBRARY)
def status() -> None:
    """Show downloads destination, storage used, queue summary, recipes, and Python adapters."""
    paths, db, settings = _workspace()
    stats = db.summary_stats()
    recipes = load_all_recipes(paths.recipes_dir)
    adapters = load_all_adapters(paths.adapters_dir)
    dl_root = resolve_downloads_root(paths.downloads_dir, settings)

    console.print(
        Panel.fit(
            f"[bold]Downloads folder:[/bold]  [cyan]{dl_root}[/cyan]\n"
            f"[bold]Downloads saved:[/bold]   {stats['downloads_count']} files ({format_bytes(stats['downloads_bytes'])})\n"
            f"[bold]Queue:[/bold]             {stats['jobs_total']} total "
            f"([cyan]{stats['jobs_pending']} pending[/cyan], "
            f"[yellow]{stats['jobs_partial']} partial[/yellow], "
            f"[green]{stats['jobs_completed']} completed[/green], "
            f"[red]{stats['jobs_failed']} failed[/red])\n"
            f"[bold]JSON recipes:[/bold]      {len(recipes)} ({', '.join(sorted(recipes)) or 'none'})\n"
            f"[bold]Python adapters:[/bold]   {len(adapters)} ({', '.join(sorted(adapters)) or 'none'})\n"
            f"[bold]Default AI CLI:[/bold]    {settings.default_provider}\n"
            f"[bold]Workspace / DB:[/bold]    {paths.db_path}",
            title="bulkdl Status",
        )
    )


# =====================================================================
# 5. Setup Data & Settings
# =====================================================================
@config_app.command("show")
def config_show() -> None:
    """Show current persistent settings and active downloads folder."""
    paths, _, settings = _workspace()
    dl_root = resolve_downloads_root(paths.downloads_dir, settings)
    table = Table(title=f"Settings ({paths.state_dir / 'settings.json'})")
    table.add_column("Setting", style="bold cyan", no_wrap=True)
    table.add_column("Value", overflow="fold")
    table.add_row("default_download_dir", f"{dl_root}" + (" (default)" if not settings.default_download_dir else " (custom)"))
    table.add_row("default_limit", str(settings.default_limit) if settings.default_limit is not None else "all")
    table.add_row("default_provider", settings.default_provider)
    table.add_row("default_delay", str(settings.default_delay) if settings.default_delay is not None else "(recipe default)")
    table.add_row("verify_files_by_default", str(settings.verify_files_by_default))
    console.print(table)


@config_app.command("set")
def config_set(
    download_dir: Optional[Path] = typer.Option(None, "--download-dir", "-d", help="Set default root folder where all new downloads go."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Set default NEW download limit."),
    provider: Optional[str] = typer.Option(None, "--provider", "-p", help="Set default AI CLI provider (agy, codex, claude, gemini)."),
    delay: Optional[float] = typer.Option(None, "--delay", min=0.0, help="Set default delay in seconds between downloads."),
    verify_files: Optional[bool] = typer.Option(None, "--verify-files/--no-verify-files", help="Re-download deleted files by default."),
) -> None:
    """Update persistent bulkdl settings."""
    paths, _, settings = _workspace()
    if download_dir is not None:
        resolved = download_dir.expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        settings.default_download_dir = str(resolved)
    if limit is not None:
        settings.default_limit = limit
    if provider is not None:
        settings.default_provider = provider.strip().lower()
    if delay is not None:
        settings.default_delay = delay
    if verify_files is not None:
        settings.verify_files_by_default = verify_files

    saved = save_settings(paths.state_dir, settings)
    console.print(f"[green]Settings saved to {saved}[/green]")
    config_show()


@config_app.command("reset")
def config_reset() -> None:
    """Reset settings back to defaults."""
    paths, _, _ = _workspace()
    saved = save_settings(paths.state_dir, UserSettings())
    console.print(f"[green]Settings reset to defaults ({saved}).[/green]")


@data_app.command("export")
def data_export(
    out: Optional[Path] = typer.Argument(None, help="Output ZIP file path (defaults to ./bulkdl-setup-<timestamp>.zip)."),
    include_history: bool = typer.Option(False, "--include-history", help="Also include the SQLite downloaded-items skip ledger."),
) -> None:
    """Export your setup (recipes, Python adapters, queued URLs, settings, optional history) to a portable ZIP."""
    paths, db, _ = _workspace()
    summary = export_setup_bundle(paths, db, out, include_history=include_history)
    console.print(
        Panel.fit(
            f"[bold green]Setup exported![/bold green]\n"
            f"Archive:          [cyan]{summary.archive_path}[/cyan]\n"
            f"JSON recipes:     {summary.recipes_count}\n"
            f"Python adapters:  {summary.adapters_count}\n"
            f"Queued jobs:      {summary.jobs_count}\n"
            f"Download history: {summary.downloads_count}" + (" (included)" if include_history else " (excluded; pass --include-history to include)"),
            title="Export Setup Data",
        )
    )


@data_app.command("import")
def data_import(
    bundle: Path = typer.Argument(..., help="Path to a bulkdl-setup-*.zip archive."),
    overwrite: bool = typer.Option(False, "--overwrite", help="Overwrite existing recipes, adapters, settings, or history records."),
    skip_settings: bool = typer.Option(False, "--skip-settings", help="Do not import settings.json."),
    skip_jobs: bool = typer.Option(False, "--skip-jobs", help="Do not import queued URLs."),
    skip_history: bool = typer.Option(False, "--skip-history", help="Do not import download history even if present in the bundle."),
) -> None:
    """Import a portable bulkdl setup ZIP into the active workspace."""
    paths, db, _ = _workspace()
    try:
        summary = import_setup_bundle(
            paths,
            db,
            bundle,
            overwrite=overwrite,
            import_settings=not skip_settings,
            import_jobs=not skip_jobs,
            import_history=not skip_history,
        )
    except Exception as exc:
        console.print(f"[bold red]Import failed:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    console.print(
        Panel.fit(
            f"[bold green]Setup imported from {summary.archive_path.name}[/bold green]\n"
            f"JSON recipes:     [green]{summary.recipes_imported} imported[/green], [yellow]{summary.recipes_skipped} skipped[/yellow]\n"
            f"Python adapters:  [green]{summary.adapters_imported} imported[/green], [yellow]{summary.adapters_skipped} skipped[/yellow]\n"
            f"Queued jobs:      [green]{summary.jobs_imported} imported[/green], [yellow]{summary.jobs_skipped} skipped[/yellow]\n"
            f"Download history: [green]{summary.downloads_imported} imported[/green], [yellow]{summary.downloads_skipped} skipped[/yellow]\n"
            f"Settings updated: {'yes' if summary.settings_imported else 'no'}",
            title="Import Setup Data",
        )
    )
    for warn in summary.warnings:
        console.print(f"[yellow]Warning:[/yellow] {warn}")


@app.command(rich_help_panel=PANEL_SETTINGS)
def doctor() -> None:
    """Run diagnostics on Python, Playwright Chromium, SQLite DB, recipes, adapters, and AI CLI providers."""
    paths, db, settings = _workspace()
    dl_root = resolve_downloads_root(paths.downloads_dir, settings)

    table = Table(title="bulkdl Doctor")
    table.add_column("Check", style="bold", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Details", overflow="fold")

    table.add_row("Python", "[green]OK[/green]", sys.version.split()[0])
    table.add_row("Workspace", "[green]OK[/green]", str(paths.root))
    table.add_row("Downloads Folder", "[green]OK[/green]", str(dl_root))

    stats = db.summary_stats()
    table.add_row("SQLite State DB", "[green]OK[/green]", f"{paths.db_path} ({stats['downloads_count']} downloads, {stats['jobs_total']} jobs)")

    try:
        recipes = load_all_recipes(paths.recipes_dir)
        table.add_row("JSON Recipes", "[green]OK[/green]", f"{len(recipes)} valid ({', '.join(sorted(recipes)) or 'none'})")
    except Exception as exc:
        table.add_row("JSON Recipes", "[red]ERROR[/red]", str(exc))

    try:
        adapters = load_all_adapters(paths.adapters_dir)
        blocking_adapters: list[str] = []
        for adp_name, (_, adp_path) in sorted(adapters.items()):
            try:
                src_text = adp_path.read_text(encoding="utf-8")
                if has_blocking_playwright_input(src_text):
                    blocking_adapters.append(adp_name)
            except Exception:
                pass
        if blocking_adapters:
            table.add_row(
                "Python Adapters",
                "[yellow]WARN[/yellow]",
                f"{len(adapters)} loaded ({', '.join(sorted(adapters))}) — "
                f"replace raw input() with ctx.wait_for_user(page, ...) in: {', '.join(blocking_adapters)}",
            )
        else:
            table.add_row("Python Adapters", "[green]OK[/green]", f"{len(adapters)} loaded ({', '.join(sorted(adapters)) or 'none'})")
    except Exception as exc:
        table.add_row("Python Adapters", "[red]ERROR[/red]", str(exc))

    # Check Playwright Chromium binary without launching a browser window
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            exe = Path(p.chromium.executable_path)
            if exe.exists():
                table.add_row("Playwright Chromium", "[green]OK[/green]", str(exe))
            else:
                table.add_row("Playwright Chromium", "[yellow]MISSING[/yellow]", "Run `python -m playwright install chromium`")
    except Exception as exc:
        table.add_row("Playwright Chromium", "[yellow]CHECK FAILED[/yellow]", str(exc))

    provs = detect_providers()
    installed_provs = [p.key for p in provs if p.installed]
    table.add_row(
        "AI CLI Providers",
        "[green]OK[/green]" if installed_provs else "[yellow]NONE[/yellow]",
        ", ".join(installed_provs) if installed_provs else "No local AI CLI found on PATH",
    )

    console.print(table)


@app.command(rich_help_panel=PANEL_SETTINGS)
def init() -> None:
    """Initialize workspace folders (.bulkdl/, recipes/, adapters/, downloads/, inspections/)."""
    paths, _, settings = _workspace()
    dl_root = resolve_downloads_root(paths.downloads_dir, settings)
    console.print(
        Panel.fit(
            f"[bold green]Initialized bulkdl workspace[/bold green]\n"
            f"Database:    {paths.db_path}\n"
            f"Recipes:     {paths.recipes_dir}\n"
            f"Adapters:    {paths.adapters_dir}\n"
            f"Downloads:   {dl_root}\n"
            f"Inspections: {paths.inspections_dir}",
            title="bulkdl",
        )
    )


def _format_uninstall_plan_lines(plan: UninstallPlan) -> str:
    mode_labels = {
        "keep-files": "Keep all files (uninstall bulkdl package only)",
        "delete-app-data": "Delete workspace data only (keep downloaded files)",
        "delete-all": "Delete ALL workspace data and downloaded files",
    }
    lines = [
        f"[bold]Mode:[/bold]      {mode_labels[plan.mode]}",
        f"[bold]Workspace:[/bold] {plan.workspace_root}",
        f"[bold]Downloads:[/bold] {plan.downloads_count} tracked file(s) ({format_bytes(plan.downloads_bytes)})",
        "",
        "[bold red]Will DELETE:[/bold red]",
        "  • bulkdl Python package & CLI command",
    ]
    for d in plan.dirs_to_delete:
        lines.append(f"  • {d}")
    if plan.extra_downloaded_files_to_delete:
        lines.append(f"  • {len(plan.extra_downloaded_files_to_delete)} tracked downloaded file(s) outside workspace/downloads")
    if plan.remove_workspace_root_if_empty and plan.workspace_root.exists():
        lines.append(f"  • {plan.workspace_root} (if empty after cleanup)")

    lines.append("")
    lines.append("[bold green]Will KEEP:[/bold green]")
    if plan.dirs_kept:
        for d in plan.dirs_kept:
            lines.append(f"  • {d}")
    else:
        lines.append("  • (no workspace folders kept)")
    if plan.editable_source_dir:
        lines.append(f"  • Local source repo (editable install): {plan.editable_source_dir}")
    return "\n".join(lines)


def _prompt_uninstall_mode_cli() -> Optional[UninstallMode]:
    try:
        import questionary

        picked = questionary.select(
            "How would you like to uninstall bulkdl?",
            choices=[
                questionary.Choice("Keep all files (uninstall bulkdl package only)", value="keep-files"),
                questionary.Choice("Delete workspace data only (keep downloaded files)", value="delete-app-data"),
                questionary.Choice("Delete everything (workspace data + downloaded files)", value="delete-all"),
                questionary.Choice("Cancel", value="cancel"),
            ],
        ).ask()
        if picked in (None, "cancel"):
            return None
        return picked
    except Exception:
        console.print("Choose an uninstall option:")
        console.print("  [1] Keep all files (uninstall bulkdl package only)")
        console.print("  [2] Delete workspace data only (keep downloaded files)")
        console.print("  [3] Delete everything (workspace data + downloaded files)")
        console.print("  [4] Cancel")
        choice = typer.prompt("Enter 1, 2, 3, or 4", default="1").strip()
        mapping: dict[str, Optional[UninstallMode]] = {
            "1": "keep-files",
            "2": "delete-app-data",
            "3": "delete-all",
            "4": None,
        }
        return mapping.get(choice)


@app.command(rich_help_panel=PANEL_SETTINGS)
def uninstall(
    keep_files: bool = typer.Option(
        False,
        "--keep-files",
        help="Uninstall bulkdl package only; keep all workspace data and downloaded files.",
    ),
    delete_app_data: bool = typer.Option(
        False,
        "--delete-app-data",
        help="Uninstall bulkdl and delete workspace data (.bulkdl, recipes, adapters, inspections), keeping downloaded files.",
    ),
    delete_all: bool = typer.Option(
        False,
        "--delete-all",
        help="Uninstall bulkdl and delete ALL workspace data AND downloaded files.",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview what would be deleted or kept without making changes."),
) -> None:
    """Uninstall bulkdl with the choice to keep all files, keep downloads only, or delete everything."""
    selected_flags = sum(1 for flag in (keep_files, delete_app_data, delete_all) if flag)
    if selected_flags > 1:
        console.print("[bold red]Choose only one of --keep-files, --delete-app-data, or --delete-all.[/bold red]")
        raise typer.Exit(code=1)

    mode: Optional[UninstallMode]
    if delete_all:
        mode = "delete-all"
    elif delete_app_data:
        mode = "delete-app-data"
    elif keep_files:
        mode = "keep-files"
    elif yes or not sys.stdin.isatty():
        mode = "keep-files"
    else:
        mode = _prompt_uninstall_mode_cli()
        if mode is None:
            console.print("[yellow]Uninstall cancelled.[/yellow]")
            return

    paths = get_workspace_paths()
    plan = build_uninstall_plan(paths, mode=mode)
    console.print(Panel.fit(_format_uninstall_plan_lines(plan), title="Uninstall Plan", border_style="yellow"))

    if dry_run:
        console.print("[cyan]Dry run — no files were deleted and bulkdl was not uninstalled.[/cyan]")
        return

    if not yes:
        confirm_msg = (
            "Permanently delete ALL workspace data & downloaded files and uninstall bulkdl?"
            if mode == "delete-all"
            else "Proceed with uninstalling bulkdl?"
        )
        if not typer.confirm(confirm_msg, default=False):
            console.print("[yellow]Uninstall cancelled.[/yellow]")
            return

    result = execute_uninstall(plan, dry_run=False, uninstall_package=True)

    summary_lines = [
        f"[bold]Package:[/bold] {result.package_message}",
        f"[bold]Deleted:[/bold] {len(result.deleted_paths)} path(s)",
        f"[bold]Kept:[/bold]    {len(result.kept_paths)} folder(s)",
    ]
    if result.kept_paths:
        for kept in result.kept_paths:
            summary_lines.append(f"  • Kept: {kept}")
    if plan.editable_source_dir:
        summary_lines.append(f"  • Preserved source repo: {plan.editable_source_dir}")
    for warn in result.warnings:
        summary_lines.append(f"[yellow]Warning:[/yellow] {warn}")

    console.print(
        Panel.fit(
            "\n".join(summary_lines),
            title="Uninstall Complete" if result.package_uninstalled else "Uninstall Finished With Warnings",
            border_style="green" if result.package_uninstalled else "yellow",
        )
    )
    if not result.package_uninstalled:
        raise typer.Exit(code=1)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
