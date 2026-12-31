"""
The process of the hot strip mill, kept in a file so that a restart continues it.

The state also holds the constants of the HMI's models. It is therefore only used again with
the same HMI version; after a model change the mill starts a new campaign.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("uvicorn.error")

SAVE_EVERY_SEC = 10.0


class MillState:
    """The last state an HMI copy sent. Kept in memory only without a path."""

    def __init__(self, path: Path | None = None, model: str = "") -> None:
        self.path = path
        self.model = model
        self.state: dict[str, Any] | None = None
        self._saved = True
        self._saved_at = 0.0
        if path and path.exists():
            self._load(path)

    def _load(self, path: Path) -> None:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if saved["model"] != self.model:
                logger.info("The mill HMI has changed since the last run; starting a new campaign")
            elif not isinstance(saved["state"], dict):
                raise ValueError("state is not an object")
            else:
                self.state = saved["state"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Could not read %s (%r); starting a new campaign", path, exc)

    def update(self, state: dict[str, Any], now: bool = False) -> None:
        self.state = state
        self._saved = False
        if now or time.monotonic() - self._saved_at >= SAVE_EVERY_SEC:
            self.save()

    def save(self) -> None:
        if self.path is None or self._saved or self.state is None:
            return
        self._saved_at = time.monotonic()
        # Write a new file first, so a crash or power cut cannot leave half a state.
        temporary = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as file:
                json.dump({"model": self.model, "state": self.state}, file)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.path)
            self._saved = True
        except OSError:
            logger.exception("Could not save the mill's state; a restart would begin a new campaign")

    def discard(self) -> None:
        """Forget the state. The file is kept aside until the next time."""
        self.state = None
        self._saved = True
        if self.path and self.path.exists():
            try:
                self.path.replace(self.path.with_suffix(".old.json"))
            except OSError:
                logger.exception("Could not set the mill's saved state aside")
