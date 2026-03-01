from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass(slots=True)
class ScanJob:
    id: str
    source_path: Path
    file_type: str
    created_at: datetime
    file_hash: str


@dataclass(slots=True)
class OcrResult:
    text: str
    char_count: int
    page_count: int
    ocr_ms: int


@dataclass(slots=True)
class TitleProposal:
    title_raw: str
    title_sanitized: str
    confidence: float
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ProcessResult:
    status: str
    final_path: Path | None
    needs_review: bool
    error: str | None
