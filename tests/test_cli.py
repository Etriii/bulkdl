"""CLI smoke tests using Typer's CliRunner."""

from pathlib import Path

from typer.testing import CliRunner

from bulkdl.cli import app

runner = CliRunner()


def test_cli_commands_end_to_end(tmp_path: Path, monkeypatch) -> None:
    # Copy built-in recipes into temp workspace
    repo_recipes = Path(__file__).resolve().parent.parent / "recipes"
    (tmp_path / "recipes").mkdir()
    for p in repo_recipes.glob("*.json"):
        (tmp_path / "recipes" / p.name).write_text(p.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("BULKDL_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("COLUMNS", "160")

    res_init = runner.invoke(app, ["init"])
    assert res_init.exit_code == 0

    res_recipes = runner.invoke(app, ["recipe", "list"])
    assert res_recipes.exit_code == 0
    assert "pixabay-sound-effects" in res_recipes.stdout
    assert "generic-media" in res_recipes.stdout

    urls_file = tmp_path / "urls.txt"
    urls_file.write_text(
        "# Batch URLs\nhttps://pixabay.com/sound-effects/search/ai/\nhttps://pixabay.com/sound-effects/search/robot/\n",
        encoding="utf-8",
    )

    res_add = runner.invoke(app, ["add", "--file", str(urls_file), "--limit", "15"])
    assert res_add.exit_code == 0
    assert "pixabay-sound-effects" in res_add.stdout

    res_queue = runner.invoke(app, ["queue", "list"])
    assert res_queue.exit_code == 0
    assert "search/ai" in res_queue.stdout
    assert "search/robot" in res_queue.stdout

    res_status = runner.invoke(app, ["status"])
    assert res_status.exit_code == 0
    assert "2 pending" in res_status.stdout


def test_global_workspace_auto_seeds_recipes_and_tui_init(tmp_path: Path, monkeypatch) -> None:
    from bulkdl.tui import InteractiveCLI

    isolated_home = tmp_path / "global_home"
    monkeypatch.setenv("BULKDL_HOME", str(isolated_home))
    monkeypatch.chdir(tmp_path)

    cli = InteractiveCLI()
    assert (isolated_home / "recipes" / "pixabay-sound-effects.json").exists()
    assert (isolated_home / "recipes" / "generic-media.json").exists()
    assert cli.db.summary_stats()["downloads_count"] == 0


def test_workspace_stays_global_even_inside_folder_with_recipes_or_dot_bulkdl(tmp_path: Path, monkeypatch) -> None:
    from bulkdl.config import resolve_workspace_root

    local_folder = tmp_path / "some-other-project"
    (local_folder / ".bulkdl").mkdir(parents=True)
    (local_folder / "recipes").mkdir(parents=True)

    monkeypatch.delenv("BULKDL_HOME", raising=False)
    monkeypatch.chdir(local_folder)

    assert resolve_workspace_root() == (Path.home() / "bulkdl-workspace").resolve()

