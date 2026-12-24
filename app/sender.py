"""Background sender for queued outreach mails: one at a time, a pause between
mails, never more than the daily limit. Queued rows live in Supabase, so a
restart loses nothing; you resume or cancel them from the outreach page."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

from .db import DatabaseError
from .gmail import GmailError

log = logging.getLogger("applypilot.sender")


def start_of_today() -> datetime:
    now = datetime.now().astimezone()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


class Sender:
    def __init__(self, db, gmail, resumes_dir: Path, *, daily_limit: int = 20, delay_seconds: float = 45):
        self.db = db
        self.gmail = gmail
        self.resumes_dir = resumes_dir
        self.daily_limit = daily_limit
        self.delay_seconds = delay_seconds
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.state = {"running": False, "current": "", "message": "", "sent": 0, "failed": 0}

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.state, running=self.running)

    def _set(self, **kw) -> None:
        with self._lock:
            self.state.update(kw)

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._stop.clear()
            self.state.update(running=True, current="", message="Sending…", sent=0, failed=0)
            self._thread = threading.Thread(target=self._run, name="outreach-sender", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def sent_today(self) -> int:
        return self.db.count_sent_since(start_of_today(), include_queued=False)

    def _run(self) -> None:
        try:
            self._loop()
        except DatabaseError as e:
            self._set(message=f"Stopped: {e.message}")
        except Exception as e:     # never die silently
            log.exception("sender crashed")
            self._set(message=f"Stopped: {type(e).__name__}")
        finally:
            self._set(running=False, current="")

    def _loop(self) -> None:
        first = True
        while not self._stop.is_set():
            queued = sorted(self.db.list_outreach(statuses=["queued"]), key=lambda r: r["created_at"])
            if not queued:
                self._set(message=self._done_message())
                return
            if self.sent_today() >= self.daily_limit:
                self._set(message=f"Daily limit of {self.daily_limit} reached. "
                                  f"{len(queued)} mail(s) stay queued; send them tomorrow.")
                return
            if not first and self._stop.wait(self.delay_seconds):
                break
            first = False
            row = queued[0]
            current = self.db.get_outreach(row["id"])
            if not current or current["status"] != "queued":      # cancelled meanwhile
                continue
            self._set(current=row["email"])
            attachment = None
            if row.get("resume"):
                attachment = self.resumes_dir / row["resume"]
                if not attachment.is_file():
                    self._fail(row, f"Resume {row['resume']} not found")
                    continue
            try:
                msg_id = self.gmail.send(row["email"], row["subject"], row["body"], attachment)
            except GmailError as e:
                if e.auth:
                    self._set(message=f"Stopped: {e.message}. Queued mails are kept.")
                    return
                self._fail(row, e.message)
                continue
            self.db.update_outreach(row["id"], {"status": "sent", "gmail_message_id": msg_id, "error": "",
                                                "sent_at": datetime.now(timezone.utc).isoformat()})
            with self._lock:
                self.state["sent"] += 1
        if self._stop.is_set():
            self._set(message="Stopped. Remaining mails stay queued.")

    def _fail(self, row: dict, error: str) -> None:
        self.db.update_outreach(row["id"], {"status": "failed", "error": error[:1000]})
        with self._lock:
            self.state["failed"] += 1

    def _done_message(self) -> str:
        s = self.state
        if not s["sent"] and not s["failed"]:
            return "Nothing queued."
        return f"Done: {s['sent']} sent" + (f", {s['failed']} failed" if s["failed"] else "") + "."
