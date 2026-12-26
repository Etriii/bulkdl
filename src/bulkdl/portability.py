"""Portable export and import of bulkdl setup data (recipes, Python adapters, queued jobs, settings, optional history)."""

from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from bulkdl import __version__
from bulkdl.config import WorkspacePaths
from bulkdl.db import StateDB
from bulkdl.filters import FilterStore, load_filter_store, save_filter_store
from bulkdl.models import Recipe
from bulkdl.settings import UserSettings, load_settings, save_settings


@dataclass
class ExportSummary:
    archive_path: Path
    recipes_count: int
    adapters_count: int
    jobs_count: int
    downloads_count: int
    included_settings: bool
    filter_sets_count: int = 0


@dataclass
class ImportSummary:
    archive_path: Path
    recipes_imported: int = 0
    recipes_skipped: int = 0
    adapters_imported: int = 0
    adapters_skipped: int = 0
    jobs_imported: int = 0
    jobs_skipped: int = 0
    downloads_imported: int = 0
    downloads_skipped: int = 0
    filter_sets_imported: int = 0
    filter_sets_skipped: int = 0
    settings_imported: bool = False
    warnings: list[str] = field(default_factory=list)


def default_export_path(root: Path) -> Path:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return (root / f"bulkdl-setup-{ts}.zip").resolve()


def export_setup_bundle(
    paths: WorkspacePaths,
    db: StateDB,
    output_path: Optional[Path] = None,
    *,
    include_history: bool = False,
) -> ExportSummary:
    """Export recipes, custom Python adapters, settings, queued jobs, and optional download skip-history into a ZIP."""
    archive = (output_path or default_export_path(paths.root)).expanduser().resolve()
    if archive.suffix.lower() != ".zip":
        archive = archive.with_suffix(".zip")
    archive.parent.mkdir(parents=True, exist_ok=True)

    settings = load_settings(paths.state_dir)
    filter_store = load_filter_store(paths.state_dir)
    jobs = db.export_jobs()
    downloads = db.export_downloads() if include_history else []

    recipe_files = sorted(paths.recipes_dir.glob("*.json")) if paths.recipes_dir.exists() else []
    adapter_files = (
        [p for p in sorted(paths.adapters_dir.glob("*.py")) if not p.name.startswith("_")]
        if paths.adapters_dir.exists()
        else []
    )

    manifest = {
        "format": "bulkdl-setup-bundle",
        "format_version": 1,
        "bulkdl_version": __version__,
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "include_history": include_history,
        "counts": {
            "recipes": len(recipe_files),
            "adapters": len(adapter_files),
            "jobs": len(jobs),
            "downloads": len(downloads),
            "filter_sets": len(filter_store.sets),
        },
    }

    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
        zf.writestr("settings.json", json.dumps(settings.model_dump(mode="json"), indent=2) + "\n")
        zf.writestr("filter_sets.json", json.dumps(filter_store.model_dump(mode="json"), indent=2) + "\n")
        zf.writestr("jobs.json", json.dumps(jobs, indent=2) + "\n")
        if include_history:
            zf.writestr("downloads.json", json.dumps(downloads, indent=2) + "\n")

        for rpath in recipe_files:
            zf.write(rpath, arcname=f"recipes/{rpath.name}")
        for apath in adapter_files:
            zf.write(apath, arcname=f"adapters/{apath.name}")

    return ExportSummary(
        archive_path=archive,
        recipes_count=len(recipe_files),
        adapters_count=len(adapter_files),
        jobs_count=len(jobs),
        downloads_count=len(downloads),
        included_settings=True,
        filter_sets_count=len(filter_store.sets),
    )


def import_setup_bundle(
    paths: WorkspacePaths,
    db: StateDB,
    archive_path: Path,
    *,
    overwrite: bool = False,
    import_settings: bool = True,
    import_jobs: bool = True,
    import_history: bool = True,
) -> ImportSummary:
    """Import a previously exported bulkdl setup ZIP into the active workspace."""
    archive = archive_path.expanduser().resolve()
    if not archive.exists():
        raise FileNotFoundError(f"Setup bundle not found: {archive}")

    paths.ensure_dirs(seed_recipes=False)
    summary = ImportSummary(archive_path=archive)

    with zipfile.ZipFile(archive, "r") as zf:
        names = set(zf.namelist())
        if "manifest.json" not in names:
            raise ValueError("Invalid setup bundle: missing manifest.json")
        manifest: dict[str, Any] = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("format") != "bulkdl-setup-bundle":
            raise ValueError(f"Unrecognized bundle format: {manifest.get('format')}")

        # 1. Recipes (validate every JSON recipe before writing)
        for member in sorted(n for n in names if n.startswith("recipes/") and n.endswith(".json")):
            filename = Path(member).name
            target = paths.recipes_dir / filename
            if target.exists() and not overwrite:
                summary.recipes_skipped += 1
                continue
            raw_text = zf.read(member).decode("utf-8")
            try:
                Recipe.model_validate(json.loads(raw_text))
            except Exception as exc:
                summary.warnings.append(f"Skipped invalid recipe {filename}: {exc}")
                summary.recipes_skipped += 1
                continue
            target.write_text(raw_text, encoding="utf-8")
            summary.recipes_imported += 1

        # 2. Custom Python adapters
        for member in sorted(n for n in names if n.startswith("adapters/") and n.endswith(".py")):
            filename = Path(member).name
            if filename.startswith("_"):
                continue
            target = paths.adapters_dir / filename
            if target.exists() and not overwrite:
                summary.adapters_skipped += 1
                continue
            target.write_bytes(zf.read(member))
            summary.adapters_imported += 1

        # 3. Settings
        if import_settings and "settings.json" in names:
            try:
                imported_settings = UserSettings.model_validate(json.loads(zf.read("settings.json").decode("utf-8")))
                existing_path = paths.state_dir / "settings.json"
                if overwrite or not existing_path.exists():
                    save_settings(paths.state_dir, imported_settings)
                    summary.settings_imported = True
            except Exception as exc:
                summary.warnings.append(f"Could not import settings.json: {exc}")

        # 3b. Configurable filter sets
        if "filter_sets.json" in names:
            try:
                incoming_store = FilterStore.model_validate(json.loads(zf.read("filter_sets.json").decode("utf-8")))
                current_store = load_filter_store(paths.state_dir)
                changed = False
                for set_name, fset in incoming_store.sets.items():
                    if set_name in current_store.sets and not overwrite:
                        summary.filter_sets_skipped += 1
                        continue
                    current_store.sets[set_name] = fset
                    summary.filter_sets_imported += 1
                    changed = True
                if changed:
                    save_filter_store(paths.state_dir, current_store)
            except Exception as exc:
                summary.warnings.append(f"Could not import filter_sets.json: {exc}")

        # 4. Queued jobs
        if import_jobs and "jobs.json" in names:
            raw_jobs = json.loads(zf.read("jobs.json").decode("utf-8"))
            for item in raw_jobs:
                url = item.get("url")
                if not url:
                    continue
                out_dir = item.get("output_dir") or str(paths.downloads_dir)
                _, created = db.add_job(
                    url=url,
                    output_dir=out_dir,
                    limit_count=item.get("limit_count"),
                    recipe_name=item.get("recipe_name"),
                    allow_duplicate=False,
                )
                if created:
                    summary.jobs_imported += 1
                else:
                    summary.jobs_skipped += 1

        # 5. Optional download skip-history
        if import_history and "downloads.json" in names:
            raw_downloads = json.loads(zf.read("downloads.json").decode("utf-8"))
            imported_cnt, skipped_cnt = db.import_downloads(raw_downloads, overwrite=overwrite)
            summary.downloads_imported = imported_cnt
            summary.downloads_skipped = skipped_cnt

    return summary
