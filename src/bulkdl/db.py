"""SQLite state store for job queue and downloaded-resource deduplication."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from bulkdl.models import DownloadRecord, JobRecord
from bulkdl.utils import canonicalize_url


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class StateDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    url TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    recipe_name TEXT,
                    limit_count INTEGER,
                    output_dir TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    downloaded_total INTEGER NOT NULL DEFAULT 0,
                    skipped_total INTEGER NOT NULL DEFAULT 0,
                    failed_total INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                CREATE INDEX IF NOT EXISTS idx_jobs_canonical_url ON jobs(canonical_url);

                CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER,
                    recipe_name TEXT NOT NULL,
                    item_key TEXT NOT NULL UNIQUE,
                    item_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    download_url TEXT,
                    canonical_download_url TEXT,
                    file_path TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'completed',
                    downloaded_at TEXT NOT NULL,
                    FOREIGN KEY(job_id) REFERENCES jobs(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_downloads_item_key ON downloads(item_key);
                CREATE INDEX IF NOT EXISTS idx_downloads_canonical_url ON downloads(canonical_download_url);
                CREATE INDEX IF NOT EXISTS idx_downloads_recipe ON downloads(recipe_name);
                """
            )

    def add_job(
        self,
        url: str,
        output_dir: str,
        limit_count: Optional[int] = None,
        recipe_name: Optional[str] = None,
        allow_duplicate: bool = False,
    ) -> tuple[JobRecord, bool]:
        """Add a URL job to the queue. Returns (job, created)."""
        canonical = canonicalize_url(url)
        now = _utc_now()
        with self._connect() as conn:
            if not allow_duplicate:
                existing = conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE canonical_url = ? AND status IN ('pending', 'running', 'partial')
                    ORDER BY id DESC LIMIT 1
                    """,
                    (canonical,),
                ).fetchone()
                if existing is not None:
                    # Update limit/output/recipe if the user re-added with new parameters
                    conn.execute(
                        """
                        UPDATE jobs
                        SET limit_count = COALESCE(?, limit_count),
                            output_dir = ?,
                            recipe_name = COALESCE(?, recipe_name),
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (limit_count, output_dir, recipe_name, now, existing["id"]),
                    )
                    updated = conn.execute("SELECT * FROM jobs WHERE id = ?", (existing["id"],)).fetchone()
                    return self._row_to_job(updated), False

            cur = conn.execute(
                """
                INSERT INTO jobs (
                    url, canonical_url, recipe_name, limit_count, output_dir,
                    status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (url.strip(), canonical, recipe_name, limit_count, output_dir, now, now),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._row_to_job(row), True

    def list_jobs(self, status: Optional[str] = None) -> list[JobRecord]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE status = ? ORDER BY id ASC", (status,)
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM jobs ORDER BY id ASC").fetchall()
            return [self._row_to_job(r) for r in rows]

    def get_job(self, job_id: int) -> Optional[JobRecord]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row else None

    def get_runnable_jobs(self, include_completed: bool = False) -> list[JobRecord]:
        statuses = ("pending", "partial", "failed", "completed") if include_completed else ("pending", "partial", "failed")
        placeholders = ",".join("?" for _ in statuses)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE status IN ({placeholders}) ORDER BY id ASC",
                statuses,
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def update_job(
        self,
        job_id: int,
        *,
        status: Optional[str] = None,
        recipe_name: Optional[str] = None,
        downloaded_delta: int = 0,
        skipped_delta: int = 0,
        failed_delta: int = 0,
        last_error: Optional[str] = None,
        clear_error: bool = False,
    ) -> None:
        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return
            new_status = status if status is not None else row["status"]
            new_recipe = recipe_name if recipe_name is not None else row["recipe_name"]
            new_error = None if clear_error else (last_error if last_error is not None else row["last_error"])
            conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    recipe_name = ?,
                    downloaded_total = downloaded_total + ?,
                    skipped_total = skipped_total + ?,
                    failed_total = failed_total + ?,
                    last_error = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_status,
                    new_recipe,
                    downloaded_delta,
                    skipped_delta,
                    failed_delta,
                    new_error,
                    now,
                    job_id,
                ),
            )

    def edit_job(
        self,
        job_id: int,
        *,
        limit_count: Optional[int],
        recipe_name: Optional[str],
        output_dir: str,
        status: Optional[str] = None,
    ) -> Optional[JobRecord]:
        now = _utc_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            new_status = status if status is not None else row["status"]
            conn.execute(
                """
                UPDATE jobs
                SET limit_count = ?,
                    recipe_name = ?,
                    output_dir = ?,
                    status = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (limit_count, recipe_name, output_dir, new_status, now, job_id),
            )
            updated = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._row_to_job(updated)

    def remove_job(self, job_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            return cur.rowcount > 0

    def clear_jobs(self, status: Optional[str] = None) -> int:
        with self._connect() as conn:
            if status:
                cur = conn.execute("DELETE FROM jobs WHERE status = ?", (status,))
            else:
                cur = conn.execute("DELETE FROM jobs")
            return cur.rowcount

    def reset_jobs(self, statuses: tuple[str, ...] = ("failed", "partial", "completed")) -> int:
        placeholders = ",".join("?" for _ in statuses)
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                f"UPDATE jobs SET status = 'pending', last_error = NULL, updated_at = ? WHERE status IN ({placeholders})",
                (now, *statuses),
            )
            return cur.rowcount

    def is_downloaded(
        self,
        item_key: str,
        download_url: Optional[str] = None,
        verify_file_exists: bool = False,
    ) -> Optional[DownloadRecord]:
        """Return existing DownloadRecord if already downloaded (by item_key or canonical download URL)."""
        canonical_dl = canonicalize_url(download_url) if download_url else None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM downloads WHERE item_key = ? AND status = 'completed' LIMIT 1",
                (item_key,),
            ).fetchone()
            if row is None and canonical_dl:
                row = conn.execute(
                    "SELECT * FROM downloads WHERE canonical_download_url = ? AND status = 'completed' LIMIT 1",
                    (canonical_dl,),
                ).fetchone()
            if row is None:
                return None
            record = self._row_to_download(row)
            if verify_file_exists and not Path(record.file_path).exists():
                return None
            return record

    def record_download(
        self,
        *,
        job_id: Optional[int],
        recipe_name: str,
        item_key: str,
        item_id: str,
        title: str,
        source_url: str,
        download_url: Optional[str],
        file_path: str,
        size_bytes: int,
        sha256: str,
        status: str = "completed",
    ) -> DownloadRecord:
        now = _utc_now()
        canonical_dl = canonicalize_url(download_url) if download_url else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO downloads (
                    job_id, recipe_name, item_key, item_id, title,
                    source_url, download_url, canonical_download_url,
                    file_path, size_bytes, sha256, status, downloaded_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    job_id = excluded.job_id,
                    title = excluded.title,
                    source_url = excluded.source_url,
                    download_url = excluded.download_url,
                    canonical_download_url = excluded.canonical_download_url,
                    file_path = excluded.file_path,
                    size_bytes = excluded.size_bytes,
                    sha256 = excluded.sha256,
                    status = excluded.status,
                    downloaded_at = excluded.downloaded_at
                """,
                (
                    job_id,
                    recipe_name,
                    item_key,
                    item_id,
                    title,
                    source_url,
                    download_url,
                    canonical_dl,
                    file_path,
                    size_bytes,
                    sha256,
                    status,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM downloads WHERE item_key = ?", (item_key,)).fetchone()
            return self._row_to_download(row)

    def list_downloads(self, limit: int = 50, recipe_name: Optional[str] = None) -> list[DownloadRecord]:
        records, _ = self.list_downloads_paginated(page=1, page_size=limit, recipe_name=recipe_name)
        return records

    def list_downloads_paginated(
        self,
        *,
        page: int = 1,
        page_size: int = 15,
        recipe_name: Optional[str] = None,
        search: Optional[str] = None,
    ) -> tuple[list[DownloadRecord], int]:
        """Return (records_for_page, total_matching_count) ordered newest first."""
        safe_page = max(1, page)
        safe_size = max(1, page_size)
        offset = (safe_page - 1) * safe_size

        clauses: list[str] = []
        params: list[object] = []
        if recipe_name:
            clauses.append("recipe_name = ?")
            params.append(recipe_name)
        if search:
            like = f"%{search.strip()}%"
            clauses.append("(title LIKE ? OR item_id LIKE ? OR source_url LIKE ? OR file_path LIKE ?)")
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM downloads {where_sql}",
                tuple(params),
            ).fetchone()
            total = int(total_row["cnt"])
            rows = conn.execute(
                f"SELECT * FROM downloads {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
                (*params, safe_size, offset),
            ).fetchall()
            return [self._row_to_download(r) for r in rows], total

    def list_download_recipes(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT recipe_name FROM downloads ORDER BY recipe_name ASC"
            ).fetchall()
            return [str(r["recipe_name"]) for r in rows]

    def export_jobs(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def export_downloads(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM downloads ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def import_downloads(
        self,
        records: list[dict[str, object]],
        *,
        overwrite: bool = False,
    ) -> tuple[int, int]:
        """Import download ledger records. Returns (imported_count, skipped_count)."""
        imported = 0
        skipped = 0
        with self._connect() as conn:
            for rec in records:
                item_key = str(rec.get("item_key") or "").strip()
                if not item_key:
                    continue
                exists = conn.execute("SELECT 1 FROM downloads WHERE item_key = ?", (item_key,)).fetchone()
                if exists and not overwrite:
                    skipped += 1
                    continue
                dl_url = str(rec.get("download_url")) if rec.get("download_url") else None
                canonical_dl = canonicalize_url(dl_url) if dl_url else None
                conn.execute(
                    """
                    INSERT INTO downloads (
                        job_id, recipe_name, item_key, item_id, title,
                        source_url, download_url, canonical_download_url,
                        file_path, size_bytes, sha256, status, downloaded_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(item_key) DO UPDATE SET
                        recipe_name = excluded.recipe_name,
                        item_id = excluded.item_id,
                        title = excluded.title,
                        source_url = excluded.source_url,
                        download_url = excluded.download_url,
                        canonical_download_url = excluded.canonical_download_url,
                        file_path = excluded.file_path,
                        size_bytes = excluded.size_bytes,
                        sha256 = excluded.sha256,
                        status = excluded.status,
                        downloaded_at = excluded.downloaded_at
                    """,
                    (
                        None,
                        str(rec.get("recipe_name") or "imported"),
                        item_key,
                        str(rec.get("item_id") or item_key),
                        str(rec.get("title") or item_key),
                        str(rec.get("source_url") or ""),
                        dl_url,
                        canonical_dl,
                        str(rec.get("file_path") or ""),
                        int(rec.get("size_bytes") or 0),
                        str(rec.get("sha256") or ""),
                        str(rec.get("status") or "completed"),
                        str(rec.get("downloaded_at") or _utc_now()),
                    ),
                )
                imported += 1
        return imported, skipped

    def verify_downloaded_files(self) -> tuple[list[DownloadRecord], list[DownloadRecord]]:
        """Return (present_records, missing_records) based on whether file_path exists on disk."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM downloads WHERE status = 'completed' ORDER BY id DESC").fetchall()
        present: list[DownloadRecord] = []
        missing: list[DownloadRecord] = []
        for r in rows:
            rec = self._row_to_download(r)
            if Path(rec.file_path).exists():
                present.append(rec)
            else:
                missing.append(rec)
        return present, missing

    def delete_download_records(self, record_ids: list[int]) -> int:
        if not record_ids:
            return 0
        placeholders = ",".join("?" for _ in record_ids)
        with self._connect() as conn:
            cur = conn.execute(f"DELETE FROM downloads WHERE id IN ({placeholders})", tuple(record_ids))
            return cur.rowcount

    def summary_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            dl_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_bytes), 0) AS total_bytes FROM downloads WHERE status = 'completed'"
            ).fetchone()
            job_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
            ).fetchall()
            counts = {r["status"]: r["cnt"] for r in job_rows}
            return {
                "downloads_count": int(dl_row["cnt"]),
                "downloads_bytes": int(dl_row["total_bytes"]),
                "jobs_pending": counts.get("pending", 0),
                "jobs_partial": counts.get("partial", 0),
                "jobs_completed": counts.get("completed", 0),
                "jobs_failed": counts.get("failed", 0),
                "jobs_total": sum(counts.values()),
            }

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            id=row["id"],
            url=row["url"],
            canonical_url=row["canonical_url"],
            recipe_name=row["recipe_name"],
            limit_count=row["limit_count"],
            output_dir=row["output_dir"],
            status=row["status"],
            downloaded_total=row["downloaded_total"],
            skipped_total=row["skipped_total"],
            failed_total=row["failed_total"],
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_download(row: sqlite3.Row) -> DownloadRecord:
        return DownloadRecord(
            id=row["id"],
            job_id=row["job_id"],
            recipe_name=row["recipe_name"],
            item_key=row["item_key"],
            item_id=row["item_id"],
            title=row["title"],
            source_url=row["source_url"],
            download_url=row["download_url"],
            canonical_download_url=row["canonical_download_url"],
            file_path=row["file_path"],
            size_bytes=row["size_bytes"],
            sha256=row["sha256"],
            status=row["status"],
            downloaded_at=row["downloaded_at"],
        )
