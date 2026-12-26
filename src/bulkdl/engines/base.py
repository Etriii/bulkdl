"""Base interfaces and result objects for download engines."""

from __future__ import annotations

import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from bulkdl.models import DiscoveredItem, Recipe


@dataclass
class DownloadedFile:
    file_path: Path
    size_bytes: int
    sha256: str
    final_url: Optional[str] = None


@dataclass
class EngineRunResult:
    pages_scanned: int = 0
    discovered: int = 0
    downloaded: int = 0
    skipped: int = 0
    failed: int = 0
    stopped_reason: str = "completed"
    error: Optional[str] = None


class BaseEngine(ABC):
    def __init__(self, recipe: Recipe) -> None:
        self.recipe = recipe

    def polite_sleep(self, delay_override: Optional[float] = None) -> None:
        if delay_override is not None:
            if delay_override > 0:
                time.sleep(delay_override)
            return
        low = max(0.0, self.recipe.rate_limit.min_delay_seconds)
        high = max(low, self.recipe.rate_limit.max_delay_seconds)
        if high > 0:
            time.sleep(random.uniform(low, high))

    @abstractmethod
    def process_url(
        self,
        url: str,
        output_dir: Path,
        *,
        limit_new: Optional[int],
        max_pages: int,
        is_already_downloaded: Callable[[DiscoveredItem], bool],
        on_downloaded: Callable[[DiscoveredItem, DownloadedFile], None],
        on_skipped: Callable[[DiscoveredItem], None],
        on_failed: Callable[[DiscoveredItem, str], None],
        on_log: Optional[Callable[[str], None]] = None,
        dry_run: bool = False,
        delay_override: Optional[float] = None,
        headless_override: Optional[bool] = None,
        browser_profile_dir: Optional[Path] = None,
    ) -> EngineRunResult:
        raise NotImplementedError
