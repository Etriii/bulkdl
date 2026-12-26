"""End-to-end tests for HttpEngine + JobRunner: pagination, NEW-download limit, and skip-already-downloaded."""

from pathlib import Path

import httpx

from bulkdl.config import get_workspace_paths
from bulkdl.db import StateDB
from bulkdl.engines.http_engine import HttpEngine
from bulkdl.models import CssDiscoveryConfig, DownloadConfig, PaginationConfig, RateLimitConfig, Recipe
from bulkdl.recipes import save_recipe
from bulkdl.runner import JobRunner


def _make_mock_transport() -> httpx.MockTransport:
    page1_html = """
    <html><body>
      <div class="card" data-id="101"><a class="title" href="/files/alpha.mp3">Alpha Sound</a></div>
      <div class="card" data-id="102"><a class="title" href="/files/beta.mp3">Beta Sound</a></div>
      <div class="card" data-id="103"><a class="title" href="/files/gamma.mp3">Gamma Sound</a></div>
      <a rel="next" href="/sfx/search/ai/?page=2">Next</a>
    </body></html>
    """
    page2_html = """
    <html><body>
      <div class="card" data-id="104"><a class="title" href="/files/delta.mp3">Delta Sound</a></div>
      <div class="card" data-id="105"><a class="title" href="/files/epsilon.mp3">Epsilon Sound</a></div>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://mock.sfx/sfx/search/ai/":
            return httpx.Response(200, text=page1_html, headers={"content-type": "text/html"})
        if url == "https://mock.sfx/sfx/search/ai/?page=2":
            return httpx.Response(200, text=page2_html, headers={"content-type": "text/html"})
        if url.startswith("https://mock.sfx/files/"):
            name = url.rsplit("/", 1)[-1]
            payload = (f"FAKE_AUDIO_{name}_" * 20).encode("utf-8")
            return httpx.Response(200, content=payload, headers={"content-type": "audio/mpeg"})
        return httpx.Response(404, text="Not found")

    return httpx.MockTransport(handler)


def test_limit_counts_only_new_downloads_and_skips_previous(tmp_path: Path) -> None:
    paths = get_workspace_paths(tmp_path)
    paths.ensure_dirs()
    db = StateDB(paths.db_path)

    recipe = Recipe(
        name="mock-sfx",
        domains=["mock.sfx"],
        mode="http",
        discovery_type="css",
        css=CssDiscoveryConfig(
            item_selector="div.card",
            id_attr="data-id",
            title_selector="a.title",
            download_selector="a.title",
            download_attr="href",
            extension_fallback="mp3",
        ),
        pagination=PaginationConfig(strategy="next_selector", next_selector="a[rel='next']", max_pages=5),
        download=DownloadConfig(method="direct", min_bytes=32),
        rate_limit=RateLimitConfig(min_delay_seconds=0.0, max_delay_seconds=0.0),
    )
    save_recipe(recipe, paths.recipes_dir)

    out_dir = tmp_path / "downloads" / "ai"
    job, _ = db.add_job("https://mock.sfx/sfx/search/ai/", str(out_dir), limit_count=2)

    runner = JobRunner(paths, db)
    client = httpx.Client(transport=_make_mock_transport())

    # Run 1: limit=2 -> downloads 101 and 102 from page 1 only
    summary1 = runner.run_job(job, engine_override=HttpEngine(recipe, client=client))
    assert summary1.result.downloaded == 2
    assert summary1.result.skipped == 0
    assert summary1.result.pages_scanned == 1
    assert summary1.result.stopped_reason == "limit_reached"
    assert len(list(out_dir.glob("*.mp3"))) == 2

    # Run 2: limit=2 -> skips 101 & 102, downloads 103 (page 1) and 104 (page 2)!
    summary2 = runner.run_job(job, limit_override=2, engine_override=HttpEngine(recipe, client=client))
    assert summary2.result.skipped == 2
    assert summary2.result.downloaded == 2
    assert summary2.result.pages_scanned == 2
    assert summary2.result.stopped_reason == "limit_reached"
    assert len(list(out_dir.glob("*.mp3"))) == 4

    # Run 3: limit=5 -> skips 101..104, downloads remaining 105, then completes cleanly
    summary3 = runner.run_job(job, limit_override=5, engine_override=HttpEngine(recipe, client=client))
    assert summary3.result.skipped == 4
    assert summary3.result.downloaded == 1
    assert summary3.result.stopped_reason == "completed"
    assert len(list(out_dir.glob("*.mp3"))) == 5
    client.close()
