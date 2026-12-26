"""Flow inspector that captures DOM + network + download behavior into an AI-ready prompt bundle.

Designed for zero-API-cost workflows with Codex Plus, Gemini Pro, or Antigravity:
run `bulkdl inspect <url>`, then hand `prompt.md` (or `bundle.md`) to your AI chat
to generate a validated `recipes/<site>.json` file.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from bulkdl.browser_session import wait_for_user_input
from bulkdl.engines.http_engine import DEFAULT_USER_AGENT
from bulkdl.recipes import recipe_json_schema
from bulkdl.utils import resolve_url, url_to_slug

MEDIA_EXT_RE = re.compile(
    r"\.(mp3|wav|ogg|flac|m4a|aac|mp4|webm|mov|zip|tar|gz|pdf|png|jpe?g|webp|svg)(\?|$)",
    re.IGNORECASE,
)

DOM_INSPECT_JS = r"""
() => {
  const summarizeEl = (el) => {
    const attrs = {};
    for (const name of ['id', 'class', 'href', 'src', 'data-id', 'data-src', 'data-mp3', 'aria-label', 'download', 'type', 'rel']) {
      const val = el.getAttribute(name);
      if (val) attrs[name] = val.slice(0, 180);
    }
    const text = (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120);
    return { tag: el.tagName.toLowerCase(), attrs, text };
  };

  const downloadCandidates = Array.from(
    document.querySelectorAll('a, button, audio, video, source')
  )
    .filter((el) => {
      const blob = [
        el.getAttribute('href') || '',
        el.getAttribute('src') || '',
        el.getAttribute('class') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('download') !== null ? 'download' : '',
        (el.innerText || '').slice(0, 80),
      ].join(' ').toLowerCase();
      return (
        el.tagName.toLowerCase() === 'audio' ||
        el.tagName.toLowerCase() === 'video' ||
        el.tagName.toLowerCase() === 'source' ||
        blob.includes('download') ||
        /\.(mp3|wav|ogg|flac|m4a|mp4|webm|zip|pdf)(\?|$)/i.test(blob)
      );
    })
    .slice(0, 40)
    .map((el) => {
      const parent = el.closest('article, li, [class*="row"], [class*="item"], [class*="card"], [class*="track"], [class*="audio"], [class*="result"]') || el.parentElement;
      return {
        element: summarizeEl(el),
        parent: parent ? {
          tag: parent.tagName.toLowerCase(),
          class: (parent.getAttribute('class') || '').slice(0, 180),
          data_id: parent.getAttribute('data-id') || null,
          sample_html: parent.outerHTML.slice(0, 500),
        } : null,
      };
    });

  const paginationCandidates = Array.from(document.querySelectorAll('a, button'))
    .filter((el) => {
      const blob = [
        el.getAttribute('href') || '',
        el.getAttribute('rel') || '',
        el.getAttribute('aria-label') || '',
        el.getAttribute('class') || '',
        (el.innerText || '').slice(0, 50),
      ].join(' ').toLowerCase();
      return (
        blob.includes('next') ||
        blob.includes('pagi=') ||
        blob.includes('page=') ||
        blob.includes('load more')
      );
    })
    .slice(0, 15)
    .map(summarizeEl);

  const classCounts = {};
  for (const el of document.querySelectorAll('article, li, div, section')) {
    const cls = (el.getAttribute('class') || '').trim();
    if (!cls) continue;
    const key = el.tagName.toLowerCase() + '.' + cls.split(/\s+/).slice(0, 3).join('.');
    classCounts[key] = (classCounts[key] || 0) + 1;
  }
  const repeatedContainers = Object.entries(classCounts)
    .filter(([, count]) => count >= 4 && count <= 120)
    .sort((a, b) => b[1] - a[1])
    .slice(0, 20)
    .map(([selector, count]) => ({ selector, count }));

  return {
    title: document.title,
    final_url: window.location.href,
    download_candidates: downloadCandidates,
    pagination_candidates: paginationCandidates,
    repeated_containers: repeatedContainers,
  };
}
"""


@dataclass
class InspectionArtifacts:
    folder: Path
    raw_json_path: Path
    bundle_md_path: Path
    prompt_md_path: Path


def inspect_http(url: str, timeout: float = 30.0) -> dict[str, Any]:
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
        resp = client.get(url)
        status_code = resp.status_code
        content_type = resp.headers.get("content-type", "")
        final_url = str(resp.url)
        text = resp.text

    soup = BeautifulSoup(text, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""

    download_candidates: list[dict[str, Any]] = []
    for el in soup.find_all(["a", "button", "audio", "video", "source"]):
        href = el.get("href") or el.get("src") or ""
        blob = " ".join(
            [
                str(href),
                " ".join(el.get("class") or []),
                str(el.get("aria-label") or ""),
                el.get_text(" ", strip=True)[:80],
            ]
        ).lower()
        if (
            el.name in ("audio", "video", "source")
            or "download" in blob
            or MEDIA_EXT_RE.search(str(href))
        ):
            resolved = resolve_url(final_url, str(href)) if href else None
            parent = el.parent
            download_candidates.append(
                {
                    "element": {
                        "tag": el.name,
                        "attrs": {
                            k: str(v)[:180]
                            for k, v in el.attrs.items()
                            if k in ("id", "class", "href", "src", "data-id", "aria-label", "download", "type")
                        },
                        "resolved_url": resolved,
                        "text": el.get_text(" ", strip=True)[:120],
                    },
                    "parent": {
                        "tag": parent.name if parent else None,
                        "class": " ".join(parent.get("class") or [])[:180] if parent else "",
                        "sample_html": str(parent)[:500] if parent else "",
                    },
                }
            )
            if len(download_candidates) >= 40:
                break

    pagination_candidates: list[dict[str, Any]] = []
    for el in soup.find_all(["a", "button"]):
        blob = " ".join(
            [
                str(el.get("href") or ""),
                str(el.get("rel") or ""),
                str(el.get("aria-label") or ""),
                el.get_text(" ", strip=True)[:50],
            ]
        ).lower()
        if any(tok in blob for tok in ("next", "pagi=", "page=", "load more")):
            pagination_candidates.append(
                {
                    "tag": el.name,
                    "href": el.get("href"),
                    "class": " ".join(el.get("class") or [])[:120],
                    "text": el.get_text(" ", strip=True)[:80],
                }
            )
            if len(pagination_candidates) >= 15:
                break

    counter: Counter[str] = Counter()
    for el in soup.find_all(["article", "li", "div", "section"]):
        classes = el.get("class") or []
        if classes:
            key = f"{el.name}." + ".".join(classes[:3])
            counter[key] += 1
    repeated_containers = [
        {"selector": sel, "count": cnt}
        for sel, cnt in counter.most_common(20)
        if 4 <= cnt <= 120
    ]

    return {
        "mode": "http",
        "requested_url": url,
        "final_url": final_url,
        "status_code": status_code,
        "content_type": content_type,
        "title": title,
        "download_candidates": download_candidates,
        "pagination_candidates": pagination_candidates,
        "repeated_containers": repeated_containers,
        "captured_media_requests": [],
        "captured_json_requests": [],
        "captured_downloads": [],
    }


def inspect_browser(
    url: str,
    browser_profile_dir: Path,
    *,
    interactive: bool = True,
    wait_seconds: float = 4.0,
    headless: bool = False,
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    browser_profile_dir.mkdir(parents=True, exist_ok=True)
    media_requests: list[dict[str, Any]] = []
    json_requests: list[dict[str, Any]] = []
    browser_downloads: list[dict[str, Any]] = []

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(browser_profile_dir),
            headless=headless,
            accept_downloads=True,
            viewport={"width": 1366, "height": 900},
        )
        page = context.pages[0] if context.pages else context.new_page()

        def _on_response(resp: Any) -> None:
            try:
                req_url = resp.url
                ctype = (resp.headers.get("content-type") or "").lower()
                if (
                    ctype.startswith(("audio/", "video/", "application/zip", "application/pdf"))
                    or MEDIA_EXT_RE.search(req_url)
                ):
                    if len(media_requests) < 40:
                        media_requests.append(
                            {
                                "url": req_url,
                                "status": resp.status,
                                "content_type": ctype,
                                "content_length": resp.headers.get("content-length"),
                            }
                        )
                elif "json" in ctype and len(json_requests) < 25:
                    body_preview = ""
                    top_keys: list[str] = []
                    try:
                        data = resp.json()
                        if isinstance(data, dict):
                            top_keys = list(data.keys())[:20]
                        body_preview = json.dumps(data)[:900]
                    except Exception:
                        pass
                    json_requests.append(
                        {
                            "url": req_url,
                            "status": resp.status,
                            "content_type": ctype,
                            "top_keys": top_keys,
                            "preview": body_preview,
                        }
                    )
            except Exception:
                pass

        def _on_download(dl: Any) -> None:
            browser_downloads.append(
                {
                    "url": dl.url,
                    "suggested_filename": dl.suggested_filename,
                }
            )
            try:
                dl.cancel()
            except Exception:
                pass

        page.on("response", _on_response)
        page.on("download", _on_download)

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(int(wait_seconds * 1000))

            if interactive and not headless:
                print(
                    "\n[inspect] Browser is open on the target URL.\n"
                    "          Optionally complete any login/verification, scroll, play 1 item, or click 1 Download button\n"
                    "          so bulkdl records the exact network & DOM flow.\n"
                )
                try:
                    wait_for_user_input(
                        page,
                        "          Press ENTER here when ready to save the AI inspection bundle... ",
                    )
                except EOFError:
                    pass

            dom_summary = page.evaluate(DOM_INSPECT_JS)
        finally:
            context.close()

    return {
        "mode": "browser",
        "requested_url": url,
        "final_url": dom_summary.get("final_url", url),
        "title": dom_summary.get("title", ""),
        "download_candidates": dom_summary.get("download_candidates", []),
        "pagination_candidates": dom_summary.get("pagination_candidates", []),
        "repeated_containers": dom_summary.get("repeated_containers", []),
        "captured_media_requests": media_requests,
        "captured_json_requests": json_requests,
        "captured_downloads": browser_downloads,
    }


def render_bundle_markdown(capture: dict[str, Any]) -> str:
    host = urlsplit(capture.get("final_url") or capture.get("requested_url", "")).netloc
    lines = [
        f"# Site Download Flow Inspection: `{host}`",
        "",
        f"- **Requested URL**: `{capture.get('requested_url')}`",
        f"- **Final URL**: `{capture.get('final_url')}`",
        f"- **Capture Mode**: `{capture.get('mode')}`",
        f"- **Page Title**: `{capture.get('title', '')}`",
        "",
    ]

    if capture.get("captured_downloads"):
        lines.append("## Captured Browser Download Events")
        lines.append("```json")
        lines.append(json.dumps(capture["captured_downloads"], indent=2))
        lines.append("```")
        lines.append("")

    if capture.get("captured_media_requests"):
        lines.append("## Captured Media Network Requests")
        lines.append("```json")
        lines.append(json.dumps(capture["captured_media_requests"][:20], indent=2))
        lines.append("```")
        lines.append("")

    if capture.get("captured_json_requests"):
        lines.append("## Captured JSON / API Network Requests")
        lines.append("```json")
        lines.append(json.dumps(capture["captured_json_requests"][:10], indent=2))
        lines.append("```")
        lines.append("")

    if capture.get("repeated_containers"):
        lines.append("## Repeated Card/List Containers")
        lines.append("```json")
        lines.append(json.dumps(capture["repeated_containers"][:15], indent=2))
        lines.append("```")
        lines.append("")

    if capture.get("download_candidates"):
        lines.append("## Candidate Download / Media DOM Elements (Sample)")
        lines.append("```json")
        lines.append(json.dumps(capture["download_candidates"][:15], indent=2))
        lines.append("```")
        lines.append("")

    if capture.get("pagination_candidates"):
        lines.append("## Candidate Pagination Elements")
        lines.append("```json")
        lines.append(json.dumps(capture["pagination_candidates"][:10], indent=2))
        lines.append("```")
        lines.append("")

    return "\n".join(lines)


def render_ai_prompt_markdown(capture: dict[str, Any], bundle_md: str) -> str:
    host = urlsplit(capture.get("final_url") or capture.get("requested_url", "")).netloc
    suggested_name = url_to_slug(host or "site", max_len=32)
    return "\n".join(
        [
            "# AI Prompt: Generate a `bulkdl` Site Recipe",
            "",
            "> Copy and paste this file into **Codex Plus**, **Gemini Pro**, or **Antigravity** (zero API cost).",
            f"> Save the returned JSON to `recipes/{suggested_name}.json` and verify with:",
            f"> `bulkdl recipe validate recipes/{suggested_name}.json`",
            "",
            "---",
            "",
            "You are generating a declarative JSON recipe for the `bulkdl` bulk resource downloader.",
            "Analyze the captured DOM, media/JSON network requests, and pagination below, and output **ONLY** a single valid JSON object conforming to the `Recipe` JSON schema.",
            "",
            "Guidelines:",
            "1. Choose `mode: \"http\"` if plain HTTP/JSON API works reliably; choose `mode: \"browser\"` if the site renders via JS, requires a browser session, or uses click-to-download buttons.",
            "2. Choose `discovery_type` from `\"css\"`, `\"network\"`, or `\"json_api\"`.",
            "3. Choose `download.method` from `\"direct\"`, `\"browser_fetch\"`, or `\"browser_click\"`.",
            "4. Pick stable CSS selectors or JSON paths that extract a **stable unique `item_id`** so `bulkdl` can skip already-downloaded items accurately across runs.",
            "5. Configure polite `rate_limit` delays and accurate `pagination` so `--limit N` can paginate cleanly until N new items are downloaded.",
            "6. Never attempt to bypass CAPTCHAs or anti-bot checks; keep `browser.pause_on_human_check: true` for browser recipes.",
            "",
            "## `Recipe` JSON Schema",
            "```json",
            recipe_json_schema(),
            "```",
            "",
            "## Captured Site Flow",
            "",
            bundle_md,
        ]
    )


def save_inspection_artifacts(capture: dict[str, Any], inspections_dir: Path) -> InspectionArtifacts:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    slug = url_to_slug(capture.get("requested_url", "site"))
    folder = inspections_dir / f"{ts}_{slug}"
    folder.mkdir(parents=True, exist_ok=True)

    raw_json_path = folder / "raw_capture.json"
    bundle_md_path = folder / "bundle.md"
    prompt_md_path = folder / "prompt.md"

    bundle_md = render_bundle_markdown(capture)
    prompt_md = render_ai_prompt_markdown(capture, bundle_md)

    raw_json_path.write_text(json.dumps(capture, indent=2) + "\n", encoding="utf-8")
    bundle_md_path.write_text(bundle_md, encoding="utf-8")
    prompt_md_path.write_text(prompt_md, encoding="utf-8")

    return InspectionArtifacts(
        folder=folder,
        raw_json_path=raw_json_path,
        bundle_md_path=bundle_md_path,
        prompt_md_path=prompt_md_path,
    )
