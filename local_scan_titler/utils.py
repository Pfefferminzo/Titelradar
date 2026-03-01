from __future__ import annotations

from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path
import re
import unicodedata


_MONTHS_DE = {
    "januar": 1,
    "jan": 1,
    "februar": 2,
    "feb": 2,
    "maerz": 3,
    "märz": 3,
    "mrz": 3,
    "april": 4,
    "apr": 4,
    "mai": 5,
    "juni": 6,
    "jun": 6,
    "juli": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "oktober": 10,
    "okt": 10,
    "november": 11,
    "nov": 11,
    "dezember": 12,
    "dez": 12,
}


def file_sha256(path: Path) -> str:
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_title(raw: str, max_length: int = 80) -> str:
    text = unicodedata.normalize("NFKC", raw).strip()
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    text = re.sub(r"[\\/:*?\"<>|]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" ._")
    if not text:
        text = "Unbenanntes Dokument"
    if len(text) > max_length:
        text = text[:max_length].rstrip(" ._")
    return text or "Unbenanntes Dokument"


def sanitize_component(raw: str, max_length: int) -> str:
    text = sanitize_title(raw, max_length=max_length)
    return text.replace("_", " ")


def normalize_correspondent_key(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.lower()
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s


def sender_from_title(title: str) -> str | None:
    parts = [p for p in (title or "").split("_") if p]
    if not parts:
        return None
    if len(parts) >= 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[0]):
        return parts[1]
    if len(parts) >= 2:
        return parts[0]
    return None


def garbage_ratio(text: str) -> float:
    if not text:
        return 1.0
    bad = 0
    for ch in text:
        if ch in "\n\r\t":
            continue
        if not ch.isprintable():
            bad += 1
    return bad / max(len(text), 1)


def ext_supported(path: Path) -> bool:
    return path.suffix.lower() in {".pdf", ".jpg", ".jpeg", ".png"}


def extract_document_date(text: str) -> str | None:
    if not text:
        return None

    today = date.today()
    keywords = ("datum", "beleg", "rechnung", "invoice", "leistungsdatum", "vom")
    candidates: list[tuple[float, date, int]] = []

    for m in re.finditer(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})\b", text):
        d = int(m.group(1))
        mo = int(m.group(2))
        y = int(m.group(3))
        if y < 100:
            y = 2000 + y if y < 70 else 1900 + y
        dt = _safe_date(y, mo, d, today)
        if not dt:
            continue
        score = 1.0
        if m.group(0).count(".") >= 1:
            score += 0.3
        score += _keyword_bonus(text, m.start(), m.end(), keywords)
        score += _temporal_bonus(dt, today)
        candidates.append((score, dt, m.start()))

    for m in re.finditer(r"\b(\d{4})[\-/](\d{1,2})[\-/](\d{1,2})\b", text):
        y = int(m.group(1))
        mo = int(m.group(2))
        d = int(m.group(3))
        dt = _safe_date(y, mo, d, today)
        if not dt:
            continue
        score = 0.9
        score += _keyword_bonus(text, m.start(), m.end(), keywords)
        score += _temporal_bonus(dt, today)
        candidates.append((score, dt, m.start()))

    month_re = "|".join(sorted(_MONTHS_DE.keys(), key=len, reverse=True))
    pattern = rf"\b(\d{{1,2}})\.?\s+({month_re})\s+(\d{{2,4}})\b"
    for m in re.finditer(pattern, text, flags=re.IGNORECASE):
        d = int(m.group(1))
        month_raw = m.group(2).lower()
        mo = _MONTHS_DE.get(month_raw)
        y = int(m.group(3))
        if y < 100:
            y = 2000 + y if y < 70 else 1900 + y
        if not mo:
            continue
        dt = _safe_date(y, mo, d, today)
        if not dt:
            continue
        score = 1.1
        score += _keyword_bonus(text, m.start(), m.end(), keywords)
        score += _temporal_bonus(dt, today)
        candidates.append((score, dt, m.start()))

    if not candidates:
        return None

    candidates.sort(key=lambda c: (-c[0], abs((today - c[1]).days), c[2]))
    return candidates[0][1].isoformat()


def extract_sender_candidate(text: str) -> str | None:
    if not text:
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    labeled_patterns = [
        r"^(?:von|from|absender|firma)\s*[:\-]\s*(.{2,80})$",
        r"^rechnung\s+von\s+(.{2,80})$",
    ]
    for ln in lines[:40]:
        for pat in labeled_patterns:
            m = re.match(pat, ln, flags=re.IGNORECASE)
            if m:
                return _cleanup_sender(m.group(1))

    company_keywords = (
        "gmbh", "ag", "ug", "kg", "gbr", "e.k", "e.v", "inc", "ltd", "bank", "versicherung"
    )
    for ln in lines[:25]:
        l = ln.lower()
        if any(k in l for k in company_keywords) and _looks_like_sender_line(ln):
            return _cleanup_sender(ln)

    for ln in lines[:15]:
        if _looks_like_sender_line(ln):
            return _cleanup_sender(ln)
    return None


def extract_subject_candidate(text: str) -> str | None:
    cands = extract_subject_candidates(text)
    return cands[0] if cands else None


def extract_subject_candidates(text: str) -> list[str]:
    if not text:
        return []

    out: list[str] = []
    seen: set[str] = set()

    def add(s: str) -> None:
        clean = sanitize_component(s, max_length=52)
        key = clean.lower()
        if not clean or key in seen:
            return
        seen.add(key)
        out.append(clean)

    ltext = text.lower()
    doc_type = _detect_doc_type(ltext)
    ref = _extract_reference(text)
    period = _extract_period(text)

    if doc_type and ref and period:
        add(f"{doc_type} {ref} {period}")
    if doc_type and ref:
        add(f"{doc_type} {ref}")
    if doc_type and period:
        add(f"{doc_type} {period}")
    if doc_type:
        add(doc_type)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    subject_keywords = (
        "rechnung", "mahnung", "angebot", "auftrag", "bestellung", "vertrag", "kontoauszug", "beleg", "quittung", "lohnabrechnung"
    )
    for ln in lines[:50]:
        l = ln.lower()
        if any(k in l for k in subject_keywords):
            add(ln)

    for ln in lines[:35]:
        if len(re.sub(r"[^A-Za-zÄÖÜäöüß]", "", ln)) >= 8 and not re.search(r"@|www\.|\biban\b|\bbic\b", ln.lower()):
            add(ln)

    return out[:5]


def _detect_doc_type(ltext: str) -> str | None:
    if "mahnung" in ltext:
        return "Mahnung"
    if "gutschrift" in ltext:
        return "Gutschrift"
    if "angebot" in ltext:
        return "Angebot"
    if "vertrag" in ltext:
        return "Vertrag"
    if "abschlag" in ltext:
        return "Abschlag"
    if "kontoauszug" in ltext:
        return "Kontoauszug"
    if "rechnung" in ltext or "invoice" in ltext:
        return "Rechnung"
    if "beleg" in ltext or "quittung" in ltext:
        return "Beleg"
    return None


def _extract_reference(text: str) -> str | None:
    pats = [
        r"(?:Rechnungs?-?Nr\.?|Rechnung\s*Nr\.?|Invoice\s*No\.?|Belegnummer|Vertragskonto|Kundennummer|Konto)\s*[:#]?\s*([A-Z0-9][A-Z0-9\-/.]{3,})",
        r"\b([A-Z]{1,4}-\d{3,}[A-Z0-9\-/]*)\b",
        r"\b(\d{5,}[A-Z0-9\-/]*)\b",
    ]
    for pat in pats:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            ref = m.group(1).strip(" .,:;)")
            ref = re.sub(r"\s+", "", ref)
            if len(ref) >= 4:
                return ref
    return None


def _extract_period(text: str) -> str | None:
    month_re = "|".join(sorted(_MONTHS_DE.keys(), key=len, reverse=True))
    m = re.search(rf"\b({month_re})\s+(20\d{{2}})\b", text, flags=re.IGNORECASE)
    if m:
        month = m.group(1)
        year = m.group(2)
        return f"{month.capitalize()} {year}"

    m2 = re.search(r"\b(20\d{2})[\-/](0[1-9]|1[0-2])\b", text)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}"
    return None


def _looks_like_sender_line(line: str) -> bool:
    if len(line) < 3 or len(line) > 80:
        return False
    if re.search(r"@|www\.|\biban\b|\bbic\b|\bust\b", line.lower()):
        return False
    letters = len(re.findall(r"[A-Za-zÄÖÜäöüß]", line))
    digits = len(re.findall(r"\d", line))
    return letters >= 4 and digits <= 8


def _cleanup_sender(line: str) -> str:
    s = re.sub(r"\s+", " ", line).strip(" .,_-")
    return sanitize_component(s, max_length=36)


def _safe_date(year: int, month: int, day: int, today: date) -> date | None:
    if year < 1990 or year > today.year + 1:
        return None
    try:
        dt = date(year, month, day)
    except ValueError:
        return None
    if dt > today + timedelta(days=370):
        return None
    return dt


def _keyword_bonus(text: str, start: int, end: int, keywords: tuple[str, ...]) -> float:
    window = text[max(0, start - 28) : min(len(text), end + 28)].lower()
    if any(k in window for k in keywords):
        return 1.0
    return 0.0


def _temporal_bonus(dt: date, today: date) -> float:
    diff = (today - dt).days
    if diff < -30:
        return -0.6
    if abs(diff) <= 365 * 2:
        return 0.25
    return 0.0
