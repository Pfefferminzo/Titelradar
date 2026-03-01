from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from .models import OcrResult
from .utils import garbage_ratio


class OcrError(RuntimeError):
    pass


def run_ocr(path: Path, language: str, *, mode: str = "normal") -> OcrResult:
    start = time.perf_counter()
    ext = path.suffix.lower()
    if ext == ".pdf":
        text, pages = _ocr_pdf(path, language, mode=mode)
    elif ext in {".jpg", ".jpeg", ".png"}:
        text, pages = _ocr_image(path, language, mode=mode)
    else:
        raise OcrError(f"Nicht unterstütztes Format: {ext}")

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    cleaned = text.strip()
    return OcrResult(
        text=cleaned,
        char_count=len(cleaned),
        page_count=pages,
        ocr_ms=elapsed_ms,
    )


def _ocr_pdf(path: Path, language: str, *, mode: str) -> tuple[str, int]:
    variants: list[list[str]] = [["--force-ocr"]]

    if mode in {"aggressive", "ultra"}:
        variants.extend(
            [
                ["--force-ocr", "--rotate-pages", "--deskew"],
                ["--force-ocr", "--rotate-pages", "--deskew", "--clean", "--remove-background"],
            ]
        )

    if mode == "ultra":
        variants.extend(
            [
                [
                    "--force-ocr",
                    "--rotate-pages",
                    "--deskew",
                    "--clean",
                    "--remove-background",
                    "--oversample",
                    "400",
                    "--optimize",
                    "0",
                ],
                [
                    "--force-ocr",
                    "--rotate-pages",
                    "--deskew",
                    "--clean-final",
                    "--remove-background",
                    "--oversample",
                    "600",
                    "--optimize",
                    "0",
                ],
            ]
        )

    best_text = ""
    best_pages = 1
    best_score = float("-inf")
    errors: list[str] = []

    for extra in variants:
        with tempfile.TemporaryDirectory(prefix="titelradar-") as tmp:
            sidecar = Path(tmp) / "ocr.txt"
            out_pdf = Path(tmp) / "ocr.pdf"
            cmd = [
                "ocrmypdf",
                *extra,
                "-l",
                language,
                "--sidecar",
                str(sidecar),
                str(path),
                str(out_pdf),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                errors.append((proc.stderr or proc.stdout or "ocrmypdf Fehler").strip())
                continue
            text = sidecar.read_text(encoding="utf-8", errors="ignore") if sidecar.exists() else ""
            pages = max(text.count("\f") + 1, 1) if text else 1
            score = _ocr_quality_score(text)
            if score > best_score:
                best_score = score
                best_text = text
                best_pages = pages

    if best_score == float("-inf"):
        raise OcrError(errors[-1] if errors else "ocrmypdf Fehler")
    return best_text, best_pages


def _ocr_image(path: Path, language: str, *, mode: str) -> tuple[str, int]:
    base_variants: list[list[str]] = [["--psm", "3"]]
    if mode in {"aggressive", "ultra"}:
        base_variants.extend(
            [
                ["--oem", "1", "--psm", "6"],
                ["--oem", "1", "--psm", "11"],
            ]
        )
    if mode == "ultra":
        base_variants.extend(
            [
                ["--oem", "1", "--psm", "4"],
                ["--oem", "1", "--psm", "12"],
            ]
        )

    best_text = ""
    best_score = float("-inf")
    errors: list[str] = []

    with tempfile.TemporaryDirectory(prefix="titelradar-img-") as tmp:
        candidates = [path]
        if mode == "ultra" and shutil.which("magick"):
            preprocess_targets = [
                (
                    [
                        "magick",
                        str(path),
                        "-colorspace",
                        "Gray",
                        "-auto-level",
                        "-sharpen",
                        "0x1.1",
                        str(Path(tmp) / "prep1.png"),
                    ],
                    Path(tmp) / "prep1.png",
                ),
                (
                    [
                        "magick",
                        str(path),
                        "-colorspace",
                        "Gray",
                        "-contrast-stretch",
                        "1%x1%",
                        "-deskew",
                        "40%",
                        str(Path(tmp) / "prep2.png"),
                    ],
                    Path(tmp) / "prep2.png",
                ),
            ]
            for cmd, out in preprocess_targets:
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode == 0 and out.exists():
                    candidates.append(out)

        for img in candidates:
            for extra in base_variants:
                cmd = ["tesseract", str(img), "stdout", "-l", language, *extra]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0:
                    errors.append((proc.stderr or proc.stdout or "tesseract Fehler").strip())
                    continue
                text = proc.stdout or ""
                score = _ocr_quality_score(text)
                if score > best_score:
                    best_score = score
                    best_text = text

    if best_score == float("-inf"):
        raise OcrError(errors[-1] if errors else "tesseract Fehler")
    return best_text, 1


def _ocr_quality_score(text: str) -> float:
    t = (text or "").strip()
    if not t:
        return -1.0
    chars = len(t)
    g = garbage_ratio(t)
    words = len(t.split())
    return chars * 0.01 + words * 0.2 - g * 20.0
