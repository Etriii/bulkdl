"""Tests for persistent settings, setup data export/import bundles, and disk verification."""

from pathlib import Path

from typer.testing import CliRunner

from bulkdl.cli import app
from bulkdl.config import get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.portability import export_setup_bundle, import_setup_bundle
from bulkdl.settings import UserSettings, load_settings, resolve_downloads_root, save_settings

runner = CliRunner()


def test_settings_persistence_and_download_root(tmp_path: Path) -> None:
    paths = get_workspace_paths(tmp_path)
    paths.ensure_dirs(seed_recipes=False)

    default_settings = load_settings(paths.state_dir)
    assert resolve_downloads_root(paths.downloads_dir, default_settings) == paths.downloads_dir.resolve()

    custom_dir = tmp_path / "my-media-library"
    save_settings(
        paths.state_dir,
        UserSettings(default_download_dir=str(custom_dir), default_limit=25, default_provider="codex"),
    )
    reloaded = load_settings(paths.state_dir)
    assert reloaded.default_limit == 25
    assert reloaded.default_provider == "codex"
    assert resolve_downloads_root(paths.downloads_dir, reloaded) == custom_dir.resolve()


def test_export_and_import_setup_bundle(tmp_path: Path) -> None:
    # Source workspace
    src_root = tmp_path / "ws_src"
    src_paths = get_workspace_paths(src_root)
    src_paths.ensure_dirs(seed_recipes=True)
    src_db = StateDB(src_paths.db_path)

    save_settings(
        src_paths.state_dir,
        UserSettings(default_download_dir=str(tmp_path / "custom_dl"), default_limit=30, default_provider="claude"),
    )
    (src_paths.adapters_dir / "custom_site.py").write_text(
        "from bulkdl.adapters import SiteAdapter, AdapterContext\n"
        "class CustomSite(SiteAdapter):\n"
        "    name = 'custom-site'\n"
        "    domains = ['custom.example']\n"
        "    def run(self, url: str, ctx: AdapterContext) -> None: pass\n",
        encoding="utf-8",
    )
    src_db.add_job("https://pixabay.com/sound-effects/search/ai/", str(src_paths.downloads_dir / "ai"), limit_count=12)
    src_db.record_download(
        job_id=None,
        recipe_name="pixabay-sound-effects",
        item_key="pixabay-sound-effects:777",
        item_id="777",
        title="Sci-Fi Hum",
        source_url="https://pixabay.com/sound-effects/search/ai/",
        download_url="https://cdn.pixabay.com/audio/777.mp3",
        file_path=str(tmp_path / "777.mp3"),
        size_bytes=1024,
        sha256="abc123",
    )

    bundle_zip = tmp_path / "backup.zip"
    exp = export_setup_bundle(src_paths, src_db, bundle_zip, include_history=True)
    assert exp.archive_path.exists()
    assert exp.recipes_count >= 3
    assert exp.adapters_count == 1
    assert exp.jobs_count == 1
    assert exp.downloads_count == 1

    # Import into a clean destination workspace
    dst_root = tmp_path / "ws_dst"
    dst_paths = get_workspace_paths(dst_root)
    dst_paths.ensure_dirs(seed_recipes=False)
    dst_db = StateDB(dst_paths.db_path)

    imp = import_setup_bundle(dst_paths, dst_db, bundle_zip, overwrite=False, import_history=True)
    assert imp.recipes_imported >= 3
    assert imp.adapters_imported == 1
    assert imp.jobs_imported == 1
    assert imp.downloads_imported == 1
    assert imp.settings_imported is True

    assert (dst_paths.adapters_dir / "custom_site.py").exists()
    assert load_settings(dst_paths.state_dir).default_provider == "claude"
    assert dst_db.is_downloaded("pixabay-sound-effects:777") is not None

    # Re-importing without overwrite skips duplicates cleanly
    imp2 = import_setup_bundle(dst_paths, dst_db, bundle_zip, overwrite=False, import_history=True)
    assert imp2.recipes_imported == 0
    assert imp2.adapters_imported == 0
    assert imp2.jobs_imported == 0
    assert imp2.downloads_imported == 0


def test_verify_missing_files_and_cli_config_data(tmp_path: Path, monkeypatch) -> None:
    ws = tmp_path / "cli_ws"
    monkeypatch.setenv("BULKDL_HOME", str(ws))
    monkeypatch.setenv("COLUMNS", "160")
    monkeypatch.chdir(tmp_path)

    custom_dl = tmp_path / "downloads_here"
    r_set = runner.invoke(app, ["config", "set", "--download-dir", str(custom_dl), "--limit", "18", "--provider", "codex"])
    assert r_set.exit_code == 0
    assert "codex" in r_set.stdout

    r_add = runner.invoke(app, ["add", "https://pixabay.com/sound-effects/search/ai/"])
    assert r_add.exit_code == 0

    # Verify newly added job uses configured custom download dir
    db = StateDB(ws / ".bulkdl" / "state.db")
    jobs = db.list_jobs()
    assert len(jobs) == 1
    assert str(custom_dl.resolve()) in jobs[0].output_dir

    # Record one existing file and one missing file, then prune missing via CLI
    present_file = custom_dl / "ok.mp3"
    present_file.parent.mkdir(parents=True, exist_ok=True)
    present_file.write_bytes(b"12345")

    db.record_download(
        job_id=jobs[0].id,
        recipe_name="pixabay-sound-effects",
        item_key="pixabay-sound-effects:ok",
        item_id="ok",
        title="Present",
        source_url="https://pixabay.com/sound-effects/search/ai/",
        download_url=None,
        file_path=str(present_file),
        size_bytes=5,
        sha256="aaa",
    )
    db.record_download(
        job_id=jobs[0].id,
        recipe_name="pixabay-sound-effects",
        item_key="pixabay-sound-effects:gone",
        item_id="gone",
        title="Deleted",
        source_url="https://pixabay.com/sound-effects/search/ai/",
        download_url=None,
        file_path=str(custom_dl / "deleted.mp3"),
        size_bytes=5,
        sha256="bbb",
    )

    r_verify = runner.invoke(app, ["verify", "--prune-missing"])
    assert r_verify.exit_code == 0
    assert "Pruned 1 missing record" in r_verify.stdout
    assert db.is_downloaded("pixabay-sound-effects:ok") is not None
    assert db.is_downloaded("pixabay-sound-effects:gone") is None

    # Export via CLI
    zip_out = tmp_path / "cli-export.zip"
    r_exp = runner.invoke(app, ["data", "export", str(zip_out), "--include-history"])
    assert r_exp.exit_code == 0
    assert zip_out.exists()
