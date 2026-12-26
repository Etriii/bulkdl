"""Job runner coordinating custom Python adapters, JSON recipes, SQLite deduplication, and execution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from bulkdl.adapters import AdapterContext, SiteAdapter, load_all_adapters, match_adapter_for_url
from bulkdl.config import WorkspacePaths
from bulkdl.db import StateDB
from bulkdl.engines import BaseEngine, BrowserEngine, DownloadedFile, EngineRunResult, HttpEngine
from bulkdl.models import DiscoveredItem, JobRecord, Recipe
from bulkdl.recipes import load_all_recipes, match_recipe_for_url


@dataclass
class JobRunSummary:
    job: JobRecord
    recipe_name: str
    result: EngineRunResult


class JobRunner:
    def __init__(self, paths: WorkspacePaths, db: StateDB) -> None:
        self.paths = paths
        self.db = db

    def build_engine(self, recipe: Recipe) -> BaseEngine:
        if recipe.mode == "browser":
            return BrowserEngine(recipe)
        return HttpEngine(recipe)

    def resolve_handler(self, url: str, preferred_name: Optional[str] = None) -> tuple[str, SiteAdapter | Recipe]:
        """Resolve either a custom Python SiteAdapter (`adapters/*.py`) or a JSON Recipe (`recipes/*.json`)."""
        adapters = load_all_adapters(self.paths.adapters_dir)
        recipes = load_all_recipes(self.paths.recipes_dir)

        if preferred_name and preferred_name != "auto":
            if preferred_name in adapters:
                return "adapter", adapters[preferred_name][0]
            return "recipe", match_recipe_for_url(url, recipes, preferred_name=preferred_name)

        matched_adapter = match_adapter_for_url(url, adapters)
        if matched_adapter is not None:
            return "adapter", matched_adapter

        return "recipe", match_recipe_for_url(url, recipes)

    def run_job(
        self,
        job: JobRecord,
        *,
        limit_override: Optional[int] = None,
        max_pages: Optional[int] = None,
        delay_override: Optional[float] = None,
        headless_override: Optional[bool] = None,
        dry_run: bool = False,
        verify_existing_files: bool = False,
        on_log: Optional[Callable[[str], None]] = None,
        engine_override: Optional[BaseEngine] = None,
    ) -> JobRunSummary:
        if engine_override is not None:
            kind = "recipe"
            handler: SiteAdapter | Recipe = engine_override.recipe
        else:
            kind, handler = self.resolve_handler(job.url, preferred_name=job.recipe_name)

        handler_name = handler.name
        limit_new = limit_override if limit_override is not None else job.limit_count
        output_dir = Path(job.output_dir)

        if not dry_run:
            self.db.update_job(job.id, status="running", recipe_name=handler_name, clear_error=True)

        def is_already_downloaded(item: DiscoveredItem) -> bool:
            record = self.db.is_downloaded(
                item_key=item.item_key(handler_name),
                download_url=item.download_url,
                verify_file_exists=verify_existing_files,
            )
            return record is not None

        def on_downloaded(item: DiscoveredItem, dl_file: DownloadedFile) -> None:
            self.db.record_download(
                job_id=job.id,
                recipe_name=handler_name,
                item_key=item.item_key(handler_name),
                item_id=item.item_id,
                title=item.title,
                source_url=item.source_page_url,
                download_url=dl_file.final_url or item.download_url,
                file_path=str(dl_file.file_path),
                size_bytes=dl_file.size_bytes,
                sha256=dl_file.sha256,
            )
            self.db.update_job(job.id, downloaded_delta=1)
            if on_log:
                on_log(f"[SAVED] {dl_file.file_path.name} ({dl_file.size_bytes:,} bytes)")

        def on_skipped(item: DiscoveredItem) -> None:
            if not dry_run:
                self.db.update_job(job.id, skipped_delta=1)
            if on_log:
                on_log(f"[SKIP]  Already downloaded: {item.title} ({item.item_id})")

        def on_failed(item: DiscoveredItem, reason: str) -> None:
            if not dry_run:
                self.db.update_job(job.id, failed_delta=1)
            if on_log:
                on_log(f"[FAIL]  {item.title}: {reason}")

        if kind == "adapter":
            assert isinstance(handler, SiteAdapter)
            ctx = AdapterContext(
                adapter_name=handler.name,
                output_dir=output_dir,
                browser_profile_dir=self.paths.browser_profile_dir,
                limit_new=limit_new,
                max_pages=max_pages or 20,
                dry_run=dry_run,
                delay_override=delay_override,
                headless=False if headless_override is None else headless_override,
                is_already_downloaded=is_already_downloaded,
                on_downloaded=on_downloaded,
                on_skipped=on_skipped,
                on_failed=on_failed,
                on_log=on_log,
            )
            try:
                handler.run(job.url, ctx)
            except Exception as exc:
                ctx.result.stopped_reason = "error"
                ctx.result.error = str(exc)
            run_result = ctx.result
        else:
            assert isinstance(handler, Recipe)
            engine = engine_override or self.build_engine(handler)
            effective_max_pages = max_pages if max_pages is not None else handler.pagination.max_pages
            run_result = engine.process_url(
                job.url,
                output_dir,
                limit_new=limit_new,
                max_pages=effective_max_pages,
                is_already_downloaded=is_already_downloaded,
                on_downloaded=on_downloaded,
                on_skipped=on_skipped,
                on_failed=on_failed,
                on_log=on_log,
                dry_run=dry_run,
                delay_override=delay_override,
                headless_override=headless_override,
                browser_profile_dir=self.paths.browser_profile_dir,
            )

        if not dry_run:
            if run_result.stopped_reason in ("error", "blocked_by_human_check"):
                final_status = "partial" if run_result.downloaded > 0 else "failed"
            else:
                final_status = "completed"
            self.db.update_job(
                job.id,
                status=final_status,
                last_error=run_result.error,
                clear_error=run_result.error is None,
            )

        updated_job = self.db.get_job(job.id) or job
        return JobRunSummary(job=updated_job, recipe_name=handler_name, result=run_result)
