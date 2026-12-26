"""Tests for bulkdl uninstall logic, CLI command, and TUI flow."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from bulkdl.cli import app
from bulkdl.config import get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.settings import UserSettings, save_settings
from bulkdl.uninstall import build_uninstall_plan, execute_uninstall

runner = CliRunner()


def _seed_workspace(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    ws_root = tmp_path / "ws"
    paths = get_workspace_paths(ws_root)
    paths.ensure_dirs(seed_recipes=True)

    # Create sample adapter, inspection, and workspace download
    (paths.adapters_dir / "demo_adapter.py").write_text("# demo\n", encoding="utf-8")
    (paths.inspections_dir / "note.md").write_text("captured\n", encoding="utf-8")
    ws_dl_file = paths.downloads_dir / "demo-site" / "clip.mp3"
    ws_dl_file.parent.mkdir(parents=True, exist_ok=True)
    ws_dl_file.write_bytes(b"audio-bytes")

    # Create a custom external download directory containing one tracked file and one unrelated file
    custom_dir = tmp_path / "custom-downloads"
    custom_dir.mkdir(parents=True, exist_ok=True)
    tracked_external = custom_dir / "demo-site" / "external.mp3"
    tracked_external.parent.mkdir(parents=True, exist_ok=True)
    tracked_external.write_bytes(b"ext-bytes")
    unrelated_external = custom_dir / "keep-me-personal.txt"
    unrelated_external.write_text("do not delete\n", encoding="utf-8")

    save_settings(paths.state_dir, UserSettings(default_download_dir=str(custom_dir)))

    db = StateDB(paths.db_path)
    db.record_download(
        job_id=None,
        recipe_name="demo",
        item_key="demo:1",
        item_id="1",
        title="Clip 1",
        source_url="https://example.com/1",
        download_url="https://example.com/1.mp3",
        file_path=str(ws_dl_file),
        size_bytes=11,
        sha256="abc",
    )
    db.record_download(
        job_id=None,
        recipe_name="demo",
        item_key="demo:2",
        item_id="2",
        title="Clip 2",
        source_url="https://example.com/2",
        download_url="https://example.com/2.mp3",
        file_path=str(tracked_external),
        size_bytes=9,
        sha256="def",
    )
    return ws_root, ws_dl_file, tracked_external, unrelated_external


def test_uninstall_keep_files_preserves_everything(tmp_path: Path) -> None:
    ws_root, ws_dl_file, tracked_external, unrelated_external = _seed_workspace(tmp_path)
    paths = get_workspace_paths(ws_root)

    called: list[bool] = []
    plan = build_uninstall_plan(paths, mode="keep-files")
    result = execute_uninstall(
        plan,
        uninstall_package=True,
        package_uninstaller=lambda: (called.append(True) or True, False, "mocked uninstall"),
    )

    assert called == [True]
    assert result.package_uninstalled is True
    assert result.deleted_paths == []
    assert paths.state_dir.exists()
    assert paths.recipes_dir.exists()
    assert ws_dl_file.exists()
    assert tracked_external.exists()
    assert unrelated_external.exists()


def test_uninstall_delete_app_data_keeps_downloads(tmp_path: Path) -> None:
    ws_root, ws_dl_file, tracked_external, unrelated_external = _seed_workspace(tmp_path)
    paths = get_workspace_paths(ws_root)

    plan = build_uninstall_plan(paths, mode="delete-app-data")
    result = execute_uninstall(
        plan,
        uninstall_package=True,
        package_uninstaller=lambda: (True, False, "mocked uninstall"),
    )

    assert result.package_uninstalled is True
    assert not paths.state_dir.exists()
    assert not paths.recipes_dir.exists()
    assert not paths.adapters_dir.exists()
    assert not paths.inspections_dir.exists()
    assert ws_dl_file.exists()
    assert tracked_external.exists()
    assert unrelated_external.exists()


def test_uninstall_delete_all_removes_workspace_and_tracked_downloads_safely(tmp_path: Path) -> None:
    ws_root, ws_dl_file, tracked_external, unrelated_external = _seed_workspace(tmp_path)
    paths = get_workspace_paths(ws_root)

    plan = build_uninstall_plan(paths, mode="delete-all")
    result = execute_uninstall(
        plan,
        uninstall_package=True,
        package_uninstaller=lambda: (True, False, "mocked uninstall"),
    )

    assert result.package_uninstalled is True
    assert not ws_root.exists()
    assert not ws_dl_file.exists()
    assert not tracked_external.exists()
    # Unrelated user file in external custom folder must NEVER be touched
    assert unrelated_external.exists()


def test_uninstall_delete_all_preserves_non_empty_shared_root(tmp_path: Path) -> None:
    ws_root, ws_dl_file, _, _ = _seed_workspace(tmp_path)
    unrelated_in_root = ws_root / "my_unrelated_notes.txt"
    unrelated_in_root.write_text("keep me\n", encoding="utf-8")
    paths = get_workspace_paths(ws_root)

    plan = build_uninstall_plan(paths, mode="delete-all")
    execute_uninstall(
        plan,
        uninstall_package=True,
        package_uninstaller=lambda: (True, False, "mocked uninstall"),
    )

    assert ws_root.exists()
    assert unrelated_in_root.exists()
    assert not paths.state_dir.exists()
    assert not ws_dl_file.exists()


def test_uninstall_dry_run_makes_no_changes(tmp_path: Path) -> None:
    ws_root, ws_dl_file, tracked_external, _ = _seed_workspace(tmp_path)
    paths = get_workspace_paths(ws_root)

    called: list[bool] = []
    plan = build_uninstall_plan(paths, mode="delete-all")
    result = execute_uninstall(
        plan,
        dry_run=True,
        uninstall_package=True,
        package_uninstaller=lambda: (called.append(True) or True, False, "should not run"),
    )

    assert called == []
    assert result.deleted_paths == []
    assert paths.state_dir.exists()
    assert ws_dl_file.exists()
    assert tracked_external.exists()


def test_cli_uninstall_flags_and_confirmations(tmp_path: Path, monkeypatch) -> None:
    ws_root, ws_dl_file, tracked_external, unrelated_external = _seed_workspace(tmp_path)
    monkeypatch.setenv("BULKDL_HOME", str(ws_root))
    monkeypatch.setenv("COLUMNS", "160")
    monkeypatch.chdir(tmp_path)

    called: list[str] = []
    monkeypatch.setattr(
        "bulkdl.uninstall.uninstall_bulkdl_package",
        lambda package_name="bulkdl": (called.append(package_name) or True, False, "mocked pip uninstall"),
    )

    # Conflicting flags fail cleanly
    res_conflict = runner.invoke(app, ["uninstall", "--keep-files", "--delete-all", "--yes"])
    assert res_conflict.exit_code == 1
    assert called == []

    # Dry run does not delete or uninstall
    res_dry = runner.invoke(app, ["uninstall", "--delete-all", "--dry-run"])
    assert res_dry.exit_code == 0
    assert "Dry run" in res_dry.stdout
    assert ws_dl_file.exists()
    assert called == []

    # Declined confirmation cancels
    res_cancel = runner.invoke(app, ["uninstall", "--delete-all"], input="n\n")
    assert res_cancel.exit_code == 0
    assert "Uninstall cancelled" in res_cancel.stdout
    assert ws_dl_file.exists()
    assert called == []

    # Confirmed --keep-files keeps everything and calls uninstaller
    res_keep = runner.invoke(app, ["uninstall", "--keep-files", "--yes"])
    assert res_keep.exit_code == 0
    assert "Uninstall Complete" in res_keep.stdout
    assert called == ["bulkdl"]
    assert ws_dl_file.exists()
    assert (ws_root / ".bulkdl").exists()

    # Confirmed --delete-all deletes workspace + tracked downloads, preserves unrelated file
    res_all = runner.invoke(app, ["uninstall", "--delete-all", "--yes"])
    assert res_all.exit_code == 0
    assert len(called) == 2
    assert not ws_root.exists()
    assert not tracked_external.exists()
    assert unrelated_external.exists()


def test_tui_flow_uninstall_exits_cleanly_without_recreating_db(tmp_path: Path, monkeypatch) -> None:
    from bulkdl.tui import InteractiveCLI

    ws_root, ws_dl_file, tracked_external, unrelated_external = _seed_workspace(tmp_path)
    monkeypatch.setenv("BULKDL_HOME", str(ws_root))
    monkeypatch.chdir(tmp_path)

    cli = InteractiveCLI(root=ws_root)

    monkeypatch.setattr("bulkdl.tui._ask_select", lambda _msg, _choices: "delete-all")
    monkeypatch.setattr("bulkdl.tui._ask_confirm", lambda _msg, default=False: True)
    monkeypatch.setattr(
        "bulkdl.uninstall.uninstall_bulkdl_package",
        lambda package_name="bulkdl": (True, False, "mocked pip uninstall"),
    )

    did_uninstall = cli.flow_uninstall()
    assert did_uninstall is True
    assert not ws_root.exists()
    assert not ws_dl_file.exists()
    assert not tracked_external.exists()
    assert unrelated_external.exists()
