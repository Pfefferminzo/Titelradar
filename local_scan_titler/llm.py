from __future__ import annotations

import json
import re
import urllib.error
import urllib.request


class LlmError(RuntimeError):
    pass


def _call_ollama(
    *,
    model: str,
    prompt: str,
    timeout: float = 60.0,
    temperature: float = 0.1,
) -> str:
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": temperature},
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.URLError as e:
        raise LlmError(f"Ollama nicht erreichbar: {e}") from e

    obj = json.loads(body)
    text = (obj.get("response") or "").strip()
    if not text:
        raise LlmError("Leere Antwort vom LLM")
    return text


def _build_metadata_prompt(ocr_text: str) -> str:
    excerpt = ocr_text[:7000]
    return (
        "Analysiere den OCR-Text und antworte nur mit einem JSON-Objekt. "
        "Ziel: Dateiname als Absender + kurzer Betreff. "
        "Format exakt: {\"sender\":\"...\",\"subject\":\"...\"}. "
        "Keine Markdown-Formatierung, keine Erklärungen. "
        "sender: Firma/Person, die das Dokument schickt. "
        "subject: kurzer Dokumentkern (z. B. Rechnung 2026-123 Stromabschlag). "
        "Beide Felder auf Deutsch, prägnant, ohne Anführungszeichen im Inhalt.\n\n"
        f"OCR-TEXT:\n{excerpt}"
    )


def generate_document_metadata(
    *, model: str, ocr_text: str, timeout: float = 60.0
) -> tuple[str, str]:
    prompt = _build_metadata_prompt(ocr_text)
    raw = _call_ollama(model=model, prompt=prompt, timeout=timeout, temperature=0.1)
    try:
        parsed = _parse_metadata_json(raw)
    except Exception as e:  # noqa: BLE001
        raise LlmError(f"LLM-Metadaten konnten nicht gelesen werden: {e}") from e

    sender = (parsed.get("sender") or "").strip()
    subject = (parsed.get("subject") or "").strip()
    if not sender and not subject:
        raise LlmError("LLM lieferte keine verwertbaren Metadaten")
    return sender, subject


def generate_document_metadata_candidates(
    *, model: str, ocr_text: str, timeout: float = 60.0, count: int = 3
) -> list[tuple[str, str]]:
    prompt = _build_metadata_prompt(ocr_text)
    temperatures = [0.1, 0.35, 0.6, 0.8]
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for temp in temperatures:
        try:
            raw = _call_ollama(
                model=model,
                prompt=prompt,
                timeout=timeout,
                temperature=temp,
            )
            parsed = _parse_metadata_json(raw)
            sender = (parsed.get("sender") or "").strip()
            subject = (parsed.get("subject") or "").strip()
            if not sender and not subject:
                continue
            key = (sender.lower(), subject.lower())
            if key in seen:
                continue
            seen.add(key)
            out.append((sender, subject))
            if len(out) >= count:
                break
        except Exception:
            continue

    if not out:
        raise LlmError("Keine LLM-Kandidaten erzeugt")
    return out


def _parse_metadata_json(raw: str) -> dict[str, str]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()

    match = re.search(r"\{[\s\S]*\}", text)
    blob = match.group(0) if match else text
    obj = json.loads(blob)
    if not isinstance(obj, dict):
        raise ValueError("JSON root ist kein Objekt")
    return {
        "sender": str(obj.get("sender", "")),
        "subject": str(obj.get("subject", "")),
    }
