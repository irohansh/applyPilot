"""Progress of the current filler run, shared between the browser worker and
the dashboard, which polls /api/run."""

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
    application_id: str | None = None
    company: str = ""
    role: str = ""
    page: int = 0
    pause_reason: str = ""      # why we need the user (paused / review / error)
    pause_id: int = 0           # bumps on every new pause, so the UI knows to redraw inputs
    attention: list[dict] = field(default_factory=list)   # fields that need the user
    events: list[dict] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def log(self, message: str, level: str = "info") -> None:
        with self._lock:
            self.events.append({
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "level": level,
                "message": message,
            })
            del self.events[:-300]

    def set(self, **changes) -> None:
        with self._lock:
            for k, v in changes.items():
                if k not in self.__dataclass_fields__ or k.startswith("_"):
                    raise AttributeError(k)
                if k == "phase" and v not in PHASES:
                    raise ValueError(v)
                setattr(self, k, v)

    def pause(self, phase: str, reason: str, attention: list[dict] | None = None) -> None:
        with self._lock:
            self.phase = phase
            self.pause_reason = reason
            self.attention = attention or []
            self.pause_id += 1

    def reset(self, **fields) -> None:
        with self._lock:
            pid = self.pause_id
            for name, f in self.__dataclass_fields__.items():
                if name.startswith("_"):
                    continue
                setattr(self, name, f.default_factory() if callable(f.default_factory) else f.default)
            self.pause_id = pid + 1
            for k, v in fields.items():
                setattr(self, k, v)

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "phase": self.phase,
                "url": self.url,
                "resume": self.resume,
                "application_id": self.application_id,
                "company": self.company,
                "role": self.role,
                "page": self.page,
                "pause_reason": self.pause_reason,
                "pause_id": self.pause_id,
                "attention": [dict(a) for a in self.attention],
                "events": list(self.events[-80:]),
            }
