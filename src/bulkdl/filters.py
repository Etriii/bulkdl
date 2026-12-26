"""User-configurable category & filter search sets stored in `.bulkdl/filter_sets.json`."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote, quote_plus

from pydantic import BaseModel, Field

from bulkdl.utils import sanitize_filename

FILTER_PLACEHOLDERS = ("{query}", "{query_plus}", "{query_slug}", "{raw}")


class FilterSet(BaseModel):
    """A reusable, user-configured collection of categorized search filter terms."""

    name: str = Field(..., min_length=1, description="Unique name for this filter set.")
    url_template: str = Field(
        ...,
        min_length=8,
        description="Search URL template containing {query}, {query_plus}, {query_slug}, or {raw}.",
    )
    recipe_name: Optional[str] = Field(
        default=None,
        description="Optional recipe or Python adapter name (None = auto-detect).",
    )
    default_limit: Optional[int] = Field(
        default=None,
        ge=1,
        description="Optional default max NEW downloads per filter term.",
    )
    categories: dict[str, list[str]] = Field(
        default_factory=dict,
        description="Mapping of category name -> ordered list of filter search terms.",
    )

    def total_filters(self) -> int:
        return sum(len(terms) for terms in self.categories.values())


class FilterStore(BaseModel):
    version: int = 1
    sets: dict[str, FilterSet] = Field(default_factory=dict)


@dataclass(frozen=True)
class ExpandedFilterTarget:
    category: str
    term: str
    url: str
    relative_subdir: Path


def filter_sets_path(state_dir: Path) -> Path:
    return state_dir / "filter_sets.json"


def load_filter_store(state_dir: Path) -> FilterStore:
    path = filter_sets_path(state_dir)
    if not path.exists():
        return FilterStore()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return FilterStore.model_validate(data)
    except Exception:
        return FilterStore()


def save_filter_store(state_dir: Path, store: FilterStore) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = filter_sets_path(state_dir)
    path.write_text(json.dumps(store.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return path


def validate_url_template(template: str) -> str:
    cleaned = template.strip()
    if not cleaned.startswith(("http://", "https://")):
        raise ValueError("URL template must start with http:// or https://")
    if not any(tok in cleaned for tok in FILTER_PLACEHOLDERS):
        raise ValueError(
            "URL template must include a placeholder: {query}, {query_plus}, {query_slug}, or {raw}."
        )
    return cleaned


def filter_term_to_slug(term: str, max_len: int = 60) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", term.strip().lower()).strip("-")
    if not cleaned:
        cleaned = sanitize_filename(term, fallback="filter")
    return cleaned[:max_len].strip("-") or "filter"


def render_filter_url(url_template: str, term: str) -> str:
    cleaned = term.strip()
    return (
        url_template.replace("{query}", quote(cleaned, safe=""))
        .replace("{query_plus}", quote_plus(cleaned))
        .replace("{query_slug}", filter_term_to_slug(cleaned))
        .replace("{raw}", cleaned)
    )


def parse_filter_terms(raw_text: str) -> list[str]:
    """Parse comma- and/or newline-separated filter terms into a deduplicated ordered list."""
    terms: list[str] = []
    seen: set[str] = set()
    for chunk in re.split(r"[,;\r\n]+", raw_text):
        cleaned = " ".join(chunk.strip().split())
        if not cleaned or cleaned.startswith("#"):
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            terms.append(cleaned)
    return terms


def parse_categorized_filter_lines(raw_text: str, default_category: str = "General") -> dict[str, list[str]]:
    """Parse text lines supporting both `Category: term1, term2` and plain comma/newline terms."""
    grouped: dict[str, list[str]] = {}
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line and not line.startswith(("http://", "https://")):
            cat_part, terms_part = line.split(":", 1)
            category = " ".join(cat_part.strip().split()) or default_category
            terms = parse_filter_terms(terms_part)
        else:
            category = default_category
            terms = parse_filter_terms(line)
        if not terms:
            continue
        bucket = grouped.setdefault(category, [])
        existing = {t.lower() for t in bucket}
        for term in terms:
            if term.lower() not in existing:
                existing.add(term.lower())
                bucket.append(term)
    return grouped


def add_terms_to_filter_set(
    filter_set: FilterSet,
    terms: list[str],
    *,
    category: str = "General",
) -> int:
    """Add unique filter terms to a category in `filter_set`. Returns count of newly added terms."""
    cat_name = " ".join(category.strip().split()) or "General"
    bucket = filter_set.categories.setdefault(cat_name, [])
    existing = {t.lower() for t in bucket}
    added = 0
    for term in terms:
        cleaned = " ".join(term.strip().split())
        if not cleaned:
            continue
        if cleaned.lower() not in existing:
            existing.add(cleaned.lower())
            bucket.append(cleaned)
            added += 1
    return added


def remove_from_filter_set(
    filter_set: FilterSet,
    *,
    category: Optional[str] = None,
    term: Optional[str] = None,
) -> int:
    """Remove a specific term or entire category from `filter_set`. Returns removed term count."""
    removed = 0
    if category and not term:
        # Case-insensitive match for category name
        target_key = next((k for k in filter_set.categories if k.lower() == category.strip().lower()), None)
        if target_key is not None:
            removed = len(filter_set.categories.pop(target_key))
        return removed

    if term:
        term_lower = term.strip().lower()
        target_cats = (
            [k for k in filter_set.categories if k.lower() == category.strip().lower()]
            if category
            else list(filter_set.categories.keys())
        )
        for cat in target_cats:
            before = filter_set.categories[cat]
            after = [t for t in before if t.lower() != term_lower]
            removed += len(before) - len(after)
            if after:
                filter_set.categories[cat] = after
            else:
                filter_set.categories.pop(cat, None)
    return removed


def expand_filter_set(
    filter_set: FilterSet,
    *,
    categories: Optional[list[str]] = None,
    terms_filter: Optional[list[str]] = None,
    search_keyword: Optional[str] = None,
) -> list[ExpandedFilterTarget]:
    """Expand matching categories & filter terms into concrete search URLs + organized subfolders."""
    cat_allow = {c.strip().lower() for c in categories if c.strip()} if categories else None
    term_allow = {t.strip().lower() for t in terms_filter if t.strip()} if terms_filter else None
    kw = search_keyword.strip().lower() if search_keyword and search_keyword.strip() else None

    targets: list[ExpandedFilterTarget] = []
    seen_urls: set[str] = set()
    set_slug = filter_term_to_slug(filter_set.name)

    for cat_name, terms in filter_set.categories.items():
        if cat_allow is not None and cat_name.lower() not in cat_allow:
            continue
        cat_slug = filter_term_to_slug(cat_name)
        for term in terms:
            if term_allow is not None and term.lower() not in term_allow:
                continue
            if kw is not None and kw not in term.lower() and kw not in cat_name.lower():
                continue
            url = render_filter_url(filter_set.url_template, term)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            rel_dir = Path(set_slug) / cat_slug / filter_term_to_slug(term)
            targets.append(
                ExpandedFilterTarget(
                    category=cat_name,
                    term=term,
                    url=url,
                    relative_subdir=rel_dir,
                )
            )
    return targets
