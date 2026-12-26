"""Tests for SQLite queue and download deduplication state."""

from pathlib import Path

from bulkdl.db import StateDB


def test_job_queue_and_dedup(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")

    job1, created1 = db.add_job(
        url="https://example.com/sounds/?b=2&a=1",
        output_dir=str(tmp_path / "out"),
        limit_count=10,
    )
    assert created1 is True
    assert job1.limit_count == 10

    # Adding equivalent canonical URL updates the existing pending job instead of duplicating
    job2, created2 = db.add_job(
        url="https://example.com/sounds?a=1&b=2",
        output_dir=str(tmp_path / "out"),
        limit_count=25,
    )
    assert created2 is False
    assert job2.id == job1.id
    assert job2.limit_count == 25

    # Explicit duplicate allowed
    job3, created3 = db.add_job(
        url="https://example.com/sounds?a=1&b=2",
        output_dir=str(tmp_path / "out2"),
        limit_count=5,
        allow_duplicate=True,
    )
    assert created3 is True
    assert job3.id != job1.id


def test_download_ledger_skip_and_verify_files(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")
    saved_file = tmp_path / "track_1.mp3"
    saved_file.write_bytes(b"ID3" + b"0" * 200)

    db.record_download(
        job_id=None,
        recipe_name="pixabay-sound-effects",
        item_key="pixabay-sound-effects:12345",
        item_id="12345",
        title="AI Voice",
        source_url="https://pixabay.com/sound-effects/search/ai/",
        download_url="https://cdn.pixabay.com/audio/ai-voice.mp3?token=abc",
        file_path=str(saved_file),
        size_bytes=203,
        sha256="deadbeef",
    )

    # Matches by item_key
    assert db.is_downloaded("pixabay-sound-effects:12345") is not None
    # Matches by canonical download URL even under a different item_key
    assert db.is_downloaded("other:999", download_url="https://cdn.pixabay.com/audio/ai-voice.mp3?token=abc") is not None

    # If file is deleted and verify_file_exists=True, treat as not downloaded
    saved_file.unlink()
    assert db.is_downloaded("pixabay-sound-effects:12345", verify_file_exists=False) is not None
    assert db.is_downloaded("pixabay-sound-effects:12345", verify_file_exists=True) is None


def test_paginated_downloads_search_and_job_edit(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")

    job, _ = db.add_job("https://example.com/pack", str(tmp_path / "out"), limit_count=10)
    edited = db.edit_job(job.id, limit_count=35, recipe_name="generic-media", output_dir=str(tmp_path / "custom"))
    assert edited is not None
    assert edited.limit_count == 35
    assert edited.recipe_name == "generic-media"

    for i in range(1, 8):
        recipe = "pixabay-sound-effects" if i % 2 == 1 else "generic-media"
        db.record_download(
            job_id=job.id,
            recipe_name=recipe,
            item_key=f"{recipe}:{i}",
            item_id=str(i),
            title=f"Robot Beep {i}" if i <= 4 else f"Laser Zap {i}",
            source_url="https://example.com/pack",
            download_url=f"https://example.com/f{i}.mp3",
            file_path=str(tmp_path / f"f{i}.mp3"),
            size_bytes=100 * i,
            sha256=f"hash{i}",
        )

    page1, total = db.list_downloads_paginated(page=1, page_size=3)
    assert total == 7
    assert len(page1) == 3
    assert [r.item_id for r in page1] == ["7", "6", "5"]

    page3, _ = db.list_downloads_paginated(page=3, page_size=3)
    assert [r.item_id for r in page3] == ["1"]

    filtered, filtered_total = db.list_downloads_paginated(page=1, page_size=10, recipe_name="pixabay-sound-effects")
    assert filtered_total == 4
    assert all(r.recipe_name == "pixabay-sound-effects" for r in filtered)

    searched, searched_total = db.list_downloads_paginated(page=1, page_size=10, search="Robot")
    assert searched_total == 4
    assert all("Robot" in r.title for r in searched)

