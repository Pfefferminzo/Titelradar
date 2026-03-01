from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
import sqlite3
from threading import Lock

from .utils import normalize_correspondent_key


@dataclass(slots=True)
class ReviewItem:
    id: int
    job_id: str
    source_path: str
    suggested_title: str
    confidence: float
    reasons: str
    error: str | None
    created_at: str


@dataclass(slots=True)
class CorrespondentItem:
    id: int
    name: str
    normalized_name: str
    usage_count: int
    created_at: str
    updated_at: str


class AuditStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._lock = Lock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL UNIQUE,
                    file_hash TEXT NOT NULL,
                    source_path TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    source_ext TEXT NOT NULL,
                    suggested_title TEXT,
                    final_title TEXT,
                    final_path TEXT,
                    ocr_text TEXT,
                    confidence REAL,
                    reasons TEXT,
                    status TEXT NOT NULL,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._ensure_documents_column("ocr_text", "TEXT")
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS correspondents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    normalized_name TEXT NOT NULL UNIQUE,
                    usage_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_hash ON documents(file_hash);"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);"
            )
            self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_correspondents_usage ON correspondents(usage_count DESC);"
            )
            self.conn.commit()

    def _ensure_documents_column(self, column: str, definition: str) -> None:
        cols = self.conn.execute("PRAGMA table_info(documents)").fetchall()
        existing = {str(c[1]) for c in cols}
        if column not in existing:
            self.conn.execute(f"ALTER TABLE documents ADD COLUMN {column} {definition}")

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def get_latest_by_hash(self, file_hash: str) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                """
                SELECT *
                FROM documents
                WHERE file_hash = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (file_hash,),
            ).fetchone()

    def upsert_document(
        self,
        *,
        job_id: str,
        file_hash: str,
        source_path: str,
        source_name: str,
        source_ext: str,
        suggested_title: str | None,
        final_title: str | None,
        final_path: str | None,
        ocr_text: str | None = None,
        confidence: float | None,
        reasons: str | None,
        status: str,
        error: str | None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self.conn.execute(
                """
                INSERT INTO documents (
                    job_id,file_hash,source_path,source_name,source_ext,suggested_title,
                    final_title,final_path,ocr_text,confidence,reasons,status,error,created_at,updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(job_id) DO UPDATE SET
                    source_path=excluded.source_path,
                    source_name=excluded.source_name,
                    source_ext=excluded.source_ext,
                    suggested_title=excluded.suggested_title,
                    final_title=excluded.final_title,
                    final_path=excluded.final_path,
                    ocr_text=COALESCE(excluded.ocr_text, documents.ocr_text),
                    confidence=excluded.confidence,
                    reasons=excluded.reasons,
                    status=excluded.status,
                    error=excluded.error,
                    updated_at=excluded.updated_at
                """,
                (
                    job_id,
                    file_hash,
                    source_path,
                    source_name,
                    source_ext,
                    suggested_title,
                    final_title,
                    final_path,
                    ocr_text,
                    confidence,
                    reasons,
                    status,
                    error,
                    now,
                    now,
                ),
            )
            self.conn.commit()

    def list_by_status(self, status: str, limit: int = 300) -> list[sqlite3.Row]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT *
                FROM documents
                WHERE status = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (status, limit),
            ).fetchall()
        return rows

    def list_review(self, limit: int = 300) -> list[ReviewItem]:
        rows = self.list_by_status("review", limit)
        out: list[ReviewItem] = []
        for r in rows:
            out.append(
                ReviewItem(
                    id=r["id"],
                    job_id=r["job_id"],
                    source_path=r["source_path"],
                    suggested_title=r["suggested_title"] or "",
                    confidence=float(r["confidence"] or 0.0),
                    reasons=r["reasons"] or "",
                    error=r["error"],
                    created_at=r["created_at"],
                )
            )
        return out

    def get_by_job_id(self, job_id: str) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(
                "SELECT * FROM documents WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()

    def resolve_correspondent(self, name: str, min_ratio: float = 0.87) -> tuple[str, str | None]:
        cleaned = (name or "").strip()
        if not cleaned:
            return cleaned, None

        key = normalize_correspondent_key(cleaned)
        if not key:
            return cleaned, None

        with self._lock:
            exact = self.conn.execute(
                "SELECT name FROM correspondents WHERE normalized_name = ? LIMIT 1",
                (key,),
            ).fetchone()
            if exact:
                return str(exact["name"]), "exact"

            rows = self.conn.execute(
                "SELECT name, normalized_name FROM correspondents"
            ).fetchall()

        best_name: str | None = None
        best_ratio = 0.0
        for r in rows:
            n = str(r["normalized_name"])
            ratio = SequenceMatcher(None, key, n).ratio()
            if key in n or n in key:
                ratio = max(ratio, 0.93)
            if ratio > best_ratio:
                best_ratio = ratio
                best_name = str(r["name"])

        if best_name is not None and best_ratio >= min_ratio:
            return best_name, f"fuzzy:{best_ratio:.2f}"

        return cleaned, None

    def learn_correspondent(self, name: str, *, increment: bool = True) -> None:
        cleaned = (name or "").strip()
        key = normalize_correspondent_key(cleaned)
        if not cleaned or not key:
            return

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            row = self.conn.execute(
                "SELECT id, usage_count FROM correspondents WHERE normalized_name = ? LIMIT 1",
                (key,),
            ).fetchone()
            if row:
                usage = int(row["usage_count"])
                usage = usage + 1 if increment else usage
                self.conn.execute(
                    "UPDATE correspondents SET name = ?, usage_count = ?, updated_at = ? WHERE id = ?",
                    (cleaned, usage, now, int(row["id"])),
                )
            else:
                self.conn.execute(
                    """
                    INSERT INTO correspondents (name, normalized_name, usage_count, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (cleaned, key, 1 if increment else 0, now, now),
                )
            self.conn.commit()

    def list_correspondents(self, limit: int = 500) -> list[CorrespondentItem]:
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT *
                FROM correspondents
                ORDER BY usage_count DESC, name COLLATE NOCASE ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            CorrespondentItem(
                id=int(r["id"]),
                name=str(r["name"]),
                normalized_name=str(r["normalized_name"]),
                usage_count=int(r["usage_count"]),
                created_at=str(r["created_at"]),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def rename_correspondent(self, corr_id: int, new_name: str) -> tuple[bool, str]:
        cleaned = (new_name or "").strip()
        key = normalize_correspondent_key(cleaned)
        if not cleaned or not key:
            return False, "Name ungültig"

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self.conn.execute(
                "SELECT id FROM correspondents WHERE normalized_name = ? LIMIT 1",
                (key,),
            ).fetchone()
            if existing and int(existing["id"]) != corr_id:
                return False, "Name existiert bereits"

            self.conn.execute(
                "UPDATE correspondents SET name = ?, normalized_name = ?, updated_at = ? WHERE id = ?",
                (cleaned, key, now, corr_id),
            )
            self.conn.commit()
        return True, "Korrespondent aktualisiert"

    def delete_correspondent(self, corr_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM correspondents WHERE id = ?", (corr_id,))
            self.conn.commit()
