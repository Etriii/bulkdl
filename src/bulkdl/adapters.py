"""Pluggable Python SiteAdapter interface so AI CLIs (Codex / Claude / Antigravity) can write custom downloaders.

Custom adapters live in `<workspace>/adapters/*.py` and automatically integrate with
bulkdl's SQLite deduplication, NEW-item limits, queue management, and paginated download browser.
"""

from __future__ import annotations

import importlib.util
import inspect
import re
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from bulkdl.browser_session import sleep_with_browser, wait_for_user_input
from bulkdl.engines.base import DownloadedFile, EngineRunResult
from bulkdl.models import DiscoveredItem
from bulkdl.utils import format_filename, sha256_file, unique_path


class AdapterError(RuntimeError):
    """Raised when loading or running a custom Python adapter fails."""


class AdapterContext:
    """Helper passed to custom SiteAdapter.run() handling dedup, limits, and SQLite recording."""

    def __init__(
        self,
        *,
        adapter_name: str,
        output_dir: Path,
        browser_profile_dir: Path,
        limit_new: Optional[int],
        max_pages: int,
        dry_run: bool,
        delay_override: Optional[float],
        headless: bool,
        is_already_downloaded: Callable[[DiscoveredItem], bool],
        on_downloaded: Callable[[DiscoveredItem, DownloadedFile], None],
        on_skipped: Callable[[DiscoveredItem], None],
        on_failed: Callable[[DiscoveredItem, str], None],
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.adapter_name = adapter_name
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir = browser_profile_dir
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        self.limit_new = limit_new
        self.max_pages = max_pages
        self.dry_run = dry_run
        self.delay_override = delay_override
        self.headless = headless
        self._is_already_downloaded = is_already_downloaded
        self._on_downloaded = on_downloaded
        self._on_skipped = on_skipped
        self._on_failed = on_failed
        self._on_log = on_log
        self.result = EngineRunResult()

    def log(self, message: str) -> None:
        if self._on_log:
            self._on_log(message)

    def wait_for_user(self, page_or_context: Any, prompt: str) -> str:
        """Pause for terminal input without freezing Playwright's browser tabs/network."""
        return wait_for_user_input(page_or_context, prompt)

    def sleep_with_browser(self, page_or_context: Any, seconds: float) -> None:
        """Sleep politely while keeping Playwright's sync driver pipe drained."""
        sleep_with_browser(page_or_context, seconds)

    def reached_limit(self) -> bool:
        return self.limit_new is not None and self.result.downloaded >= self.limit_new

    def mark_page_scanned(self) -> None:
        self.result.pages_scanned += 1

    def is_downloaded(
        self,
        item_id: str,
        *,
        title: str = "",
        source_url: str = "",
        download_url: Optional[str] = None,
    ) -> bool:
        item = DiscoveredItem(
            item_id=str(item_id),
            title=title or str(item_id),
            source_page_url=source_url,
            download_url=download_url,
        )
        return self._is_already_downloaded(item)

    def make_output_path(self, item_id: str, title: str, ext: str, template: str = "{id}_{title}.{ext}") -> Path:
        filename = format_filename(template, item_id=str(item_id), title=title, ext=ext)
        return unique_path(self.output_dir / filename)

    def record_skipped(self, item_id: str, title: str, source_url: str = "", download_url: Optional[str] = None) -> None:
        item = DiscoveredItem(
            item_id=str(item_id),
            title=title or str(item_id),
            source_page_url=source_url,
            download_url=download_url,
        )
        self.result.discovered += 1
        self.result.skipped += 1
        self._on_skipped(item)

    def record_saved(
        self,
        item_id: str,
        title: str,
        file_path: Path,
        *,
        source_url: str,
        download_url: Optional[str] = None,
    ) -> None:
        path = Path(file_path)
        item = DiscoveredItem(
            item_id=str(item_id),
            title=title or path.stem,
            source_page_url=source_url,
            download_url=download_url,
            ext=path.suffix.lstrip(".") or "bin",
        )
        self.result.discovered += 1
        self.result.downloaded += 1
        if self.dry_run:
            self.log(f"[DRY RUN] Would save: {title} -> {path.name}")
            return
        dl_file = DownloadedFile(
            file_path=path,
            size_bytes=path.stat().st_size,
            sha256=sha256_file(path),
            final_url=download_url,
        )
        self._on_downloaded(item, dl_file)

    def record_dry_run_item(self, item_id: str, title: str, download_url: Optional[str] = None) -> None:
        self.result.discovered += 1
        self.result.downloaded += 1
        self.log(f"[DRY RUN] Would download: {title} ({item_id}) {download_url or ''}".strip())

    def record_failed(self, item_id: str, title: str, reason: str, source_url: str = "") -> None:
        item = DiscoveredItem(
            item_id=str(item_id),
            title=title or str(item_id),
            source_page_url=source_url,
        )
        self.result.discovered += 1
        self.result.failed += 1
        self._on_failed(item, reason)


class SiteAdapter(ABC):
    """Base class for custom Python download adapters in `adapters/*.py`."""

    name: str = ""
    description: str = ""
    domains: list[str] = []
    url_patterns: list[str] = []
    mode: str = "python"

    @abstractmethod
    def run(self, url: str, ctx: AdapterContext) -> None:
        """Discover and download resources from `url`, respecting `ctx.is_downloaded` and `ctx.reached_limit()`."""
        raise NotImplementedError


def load_adapter_file(path: Path) -> list[SiteAdapter]:
    """Dynamically load all concrete SiteAdapter subclasses from a Python file."""
    module_name = f"bulkdl_user_adapter_{path.stem}_{abs(hash(str(path.resolve())))}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise AdapterError(f"Could not load adapter module from {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise AdapterError(f"Failed importing adapter {path}: {exc}") from exc

    adapters: list[SiteAdapter] = []
    for _, obj in inspect.getmembers(module, inspect.isclass):
        if issubclass(obj, SiteAdapter) and obj is not SiteAdapter and not inspect.isabstract(obj):
            instance = obj()
            if not instance.name:
                instance.name = path.stem.replace("_", "-")
            adapters.append(instance)
    return adapters


def load_all_adapters(adapters_dir: Path) -> dict[str, tuple[SiteAdapter, Path]]:
    loaded: dict[str, tuple[SiteAdapter, Path]] = {}
    if not adapters_dir.exists():
        return loaded
    for path in sorted(adapters_dir.glob("*.py")):
        if path.name.startswith("_"):
            continue
        for adapter in load_adapter_file(path):
            loaded[adapter.name] = (adapter, path)
    return loaded


def match_adapter_for_url(
    url: str,
    adapters: dict[str, tuple[SiteAdapter, Path]],
    preferred_name: Optional[str] = None,
) -> Optional[SiteAdapter]:
    if preferred_name and preferred_name != "auto":
        if preferred_name in adapters:
            return adapters[preferred_name][0]
        return None

    host = urlsplit(url).netloc.lower()
    host_no_www = host[4:] if host.startswith("www.") else host

    for adapter, _ in adapters.values():
        if any(re.search(pat, url, re.IGNORECASE) for pat in adapter.url_patterns):
            return adapter

    for adapter, _ in adapters.values():
        if any(
            host == d.lower() or host_no_www == d.lower() or host.endswith(f".{d.lower()}")
            for d in adapter.domains
        ):
            return adapter

    return None


ADAPTER_CONTRACT_DOC = '''
```python
# Save custom Python adapters to: adapters/<site_name>.py
from pathlib import Path
from bulkdl.adapters import SiteAdapter, AdapterContext

class MySiteAdapter(SiteAdapter):
    name = "<site-name>"
    description = "Custom downloader for <site>"
    domains = ["example.com"]
    url_patterns = [r"example\\.com/path/"]

    def run(self, url: str, ctx: AdapterContext) -> None:
        # Use httpx OR Playwright persistent context:
        # from playwright.sync_api import sync_playwright
        # with sync_playwright() as p:
        #     context = p.chromium.launch_persistent_context(
        #         user_data_dir=str(ctx.browser_profile_dir),
        #         headless=ctx.headless,
        #         accept_downloads=True,
        #     )
        #     page = context.pages[0] if context.pages else context.new_page()
        #     page.goto(url, wait_until="domcontentloaded", timeout=60000)
        #     ctx.mark_page_scanned()
        #     # IMPORTANT: When pausing for manual login/verification or sleeping while Playwright is open,
        #     # ALWAYS use `ctx.wait_for_user(page, "...")` and `ctx.sleep_with_browser(page, seconds)`
        #     # instead of raw `input()` or `time.sleep()`, so Playwright's driver pipe stays drained
        #     # and new browser tabs / verification frames never freeze.
        #     # For each item discovered:
        #     #   if ctx.is_downloaded(item_id, title=title, source_url=page.url, download_url=dl_url):
        #     #       ctx.record_skipped(item_id, title, source_url=page.url, download_url=dl_url)
        #     #       continue
        #     #   if ctx.dry_run:
        #     #       ctx.record_dry_run_item(item_id, title, dl_url)
        #     #   else:
        #     #       target = ctx.make_output_path(item_id, title, ext)
        #     #       # ... download via httpx or page.expect_download() -> shutil.copy2(dl.path(), target) ...
        #     #       ctx.record_saved(item_id, title, target, source_url=page.url, download_url=dl_url)
        #     #   if ctx.reached_limit():
        #     #       ctx.result.stopped_reason = "limit_reached"
        #     #       return
        pass
```
'''.strip()
