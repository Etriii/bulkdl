"""Tests for user-configurable category & filter search sets (core, CLI, and portability)."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from bulkdl.cli import app
from bulkdl.config import get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.filters import (
    FilterSet,
    add_terms_to_filter_set,
    expand_filter_set,
    load_filter_store,
    parse_categorized_filter_lines,
    parse_filter_terms,
    remove_from_filter_set,
    render_filter_url,
    save_filter_store,
    validate_url_template,
)
from bulkdl.portability import export_setup_bundle, import_setup_bundle

runner = CliRunner()


def test_parse_and_render_filter_urls() -> None:
    terms = parse_filter_terms("rain on window, distant thunder, rain on window, busy café ambience")
    assert terms == ["rain on window", "distant thunder", "busy café ambience"]

    assert (
        render_filter_url("https://example.org/search?q={query}", "rain on window")
        == "https://example.org/search?q=rain%20on%20window"
    )
    assert (
        render_filter_url("https://example.org/search?q={query_plus}", "rain on window")
        == "https://example.org/search?q=rain+on+window"
    )
    assert (
        render_filter_url("https://example.org/sfx/{query_slug}/", "footsteps on wet concrete")
        == "https://example.org/sfx/footsteps-on-wet-concrete/"
    )

    with pytest.raises(ValueError):
        validate_url_template("https://example.org/search-no-placeholder")


def test_parse_categorized_filter_lines_and_expand() -> None:
    text = """
    # Comment line ignored
    Nature & Weather: rain on window, distant thunder, ocean waves
    Cinematic: cinematic whoosh, deep riser, sub-bass drop
    UI: soft button click, hover beep
    """
    grouped = parse_categorized_filter_lines(text)
    assert list(grouped.keys()) == ["Nature & Weather", "Cinematic", "UI"]
    assert grouped["Nature & Weather"] == ["rain on window", "distant thunder", "ocean waves"]

    fset = FilterSet(
        name="my-sfx",
        url_template="https://archive.example.org/search?q={query_plus}",
        default_limit=3,
        categories=grouped,
    )

    all_targets = expand_filter_set(fset)
    assert len(all_targets) == 8

    nature_only = expand_filter_set(fset, categories=["nature & weather"])
    assert [t.term for t in nature_only] == ["rain on window", "distant thunder", "ocean waves"]
    assert nature_only[0].relative_subdir == Path("my-sfx/nature-weather/rain-on-window")

    keyword_only = expand_filter_set(fset, search_keyword="riser")
    assert [t.term for t in keyword_only] == ["deep riser"]

    removed = remove_from_filter_set(fset, term="hover beep")
    assert removed == 1
    assert fset.categories["UI"] == ["soft button click"]


def test_cli_filter_create_add_show_queue_quick_remove(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("BULKDL_HOME", str(tmp_path))
    monkeypatch.setenv("COLUMNS", "160")

    # Starts empty — no built-in hardcoded filters
    res_empty = runner.invoke(app, ["filter", "list"])
    assert res_empty.exit_code == 0
    assert "No filter sets configured" in res_empty.stdout

    # Create a custom filter set with initial comma-separated filters
    res_create = runner.invoke(
        app,
        [
            "filter",
            "create",
            "my-sfx",
            "--url-template",
            "https://archive.example.org/search?q={query_plus}",
            "--category",
            "Nature",
            "--filters",
            "rain on window, distant thunder",
            "--limit",
            "4",
        ],
    )
    assert res_create.exit_code == 0
    assert "Saved filter set 'my-sfx'" in res_create.stdout

    # Add categorized filters from a text file
    filters_file = tmp_path / "filters.txt"
    filters_file.write_text(
        "Sci-Fi: laser beam, spaceship hum\nAnimals: dog barking in the distance, crickets\n",
        encoding="utf-8",
    )
    res_add = runner.invoke(app, ["filter", "add", "my-sfx", "--file", str(filters_file)])
    assert res_add.exit_code == 0
    assert "Added 4 new filter(s)" in res_add.stdout

    # Show filtered by keyword
    res_show = runner.invoke(app, ["filter", "show", "my-sfx", "--search", "laser"])
    assert res_show.exit_code == 0
    assert "laser beam" in res_show.stdout
    assert "crickets" not in res_show.stdout

    # Queue only selected categories
    res_queue = runner.invoke(
        app,
        ["filter", "queue", "my-sfx", "--category", "Nature", "--category", "Sci-Fi"],
    )
    assert res_queue.exit_code == 0
    assert "Queued 4 filtered search job(s)" in res_queue.stdout

    db = StateDB(tmp_path / ".bulkdl" / "state.db")
    jobs = db.list_jobs()
    assert len(jobs) == 4
    assert all(j.limit_count == 4 for j in jobs)
    assert any("rain+on+window" in j.url for j in jobs)
    assert any("laser+beam" in j.url for j in jobs)

    # One-shot quick filter search without saving a set
    res_quick = runner.invoke(
        app,
        [
            "filter",
            "quick",
            "--url-template",
            "https://example.org/sfx/{query_slug}",
            "--filters",
            "door creaking, keys jingling",
            "--limit",
            "2",
        ],
    )
    assert res_quick.exit_code == 0
    assert "Queued 2 filtered search job(s)" in res_quick.stdout

    # Remove category and then remove set
    res_rm_cat = runner.invoke(app, ["filter", "remove", "my-sfx", "--category", "Animals"])
    assert res_rm_cat.exit_code == 0
    assert "Removed 2 filter term(s)" in res_rm_cat.stdout

    res_rm_set = runner.invoke(app, ["filter", "remove", "my-sfx"])
    assert res_rm_set.exit_code == 0
    assert "Deleted filter set 'my-sfx'" in res_rm_set.stdout


def test_filter_sets_export_and_import_portability(tmp_path: Path) -> None:
    src_paths = get_workspace_paths(tmp_path / "src_ws")
    src_paths.ensure_dirs(seed_recipes=False)
    src_db = StateDB(src_paths.db_path)

    store = load_filter_store(src_paths.state_dir)
    fset = FilterSet(name="custom-audio", url_template="https://example.org/?q={query}")
    add_terms_to_filter_set(fset, ["clock ticking", "camera shutter"], category="Mechanical")
    store.sets[fset.name] = fset
    save_filter_store(src_paths.state_dir, store)

    zip_path = tmp_path / "setup.zip"
    exp = export_setup_bundle(src_paths, src_db, zip_path)
    assert exp.filter_sets_count == 1

    dst_paths = get_workspace_paths(tmp_path / "dst_ws")
    dst_paths.ensure_dirs(seed_recipes=False)
    dst_db = StateDB(dst_paths.db_path)
    imp = import_setup_bundle(dst_paths, dst_db, zip_path)
    assert imp.filter_sets_imported == 1

    loaded = load_filter_store(dst_paths.state_dir)
    assert "custom-audio" in loaded.sets
    assert loaded.sets["custom-audio"].categories["Mechanical"] == ["clock ticking", "camera shutter"]
