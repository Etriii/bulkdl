"""Tests for custom Python SiteAdapter plugins and AI CLI provider command generation."""

from pathlib import Path

from bulkdl.adapters import load_all_adapters
from bulkdl.config import get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.providers import CliProvider, build_agent_setup_prompt, build_provider_command
from bulkdl.runner import JobRunner


def test_python_adapter_runs_with_dedup_and_new_limit(tmp_path: Path) -> None:
    paths = get_workspace_paths(tmp_path)
    paths.ensure_dirs(seed_recipes=False)
    db = StateDB(paths.db_path)

    adapter_code = '''
from bulkdl.adapters import SiteAdapter, AdapterContext

class DemoClickAdapter(SiteAdapter):
    name = "demo-click-site"
    description = "Simulated browser-click Python adapter"
    domains = ["demo.click"]
    url_patterns = [r"demo\\.click/sfx/"]

    def run(self, url: str, ctx: AdapterContext) -> None:
        ctx.mark_page_scanned()
        items = [
            ("a1", "Beep One", "https://demo.click/a1.mp3"),
            ("a2", "Beep Two", "https://demo.click/a2.mp3"),
            ("a3", "Beep Three", "https://demo.click/a3.mp3"),
        ]
        for item_id, title, dl_url in items:
            if ctx.is_downloaded(item_id, title=title, source_url=url, download_url=dl_url):
                ctx.record_skipped(item_id, title, source_url=url, download_url=dl_url)
                continue
            target = ctx.make_output_path(item_id, title, "mp3")
            target.write_bytes((f"AUDIO_{item_id}_DATA" * 10).encode("utf-8"))
            ctx.record_saved(item_id, title, target, source_url=url, download_url=dl_url)
            if ctx.reached_limit():
                ctx.result.stopped_reason = "limit_reached"
                return
'''
    (paths.adapters_dir / "demo_click_site.py").write_text(adapter_code, encoding="utf-8")

    loaded = load_all_adapters(paths.adapters_dir)
    assert "demo-click-site" in loaded

    out_dir = tmp_path / "downloads" / "demo"
    job, _ = db.add_job("https://demo.click/sfx/ai/", str(out_dir), limit_count=2)
    runner = JobRunner(paths, db)

    # First run downloads 2 new items
    s1 = runner.run_job(job)
    assert s1.recipe_name == "demo-click-site"
    assert s1.result.downloaded == 2
    assert s1.result.skipped == 0
    assert s1.result.stopped_reason == "limit_reached"

    # Second run skips first 2 and downloads the 3rd new item
    s2 = runner.run_job(job, limit_override=2)
    assert s2.result.skipped == 2
    assert s2.result.downloaded == 1
    assert len(list(out_dir.glob("*.mp3"))) == 3


def test_provider_commands_and_prompt_generation(tmp_path: Path) -> None:
    paths = get_workspace_paths(tmp_path)
    paths.ensure_dirs(seed_recipes=False)
    prompt_file = tmp_path / "setup_task.md"

    prompt = build_agent_setup_prompt(
        url="https://pixabay.com/sound-effects/search/ai/",
        paths=paths,
    )
    assert "SiteAdapter" in prompt
    assert "pixabay.com/sound-effects/search/ai/" in prompt
    assert "Never attempt to solve or bypass CAPTCHAs" in prompt

    agy = CliProvider("agy", "Antigravity CLI", "agy", "C:/bin/agy.exe")
    claude = CliProvider("claude", "Claude Code", "claude", "C:/bin/claude.exe")
    codex = CliProvider("codex", "Codex CLI", "codex", "C:/bin/codex.exe")

    assert build_provider_command(agy, prompt_file, workspace_root=tmp_path, interactive=True)[:2] == ["C:/bin/agy.exe", "-i"]
    assert build_provider_command(agy, prompt_file, workspace_root=tmp_path, interactive=False)[:2] == ["C:/bin/agy.exe", "-p"]
    assert build_provider_command(claude, prompt_file, workspace_root=tmp_path, interactive=False)[:2] == ["C:/bin/claude.exe", "-p"]
    assert build_provider_command(codex, prompt_file, workspace_root=tmp_path, interactive=False)[:2] == ["C:/bin/codex.exe", "exec"]
