from __future__ import annotations

import argparse
from pathlib import Path
import queue
import shutil

from .config import ensure_runtime_dirs, load_config
from .pipeline import ScanPipeline
from .storage import AuditStore
from .watcher import InboxWatcher


def dependency_check() -> list[str]:
    missing: list[str] = []
    for cmd in ["ocrmypdf", "tesseract"]:
        if shutil.which(cmd) is None:
            missing.append(cmd)
    # Ollama wird via lokalen HTTP-Endpunkt genutzt; CLI optional.
    if shutil.which("ollama") is None:
        missing.append("ollama (CLI optional, aber ollama service muss laufen)")
    return missing


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Titelradar")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("/Users/samutze/Titelradar/config.toml"),
        help="Pfad zur config.toml",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Nur lokale Abhängigkeiten prüfen und beenden",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config(args.config)

    if args.check:
        missing = dependency_check()
        if missing:
            print("Fehlende Tools:")
            for m in missing:
                print(f"- {m}")
            raise SystemExit(1)
        print("OK: Alle benötigten Tools gefunden.")
        raise SystemExit(0)

    ensure_runtime_dirs(cfg)
    event_queue: "queue.Queue[str]" = queue.Queue()

    import tkinter as tk
    from .gui import AppGUI

    store = AuditStore(cfg.paths.db_path)
    pipeline = ScanPipeline(cfg, store)
    watcher = InboxWatcher(cfg, pipeline, event_queue)

    root = tk.Tk()
    gui = AppGUI(root, cfg, store, pipeline, event_queue)
    watcher.start()

    def _on_close() -> None:
        watcher.stop()
        store.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", _on_close)
    gui.status_var.set("Watcher aktiv. Lege Dateien in den inbox-Ordner.")
    root.mainloop()


if __name__ == "__main__":
    main()
