from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import shutil
import uuid

from .config import AppConfig
from .llm import (
    LlmError,
    generate_document_metadata,
    generate_document_metadata_candidates,
)
from .models import ProcessResult, ScanJob, TitleProposal
from .ocr import OcrError, run_ocr
from .storage import AuditStore
from .utils import (
    ext_supported,
    extract_document_date,
    extract_sender_candidate,
    extract_subject_candidate,
    extract_subject_candidates,
    file_sha256,
    garbage_ratio,
    sanitize_component,
    sanitize_title,
    sender_from_title,
)


class ScanPipeline:
    def __init__(self, cfg: AppConfig, store: AuditStore) -> None:
        self.cfg = cfg
        self.store = store

    def process_path(
        self,
        path: Path,
        *,
        force: bool = False,
        existing_job_id: str | None = None,
        existing_file_hash: str | None = None,
        ocr_mode: str = "normal",
    ) -> ProcessResult:
        if not ext_supported(path):
            return ProcessResult("ignored", None, False, f"Unsupported file: {path.name}")

        job = ScanJob(
            id=existing_job_id or str(uuid.uuid4()),
            source_path=path,
            file_type=path.suffix.lower().lstrip("."),
            created_at=datetime.now(timezone.utc),
            file_hash=existing_file_hash or file_sha256(path),
        )
        if not force:
            latest_same_hash = self.store.get_latest_by_hash(job.file_hash)
            if latest_same_hash is not None and latest_same_hash["status"] == "processed":
                suggested = (
                    latest_same_hash["final_title"]
                    or latest_same_hash["suggested_title"]
                    or "Duplikat"
                )
                self._write_review(
                    job,
                    suggested_title=suggested,
                    confidence=0.0,
                    reasons=["Datei ist Duplikat eines bereits verarbeiteten Dokuments"],
                    error=None,
                    ocr_text=None,
                )
                return ProcessResult(
                    "review",
                    None,
                    True,
                    "Duplikat eines bereits verarbeiteten Dokuments",
                )

        try:
            ocr_result = run_ocr(path, self.cfg.ocr_language, mode=ocr_mode)
        except OcrError as e:
            self._write_error(job, str(e), ocr_text=None)
            return ProcessResult("error", None, False, str(e))

        if ocr_result.char_count < 20:
            reason = "OCR-Text zu kurz"
            self._write_review(
                job,
                suggested_title="",
                confidence=0.0,
                reasons=[reason],
                error=None,
                ocr_text=ocr_result.text,
            )
            return ProcessResult("review", None, True, reason)

        reasons: list[str] = []
        uncertainty_reasons: list[str] = []

        sender, subject, meta_source = self._extract_sender_subject(ocr_result.text)
        reasons.append(f"Metadatenquelle: {meta_source}")

        if sender == "Unbekannt":
            uncertainty_reasons.append("Absender unsicher")
        if subject == "Dokument":
            uncertainty_reasons.append("Betreff unsicher")

        if sender != "Unbekannt":
            sender, match_info = self.store.resolve_correspondent(sender)
            if match_info:
                reasons.append(f"Korrespondent-Match: {match_info}")
            else:
                uncertainty_reasons.append("Korrespondent neu/unbestätigt")

        proposal = self._build_proposal(
            raw_title=subject,
            ocr_text=ocr_result.text,
            char_count=ocr_result.char_count,
        )

        filename_stem, date_reason, date_found = self._compose_filename_stem(
            sender=sender,
            subject=proposal.title_sanitized,
            ocr_text=ocr_result.text,
        )
        if date_reason:
            reasons.append(date_reason)
        if self.cfg.title_include_extracted_date and not date_found:
            uncertainty_reasons.append("Kein Dokumentdatum erkannt")

        reasons.extend(proposal.reasons)

        if uncertainty_reasons:
            self._write_review(
                job,
                suggested_title=filename_stem,
                confidence=min(proposal.confidence, 0.45),
                reasons=[*reasons, *uncertainty_reasons],
                error=None,
                ocr_text=ocr_result.text,
            )
            return ProcessResult("review", None, True, "Unsichere Metadaten")

        if proposal.confidence < self.cfg.confidence_threshold_review:
            self._write_review(
                job,
                suggested_title=filename_stem,
                confidence=proposal.confidence,
                reasons=reasons,
                error=None,
                ocr_text=ocr_result.text,
            )
            return ProcessResult("review", None, True, "Niedrige Confidence")

        dest = self.cfg.paths.processed / f"{filename_stem}{path.suffix.lower()}"
        if dest.exists():
            self._write_review(
                job,
                suggested_title=filename_stem,
                confidence=proposal.confidence,
                reasons=[*reasons, "Namenskonflikt: manuelle Bestätigung nötig"],
                error=None,
                ocr_text=ocr_result.text,
            )
            return ProcessResult("review", None, True, "Namenskonflikt")

        final = self._move_and_record(
            job=job,
            proposed=proposal,
            destination=dest,
            final_title=filename_stem,
            final_reasons=reasons,
            ocr_text=ocr_result.text,
        )
        return ProcessResult("processed", final, False, None)

    def approve_review(self, job_id: str, title_override: str | None = None) -> tuple[bool, str]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Review-Eintrag nicht gefunden"

        src = Path(row["source_path"])
        if not src.exists():
            repaired = self._repair_source_path(row)
            if repaired is None:
                return False, "Quelldatei nicht vorhanden"
            src = repaired

        chosen = title_override.strip() if title_override else (row["suggested_title"] or "")
        chosen = sanitize_title(chosen, self.cfg.title_max_length)
        dest = self.cfg.paths.processed / f"{chosen}{row['source_ext']}"
        if dest.exists():
            return False, f"Datei existiert bereits: {dest.name}"

        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dest))
        self.store.upsert_document(
            job_id=job_id,
            file_hash=row["file_hash"],
            source_path=str(dest),
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=row["suggested_title"],
            final_title=chosen,
            final_path=str(dest),
            ocr_text=row["ocr_text"],
            confidence=row["confidence"],
            reasons=row["reasons"],
            status="processed",
            error=None,
        )
        corr = sender_from_title(chosen)
        if corr:
            self.store.learn_correspondent(corr)
        return True, f"Verschoben nach processed: {dest.name}"

    def reject_review(self, job_id: str, reason: str) -> tuple[bool, str]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Review-Eintrag nicht gefunden"

        src = Path(str(row["source_path"]))
        if not src.exists():
            repaired = self._repair_source_path(row)
            if repaired is not None:
                src = repaired

        dest = self.cfg.paths.rejected / str(row["source_name"])
        dest = self._unique_destination(self.cfg.paths.rejected, dest.name)
        final_source_path = str(row["source_path"])
        if src.exists() and src.is_file() and src.resolve() != dest.resolve():
            shutil.move(str(src), str(dest))
            final_source_path = str(dest)

        self.store.upsert_document(
            job_id=job_id,
            file_hash=row["file_hash"],
            source_path=final_source_path,
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=row["suggested_title"],
            final_title=None,
            final_path=None,
            ocr_text=row["ocr_text"],
            confidence=row["confidence"],
            reasons=row["reasons"],
            status="rejected",
            error=reason or "Abgelehnt",
        )
        return True, f"Nach rejected verschoben: {Path(final_source_path).name}"

    def delete_processed(self, job_id: str) -> tuple[bool, str]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Eintrag nicht gefunden"
        if str(row["status"]) != "processed":
            return False, "Nur verarbeitete Dokumente können gelöscht werden"

        src: Path | None = None
        final_path = str(row["final_path"] or "").strip()
        if final_path:
            p = Path(final_path)
            if p.exists() and p.is_file():
                src = p

        if src is None:
            candidate = Path(str(row["source_path"]))
            if candidate.exists() and candidate.is_file():
                src = candidate

        if src is not None:
            try:
                src.unlink()
            except OSError as e:
                return False, f"Löschen fehlgeschlagen: {e}"
            delete_msg = "Manuell gelöscht (Processed)"
            result_msg = f"Datei gelöscht: {src.name}"
        else:
            delete_msg = "Als gelöscht markiert (Datei nicht mehr vorhanden)"
            result_msg = "Datei war bereits nicht vorhanden; Eintrag als gelöscht markiert"

        self.store.upsert_document(
            job_id=job_id,
            file_hash=row["file_hash"],
            source_path=str(row["source_path"]),
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=row["suggested_title"],
            final_title=row["final_title"],
            final_path=None,
            ocr_text=row["ocr_text"],
            confidence=row["confidence"],
            reasons=row["reasons"],
            status="deleted",
            error=delete_msg,
        )
        return True, result_msg

    def retry_ocr(self, job_id: str) -> tuple[bool, str]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Eintrag nicht gefunden"
        src = Path(row["source_path"])
        if not src.exists():
            repaired = self._repair_source_path(row)
            if repaired is None:
                return False, "Quelldatei fehlt (auch nach Pfad-Reparatur)"
            src = repaired
        self.store.upsert_document(
            job_id=job_id,
            file_hash=row["file_hash"],
            source_path=str(src),
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=row["suggested_title"],
            final_title=None,
            final_path=None,
            ocr_text=None,
            confidence=row["confidence"],
            reasons=row["reasons"],
            status="retry_pending",
            error=None,
        )
        result = self.process_path(
            src,
            force=True,
            existing_job_id=job_id,
            existing_file_hash=row["file_hash"],
            ocr_mode="ultra",
        )
        if result.status in {"processed", "review"}:
            return True, f"Retry OCR (Ultra) abgeschlossen: {result.status}"
        return False, f"Retry OCR fehlgeschlagen: {result.error or result.status}"

    def retry_llm(self, job_id: str) -> tuple[bool, str, list[str]]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Eintrag nicht gefunden", []

        ocr_text = str(row["ocr_text"] or "").strip()
        if not ocr_text:
            src = Path(row["source_path"])
            if not src.exists():
                repaired = self._repair_source_path(row)
                if repaired is None:
                    return False, "Quelldatei fehlt (auch nach Pfad-Reparatur)", []
                src = repaired
            try:
                ocr_result = run_ocr(src, self.cfg.ocr_language, mode="normal")
            except OcrError as e:
                return False, f"Retry LLM konnte OCR nicht laden: {e}", []
            ocr_text = ocr_result.text
            self.store.upsert_document(
                job_id=job_id,
                file_hash=row["file_hash"],
                source_path=str(src),
                source_name=row["source_name"],
                source_ext=row["source_ext"],
                suggested_title=row["suggested_title"],
                final_title=row["final_title"],
                final_path=row["final_path"],
                ocr_text=ocr_text,
                confidence=row["confidence"],
                reasons=row["reasons"],
                status="review",
                error=None,
            )

        try:
            meta_candidates = generate_document_metadata_candidates(
                model=self.cfg.llm_model,
                ocr_text=ocr_text,
                count=3,
            )
        except LlmError as e:
            return False, f"Retry LLM fehlgeschlagen: {e}", []

        suggestions = self._build_filename_suggestions(ocr_text, meta_candidates)
        if not suggestions:
            return False, "Retry LLM lieferte keine Vorschläge", []

        self.set_review_suggested_title(job_id, suggestions[0], extra_reason="Neue LLM-Vorschläge erzeugt")
        return True, "LLM-Vorschläge erzeugt", suggestions

    def set_review_suggested_title(
        self,
        job_id: str,
        new_title: str,
        *,
        extra_reason: str | None = None,
    ) -> tuple[bool, str]:
        row = self.store.get_by_job_id(job_id)
        if row is None:
            return False, "Review-Eintrag nicht gefunden"

        title = sanitize_title(new_title, self.cfg.title_max_length)
        reasons = str(row["reasons"] or "")
        if extra_reason:
            reasons = (reasons + "; " + extra_reason).strip("; ")

        self.store.upsert_document(
            job_id=job_id,
            file_hash=row["file_hash"],
            source_path=row["source_path"],
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=title,
            final_title=None,
            final_path=None,
            ocr_text=row["ocr_text"],
            confidence=row["confidence"],
            reasons=reasons,
            status="review",
            error=None,
        )
        return True, "Vorschlag aktualisiert"

    def _build_filename_suggestions(
        self,
        ocr_text: str,
        meta_candidates: list[tuple[str, str]],
    ) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        heuristic_subjects = extract_subject_candidates(ocr_text)

        def add(sender_raw: str, subject_raw: str) -> None:
            sender = sanitize_component(sender_raw, max_length=36) if sender_raw else ""
            subject = sanitize_component(subject_raw, max_length=50) if subject_raw else ""
            if not sender:
                sender = extract_sender_candidate(ocr_text) or "Unbekannt"
            if sender != "Unbekannt":
                sender, _ = self.store.resolve_correspondent(sender)
            if not subject:
                subject = heuristic_subjects[0] if heuristic_subjects else (extract_subject_candidate(ocr_text) or "Dokument")

            title, _, _ = self._compose_filename_stem(
                sender=sender,
                subject=sanitize_title(subject, self.cfg.title_max_length),
                ocr_text=ocr_text,
            )
            key = title.lower()
            if key in seen:
                return
            seen.add(key)
            out.append(title)

        for sender_raw, subject_raw in meta_candidates:
            add(sender_raw, subject_raw)
            if len(out) >= 3:
                return out[:3]

        # Always add deterministic subject candidates as fallback/improvement.
        for hs in heuristic_subjects:
            add("", hs)
            if len(out) >= 3:
                return out[:3]

        return out[:3]

    def _extract_sender_subject(self, ocr_text: str) -> tuple[str, str, str]:
        source = "llm"
        llm_sender = ""
        llm_subject = ""
        try:
            llm_sender, llm_subject = generate_document_metadata(
                model=self.cfg.llm_model,
                ocr_text=ocr_text,
            )
        except LlmError:
            source = "heuristik"

        sender = sanitize_component(llm_sender, max_length=36) if llm_sender else ""
        subject = sanitize_component(llm_subject, max_length=50) if llm_subject else ""

        if not sender:
            sender = extract_sender_candidate(ocr_text) or "Unbekannt"
            source = "heuristik" if source != "llm" else "llm+heuristik"
        heuristic_subjects = extract_subject_candidates(ocr_text)
        if not subject:
            subject = heuristic_subjects[0] if heuristic_subjects else (extract_subject_candidate(ocr_text) or "Dokument")
            source = "heuristik" if source != "llm" else "llm+heuristik"
        elif subject.lower() in {"dokument", "unterlagen", "schreiben", "rechnung"} and heuristic_subjects:
            subject = heuristic_subjects[0]
            source = "llm+heuristik"

        return sender, subject, source

    def _build_proposal(self, *, raw_title: str, ocr_text: str, char_count: int) -> TitleProposal:
        reasons: list[str] = []
        score = 0.0

        if char_count >= 120:
            score += 0.35
            reasons.append("OCR-Text ausreichend lang")
        elif char_count >= 60:
            score += 0.2
            reasons.append("OCR-Text mittel")
        else:
            score += 0.05
            reasons.append("OCR-Text kurz")

        g_ratio = garbage_ratio(ocr_text)
        if g_ratio < 0.01:
            score += 0.25
            reasons.append("OCR-Qualität gut")
        elif g_ratio < 0.04:
            score += 0.15
            reasons.append("OCR-Qualität mittel")
        else:
            score -= 0.1
            reasons.append("Viele unlesbare Zeichen")

        title = sanitize_title(raw_title, self.cfg.title_max_length)
        if 6 <= len(title) <= self.cfg.title_max_length:
            score += 0.25
            reasons.append("Titel-Länge plausibel")
        else:
            score -= 0.1
            reasons.append("Titel-Länge unplausibel")

        lowered = title.lower()
        if any(bad in lowered for bad in ["titel", "dokument", "unbenannt"]):
            score -= 0.2
            reasons.append("Titel wirkt generisch")

        score = max(0.0, min(1.0, score))
        return TitleProposal(
            title_raw=raw_title,
            title_sanitized=title,
            confidence=score,
            reasons=reasons,
        )

    def _compose_filename_stem(
        self,
        *,
        sender: str,
        subject: str,
        ocr_text: str,
    ) -> tuple[str, str | None, bool]:
        parts: list[str] = []
        date_reason: str | None = None
        date_found = False

        if self.cfg.title_include_extracted_date:
            doc_date = extract_document_date(ocr_text)
            if doc_date:
                parts.append(doc_date)
                date_reason = f"Dokumentdatum erkannt: {doc_date}"
                date_found = True

        parts.append(sender)
        parts.append(subject)
        composed = sanitize_title("_".join(p for p in parts if p), self.cfg.title_max_length)
        return composed, date_reason, date_found

    def _write_error(self, job: ScanJob, error: str, ocr_text: str | None) -> None:
        dest = self._unique_destination(self.cfg.paths.error, job.source_path.name)
        try:
            if job.source_path.exists() and job.source_path.resolve() != dest.resolve():
                shutil.move(str(job.source_path), str(dest))
            source_path = str(dest)
        except Exception:
            source_path = str(job.source_path)

        self.store.upsert_document(
            job_id=job.id,
            file_hash=job.file_hash,
            source_path=source_path,
            source_name=job.source_path.name,
            source_ext=job.source_path.suffix.lower(),
            suggested_title=None,
            final_title=None,
            final_path=None,
            ocr_text=ocr_text,
            confidence=0.0,
            reasons="",
            status="error",
            error=error,
        )

    def _write_review(
        self,
        job: ScanJob,
        *,
        suggested_title: str,
        confidence: float,
        reasons: list[str],
        error: str | None,
        ocr_text: str | None,
    ) -> None:
        dest = self._unique_destination(self.cfg.paths.review, job.source_path.name)
        if job.source_path.exists() and job.source_path.resolve() != dest.resolve():
            shutil.move(str(job.source_path), str(dest))

        self.store.upsert_document(
            job_id=job.id,
            file_hash=job.file_hash,
            source_path=str(dest),
            source_name=job.source_path.name,
            source_ext=job.source_path.suffix.lower(),
            suggested_title=suggested_title,
            final_title=None,
            final_path=None,
            ocr_text=ocr_text,
            confidence=confidence,
            reasons="; ".join(reasons),
            status="review",
            error=error,
        )

    def _move_and_record(
        self,
        *,
        job: ScanJob,
        proposed: TitleProposal,
        destination: Path,
        final_title: str,
        final_reasons: list[str],
        ocr_text: str | None,
    ) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(job.source_path), str(destination))
        self.store.upsert_document(
            job_id=job.id,
            file_hash=job.file_hash,
            source_path=str(destination),
            source_name=job.source_path.name,
            source_ext=job.source_path.suffix.lower(),
            suggested_title=final_title,
            final_title=final_title,
            final_path=str(destination),
            ocr_text=ocr_text,
            confidence=proposed.confidence,
            reasons="; ".join(final_reasons),
            status="processed",
            error=None,
        )
        corr = sender_from_title(final_title)
        if corr:
            self.store.learn_correspondent(corr)
        return destination

    def _unique_destination(self, folder: Path, filename: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        candidate = folder / filename
        if not candidate.exists():
            return candidate
        stem = Path(filename).stem
        suffix = Path(filename).suffix
        i = 1
        while True:
            candidate = folder / f"{stem}_{i:02d}{suffix}"
            if not candidate.exists():
                return candidate
            i += 1

    def _repair_source_path(self, row: object) -> Path | None:
        raw_path = str(row["source_path"])
        source_name = str(row["source_name"])
        source_ext = str(row["source_ext"])
        file_hash = str(row["file_hash"])
        original = Path(raw_path)

        latest = self.store.get_latest_by_hash(file_hash)
        if latest is not None:
            latest_path = Path(str(latest["source_path"]))
            if latest_path.exists() and latest_path.is_file():
                return latest_path

        candidates: list[Path] = []
        candidates.append(self.cfg.paths.review / original.name)
        candidates.append(self.cfg.paths.error / original.name)
        candidates.append(self.cfg.paths.inbox / original.name)
        candidates.append(self.cfg.paths.processed / original.name)
        candidates.append(self.cfg.paths.rejected / original.name)

        if "/Dokumenttitel/" in raw_path:
            candidates.append(Path(raw_path.replace("/Dokumenttitel/", "/Titelradar/")))

        if source_name:
            for folder in (
                self.cfg.paths.review,
                self.cfg.paths.error,
                self.cfg.paths.inbox,
                self.cfg.paths.processed,
                self.cfg.paths.rejected,
            ):
                candidates.append(folder / source_name)
                if source_ext:
                    stem = Path(source_name).stem
                    suffix = source_ext
                    for i in range(1, 100):
                        candidates.append(folder / f"{stem}_{i:02d}{suffix}")

        seen: set[Path] = set()
        for c in candidates:
            if c in seen:
                continue
            seen.add(c)
            if c.exists() and c.is_file():
                self._persist_repaired_source_path(row, c)
                return c

        matched = self._find_by_hash_in_runtime(file_hash)
        if matched is not None:
            self._persist_repaired_source_path(row, matched)
            return matched

        return None

    def _persist_repaired_source_path(self, row: object, repaired: Path) -> None:
        self.store.upsert_document(
            job_id=row["job_id"],
            file_hash=row["file_hash"],
            source_path=str(repaired),
            source_name=row["source_name"],
            source_ext=row["source_ext"],
            suggested_title=row["suggested_title"],
            final_title=row["final_title"],
            final_path=row["final_path"],
            ocr_text=row["ocr_text"],
            confidence=row["confidence"],
            reasons=row["reasons"],
            status=row["status"],
            error=row["error"],
        )

    def _find_by_hash_in_runtime(self, target_hash: str) -> Path | None:
        for folder in (
            self.cfg.paths.review,
            self.cfg.paths.error,
            self.cfg.paths.inbox,
            self.cfg.paths.processed,
            self.cfg.paths.rejected,
        ):
            if not folder.exists():
                continue
            for path in folder.iterdir():
                if not path.is_file() or not ext_supported(path):
                    continue
                try:
                    if file_sha256(path) == target_hash:
                        return path
                except OSError:
                    continue
        return None
