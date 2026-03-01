import unittest

from local_scan_titler.utils import (
    extract_document_date,
    extract_sender_candidate,
    extract_subject_candidate,
    extract_subject_candidates,
    garbage_ratio,
    normalize_correspondent_key,
    sanitize_title,
    sender_from_title,
)


class UtilsTests(unittest.TestCase):
    def test_sanitize_title_removes_forbidden_chars(self) -> None:
        raw = 'Rechnung: ACME/2026?*"'
        out = sanitize_title(raw, max_length=80)
        self.assertNotIn("/", out)
        self.assertNotIn(":", out)
        self.assertNotIn("?", out)
        self.assertTrue(out.startswith("Rechnung"))

    def test_sanitize_title_fallback(self) -> None:
        self.assertEqual(sanitize_title("   "), "Unbenanntes Dokument")

    def test_garbage_ratio_nonprintable(self) -> None:
        text = "Hallo\x00\x01Welt"
        self.assertGreater(garbage_ratio(text), 0.0)

    def test_extract_document_date_numeric(self) -> None:
        text = "Rechnungsdatum: 28.02.2026\nFälligkeit: 15.03.2026"
        self.assertEqual(extract_document_date(text), "2026-02-28")

    def test_extract_document_date_iso(self) -> None:
        text = "Invoice date 2025-12-11, customer XYZ"
        self.assertEqual(extract_document_date(text), "2025-12-11")

    def test_extract_document_date_with_month_name(self) -> None:
        text = "Belegdatum 3 März 2024\nPositionen ..."
        self.assertEqual(extract_document_date(text), "2024-03-03")

    def test_extract_sender_candidate(self) -> None:
        text = "Von: Stadtwerke Musterstadt GmbH\nRechnung 2026-123"
        self.assertEqual(extract_sender_candidate(text), "Stadtwerke Musterstadt GmbH")

    def test_extract_subject_candidate(self) -> None:
        text = "Stadtwerke Musterstadt GmbH\nRechnung 2026-123 Stromabschlag Februar"
        cand = extract_subject_candidate(text) or ""
        self.assertTrue("Rechnung" in cand or "Abschlag" in cand)

    def test_normalize_correspondent_key(self) -> None:
        self.assertEqual(normalize_correspondent_key("Müller & Söhne GmbH"), "mullersohnegmbh")

    def test_sender_from_title(self) -> None:
        self.assertEqual(
            sender_from_title("2026-02-28_Stadtwerke Musterstadt_Rechnung 123"),
            "Stadtwerke Musterstadt",
        )

    def test_extract_subject_candidates_structured(self) -> None:
        text = (
            "Rechnung Nr: 2026-99871\n"
            "Leistungszeitraum Februar 2026\n"
            "Vielen Dank"
        )
        cands = extract_subject_candidates(text)
        self.assertTrue(len(cands) >= 1)
        self.assertIn("Rechnung", cands[0])


if __name__ == "__main__":
    unittest.main()
