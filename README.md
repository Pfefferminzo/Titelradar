# Titelradar

Lokales macOS-Tool, das Scan-Dateien aus einem `inbox`-Ordner verarbeitet:
- OCR mit `ocrmypdf` (PDF) bzw. `tesseract` (JPG/PNG)
- lokales LLM mit `ollama`
- automatische Umbenennung bei hoher Sicherheit
- Review-Queue bei niedriger Sicherheit oder Namenskonflikten
- SQLite-Audit-Log
- kleine Tkinter-GUI

## Voraussetzungen (lokal)

```bash
brew install tesseract ocrmypdf ollama
ollama pull qwen2.5:7b-instruct
```

Python:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
# optional für eventbasierten Watcher statt Polling
pip install watchdog
```

## Start

```bash
titelradar --config /Users/samutze/Titelradar/config.toml
```

Beim ersten Start wird unter `base_dir` die Struktur erzeugt:
- `inbox`
- `processed`
- `review`
- `error`
- `audit.db`

## Bedienung

- Lege `PDF/JPG/PNG` in `inbox`.
- Der Watcher verarbeitet neue, stabile Dateien automatisch.
- In der GUI kannst du Review-Fälle freigeben, bearbeiten oder ablehnen.
- Bei Namenskollision erfolgt manuelle Eingabe eines neuen Titels.

## Health Check

```bash
titelradar --config /Users/samutze/Titelradar/config.toml --check
```

Prüft lokale Abhängigkeiten (`ollama`, `ocrmypdf`, `tesseract`).
