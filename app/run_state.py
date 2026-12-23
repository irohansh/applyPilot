"""Progress of the current filler run, shared between the browser worker
(stage 3) and the dashboard, which polls /api/run."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone

# idle → running ⇄ paused → review → applied | stopped | error
PHASES = ("idle", "running", "paused", "review", "applied", "stopped", "error")


@dataclass
class RunState:
    phase: str = "idle"
    url: str = ""
    resume: str = ""
    application_id: int | None = None
    page: int = 0
    pause_reason: str = ""      # why we stopped and need the user
    events: list[dict] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def log(self, message: str, level: str = "info") -> None:
        with self._lock:
            self.events.append({
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "level": level,
                "message": message,
            })
            del self.events[:-200]

    def set(self, **changes) -> None:
        with self._lock:
            for k, v in changes.items():
                if k not in self.__dataclass_fields__ or k.startswith("_"):
                    raise AttributeError(k)
                setattr(self, k, v)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "phase": self.phase,
                "url": self.url,
                "resume": self.resume,
                "application_id": self.application_id,
                "page": self.page,
                "pause_reason": self.pause_reason,
                "events": list(self.events[-50:]),
            }
