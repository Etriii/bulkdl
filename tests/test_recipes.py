"""Tests for recipe loading, validation, and URL matching."""

from pathlib import Path

import pytest

from bulkdl.recipes import RecipeError, load_all_recipes, load_recipe_file, match_recipe_for_url


REPO_RECIPES = Path(__file__).resolve().parent.parent / "recipes"


def test_builtin_recipes_load_and_validate() -> None:
    recipes = load_all_recipes(REPO_RECIPES)
    assert "generic-media" in recipes
    assert "pixabay-sound-effects" in recipes
    assert "wikimedia-commons-api" in recipes


def test_url_matching_priority() -> None:
    recipes = load_all_recipes(REPO_RECIPES)

    pixabay = match_recipe_for_url("https://pixabay.com/sound-effects/search/ai/", recipes)
    assert pixabay.name == "pixabay-sound-effects"

    commons = match_recipe_for_url("https://commons.wikimedia.org/wiki/Special:Search/robot", recipes)
    assert commons.name == "wikimedia-commons-api"

    fallback = match_recipe_for_url("https://random-site.example.org/files/", recipes)
    assert fallback.name == "generic-media"


def test_invalid_recipe_rejected(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text('{"name": "broken", "mode": "http", "discovery_type": "css"}', encoding="utf-8")
    with pytest.raises(RecipeError):
        load_recipe_file(bad)
