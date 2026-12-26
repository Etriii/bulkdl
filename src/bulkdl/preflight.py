"""Pre-flight URL feasibility checker giving plain-English heads-ups before setup or downloading."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Literal, Optional
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from bulkdl.engines.http_engine import DEFAULT_USER_AGENT

Verdict = Literal["ready", "caution", "likely_blocked", "unreachable"]

MEDIA_LINK_RE = re.compile(
    r"\.(mp3|wav|ogg|flac|m4a|aac|mp4|webm|mov|zip|tar|gz|pdf|png|jpe?g|webp|svg)(\?|$)",
    re.IGNORECASE,
)

# Sites whose web download buttons are known to enforce Cloudflare Turnstile or anti-bot
# challenges even when the listing page itself returns HTTP 200.
KNOWN_GATED_WEB_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"(^|\.)pixabay\.com$", re.IGNORECASE),
        "Pixabay's web Download buttons use Cloudflare Turnstile anti-bot verification, "
        "which commonly rejects automated browsers ('Error getting turnstile token').",
        "Download manually in your normal browser, or try an open/API-backed library "
        "(such as Wikimedia Commons, Freesound API, or Internet Archive).",
    ),
]

CHALLENGE_MARKERS: list[tuple[str, str]] = [
    ("challenges.cloudflare.com", "Cloudflare Turnstile / challenge script"),
    ("cf-turnstile", "Cloudflare Turnstile widget"),
    ("cf-challenge", "Cloudflare anti-bot challenge"),
    ("just a moment...", "Cloudflare 'Just a moment' verification gate"),
    ("attention required! | cloudflare", "Cloudflare block / challenge page"),
    ("verify you are human", "Human verification prompt"),
    ("g-recaptcha", "Google reCAPTCHA"),
    ("recaptcha/api.js", "Google reCAPTCHA"),
    ("hcaptcha.com", "hCaptcha challenge"),
    ("px-captcha", "PerimeterX anti-bot check"),
    ("geo.captcha-delivery.com", "DataDome anti-bot check"),
]

LOGIN_URL_RE = re.compile(r"/(?:accounts?/)?(?:log[-_]?in|sign[-_]?in|auth)(?:/|\?|$)", re.IGNORECASE)


@dataclass
class PreflightReport:
    url: str
    final_url: str
    verdict: Verdict
    headline: str
    explanation: str
    recommendation: str
    status_code: Optional[int] = None
    content_type: str = ""
    matched_handler: Optional[str] = None
    signals: list[str] = field(default_factory=list)


def _match_known_gated_host(url: str) -> Optional[tuple[str, str]]:
    host = (urlsplit(url).hostname or "").lower()
    for pattern, reason, advice in KNOWN_GATED_WEB_PATTERNS:
        if pattern.search(host):
            return reason, advice
    return None


def _default_http_fetch(
    url: str,
    timeout: float,
    extra_headers: Optional[dict[str, str]] = None,
) -> tuple[int, str, dict[str, str], str]:
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    with httpx.Client(headers=headers, follow_redirects=True, timeout=timeout) as client:
        resp = client.get(url)
        lower_headers = {k.lower(): v for k, v in resp.headers.items()}
        # Only decode text for HTML/JSON/text responses
        ctype = lower_headers.get("content-type", "").lower()
        body = resp.text[:150_000] if any(t in ctype for t in ("html", "json", "text", "xml")) else ""
        return resp.status_code, str(resp.url), lower_headers, body


def check_url_feasibility(
    url: str,
    *,
    matched_handler: Optional[str] = None,
    extra_headers: Optional[dict[str, str]] = None,
    timeout: float = 10.0,
    http_fetch: Optional[Callable[[str, float], tuple[int, str, dict[str, str], str]]] = None,
) -> PreflightReport:
    """Run a fast read-only check to warn users early if a URL is blocked, gated, or ready."""
    signals: list[str] = []
    cleaned_url = url.strip()

    if matched_handler:
        signals.append(f"Matched existing downloader: {matched_handler}")

    known_gate = _match_known_gated_host(cleaned_url)
    if known_gate:
        reason, advice = known_gate
        signals.append("Known Turnstile / anti-bot verification on web download buttons")
        return PreflightReport(
            url=cleaned_url,
            final_url=cleaned_url,
            verdict="likely_blocked",
            headline="Likely blocked for automated bulk downloading",
            explanation=reason,
            recommendation=advice,
            matched_handler=matched_handler,
            signals=signals,
        )

    try:
        if http_fetch is not None:
            status_code, final_url, headers, body = http_fetch(cleaned_url, timeout)
        else:
            status_code, final_url, headers, body = _default_http_fetch(cleaned_url, timeout, extra_headers)
    except Exception as exc:
        return PreflightReport(
            url=cleaned_url,
            final_url=cleaned_url,
            verdict="unreachable",
            headline="Could not reach this URL",
            explanation=f"Network check failed: {exc}",
            recommendation="Double-check the URL spelling and your internet connection, then try again.",
            matched_handler=matched_handler,
            signals=signals + [f"Connection error: {exc}"],
        )

    ctype = (headers.get("content-type") or "").lower()
    signals.append(f"HTTP {status_code} ({ctype.split(';')[0] or 'unknown content type'})")

    body_lower = body.lower()
    cf_mitigated = (headers.get("cf-mitigated") or "").lower()

    # 1. Active anti-bot / CAPTCHA / Turnstile challenge detection
    detected_challenges: list[str] = []
    if cf_mitigated == "challenge":
        detected_challenges.append("Cloudflare anti-bot challenge header (cf-mitigated)")
    for marker, label in CHALLENGE_MARKERS:
        if marker in body_lower and label not in detected_challenges:
            detected_challenges.append(label)

    if detected_challenges and status_code in (403, 429, 503):
        signals.extend(f"Detected: {c}" for c in detected_challenges)
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="likely_blocked",
            headline="Blocked by anti-bot / human verification",
            explanation=(
                "This site actively blocks automated tools using human verification "
                f"({', '.join(detected_challenges[:2])}). bulkdl cannot bypass CAPTCHA or Turnstile checks."
            ),
            recommendation=(
                "Download files manually in your regular browser, or check if the site offers "
                "an official API or bulk archive."
            ),
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    # 2. HTTP 401 / 403 / 429 or redirect to a login page
    if status_code == 401 or LOGIN_URL_RE.search(urlsplit(final_url).path):
        signals.append("Requires account sign-in")
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="caution",
            headline="Requires login before downloading",
            explanation=(
                "This page redirected to a login screen or requires authentication. "
                "Automated downloads will not work until you sign in."
            ),
            recommendation=(
                "Use a browser-mode setup and sign in manually in the browser window, "
                "or use an API key if the site provides one."
            ),
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    if status_code in (403, 429, 503):
        signals.append(f"Server denied automated HTTP request (HTTP {status_code})")
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="likely_blocked",
            headline=f"Site denied automated access (HTTP {status_code})",
            explanation=(
                f"The server responded with HTTP {status_code}. It likely restricts automated "
                "requests, rate-limits traffic, or requires a regular browser session."
            ),
            recommendation=(
                "You can still try inspecting it in browser mode, or download manually if the site "
                "blocks automated browsers too."
            ),
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    if status_code >= 400:
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="unreachable",
            headline=f"Page returned HTTP {status_code}",
            explanation=f"The server returned an error status (HTTP {status_code}) for this URL.",
            recommendation="Check that the URL opens normally in your browser and is not broken or private.",
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    # 3. Direct JSON API or direct media file -> best case
    if "json" in ctype or ctype.startswith(("audio/", "video/", "image/", "application/zip", "application/pdf")):
        signals.append("Direct API or downloadable media response (no anti-bot page)")
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="ready",
            headline="Ready for fast automated downloading",
            explanation="This URL returns a clean API or direct media response with no anti-bot wall detected.",
            recommendation="Proceed — this is the most reliable type of source for bulkdl.",
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    # 4. HTML page with embedded challenge markers (HTTP 200 but Turnstile/CAPTCHA script present)
    if detected_challenges:
        signals.extend(f"Detected: {c}" for c in detected_challenges)
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="caution",
            headline="Page includes human verification scripts",
            explanation=(
                "The page opened, but it includes anti-bot/CAPTCHA scripts "
                f"({', '.join(detected_challenges[:2])}). Downloads may pause for manual verification "
                "or fail if the site blocks automated clicks."
            ),
            recommendation=(
                "You can test with a small dry run (`--limit 2 --dry-run`), or download manually "
                "if verification blocks downloads."
            ),
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    # 5. Normal HTML page: check whether media links exist directly or if it's JS-rendered
    soup = BeautifulSoup(body, "html.parser")
    media_count = 0
    for el in soup.find_all(["a", "audio", "video", "source"]):
        href = str(el.get("href") or el.get("src") or "")
        if el.name in ("audio", "video", "source") or MEDIA_LINK_RE.search(href):
            media_count += 1
            if media_count >= 10:
                break

    text_len = len(soup.get_text(" ", strip=True))
    if media_count > 0:
        signals.append(f"Found {media_count}+ direct media/file links in HTML")
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="ready",
            headline="Looks good for automated downloading",
            explanation=(
                "This page loaded cleanly without anti-bot challenges and already exposes "
                "downloadable media links in its HTML."
            ),
            recommendation="You can proceed with downloading or AI recipe setup.",
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    if text_len < 300:
        signals.append("Minimal static HTML (likely JavaScript-rendered app)")
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="caution",
            headline="JavaScript-heavy page — needs browser inspection",
            explanation=(
                "This page loads its items dynamically with JavaScript rather than plain HTML. "
                "It may work using browser mode or a custom adapter, unless the site requires verification."
            ),
            recommendation="Run AI Setup or `bulkdl inspect` to see how its downloads work before queuing a large batch.",
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    signals.append("Page loaded cleanly with no anti-bot wall detected")
    if matched_handler:
        return PreflightReport(
            url=cleaned_url,
            final_url=final_url,
            verdict="ready",
            headline="Looks good for automated downloading",
            explanation=f"Page loaded cleanly and matches existing downloader '{matched_handler}'.",
            recommendation="Proceed with a quick dry run or start downloading.",
            status_code=status_code,
            content_type=ctype,
            matched_handler=matched_handler,
            signals=signals,
        )

    return PreflightReport(
        url=cleaned_url,
        final_url=final_url,
        verdict="caution",
        headline="Reachable, but needs a site recipe or adapter",
        explanation=(
            "The page loaded with no anti-bot wall detected, but direct file links weren't obvious "
            "in raw HTML (downloads may use buttons or background API calls)."
        ),
        recommendation="Use AI Setup or `bulkdl inspect` to check whether the site's download flow can be automated.",
        status_code=status_code,
        content_type=ctype,
        matched_handler=matched_handler,
        signals=signals,
    )
