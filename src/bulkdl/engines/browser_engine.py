"""Playwright persistent-browser engine for JS-heavy sites, network sniffing, and click-to-download flows."""

from __future__ import annotations

import random
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from bulkdl.browser_session import sleep_with_browser, wait_for_user_input
from bulkdl.engines.base import BaseEngine, DownloadedFile, EngineRunResult
from bulkdl.models import DiscoveredItem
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

HUMAN_CHECK_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "verify you are human",
    "are you human",
    "security check",
    "access denied",
)


class BrowserEngine(BaseEngine):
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
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            return EngineRunResult(
                stopped_reason="error",
                error=f"Playwright is not installed ({exc}). Run `pip install playwright` and `playwright install chromium`.",
            )

        result = EngineRunResult()
        output_dir.mkdir(parents=True, exist_ok=True)
        seen_keys_in_run: set[str] = set()
        headless = self.recipe.browser.headless if headless_override is None else headless_override
        profile_dir = browser_profile_dir or (Path.cwd() / ".bulkdl" / "browser-profile")
        profile_dir.mkdir(parents=True, exist_ok=True)

        captured_media_urls: list[dict[str, str]] = []
        captured_json_payloads: list[tuple[str, Any]] = []

        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=headless,
                accept_downloads=True,
                viewport={"width": 1366, "height": 900},
            )
            page = context.pages[0] if context.pages else context.new_page()

            def _on_response(response: Any) -> None:
                try:
                    req_url = response.url
                    ctype = (response.headers.get("content-type") or "").lower()
                    net_cfg = self.recipe.network
                    if net_cfg and net_cfg.media_url_regex:
                        if re.search(net_cfg.media_url_regex, req_url, re.IGNORECASE):
                            captured_media_urls.append({"url": req_url, "content_type": ctype})
                    if net_cfg and net_cfg.json_url_regex:
                        if re.search(net_cfg.json_url_regex, req_url, re.IGNORECASE) and "json" in ctype:
                            captured_json_payloads.append((req_url, response.json()))
                except Exception:
                    pass

            page.on("response", _on_response)

            try:
                page_num = self.recipe.pagination.start_page
                next_url: Optional[str] = url
                visited_urls: set[str] = set()

                while next_url and result.pages_scanned < max_pages:
                    if next_url in visited_urls:
                        break
                    visited_urls.add(next_url)
                    result.pages_scanned += 1
                    captured_media_urls.clear()
                    captured_json_payloads.clear()

                    if on_log:
                        on_log(f"Opening page {result.pages_scanned}: {next_url}")

                    page.goto(next_url, wait_until=self.recipe.browser.wait_until, timeout=60000)
                    page.wait_for_timeout(self.recipe.browser.wait_after_load_ms)

                    if not self._handle_human_check_if_present(page, headless=headless, on_log=on_log):
                        result.stopped_reason = "blocked_by_human_check"
                        result.error = "Stopped at human verification or login gate."
                        return result

                    if self.recipe.browser.wait_for_selector:
                        try:
                            page.wait_for_selector(self.recipe.browser.wait_for_selector, timeout=12000)
                        except Exception:
                            if not self._handle_human_check_if_present(page, headless=headless, on_log=on_log, force_prompt=False):
                                result.stopped_reason = "blocked_by_human_check"
                                result.error = "Target selector did not appear (possible gate or changed layout)."
                                return result

                    if self.recipe.pagination.strategy == "scroll":
                        for _ in range(self.recipe.pagination.scroll_times):
                            page.mouse.wheel(0, 1800)
                            page.wait_for_timeout(self.recipe.pagination.scroll_wait_ms)

                    if self.recipe.discovery_type == "network":
                        items = self._discover_network_items(
                            page,
                            captured_media_urls,
                            captured_json_payloads,
                            result.pages_scanned,
                        )
                    else:
                        items = self._discover_css_items(page, result.pages_scanned)

                    if not items:
                        if result.pages_scanned == 1 and on_log:
                            on_log(
                                "No matching items found on page 1. Run `bulkdl inspect` to capture the live DOM/network flow and update the recipe."
                            )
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
                                on_log(f"[DRY RUN] Would download: {item.title} ({item.download_url or 'browser_click'})")
                            if limit_new is not None and result.downloaded >= limit_new:
                                result.stopped_reason = "limit_reached"
                                return result
                            continue

                        try:
                            dl_file = self._download_item(page, context, item, output_dir)
                            result.downloaded += 1
                            on_downloaded(item, dl_file)
                        except Exception as exc:
                            result.failed += 1
                            on_failed(item, str(exc))

                        if limit_new is not None and result.downloaded >= limit_new:
                            result.stopped_reason = "limit_reached"
                            return result

                        self._polite_sleep_page(page, delay_override)

                    next_url = self._next_page_url(page, url, page_num)
                    page_num += self.recipe.pagination.page_step

                if result.pages_scanned >= max_pages and next_url:
                    result.stopped_reason = "max_pages_reached"
            except Exception as exc:
                result.stopped_reason = "error"
                result.error = str(exc)
            finally:
                context.close()

        return result

    def _is_human_check_visible(self, page: Any) -> bool:
        try:
            title = (page.title() or "").lower()
            if any(marker in title for marker in HUMAN_CHECK_TITLE_MARKERS):
                return True
            gate_selectors = [
                'iframe[src*="challenges.cloudflare.com"]',
                'iframe[src*="turnstile"]',
                'iframe[src*="recaptcha"]',
                'iframe[src*="hcaptcha"]',
                "#challenge-running",
                ".cf-turnstile",
            ]
            for sel in gate_selectors:
                if page.locator(sel).count() > 0:
                    return True
        except Exception:
            return False
        return False

    def _handle_human_check_if_present(
        self,
        page: Any,
        *,
        headless: bool,
        on_log: Optional[Callable[[str], None]],
        force_prompt: bool = False,
    ) -> bool:
        if not self.recipe.browser.pause_on_human_check:
            return True
        if not force_prompt and not self._is_human_check_visible(page):
            return True
        if headless:
            if on_log:
                on_log(
                    "Human verification or login gate detected while running headless. Re-run with `--headed` so you can complete it in the browser window."
                )
            return False

        msg = (
            "\n[!] Human verification or login prompt detected in the browser window.\n"
            "    Complete it manually in the open browser window, then press ENTER here to continue (or type 'q' to stop): "
        )
        try:
            answer = wait_for_user_input(page, msg).strip().lower()
        except EOFError:
            return False
        if answer in ("q", "quit", "stop"):
            return False
        page.wait_for_timeout(1200)
        return not self._is_human_check_visible(page)

    def _polite_sleep_page(self, page: Any, delay_override: Optional[float] = None) -> None:
        if delay_override is not None:
            delay = max(0.0, delay_override)
        else:
            low = max(0.0, self.recipe.rate_limit.min_delay_seconds)
            high = max(low, self.recipe.rate_limit.max_delay_seconds)
            delay = random.uniform(low, high) if high > 0 else 0.0
        if delay > 0:
            sleep_with_browser(page, delay)

    def _discover_css_items(self, page: Any, page_index: int) -> list[DiscoveredItem]:
        assert self.recipe.css is not None
        cfg = self.recipe.css
        locator = page.locator(cfg.item_selector)
        count = locator.count()
        items: list[DiscoveredItem] = []

        for idx in range(count):
            card = locator.nth(idx)
            dl_url: Optional[str] = None
            if cfg.download_selector or self.recipe.download.method != "browser_click":
                target = card.locator(cfg.download_selector).first if cfg.download_selector else card
                if target.count() > 0:
                    raw_href = target.get_attribute(cfg.download_attr or "href")
                    if raw_href and not raw_href.startswith(("javascript:", "mailto:", "#")):
                        dl_url = resolve_url(page.url, raw_href)

            if dl_url and cfg.url_filter_regex and not re.search(cfg.url_filter_regex, dl_url, re.IGNORECASE):
                continue

            if self.recipe.download.method != "browser_click" and not dl_url:
                continue

            detail_url: Optional[str] = None
            if cfg.detail_url_selector:
                dt = card.locator(cfg.detail_url_selector).first
                if dt.count() > 0:
                    raw_dt = dt.get_attribute(cfg.detail_url_attr)
                    if raw_dt:
                        detail_url = resolve_url(page.url, raw_dt)

            item_id = self._extract_locator_id(card, cfg.id_selector, cfg.id_attr, cfg.id_regex)
            if not item_id:
                item_id = short_hash(dl_url or detail_url or f"{page.url}#{idx}")

            title = self._extract_locator_text(card, cfg.title_selector, cfg.title_attr)
            if not title:
                title = Path(urlsplit(dl_url or detail_url or "").path).stem or item_id

            ext = guess_extension(url=dl_url, fallback=cfg.extension_fallback)
            items.append(
                DiscoveredItem(
                    item_id=item_id,
                    title=title,
                    source_page_url=page.url,
                    download_url=dl_url,
                    detail_url=detail_url,
                    ext=ext,
                    page_index=page_index,
                    dom_index=idx,
                )
            )
        return items

    def _discover_network_items(
        self,
        page: Any,
        captured_media_urls: list[dict[str, str]],
        captured_json_payloads: list[tuple[str, Any]],
        page_index: int,
    ) -> list[DiscoveredItem]:
        assert self.recipe.network is not None
        cfg = self.recipe.network

        if cfg.trigger_selector:
            triggers = page.locator(cfg.trigger_selector)
            trigger_count = min(triggers.count(), 40)
            for idx in range(trigger_count):
                try:
                    triggers.nth(idx).click(timeout=2000)
                    page.wait_for_timeout(350)
                except Exception:
                    continue
        page.wait_for_timeout(cfg.wait_after_load_ms)

        items: list[DiscoveredItem] = []
        if cfg.json_items_path and captured_json_payloads:
            for req_url, payload in captured_json_payloads:
                raw_items = extract_dot_path(payload, cfg.json_items_path)
                if isinstance(raw_items, dict):
                    raw_list = list(raw_items.values())
                elif isinstance(raw_items, list):
                    raw_list = raw_items
                else:
                    continue
                for idx, entry in enumerate(raw_list):
                    dl_url = extract_dot_path(entry, cfg.download_url_field)
                    if not dl_url or not isinstance(dl_url, str):
                        continue
                    dl_url = resolve_url(req_url, dl_url)
                    raw_id = extract_dot_path(entry, cfg.id_field) if cfg.id_field else None
                    item_id = str(raw_id) if raw_id is not None else short_hash(dl_url)
                    raw_title = extract_dot_path(entry, cfg.title_field) if cfg.title_field else None
                    title = str(raw_title).strip() if raw_title else (Path(urlsplit(dl_url).path).stem or item_id)
                    ext = guess_extension(url=dl_url, fallback=cfg.extension_fallback)
                    items.append(
                        DiscoveredItem(
                            item_id=item_id,
                            title=title,
                            source_page_url=page.url,
                            download_url=dl_url,
                            ext=ext,
                            page_index=page_index,
                            dom_index=idx,
                        )
                    )

        for idx, media in enumerate(captured_media_urls):
            dl_url = media["url"]
            ext = guess_extension(url=dl_url, content_type=media.get("content_type"), fallback=cfg.extension_fallback)
            stem = Path(urlsplit(dl_url).path).stem or f"media_{idx + 1}"
            items.append(
                DiscoveredItem(
                    item_id=short_hash(dl_url),
                    title=stem,
                    source_page_url=page.url,
                    download_url=dl_url,
                    ext=ext,
                    page_index=page_index,
                    dom_index=idx,
                )
            )
        return items

    def _download_item(self, page: Any, context: Any, item: DiscoveredItem, output_dir: Path) -> DownloadedFile:
        method = self.recipe.download.method
        timeout_ms = int(self.recipe.download.timeout_seconds * 1000)

        if method == "browser_click":
            assert self.recipe.css is not None
            assert self.recipe.download.click_selector is not None
            if item.dom_index is None:
                raise RuntimeError("browser_click requires an item discovered via DOM/CSS.")
            card = page.locator(self.recipe.css.item_selector).nth(item.dom_index)
            button = card.locator(self.recipe.download.click_selector).first
            button.scroll_into_view_if_needed(timeout=5000)

            with page.expect_download(timeout=timeout_ms) as dl_info:
                button.click(timeout=8000)
                if self.recipe.download.post_click_selector:
                    confirm = page.locator(self.recipe.download.post_click_selector).first
                    try:
                        confirm.wait_for(state="visible", timeout=3500)
                        confirm.click(timeout=5000)
                    except Exception:
                        pass

            download = dl_info.value
            suggested = download.suggested_filename
            ext = guess_extension(
                url=download.url,
                suggested_filename=suggested,
                fallback=item.ext,
            )
            filename = format_filename(
                self.recipe.filename_template,
                item_id=item.item_id,
                title=item.title or Path(suggested).stem,
                ext=ext,
            )
            target = unique_path(output_dir / filename)
            temp_path = Path(download.path())
            shutil.copy2(temp_path, target)
            size = target.stat().st_size
            if size < self.recipe.download.min_bytes:
                target.unlink(missing_ok=True)
                raise RuntimeError(f"Downloaded file too small ({size} bytes).")
            return DownloadedFile(
                file_path=target,
                size_bytes=size,
                sha256=sha256_file(target),
                final_url=download.url,
            )

        # browser_fetch or direct using authenticated browser context
        if not item.download_url:
            raise RuntimeError(f"Item '{item.title}' has no download_url.")

        headers = dict(self.recipe.download.headers)
        if self.recipe.download.referer_from_page:
            headers.setdefault("Referer", item.source_page_url)

        resp = context.request.get(item.download_url, headers=headers, timeout=timeout_ms)
        if not resp.ok:
            raise RuntimeError(f"Browser fetch failed with HTTP {resp.status} for {item.download_url}")
        body = resp.body()
        if len(body) < self.recipe.download.min_bytes:
            raise RuntimeError(f"Downloaded file too small ({len(body)} bytes).")

        content_type = resp.headers.get("content-type")
        ext = guess_extension(url=resp.url, content_type=content_type, fallback=item.ext)
        filename = format_filename(
            self.recipe.filename_template,
            item_id=item.item_id,
            title=item.title,
            ext=ext,
        )
        target = unique_path(output_dir / filename)
        target.write_bytes(body)
        return DownloadedFile(
            file_path=target,
            size_bytes=len(body),
            sha256=sha256_file(target),
            final_url=resp.url,
        )

    def _next_page_url(self, page: Any, initial_url: str, current_page: int) -> Optional[str]:
        pag = self.recipe.pagination
        if pag.strategy in ("none", "scroll"):
            return None
        if pag.strategy == "next_selector" and pag.next_selector:
            loc = page.locator(pag.next_selector).first
            if loc.count() > 0:
                href = loc.get_attribute("href")
                if href:
                    return resolve_url(page.url, href)
            return None
        if pag.strategy == "query_param" and pag.param_name:
            return set_query_param(initial_url, pag.param_name, current_page + pag.page_step)
        if pag.strategy == "url_template" and pag.url_template:
            return pag.url_template.format(base_url=initial_url.rstrip("/"), page=current_page + pag.page_step)
        return None

    @staticmethod
    def _extract_locator_id(
        card: Any,
        selector: Optional[str],
        attr: Optional[str],
        regex: Optional[str],
    ) -> Optional[str]:
        target = card.locator(selector).first if selector else card
        if target.count() == 0:
            return None
        raw = target.get_attribute(attr) if attr else target.inner_text()
        if not raw:
            return None
        text = raw.strip()
        if regex:
            m = re.search(regex, text)
            if m:
                return m.group(1) if m.groups() else m.group(0)
            return None
        return text

    @staticmethod
    def _extract_locator_text(card: Any, selector: Optional[str], attr: Optional[str]) -> str:
        target = card.locator(selector).first if selector else card
        if target.count() == 0:
            return ""
        raw = target.get_attribute(attr) if attr else target.inner_text()
        return " ".join((raw or "").split())
