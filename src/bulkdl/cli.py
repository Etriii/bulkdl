"""Typer + Rich command-line interface for bulkdl."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from bulkdl.adapters import load_all_adapters
from bulkdl.config import WorkspacePaths, get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.inspector import inspect_browser, inspect_http, save_inspection_artifacts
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
from bulkdl.utils import format_bytes, url_to_slug

console = Console()
app = typer.Typer(
    name="bulkdl",
    help="Scalable recipe-driven bulk resource downloader with interactive CLI, AI flow inspection, and SQLite deduplication.",
    invoke_without_command=True,
)
queue_app = typer.Typer(help="Inspect and manage queued download URLs.", no_args_is_help=True)
recipe_app = typer.Typer(help="Manage and validate site download recipes.", no_args_is_help=True)

app.add_typer(queue_app, name="queue")
app.add_typer(recipe_app, name="recipe")


@app.callback()
def _root_callback(ctx: typer.Context) -> None:
    """Launch the interactive CLI dashboard when called with no subcommand."""
    if ctx.invoked_subcommand is None:
        from bulkdl.tui import launch_interactive_cli

        launch_interactive_cli()


@app.command("ui")
def ui_command() -> None:
    """Launch the interactive CLI dashboard (same as running `bulkdl` with no arguments)."""
    from bulkdl.tui import launch_interactive_cli

    launch_interactive_cli()


def _workspace(root: Optional[Path] = None) -> tuple[WorkspacePaths, StateDB]:
    paths = get_workspace_paths(root)
    paths.ensure_dirs()
    db = StateDB(paths.db_path)
    return paths, db


def _default_output_for_url(paths: WorkspacePaths, url: str, out: Optional[Path]) -> Path:
    if out is not None:
        return out.resolve()
    return (paths.downloads_dir / url_to_slug(url)).resolve()


@app.command()
def init() -> None:
    """Initialize workspace folders (.bulkdl/, recipes/, downloads/, inspections/)."""
    paths, _ = _workspace()
    console.print(
        Panel.fit(
            f"[bold green]Initialized bulkdl workspace[/bold green]\n"
            f"Database:    {paths.db_path}\n"
            f"Recipes:     {paths.recipes_dir}\n"
            f"Downloads:   {paths.downloads_dir}\n"
            f"Inspections: {paths.inspections_dir}",
            title="bulkdl",
        )
    )


@app.command()
def setup(
    url: str = typer.Argument(..., help="Target URL path for an AI CLI provider to research & build a downloader for."),
    provider: str = typer.Option("agy", "--provider", "-p", help="AI CLI provider: agy (Antigravity), codex, claude, or gemini."),
    capture: bool = typer.Option(True, "--capture/--no-capture", help="Pre-capture live DOM/network flow with Playwright before launching the AI CLI."),
    http_capture: bool = typer.Option(False, "--http-capture", help="Use fast HTTP capture instead of browser capture."),
    auto: bool = typer.Option(False, "--auto", help="Run provider non-interactively instead of an interactive session."),
) -> None:
    """Ask a local AI CLI (Antigravity / Codex / Claude / Gemini) to inspect a URL and build a reusable recipe or Python adapter."""
    paths, _ = _workspace()
    prov = get_provider(provider)
    if prov is None or not prov.installed:
        installed = [p.key for p in detect_providers() if p.installed]
        console.print(
            f"[bold red]Provider '{provider}' is not installed on PATH.[/bold red] "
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


@app.command()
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


@app.command()
def inspect(
    url: str = typer.Argument(..., help="Target URL path to inspect (e.g. https://pixabay.com/sound-effects/search/ai/)."),
    http: bool = typer.Option(False, "--http", help="Use fast HTTP HTML capture instead of opening a Playwright browser."),
    headless: bool = typer.Option(False, "--headless", help="Run browser inspection headlessly (non-interactive)."),
    wait_seconds: float = typer.Option(3.0, "--wait", help="Seconds to wait after page load before capturing."),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="Skip waiting for ENTER during browser capture."),
) -> None:
    """Capture a site's download flow and generate a zero-API-cost prompt for Codex Plus / Gemini Pro."""
    paths, _ = _workspace()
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
            f"AI Prompt (paste into Codex Plus / Gemini Pro / Antigravity):\n"
            f"  [bold]{artifacts.prompt_md_path}[/bold]\n"
            f"Compact Summary:\n"
            f"  {artifacts.bundle_md_path}\n"
            f"Raw JSON:\n"
            f"  {artifacts.raw_json_path}\n\n"
            f"Counts: {len(capture.get('download_candidates', []))} DOM candidates, "
            f"{len(capture.get('captured_media_requests', []))} media requests, "
            f"{len(capture.get('captured_json_requests', []))} JSON APIs, "
            f"{len(capture.get('captured_downloads', []))} download events.",
            title="Flow Captured",
        )
    )


@app.command()
def add(
    urls: list[str] = typer.Argument(None, help="One or more URLs to queue for downloading."),
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Text file with one URL per line (# comments ignored)."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW resources to download per URL (skips already-downloaded)."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output directory (defaults to downloads/<url-slug>/)."),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe name to bind, or 'auto' to auto-match."),
    allow_duplicate: bool = typer.Option(False, "--allow-duplicate", help="Queue even if this URL is already pending."),
) -> None:
    """Queue one or many URLs for scalable batch downloading."""
    paths, db = _workspace()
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

    recipes = load_all_recipes(paths.recipes_dir)
    table = Table(title="Queued URLs")
    table.add_column("Job ID", justify="right", no_wrap=True)
    table.add_column("Action", no_wrap=True)
    table.add_column("Recipe", no_wrap=True)
    table.add_column("New Limit", justify="right", no_wrap=True)
    table.add_column("Output Dir", overflow="fold")
    table.add_column("URL", overflow="fold")

    for url in target_urls:
        matched_name: Optional[str] = None
        try:
            matched = match_recipe_for_url(url, recipes, preferred_name=recipe)
            matched_name = matched.name
        except RecipeError:
            matched_name = None if recipe == "auto" else recipe

        # When multiple URLs are added with a single --out base folder, keep each URL in a subfolder unless 1 URL
        if out is not None and len(target_urls) > 1:
            job_out = (out / url_to_slug(url)).resolve()
        else:
            job_out = _default_output_for_url(paths, url, out)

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


@app.command()
def run(
    job_id: Optional[int] = typer.Option(None, "--job-id", help="Run only a specific job ID."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Override max NEW downloads per job for this run."),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", min=1, help="Safety cap on pages scanned per job."),
    delay: Optional[float] = typer.Option(None, "--delay", min=0.0, help="Override delay (seconds) between downloads."),
    headed: Optional[bool] = typer.Option(None, "--headed/--headless", help="Override browser visibility for browser recipes."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Discover and show NEW vs SKIPPED items without downloading."),
    include_completed: bool = typer.Option(False, "--include-completed", "--all", help="Also re-run completed jobs to fetch additional new items."),
    verify_files: bool = typer.Option(False, "--verify-files", help="Re-download items whose local file was deleted from disk."),
) -> None:
    """Execute queued download jobs, skipping already-downloaded resources."""
    paths, db = _workspace()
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

    summary_table = Table(title="Run Summary" + (" (DRY RUN)" if dry_run else ""))
    summary_table.add_column("Job", justify="right")
    summary_table.add_column("Recipe")
    summary_table.add_column("Pages", justify="right")
    summary_table.add_column("New", justify="right", style="green")
    summary_table.add_column("Skipped", justify="right", style="yellow")
    summary_table.add_column("Failed", justify="right", style="red")
    summary_table.add_column("Status")

    for job in jobs:
        console.rule(f"[bold cyan]Job #{job.id}[/bold cyan] {job.url}")
        try:
            summary = runner.run_job(
                job,
                limit_override=limit,
                max_pages=max_pages,
                delay_override=delay,
                headless_override=headless_override,
                dry_run=dry_run,
                verify_existing_files=verify_files,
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


@app.command()
def download(
    url: str = typer.Argument(..., help="URL path to download resources from."),
    limit: Optional[int] = typer.Option(None, "--limit", "-n", min=1, help="Max NEW resources to download (skips already-downloaded)."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Output directory."),
    recipe: str = typer.Option("auto", "--recipe", "-r", help="Recipe name or 'auto'."),
    max_pages: Optional[int] = typer.Option(None, "--max-pages", min=1, help="Max pages to scan."),
    delay: Optional[float] = typer.Option(None, "--delay", min=0.0, help="Delay in seconds between downloads."),
    headed: Optional[bool] = typer.Option(None, "--headed/--headless", help="Override browser visibility."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Preview NEW vs SKIPPED items without downloading."),
    verify_files: bool = typer.Option(False, "--verify-files", help="Re-download if the previously saved file is missing on disk."),
) -> None:
    """One-shot shortcut: queue a URL and immediately download up to N new resources."""
    paths, db = _workspace()
    job_out = _default_output_for_url(paths, url, out)
    job, _ = db.add_job(
        url=url,
        output_dir=str(job_out),
        limit_count=limit,
        recipe_name=None if recipe == "auto" else recipe,
    )
    runner = JobRunner(paths, db)
    headless_override = None if headed is None else (not headed)

    console.rule(f"[bold cyan]Downloading[/bold cyan] {url}")
    try:
        summary = runner.run_job(
            job,
            limit_override=limit,
            max_pages=max_pages,
            delay_override=delay,
            headless_override=headless_override,
            dry_run=dry_run,
            verify_existing_files=verify_files,
            on_log=lambda msg: console.print(f"  {msg}"),
        )
    except RecipeError as exc:
        console.print(f"[bold red]Recipe error:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc

    res = summary.result
    console.print(
        Panel.fit(
            f"Recipe: [bold]{summary.recipe_name}[/bold]\n"
            f"Output: {job.output_dir}\n"
            f"Pages scanned: {res.pages_scanned} | "
            f"[green]New downloaded: {res.downloaded}[/green] | "
            f"[yellow]Skipped (already downloaded): {res.skipped}[/yellow] | "
            f"[red]Failed: {res.failed}[/red]\n"
            f"Result: {res.stopped_reason}" + (f" ({res.error})" if res.error else ""),
            title="Download Complete" if not dry_run else "Dry Run Complete",
        )
    )


@queue_app.command("list")
def queue_list(
    status: Optional[str] = typer.Option(None, "--status", help="Filter by status (pending, running, partial, completed, failed)."),
) -> None:
    """Show all queued URL jobs."""
    _, db = _workspace()
    jobs = db.list_jobs(status=status)
    if not jobs:
        console.print("[yellow]Queue is empty.[/yellow]")
        return

    table = Table(title="Download Queue")
    table.add_column("ID", justify="right", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Recipe", no_wrap=True)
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


@queue_app.command("remove")
def queue_remove(job_id: int = typer.Argument(..., help="Job ID to remove from the queue.")) -> None:
    """Remove a specific job from the queue (does not delete downloaded files or history)."""
    _, db = _workspace()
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
    _, db = _workspace()
    removed = db.clear_jobs(status=status)
    console.print(f"[green]Cleared {removed} job(s).[/green]")


@queue_app.command("retry")
def queue_retry(
    include_completed: bool = typer.Option(False, "--include-completed", help="Also reset completed jobs back to pending."),
) -> None:
    """Reset failed/partial jobs back to pending so the next `bulkdl run` retries them."""
    _, db = _workspace()
    statuses = ("failed", "partial", "completed") if include_completed else ("failed", "partial")
    count = db.reset_jobs(statuses=statuses)
    console.print(f"[green]Reset {count} job(s) to pending.[/green]")


@recipe_app.command("list")
def recipe_list() -> None:
    """List all available JSON recipes and custom Python adapters."""
    paths, _ = _workspace()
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
    paths, _ = _workspace()
    try:
        rec = load_recipe_file(path)
    except RecipeError as exc:
        console.print(f"[bold red]Cannot import invalid recipe:[/bold red] {exc}")
        raise typer.Exit(code=1) from exc
    filename = f"{name}.json" if name else f"{rec.name}.json"
    saved = save_recipe(rec, paths.recipes_dir, filename=filename)
    console.print(f"[bold green]Installed recipe '{rec.name}' -> {saved}[/bold green]")


@recipe_app.command("schema")
def recipe_schema() -> None:
    """Print the Recipe JSON schema (useful for Codex Plus / Gemini Pro prompts)."""
    typer.echo(recipe_json_schema())


@app.command()
def status() -> None:
    """Show overall workspace status, queue counters, and total downloaded storage."""
    paths, db = _workspace()
    stats = db.summary_stats()
    recipes = load_all_recipes(paths.recipes_dir)
    adapters = load_all_adapters(paths.adapters_dir)

    console.print(
        Panel.fit(
            f"[bold]Downloads saved:[/bold] {stats['downloads_count']} files ({format_bytes(stats['downloads_bytes'])})\n"
            f"[bold]Jobs:[/bold] {stats['jobs_total']} total "
            f"([cyan]{stats['jobs_pending']} pending[/cyan], "
            f"[yellow]{stats['jobs_partial']} partial[/yellow], "
            f"[green]{stats['jobs_completed']} completed[/green], "
            f"[red]{stats['jobs_failed']} failed[/red])\n"
            f"[bold]Installed recipes:[/bold] {len(recipes)} ({', '.join(sorted(recipes)) or 'none'})\n"
            f"[bold]Python adapters:[/bold] {len(adapters)} ({', '.join(sorted(adapters)) or 'none'})\n"
            f"[bold]State DB:[/bold] {paths.db_path}",
            title="bulkdl Status",
        )
    )


@app.command()
def history(
    page: int = typer.Option(1, "--page", "-p", min=1, help="Page number to view."),
    page_size: int = typer.Option(20, "--page-size", "--limit", "-n", min=1, help="Number of downloads per page."),
    recipe: Optional[str] = typer.Option(None, "--recipe", "-r", help="Filter history by recipe name."),
    search: Optional[str] = typer.Option(None, "--search", "-s", help="Search by title, item ID, URL, or filename."),
) -> None:
    """Show paginated download history recorded in SQLite."""
    import math

    _, db = _workspace()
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
    table.add_column("Recipe", no_wrap=True)
    table.add_column("Item ID", no_wrap=True)
    table.add_column("Title", overflow="fold")
    table.add_column("Size", justify="right", no_wrap=True)
    table.add_column("Downloaded At", no_wrap=True)
    table.add_column("File", overflow="fold")

    for rec in records:
        table.add_row(
            str(rec.id),
            rec.recipe_name,
            rec.item_id[:20],
            rec.title[:36],
            format_bytes(rec.size_bytes),
            rec.downloaded_at,
            Path(rec.file_path).name,
        )
    console.print(table)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
