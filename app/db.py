"""SQLite storage. SQLite is the source of truth; Notion is a mirror
(stage 2), so every local change marks the row `notion_dirty = 1` and a
failed sync never loses data."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .jobs import url_key

STATUSES = ("Draft", "Applied", "OA", "Interview", "Offer", "Rejected")

# Append-only list of migrations; index + 1 == PRAGMA user_version after it runs.
_MIGRATIONS: list[str] = [
    f"""
    CREATE TABLE applications (
        id               INTEGER PRIMARY KEY,
        company          TEXT NOT NULL DEFAULT '',
        role             TEXT NOT NULL DEFAULT '',
        job_id           TEXT NOT NULL DEFAULT '',
        url              TEXT NOT NULL DEFAULT '',
        url_key          TEXT NOT NULL DEFAULT '',
        resume           TEXT NOT NULL DEFAULT '',
        status           TEXT NOT NULL DEFAULT 'Draft'
                         CHECK (status IN ({", ".join(repr(s) for s in STATUSES)})),
        applied_on       TEXT,                       -- YYYY-MM-DD
        notes            TEXT NOT NULL DEFAULT '',
        created_at       TEXT NOT NULL,
        updated_at       TEXT NOT NULL,
        notion_page_id   TEXT,
        notion_dirty     INTEGER NOT NULL DEFAULT 1,
        notion_synced_at TEXT,
        notion_error     TEXT
    );
    CREATE INDEX idx_app_url_key ON applications(url_key);
    CREATE INDEX idx_app_company_job ON applications(lower(company), job_id);
    CREATE INDEX idx_app_dirty ON applications(notion_dirty);
    """,
]

EDITABLE = ("company", "role", "job_id", "url", "resume", "status", "applied_on", "notes")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Database:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:  # commit on success, rollback on error
                yield conn
        finally:
            conn.close()

    def migrate(self) -> None:
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            for i, sql in enumerate(_MIGRATIONS[version:], start=version + 1):
                conn.executescript(sql)
                conn.execute(f"PRAGMA user_version = {i}")

    # ---- CRUD -------------------------------------------------------------

    def create(self, data: dict[str, Any]) -> dict:
        fields = self._clean(data)
        fields.setdefault("status", "Draft")
        if fields["status"] == "Applied" and not fields.get("applied_on"):
            fields["applied_on"] = date.today().isoformat()
        fields["url_key"] = url_key(fields.get("url", ""))
        fields["created_at"] = fields["updated_at"] = _now()
        cols = ", ".join(fields)
        marks = ", ".join(f":{k}" for k in fields)
        with self.connect() as conn:
            cur = conn.execute(f"INSERT INTO applications ({cols}) VALUES ({marks})", fields)
            return self._get(conn, cur.lastrowid)

    def get(self, app_id: int) -> dict | None:
        with self.connect() as conn:
            return self._get(conn, app_id)

    def update(self, app_id: int, data: dict[str, Any]) -> dict | None:
        fields = self._clean(data)
        with self.connect() as conn:
            current = self._get(conn, app_id)
            if current is None:
                return None
            if not fields:
                return current
            if fields.get("status") == "Applied" and not (fields.get("applied_on") or current["applied_on"]):
                fields["applied_on"] = date.today().isoformat()
            if "url" in fields:
                fields["url_key"] = url_key(fields["url"])
            fields["updated_at"] = _now()
            fields["notion_dirty"] = 1
            sets = ", ".join(f"{k} = :{k}" for k in fields)
            conn.execute(f"UPDATE applications SET {sets} WHERE id = :id", {**fields, "id": app_id})
            return self._get(conn, app_id)

    def delete(self, app_id: int) -> bool:
        with self.connect() as conn:
            return conn.execute("DELETE FROM applications WHERE id = ?", (app_id,)).rowcount > 0

    def list(self, q: str = "", status: str = "") -> list[dict]:
        sql = "SELECT * FROM applications WHERE 1=1"
        args: list[Any] = []
        if status:
            sql += " AND status = ?"
            args.append(status)
        for term in q.split():
            like = f"%{_like_escape(term)}%"
            sql += (" AND (company LIKE ? ESCAPE '\\' OR role LIKE ? ESCAPE '\\'"
                    " OR job_id LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\'"
                    " OR notes LIKE ? ESCAPE '\\' OR resume LIKE ? ESCAPE '\\')")
            args += [like] * 6
        sql += " ORDER BY COALESCE(applied_on, substr(created_at, 1, 10)) DESC, id DESC"
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, args)]

    def find_duplicates(self, *, url: str = "", company: str = "", job_id: str = "",
                        role: str = "", exclude_id: int | None = None) -> list[dict]:
        """Possible earlier applications to the same job, each with a `match` reason."""
        key = url_key(url)
        company, job_id, role = company.strip(), job_id.strip(), role.strip()
        found: dict[int, dict] = {}

        def add(rows, reason):
            for r in rows:
                if r["id"] != exclude_id and r["id"] not in found:
                    found[r["id"]] = {**dict(r), "match": reason}

        with self.connect() as conn:
            if key:
                add(conn.execute("SELECT * FROM applications WHERE url_key = ?", (key,)), "same link")
            if job_id:
                if company:
                    add(conn.execute(
                        "SELECT * FROM applications WHERE job_id = ? AND lower(company) = lower(?)",
                        (job_id, company)), "same company and job ID")
                else:
                    add(conn.execute("SELECT * FROM applications WHERE job_id = ?", (job_id,)),
                        "same job ID")
            if company and role:
                add(conn.execute(
                    "SELECT * FROM applications WHERE lower(company) = lower(?) AND lower(role) = lower(?)",
                    (company, role)), "same company and role")
        return list(found.values())

    # ---- helpers ----------------------------------------------------------

    @staticmethod
    def _get(conn: sqlite3.Connection, app_id: int) -> dict | None:
        row = conn.execute("SELECT * FROM applications WHERE id = ?", (app_id,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _clean(data: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k in EDITABLE:
            if k not in data:
                continue
            v = data[k]
            if k == "applied_on":
                out[k] = v.isoformat() if isinstance(v, date) else (v or None)
            else:
                out[k] = "" if v is None else str(v).strip()
        if "status" in out and out["status"] not in STATUSES:
            raise ValueError(f"invalid status: {out['status']!r}")
        return out
