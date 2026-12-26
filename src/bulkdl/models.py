"""Pydantic data models for recipes, discovered resources, queue jobs, and download records."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator


class PaginationConfig(BaseModel):
    strategy: Literal["none", "next_selector", "query_param", "url_template", "scroll"] = "none"
    next_selector: Optional[str] = None
    param_name: Optional[str] = None
    start_page: int = 1
    page_step: int = 1
    url_template: Optional[str] = None
    scroll_times: int = 3
    scroll_wait_ms: int = 1200
    max_pages: int = 20


class CssDiscoveryConfig(BaseModel):
    item_selector: str
    id_selector: Optional[str] = None
    id_attr: Optional[str] = None
    id_regex: Optional[str] = None
    title_selector: Optional[str] = None
    title_attr: Optional[str] = None
    download_selector: Optional[str] = None
    download_attr: Optional[str] = "href"
    detail_url_selector: Optional[str] = None
    detail_url_attr: str = "href"
    extension_fallback: str = "bin"
    url_filter_regex: Optional[str] = None


class NetworkDiscoveryConfig(BaseModel):
    media_url_regex: Optional[str] = None
    json_url_regex: Optional[str] = None
    json_items_path: Optional[str] = None
    id_field: Optional[str] = None
    title_field: Optional[str] = None
    download_url_field: Optional[str] = None
    trigger_selector: Optional[str] = None
    extension_fallback: str = "bin"
    wait_after_load_ms: int = 2500


class JsonApiDiscoveryConfig(BaseModel):
    endpoint_template: Optional[str] = None
    url_regex: Optional[str] = None
    items_path: str
    id_field: str
    title_field: Optional[str] = None
    download_url_field: str
    extension_fallback: str = "bin"
    next_cursor_path: Optional[str] = None
    cursor_param: Optional[str] = None


class DownloadConfig(BaseModel):
    method: Literal["direct", "browser_fetch", "browser_click"] = "direct"
    click_selector: Optional[str] = None
    post_click_selector: Optional[str] = None
    referer_from_page: bool = True
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = 60.0
    min_bytes: int = 64


class RateLimitConfig(BaseModel):
    min_delay_seconds: float = 0.8
    max_delay_seconds: float = 2.0
    concurrency: int = 2
    max_retries: int = 2


class BrowserConfig(BaseModel):
    headless: bool = False
    wait_until: Literal["load", "domcontentloaded", "networkidle"] = "domcontentloaded"
    wait_for_selector: Optional[str] = None
    wait_after_load_ms: int = 2000
    pause_on_human_check: bool = True


class Recipe(BaseModel):
    name: str
    description: str = ""
    version: int = 1
    domains: list[str] = Field(default_factory=list)
    url_patterns: list[str] = Field(default_factory=list)
    mode: Literal["http", "browser"] = "http"
    discovery_type: Literal["css", "network", "json_api"] = "css"
    css: Optional[CssDiscoveryConfig] = None
    network: Optional[NetworkDiscoveryConfig] = None
    json_api: Optional[JsonApiDiscoveryConfig] = None
    pagination: PaginationConfig = Field(default_factory=PaginationConfig)
    download: DownloadConfig = Field(default_factory=DownloadConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    filename_template: str = "{id}_{title}.{ext}"
    headers: dict[str, str] = Field(default_factory=dict)
    notes: str = ""

    @model_validator(mode="after")
    def validate_discovery_section(self) -> "Recipe":
        if self.discovery_type == "css" and self.css is None:
            raise ValueError("Recipe with discovery_type='css' must define 'css'.")
        if self.discovery_type == "network" and self.network is None:
            raise ValueError("Recipe with discovery_type='network' must define 'network'.")
        if self.discovery_type == "json_api" and self.json_api is None:
            raise ValueError("Recipe with discovery_type='json_api' must define 'json_api'.")
        if self.download.method in ("browser_fetch", "browser_click") and self.mode != "browser":
            raise ValueError("download.method='browser_fetch' or 'browser_click' requires mode='browser'.")
        if self.download.method == "browser_click" and not self.download.click_selector:
            raise ValueError("download.method='browser_click' requires download.click_selector.")
        return self


@dataclass
class DiscoveredItem:
    item_id: str
    title: str
    source_page_url: str
    download_url: Optional[str] = None
    detail_url: Optional[str] = None
    ext: str = "bin"
    page_index: int = 1
    dom_index: Optional[int] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def item_key(self, recipe_name: str) -> str:
        return f"{recipe_name}:{self.item_id}"


@dataclass
class JobRecord:
    id: int
    url: str
    canonical_url: str
    recipe_name: Optional[str]
    limit_count: Optional[int]
    output_dir: str
    status: str
    downloaded_total: int
    skipped_total: int
    failed_total: int
    last_error: Optional[str]
    created_at: str
    updated_at: str


@dataclass
class DownloadRecord:
    id: int
    job_id: Optional[int]
    recipe_name: str
    item_key: str
    item_id: str
    title: str
    source_url: str
    download_url: Optional[str]
    canonical_download_url: Optional[str]
    file_path: str
    size_bytes: int
    sha256: str
    status: str
    downloaded_at: str
