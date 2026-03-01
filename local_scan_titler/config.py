from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib


@dataclass(slots=True)
class PathsConfig:
    base_dir: Path
    inbox: Path
    processed: Path
    review: Path
    error: Path
    rejected: Path
    db_path: Path


@dataclass(slots=True)
class AppConfig:
    paths: PathsConfig
    ocr_language: str
    llm_runtime: str
    llm_model: str
    title_max_length: int
    title_sanitization: str
    title_include_extracted_date: bool
    confidence_threshold_review: float
    poll_interval_seconds: float
    stable_checks: int
    stable_wait_seconds: float


def load_config(path: Path) -> AppConfig:
    with path.open("rb") as f:
        raw = tomllib.load(f)

    p = raw["paths"]
    base = Path(p["base_dir"]).expanduser().resolve()
    inbox = (base / p.get("inbox", "inbox")).resolve()
    processed = (base / p.get("processed", "processed")).resolve()
    review = (base / p.get("review", "review")).resolve()
    error = (base / p.get("error", "error")).resolve()
    rejected = (base / p.get("rejected", "rejected")).resolve()
    db_path = base / "audit.db"

    return AppConfig(
        paths=PathsConfig(
            base_dir=base,
            inbox=inbox,
            processed=processed,
            review=review,
            error=error,
            rejected=rejected,
            db_path=db_path,
        ),
        ocr_language=raw.get("ocr", {}).get("language", "deu"),
        llm_runtime=raw.get("llm", {}).get("runtime", "ollama"),
        llm_model=raw.get("llm", {}).get("model", "qwen2.5:7b-instruct"),
        title_max_length=int(raw.get("title", {}).get("max_length", 80)),
        title_sanitization=raw.get("title", {}).get("sanitization", "safe_compact"),
        title_include_extracted_date=bool(
            raw.get("title", {}).get("include_extracted_date", True)
        ),
        confidence_threshold_review=float(
            raw.get("confidence", {}).get("threshold_review", 0.62)
        ),
        poll_interval_seconds=float(raw.get("watcher", {}).get("poll_interval_seconds", 2.0)),
        stable_checks=int(raw.get("watcher", {}).get("stable_checks", 2)),
        stable_wait_seconds=float(raw.get("watcher", {}).get("stable_wait_seconds", 1.0)),
    )


def ensure_runtime_dirs(cfg: AppConfig) -> None:
    cfg.paths.base_dir.mkdir(parents=True, exist_ok=True)
    cfg.paths.inbox.mkdir(parents=True, exist_ok=True)
    cfg.paths.processed.mkdir(parents=True, exist_ok=True)
    cfg.paths.review.mkdir(parents=True, exist_ok=True)
    cfg.paths.error.mkdir(parents=True, exist_ok=True)
    cfg.paths.rejected.mkdir(parents=True, exist_ok=True)
