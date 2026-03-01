from __future__ import annotations

from pathlib import Path
from threading import Event, Thread
import queue
import time

from .config import AppConfig
from .pipeline import ScanPipeline
from .utils import ext_supported


class InboxWatcher:
    def __init__(
        self,
        cfg: AppConfig,
        pipeline: ScanPipeline,
        event_queue: "queue.Queue[str]",
    ) -> None:
        self.cfg = cfg
        self.pipeline = pipeline
        self.event_queue = event_queue
        self.stop_event = Event()
        self.thread: Thread | None = None
        self._known_sizes: dict[Path, tuple[int, int]] = {}

    def start(self) -> None:
        self.thread = Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=2)

    def _run(self) -> None:
        while not self.stop_event.is_set():
            self._scan_once()
            self.stop_event.wait(self.cfg.poll_interval_seconds)

    def _scan_once(self) -> None:
        for path in self.cfg.paths.inbox.iterdir():
            if not path.is_file() or not ext_supported(path):
                continue

            stable = self._is_stable(path)
            if not stable:
                continue

            result = self.pipeline.process_path(path)
            msg = f"{path.name} -> {result.status}"
            if result.error:
                msg = f"{msg} ({result.error})"
            self.event_queue.put(msg)

    def _is_stable(self, path: Path) -> bool:
        size = path.stat().st_size
        prev_size, stable_count = self._known_sizes.get(path, (-1, 0))
        if size == prev_size:
            stable_count += 1
        else:
            stable_count = 0
        self._known_sizes[path] = (size, stable_count)

        if stable_count >= self.cfg.stable_checks:
            time.sleep(self.cfg.stable_wait_seconds)
            return True
        return False
