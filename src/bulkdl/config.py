"""Workspace path resolution and automatic seeding of built-in starter recipes."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkspacePaths:
    root: Path
    state_dir: Path
    db_path: Path
    recipes_dir: Path
    adapters_dir: Path
    downloads_dir: Path
    inspections_dir: Path
    browser_profile_dir: Path

    def ensure_dirs(self, seed_recipes: bool = True) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.recipes_dir.mkdir(parents=True, exist_ok=True)
        self.adapters_dir.mkdir(parents=True, exist_ok=True)
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.inspections_dir.mkdir(parents=True, exist_ok=True)
        self.browser_profile_dir.mkdir(parents=True, exist_ok=True)
        if seed_recipes:
            seed_starter_recipes(self.recipes_dir)


def _starter_recipes_source() -> Path:
    return Path(__file__).resolve().parent / "starter_recipes"


def seed_starter_recipes(recipes_dir: Path) -> list[Path]:
    """Copy bundled starter recipes if they do not already exist in recipes_dir."""
    src_dir = _starter_recipes_source()
    copied: list[Path] = []
    if not src_dir.exists():
        return copied
    recipes_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(src_dir.glob("*.json")):
        dst = recipes_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
            copied.append(dst)
    return copied


def resolve_workspace_root(explicit_root: Path | None = None) -> Path:
    """Resolve the active workspace directory.

    Priority:
    1. Explicit root argument (used by tests or CLI option)
    2. BULKDL_HOME environment variable
    3. Current working directory if it already looks like a bulkdl workspace (.bulkdl/ or recipes/)
    4. User-global default directory (~/.bulkdl-workspace) so `bulkdl` works from any terminal directory
    """
    if explicit_root is not None:
        return explicit_root.resolve()

    env_home = os.environ.get("BULKDL_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()

    cwd = Path.cwd().resolve()
    if (cwd / ".bulkdl").exists() or (cwd / "recipes").exists():
        return cwd

    return (Path.home() / "bulkdl-workspace").resolve()


def get_workspace_paths(root: Path | None = None) -> WorkspacePaths:
    base = resolve_workspace_root(root)
    state_dir = base / ".bulkdl"
    return WorkspacePaths(
        root=base,
        state_dir=state_dir,
        db_path=state_dir / "state.db",
        recipes_dir=base / "recipes",
        adapters_dir=base / "adapters",
        downloads_dir=base / "downloads",
        inspections_dir=base / "inspections",
        browser_profile_dir=state_dir / "browser-profile",
    )
