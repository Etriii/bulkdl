"""Tests for AI inspection bundle & zero-API-cost prompt generation."""

from pathlib import Path

from bulkdl.inspector import save_inspection_artifacts


def test_save_inspection_artifacts_generates_prompt_and_bundle(tmp_path: Path) -> None:
    capture = {
        "mode": "browser",
        "requested_url": "https://pixabay.com/sound-effects/search/ai/",
        "final_url": "https://pixabay.com/sound-effects/search/ai/",
        "title": "Free AI Sound Effects Download - Pixabay",
        "download_candidates": [
            {"element": {"tag": "button", "text": "Download"}, "parent": {"tag": "div", "class": "audioRow--123"}}
        ],
        "pagination_candidates": [{"tag": "a", "attrs": {"href": "?pagi=2"}, "text": "Next page"}],
        "repeated_containers": [{"selector": "div.audioRow--123", "count": 20}],
        "captured_media_requests": [{"url": "https://cdn.pixabay.com/audio/sample.mp3", "content_type": "audio/mpeg"}],
        "captured_json_requests": [],
        "captured_downloads": [{"url": "https://cdn.pixabay.com/audio/sample.mp3", "suggested_filename": "ai.mp3"}],
    }

    artifacts = save_inspection_artifacts(capture, tmp_path / "inspections")
    assert artifacts.raw_json_path.exists()
    assert artifacts.bundle_md_path.exists()
    assert artifacts.prompt_md_path.exists()

    prompt_text = artifacts.prompt_md_path.read_text(encoding="utf-8")
    assert "Codex Plus" in prompt_text
    assert "Gemini Pro" in prompt_text
    assert "Recipe" in prompt_text
    assert "cdn.pixabay.com/audio/sample.mp3" in prompt_text
