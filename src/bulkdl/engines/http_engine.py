"""HTTP and JSON API extraction + streaming download engine powered by httpx & BeautifulSoup."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote_plus, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from bulkdl.engines.base import BaseEngine, DownloadedFile, EngineRunResult
from bulkdl.models import DiscoveredItem, Recipe
from bulkdl.utils import (
    extract_dot_path,
    format_filename,
    guess_extension,
    resolve_url,
    set_query_param,
    sha256_file,
    short_hash,
    unique_path,
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class HttpEngine(BaseEngine):
    def __init__(self, recipe: Recipe, client: Optional[httpx.Client] = None) -> None:
        super().__init__(recipe)
        self._external_client = client

    def _build_client(self) -> httpx.Client:
        headers = {"User-Agent": DEFAULT_USER_AGENT, **self.recipe.headers}
        return httpx.Client(
            headers=headers,
            follow_redirects=True,
            timeout=self.recipe.download.timeout_seconds,
        )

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
        del headless_override, browser_profile_dir
        result = EngineRunResult()
        output_dir.mkdir(parents=True, exist_ok=True)
        seen_keys_in_run: set[str] = set()

        owns_client = self._external_client is None
        client = self._external_client or self._build_client()

        try:
            page_num = self.recipe.pagination.start_page
            next_url: Optional[str] = self._initial_request_url(url)
            visited_urls: set[str] = set()

            while next_url and result.pages_scanned < max_pages:
                if next_url in visited_urls:
                    break
                visited_urls.add(next_url)
                result.pages_scanned += 1
                if on_log:
                    on_log(f"Scanning page {result.pages_scanned}: {next_url}")

                resp = client.get(next_url)
                resp.raise_for_status()

                if self.recipe.discovery_type == "json_api":
                    payload = resp.json()
                    items = self._extract_json_items(payload, next_url, result.pages_scanned)
                    next_url = self._next_json_url(url, next_url, payload, page_num)
                else:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    items = self._extract_css_items(soup, str(resp.url), result.pages_scanned)
                    next_url = self._next_html_url(url, str(resp.url), soup, page_num)

                page_num += self.recipe.pagination.page_step

                if not items:
                    if result.pages_scanned == 1 and on_log:
                        on_log("No matching items found on page 1. Consider running `bulkdl inspect` to refine the recipe.")
                    break

                for item in items:
                    item_key = item.item_key(self.recipe.name)
                    if item_key in seen_keys_in_run:
                        continue
                    seen_keys_in_run.add(item_key)
                    result.discovered += 1

                    if is_already_downloaded(item):
                        result.skipped += 1
                        on_skipped(item)
                        continue

                    if dry_run:
                        result.downloaded += 1
                        if on_log:
                            on_log(f"[DRY RUN] Would download: {item.title} ({item.download_url})")
                        if limit_new is not None and result.downloaded >= limit_new:
                            result.stopped_reason = "limit_reached"
                            return result
                        continue

                    try:
                        dl_file = self._download_item(client, item, output_dir)
                        result.downloaded += 1
                        on_downloaded(item, dl_file)
                    except Exception as exc:
                        result.failed += 1
                        on_failed(item, str(exc))

                    if limit_new is not None and result.downloaded >= limit_new:
                        result.stopped_reason = "limit_reached"
                        return result

                    self.polite_sleep(delay_override)

                if next_url:
                    self.polite_sleep(delay_override)

            if result.pages_scanned >= max_pages and next_url:
                result.stopped_reason = "max_pages_reached"
        except Exception as exc:
            result.stopped_reason = "error"
            result.error = str(exc)
        finally:
            if owns_client:
                client.close()

        return result

    def _initial_request_url(self, user_url: str) -> str:
        if self.recipe.discovery_type == "json_api" and self.recipe.json_api and self.recipe.json_api.endpoint_template:
            cfg = self.recipe.json_api
            context = self._url_template_context(user_url, cfg.url_regex)
            return cfg.endpoint_template.format(**context)
        return user_url

    @staticmethod
    def _url_template_context(user_url: str, url_regex: Optional[str]) -> dict[str, str]:
        parts = urlsplit(user_url)
        segments = [seg for seg in parts.path.split("/") if seg]
        last_segment = segments[-1] if segments else ""
        ctx: dict[str, str] = {
            "url": user_url,
            "query": quote_plus(last_segment),
            "raw_query": last_segment,
            "path": parts.path,
            "host": parts.netloc,
        }
        if url_regex:
            match = re.search(url_regex, user_url)
            if match:
                for k, v in match.groupdict().items():
                    if v is not None:
                        ctx[k] = quote_plus(v)
                        ctx[f"raw_{k}"] = v
        return ctx

    def _extract_css_items(self, soup: BeautifulSoup, page_url: str, page_index: int) -> list[DiscoveredItem]:
        assert self.recipe.css is not None
        cfg = self.recipe.css
        elements = soup.select(cfg.item_selector)
        items: list[DiscoveredItem] = []

        for idx, el in enumerate(elements):
            dl_url = self._extract_url_from_tag(el, cfg.download_selector, cfg.download_attr, page_url)
            detail_url = (
                self._extract_url_from_tag(el, cfg.detail_url_selector, cfg.detail_url_attr, page_url)
                if cfg.detail_url_selector
                else None
            )
            if not dl_url:
                continue
            if cfg.url_filter_regex and not re.search(cfg.url_filter_regex, dl_url, re.IGNORECASE):
                continue

            item_id = self._extract_id_from_tag(el, cfg.id_selector, cfg.id_attr, cfg.id_regex) or short_hash(dl_url)
            title = self._extract_text_from_tag(el, cfg.title_selector, cfg.title_attr)
            if not title:
                title = Path(urlsplit(dl_url).path).stem or item_id
            ext = guess_extension(url=dl_url, fallback=cfg.extension_fallback)

            items.append(
                DiscoveredItem(
                    item_id=item_id,
                    title=title,
                    source_page_url=page_url,
                    download_url=dl_url,
                    detail_url=detail_url,
                    ext=ext,
                    page_index=page_index,
                    dom_index=idx,
                )
            )
        return items

    def _extract_json_items(self, payload: Any, page_url: str, page_index: int) -> list[DiscoveredItem]:
        assert self.recipe.json_api is not None
        cfg = self.recipe.json_api
        raw_items = extract_dot_path(payload, cfg.items_path)
        if isinstance(raw_items, dict):
            raw_list = list(raw_items.values())
        elif isinstance(raw_items, list):
            raw_list = raw_items
        else:
            return []

        items: list[DiscoveredItem] = []
        for idx, entry in enumerate(raw_list):
            dl_url = extract_dot_path(entry, cfg.download_url_field)
            if not dl_url or not isinstance(dl_url, str):
                continue
            dl_url = resolve_url(page_url, dl_url)
            raw_id = extract_dot_path(entry, cfg.id_field)
            item_id = str(raw_id) if raw_id is not None else short_hash(dl_url)
            raw_title = extract_dot_path(entry, cfg.title_field) if cfg.title_field else None
            title = str(raw_title).strip() if raw_title else (Path(urlsplit(dl_url).path).stem or item_id)
            ext = guess_extension(url=dl_url, fallback=cfg.extension_fallback)
            items.append(
                DiscoveredItem(
                    item_id=item_id,
                    title=title,
                    source_page_url=page_url,
                    download_url=dl_url,
                    ext=ext,
                    page_index=page_index,
                    dom_index=idx,
                )
            )
        return items

    def _next_html_url(self, initial_url: str, current_url: str, soup: BeautifulSoup, current_page: int) -> Optional[str]:
        pag = self.recipe.pagination
        if pag.strategy == "none":
            return None
        if pag.strategy == "next_selector" and pag.next_selector:
            tag = soup.select_one(pag.next_selector)
            if tag and tag.get("href"):
                return resolve_url(current_url, str(tag.get("href")))
            return None
        if pag.strategy == "query_param" and pag.param_name:
            return set_query_param(initial_url, pag.param_name, current_page + pag.page_step)
        if pag.strategy == "url_template" and pag.url_template:
            return pag.url_template.format(base_url=initial_url.rstrip("/"), page=current_page + pag.page_step)
        return None

    def _next_json_url(self, initial_url: str, current_url: str, payload: Any, current_page: int) -> Optional[str]:
        assert self.recipe.json_api is not None
        cfg = self.recipe.json_api
        if cfg.next_cursor_path and cfg.cursor_param:
            token = extract_dot_path(payload, cfg.next_cursor_path)
            if token:
                return set_query_param(current_url, cfg.cursor_param, str(token))
            return None
        pag = self.recipe.pagination
        if pag.strategy == "query_param" and pag.param_name:
            return set_query_param(current_url, pag.param_name, current_page + pag.page_step)
        if pag.strategy == "url_template" and pag.url_template:
            return pag.url_template.format(base_url=initial_url.rstrip("/"), page=current_page + pag.page_step)
        return None

    def _download_item(self, client: httpx.Client, item: DiscoveredItem, output_dir: Path) -> DownloadedFile:
        if not item.download_url:
            raise RuntimeError(f"Item '{item.title}' has no download URL.")

        headers = dict(self.recipe.download.headers)
        if self.recipe.download.referer_from_page:
            headers.setdefault("Referer", item.source_page_url)

        last_exc: Optional[Exception] = None
        attempts = max(1, self.recipe.rate_limit.max_retries + 1)

        for _ in range(attempts):
            try:
                with client.stream("GET", item.download_url, headers=headers) as resp:
                    resp.raise_for_status()
                    content_type = resp.headers.get("content-type")
                    disposition = resp.headers.get("content-disposition", "")
                    suggested = self._filename_from_disposition(disposition)
                    ext = guess_extension(
                        url=str(resp.url),
                        content_type=content_type,
                        suggested_filename=suggested,
                        fallback=item.ext,
                    )
                    filename = format_filename(
                        self.recipe.filename_template,
                        item_id=item.item_id,
                        title=item.title,
                        ext=ext,
                    )
                    target = unique_path(output_dir / filename)
                    part_path = target.with_suffix(target.suffix + ".part")

                    size = 0
                    with part_path.open("wb") as out:
                        for chunk in resp.iter_bytes():
                            if chunk:
                                out.write(chunk)
                                size += len(chunk)

                    if size < self.recipe.download.min_bytes:
                        part_path.unlink(missing_ok=True)
                        raise RuntimeError(
                            f"Downloaded file too small ({size} bytes < {self.recipe.download.min_bytes} bytes)."
                        )

                    part_path.replace(target)
                    return DownloadedFile(
                        file_path=target,
                        size_bytes=size,
                        sha256=sha256_file(target),
                        final_url=str(resp.url),
                    )
            except Exception as exc:
                last_exc = exc
        raise RuntimeError(f"Download failed after {attempts} attempts: {last_exc}") from last_exc

    @staticmethod
    def _extract_url_from_tag(
        el: Tag,
        selector: Optional[str],
        attr: Optional[str],
        page_url: str,
    ) -> Optional[str]:
        target = el.select_one(selector) if selector else el
        if target is None:
            return None
        attr_name = attr or "href"
        raw = target.get(attr_name)
        if not raw:
            return None
        if isinstance(raw, list):
            raw = raw[0] if raw else ""
        value = str(raw).strip()
        if not value or value.startswith(("javascript:", "mailto:", "#")):
            return None
        return resolve_url(page_url, value)

    @staticmethod
    def _extract_text_from_tag(el: Tag, selector: Optional[str], attr: Optional[str]) -> str:
        target = el.select_one(selector) if selector else el
        if target is None:
            return ""
        if attr:
            raw = target.get(attr)
            if isinstance(raw, list):
                raw = " ".join(str(x) for x in raw)
            return str(raw or "").strip()
        return " ".join(target.get_text(" ", strip=True).split())

    @staticmethod
    def _extract_id_from_tag(
        el: Tag,
        selector: Optional[str],
        attr: Optional[str],
        regex: Optional[str],
    ) -> Optional[str]:
        target = el.select_one(selector) if selector else el
        if target is None:
            return None
        raw_val = target.get(attr) if attr else target.get_text(" ", strip=True)
        if isinstance(raw_val, list):
            raw_val = raw_val[0] if raw_val else None
        if not raw_val:
            return None
        text = str(raw_val).strip()
        if regex:
            m = re.search(regex, text)
            if m:
                return m.group(1) if m.groups() else m.group(0)
            return None
        return text

    @staticmethod
    def _filename_from_disposition(disposition: str) -> Optional[str]:
        if not disposition:
            return None
        match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', disposition, re.IGNORECASE)
        return match.group(1).strip() if match else None
