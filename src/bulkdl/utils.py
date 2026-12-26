"""Utility helpers for URL normalization, safe filenames, hashing, and nested extraction."""

from __future__ import annotations

import hashlib
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit


INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
WHITESPACE_RUN = re.compile(r"\s+")


def canonicalize_url(url: str) -> str:
    """Normalize a URL for consistent deduplication."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = sorted(parse_qsl(parts.query, keep_blank_values=True))
    query = urlencode(query_pairs)
    return urlunsplit((scheme, netloc, path, query, ""))


def resolve_url(base_url: str, href: str) -> str:
    return urljoin(base_url, href.strip())


def set_query_param(url: str, param: str, value: str | int) -> str:
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params[param] = str(value)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def url_to_slug(url: str, max_len: int = 60) -> str:
    parts = urlsplit(url)
    raw = f"{parts.netloc}_{parts.path}".strip("_/")
    if parts.query:
        raw = f"{raw}_{parts.query}"
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-").lower()
    return (slug[:max_len].strip("-")) or "site"


def sanitize_filename(value: str, max_len: int = 110, fallback: str = "item") -> str:
    cleaned = INVALID_FILENAME_CHARS.sub(" ", value or "")
    cleaned = WHITESPACE_RUN.sub("_", cleaned).strip(" ._")
    if not cleaned:
        cleaned = fallback
    return cleaned[:max_len].rstrip(" ._") or fallback


def guess_extension(
    url: str | None = None,
    content_type: str | None = None,
    suggested_filename: str | None = None,
    fallback: str = "bin",
) -> str:
    if suggested_filename:
        ext = Path(suggested_filename).suffix.lstrip(".").lower()
        if ext and len(ext) <= 8:
            return ext

    if url:
        path = urlsplit(url).path
        ext = Path(path).suffix.lstrip(".").lower()
        if ext and len(ext) <= 8 and ext.isalnum():
            return ext

    if content_type:
        mime = content_type.split(";")[0].strip().lower()
        overrides = {
            "audio/mpeg": "mp3",
            "audio/mp3": "mp3",
            "audio/wav": "wav",
            "audio/x-wav": "wav",
            "audio/ogg": "ogg",
            "audio/flac": "flac",
            "audio/mp4": "m4a",
            "video/mp4": "mp4",
            "video/webm": "webm",
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
            "image/svg+xml": "svg",
            "application/zip": "zip",
            "application/pdf": "pdf",
        }
        if mime in overrides:
            return overrides[mime]
        guessed = mimetypes.guess_extension(mime)
        if guessed:
            return guessed.lstrip(".").lower()

    return fallback.lstrip(".") or "bin"


def format_filename(
    template: str,
    item_id: str,
    title: str,
    ext: str,
    extra: dict[str, Any] | None = None,
) -> str:
    context: dict[str, str] = {
        "id": sanitize_filename(item_id, max_len=48, fallback="id"),
        "title": sanitize_filename(title, max_len=90, fallback="resource"),
        "ext": sanitize_filename(ext.lstrip("."), max_len=10, fallback="bin"),
    }
    if extra:
        for k, v in extra.items():
            context[k] = sanitize_filename(str(v), max_len=60, fallback="")

    try:
        rendered = template.format(**context)
    except KeyError:
        rendered = f"{context['id']}_{context['title']}.{context['ext']}"

    stem = Path(rendered).stem
    suffix = Path(rendered).suffix or f".{context['ext']}"
    return f"{sanitize_filename(stem, max_len=130)}{suffix}"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    counter = 2
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def short_hash(text: str, length: int = 12) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:length]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def extract_dot_path(data: Any, path: str | None) -> Any:
    """Extract nested dict/list value using simple dot notation (e.g. 'query.pages.0.imageinfo.0.url')."""
    if not path:
        return data
    current = data
    for segment in path.split("."):
        if current is None:
            return None
        if isinstance(current, dict):
            if segment == "*":
                current = list(current.values())
            else:
                current = current.get(segment)
        elif isinstance(current, list):
            try:
                idx = int(segment)
                current = current[idx] if -len(current) <= idx < len(current) else None
            except ValueError:
                return None
        else:
            return None
    return current


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{size} B"
