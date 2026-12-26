"""Safe uninstallation and optional workspace/file cleanup for bulkdl."""

from __future__ import annotations

import gc
import importlib.metadata
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal, Optional
from urllib.parse import unquote, urlparse

from bulkdl.config import WorkspacePaths
from bulkdl.settings import load_settings, resolve_downloads_root

UninstallMode = Literal["keep-files", "delete-app-data", "delete-all"]

_PROTECTED_SUBDIRS = frozenset({"downloads", "desktop", "documents", "pictures", "music", "videos"})


@dataclass
class UninstallPlan:
    mode: UninstallMode
    workspace_root: Path
    downloads_root: Path
    custom_downloads_root: Optional[Path]
    dirs_to_delete: list[Path] = field(default_factory=list)
    extra_downloaded_files_to_delete: list[Path] = field(default_factory=list)
    dirs_kept: list[Path] = field(default_factory=list)
    editable_source_dir: Optional[Path] = None
    remove_workspace_root_if_empty: bool = False
    downloads_count: int = 0
    downloads_bytes: int = 0


@dataclass
class UninstallResult:
    plan: UninstallPlan
    deleted_paths: list[Path] = field(default_factory=list)
    kept_paths: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    package_uninstalled: bool = False
    deferred_package_uninstall: bool = False
    package_message: str = ""


def _is_protected_dir(path: Path) -> bool:
    """Return True if path is a drive root, user home, or common OS user folder."""
    resolved = path.expanduser().resolve()
    home = Path.home().resolve()
    if resolved == home or resolved == resolved.parent:
        return True
    if resolved.parent == home and resolved.name.lower() in _PROTECTED_SUBDIRS:
        return True
    return False


def _is_within(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _file_url_to_path(url: str) -> Optional[Path]:
    parsed = urlparse(url)
    if parsed.scheme != "file":
        return None
    raw_path = unquote(parsed.path)
    if sys.platform.startswith("win") and raw_path.startswith("/") and len(raw_path) >= 3 and raw_path[2] == ":":
        raw_path = raw_path[1:]
    return Path(raw_path).resolve()


def detect_editable_source_dir(package_name: str = "bulkdl") -> Optional[Path]:
    """Return the local source directory if bulkdl is installed in editable mode."""
    try:
        dist = importlib.metadata.distribution(package_name)
    except importlib.metadata.PackageNotFoundError:
        return None
    raw = dist.read_text("direct_url.json")
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:
        return None
    dir_info = data.get("dir_info") or {}
    if not dir_info.get("editable"):
        return None
    url = data.get("url")
    if not isinstance(url, str):
        return None
    return _file_url_to_path(url)


def _read_db_download_info(db_path: Path) -> tuple[int, int, list[Path]]:
    """Read (count, total_bytes, file_paths) from state.db without creating or locking it."""
    if not db_path.exists():
        return 0, 0, []
    conn: Optional[sqlite3.Connection] = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS total_bytes "
            "FROM downloads WHERE status = 'completed'"
        ).fetchone()
        count = int(row["cnt"]) if row else 0
        total_bytes = int(row["total_bytes"]) if row else 0
        file_rows = conn.execute("SELECT file_path FROM downloads WHERE file_path != ''").fetchall()
        files = [Path(str(r["file_path"])) for r in file_rows if r["file_path"]]
        return count, total_bytes, files
    except Exception:
        return 0, 0, []
    finally:
        if conn is not None:
            conn.close()


def build_uninstall_plan(paths: WorkspacePaths, *, mode: UninstallMode) -> UninstallPlan:
    """Build a non-destructive preview plan for uninstalling bulkdl."""
    settings = load_settings(paths.state_dir)
    downloads_root = resolve_downloads_root(paths.downloads_dir, settings)
    custom_downloads_root: Optional[Path] = None
    if settings.default_download_dir:
        candidate = Path(settings.default_download_dir).expanduser().resolve()
        if candidate != paths.downloads_dir.resolve():
            custom_downloads_root = candidate

    dl_count, dl_bytes, recorded_files = _read_db_download_info(paths.db_path)

    app_data_dirs = [
        paths.state_dir,
        paths.recipes_dir,
        paths.adapters_dir,
        paths.inspections_dir,
    ]
    existing_app_dirs = [d for d in app_data_dirs if d.exists()]
    existing_workspace_downloads = [paths.downloads_dir] if paths.downloads_dir.exists() else []

    dirs_to_delete: list[Path] = []
    extra_files_to_delete: list[Path] = []
    dirs_kept: list[Path] = []
    remove_root_if_empty = False

    if mode == "keep-files":
        dirs_kept.extend(existing_app_dirs)
        dirs_kept.extend(existing_workspace_downloads)
        if custom_downloads_root and custom_downloads_root.exists():
            dirs_kept.append(custom_downloads_root)
    elif mode == "delete-app-data":
        dirs_to_delete.extend(existing_app_dirs)
        dirs_kept.extend(existing_workspace_downloads)
        if custom_downloads_root and custom_downloads_root.exists():
            dirs_kept.append(custom_downloads_root)
    elif mode == "delete-all":
        dirs_to_delete.extend(existing_app_dirs)
        dirs_to_delete.extend(existing_workspace_downloads)
        # Only delete individually tracked downloaded files that live outside workspace/downloads
        # so we never wipe a user's shared folder (e.g., ~/Downloads).
        seen_extra: set[Path] = set()
        for fpath in recorded_files:
            try:
                resolved = fpath.expanduser().resolve()
            except Exception:
                continue
            if _is_within(resolved, paths.downloads_dir):
                continue
            if resolved.is_file() and resolved not in seen_extra:
                seen_extra.add(resolved)
                extra_files_to_delete.append(resolved)
        remove_root_if_empty = not _is_protected_dir(paths.root)
    else:
        raise ValueError(f"Unsupported uninstall mode: {mode}")

    return UninstallPlan(
        mode=mode,
        workspace_root=paths.root.resolve(),
        downloads_root=downloads_root,
        custom_downloads_root=custom_downloads_root,
        dirs_to_delete=dirs_to_delete,
        extra_downloaded_files_to_delete=extra_files_to_delete,
        dirs_kept=dirs_kept,
        editable_source_dir=detect_editable_source_dir(),
        remove_workspace_root_if_empty=remove_root_if_empty,
        downloads_count=dl_count,
        downloads_bytes=dl_bytes,
    )


def _handle_remove_readonly(func, path: str, _exc_info) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:
        raise


def _rmtree_safe(target: Path, retries: int = 3, delay_seconds: float = 0.25) -> None:
    last_exc: Optional[Exception] = None
    rmtree_kwargs = (
        {"onexc": _handle_remove_readonly}
        if sys.version_info >= (3, 12)
        else {"onerror": _handle_remove_readonly}
    )
    for attempt in range(retries):
        try:
            shutil.rmtree(target, **rmtree_kwargs)
            return
        except FileNotFoundError:
            return
        except PermissionError as exc:
            last_exc = exc
            gc.collect()
            if attempt < retries - 1:
                time.sleep(delay_seconds)
    if last_exc is not None:
        raise last_exc


def _prune_empty_parents(start_dir: Path, stop_at: Optional[Path] = None) -> None:
    """Remove empty parent directories created by bulkdl, stopping at protected or non-empty dirs."""
    current = start_dir.resolve()
    stop_resolved = stop_at.resolve() if stop_at is not None else None
    for _ in range(4):
        if _is_protected_dir(current):
            break
        if not current.exists() or not current.is_dir():
            break
        try:
            if any(current.iterdir()):
                break
            current.rmdir()
        except OSError:
            break
        if stop_resolved is not None and current == stop_resolved:
            break
        current = current.parent


def _is_running_from_windows_exe() -> bool:
    if not sys.platform.startswith("win"):
        return False
    argv0 = sys.argv[0] if sys.argv else ""
    stem = Path(argv0).stem.lower()
    return stem == "bulkdl"


def _spawn_deferred_windows_pip_uninstall(package_name: str = "bulkdl") -> tuple[bool, bool, str]:
    """Schedule `python -m pip uninstall -y bulkdl` right after bulkdl.exe exits on Windows."""
    current_pid = os.getpid()
    helper_code = (
        "import ctypes, subprocess, sys, time\n"
        f"pid = {current_pid}\n"
        "SYNCHRONIZE = 0x00100000\n"
        "try:\n"
        "    k32 = ctypes.windll.kernel32\n"
        "    handle = k32.OpenProcess(SYNCHRONIZE, False, pid)\n"
        "    if handle:\n"
        "        k32.WaitForSingleObject(handle, 5000)\n"
        "        k32.CloseHandle(handle)\n"
        "except Exception:\n"
        "    time.sleep(1.0)\n"
        "time.sleep(0.5)\n"
        "for _ in range(4):\n"
        f"    res = subprocess.run([sys.executable, '-m', 'pip', 'uninstall', '-y', {package_name!r}], "
        "capture_output=True, text=True)\n"
        "    if res.returncode == 0:\n"
        "        break\n"
        "    time.sleep(0.5)\n"
    )
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    try:
        subprocess.Popen(
            [sys.executable, "-c", helper_code],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            close_fds=True,
        )
        return (
            True,
            True,
            "Scheduled automatic `pip uninstall -y bulkdl` to run as soon as bulkdl.exe exits (takes ~1 second).",
        )
    except Exception as exc:
        return (
            False,
            False,
            f"Could not launch deferred pip uninstall ({exc}). Run `pip uninstall -y {package_name}` manually.",
        )


def uninstall_bulkdl_package(package_name: str = "bulkdl") -> tuple[bool, bool, str]:
    """Uninstall the Python package via pip.

    Returns (success, deferred, message).
    """
    if _is_running_from_windows_exe():
        return _spawn_deferred_windows_pip_uninstall(package_name)

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "uninstall", "-y", package_name],
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception as exc:
        return False, False, f"Failed to run pip uninstall: {exc}"

    combined = (proc.stdout or "").strip() or (proc.stderr or "").strip()
    if proc.returncode == 0:
        return True, False, combined or f"Uninstalled {package_name}."
    return False, False, combined or f"pip uninstall exited with code {proc.returncode}."


def execute_uninstall(
    plan: UninstallPlan,
    *,
    dry_run: bool = False,
    uninstall_package: bool = True,
    package_uninstaller: Optional[Callable[[], tuple[bool, bool, str]]] = None,
) -> UninstallResult:
    """Execute a prepared UninstallPlan."""
    result = UninstallResult(plan=plan, kept_paths=list(plan.dirs_kept))
    if dry_run:
        result.package_message = "Dry run — package not uninstalled."
        return result

    gc.collect()

    # 1. Remove tracked downloaded files outside workspace/downloads (delete-all mode)
    for fpath in plan.extra_downloaded_files_to_delete:
        try:
            if fpath.exists():
                parent = fpath.parent
                fpath.unlink()
                result.deleted_paths.append(fpath)
                _prune_empty_parents(parent, stop_at=plan.custom_downloads_root)
        except Exception as exc:
            result.warnings.append(f"Could not delete file {fpath}: {exc}")

    # 2. Remove targeted workspace subdirectories
    for directory in plan.dirs_to_delete:
        if not directory.exists():
            continue
        try:
            _rmtree_safe(directory)
            result.deleted_paths.append(directory)
        except Exception as exc:
            result.warnings.append(f"Could not delete directory {directory}: {exc}")

    # 3. Remove workspace root directory only if it is now completely empty
    if plan.remove_workspace_root_if_empty and plan.workspace_root.exists():
        try:
            if not any(plan.workspace_root.iterdir()):
                plan.workspace_root.rmdir()
                result.deleted_paths.append(plan.workspace_root)
        except OSError:
            result.warnings.append(
                f"Workspace folder {plan.workspace_root} is empty but could not be removed "
                "(it may be your current terminal directory)."
            )

    # 4. Uninstall the Python package itself
    if uninstall_package:
        uninstaller = package_uninstaller or uninstall_bulkdl_package
        ok, deferred, message = uninstaller()
        result.package_uninstalled = ok
        result.deferred_package_uninstall = deferred
        result.package_message = message
        if not ok:
            result.warnings.append(message)

    return result
