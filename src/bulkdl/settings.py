"""Persistent user settings stored in `.bulkdl/settings.json`."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field


class UserSettings(BaseModel):
    default_download_dir: Optional[str] = Field(
        default=None,
        description="Custom root directory where downloads are saved (defaults to <workspace>/downloads).",
    )
    default_limit: Optional[int] = Field(
        default=15,
        description="Default max NEW downloads per URL when adding jobs interactively.",
    )
    default_provider: str = Field(
        default="agy",
        description="Preferred local AI CLI provider (agy, codex, claude, gemini).",
    )
    default_delay: Optional[float] = Field(
        default=None,
        description="Optional global delay override (seconds) between downloads.",
    )
    verify_files_by_default: bool = Field(
        default=False,
        description="If true, re-download items whose local file is missing on disk.",
    )


def settings_path(state_dir: Path) -> Path:
    return state_dir / "settings.json"


def load_settings(state_dir: Path) -> UserSettings:
    path = settings_path(state_dir)
    if not path.exists():
        return UserSettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return UserSettings.model_validate(data)
    except Exception:
        return UserSettings()


def save_settings(state_dir: Path, settings: UserSettings) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    path = settings_path(state_dir)
    path.write_text(json.dumps(settings.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return path


def resolve_downloads_root(default_workspace_downloads: Path, settings: UserSettings) -> Path:
    if settings.default_download_dir:
        return Path(settings.default_download_dir).expanduser().resolve()
    return default_workspace_downloads.resolve()
