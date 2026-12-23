"""Runs the scoring in the background, so that it goes on when the user opens another page."""
from __future__ import annotations

import logging
import threading
from pathlib import Path

import streamlit as st

from incident_rag.synth.evaluate import Inputs, evaluate

LOG = logging.getLogger(__name__)


class ScoringRun:
    """At most one run at a time in the whole app, because every ticket costs money."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.total = self.done = 0
        self.errors: list[str] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self.running and self._stop.is_set()

    def start(self, resolver, x: Inputs, out: Path, todo: int) -> bool:
        """False if a run is already going on."""
        with self._lock:
            if self.running:
                return False
            self._stop.clear()
            self.total, self.done, self.errors = todo, 0, []
            self._thread = threading.Thread(target=self._run, args=(resolver, x, out), daemon=True, name="scoring")
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()

    def _progress(self, row: dict) -> None:
        self.done += 1
        if "error" in row:
            self.errors.append(f"{row['seed_id']}: {row['error']}")

    def _run(self, resolver, x: Inputs, out: Path) -> None:
        try:
            evaluate(resolver, x.test, x.truth, x.labels, x.to_seed, out, self._progress, self._stop.is_set)
        except Exception as e:  # shown on the page
            LOG.exception("The scoring failed")
            self.errors.append(str(e))


@st.cache_resource
def get_scoring() -> ScoringRun:
    return ScoringRun()
