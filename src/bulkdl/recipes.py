"""Recipe loading, validation, URL matching, and schema helpers."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from bulkdl.models import Recipe


class RecipeError(RuntimeError):
    """Raised when a recipe cannot be loaded or matched."""


def load_recipe_file(path: Path) -> Recipe:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RecipeError(f"Invalid JSON in {path}: {exc}") from exc
    try:
        return Recipe.model_validate(raw)
    except Exception as exc:
        raise RecipeError(f"Recipe schema validation failed for {path}: {exc}") from exc


def load_all_recipes(recipes_dir: Path) -> dict[str, tuple[Recipe, Path]]:
    recipes: dict[str, tuple[Recipe, Path]] = {}
    if not recipes_dir.exists():
        return recipes
    for path in sorted(recipes_dir.glob("*.json")):
        recipe = load_recipe_file(path)
        recipes[recipe.name] = (recipe, path)
    return recipes


def match_recipe_for_url(
    url: str,
    recipes: dict[str, tuple[Recipe, Path]],
    preferred_name: Optional[str] = None,
) -> Recipe:
    if preferred_name and preferred_name != "auto":
        if preferred_name not in recipes:
            available = ", ".join(sorted(recipes)) or "(none)"
            raise RecipeError(f"Recipe '{preferred_name}' not found. Available: {available}")
        return recipes[preferred_name][0]

    host = urlsplit(url).netloc.lower()
    if host.startswith("www."):
        host_no_www = host[4:]
    else:
        host_no_www = host

    # 1. Most specific match: explicit url_patterns match
    pattern_matches: list[Recipe] = []
    domain_matches: list[Recipe] = []
    generic_fallback: Optional[Recipe] = None

    for recipe, _ in recipes.values():
        if recipe.name == "generic-media":
            generic_fallback = recipe
            continue
        matched_pattern = any(re.search(pat, url, re.IGNORECASE) for pat in recipe.url_patterns)
        if matched_pattern:
            pattern_matches.append(recipe)
            continue
        matched_domain = any(
            host == d.lower() or host_no_www == d.lower() or host.endswith(f".{d.lower()}")
            for d in recipe.domains
        )
        if matched_domain:
            domain_matches.append(recipe)

    if pattern_matches:
        # Prefer recipe with longest matching pattern
        return pattern_matches[0]
    if domain_matches:
        return domain_matches[0]
    if generic_fallback is not None:
        return generic_fallback

    raise RecipeError(
        f"No matching recipe found for {url}. Run `bulkdl inspect \"{url}\"` to capture its download flow and generate a recipe."
    )


def save_recipe(recipe: Recipe, recipes_dir: Path, filename: Optional[str] = None) -> Path:
    recipes_dir.mkdir(parents=True, exist_ok=True)
    target = recipes_dir / (filename or f"{recipe.name}.json")
    target.write_text(json.dumps(recipe.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return target


def recipe_json_schema() -> str:
    return json.dumps(Recipe.model_json_schema(), indent=2)
