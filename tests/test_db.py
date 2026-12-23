import sqlite3
from datetime import date

import pytest

from app.db import Database


def test_migration_is_idempotent(settings):
    Database(settings.db_path)
    Database(settings.db_path)
    with sqlite3.connect(settings.db_path) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1


def test_create_and_get(db):
    row = db.create({"company": " Acme ", "role": "SWE", "url": "https://jobs.lever.co/acme/x?utm_a=1"})
    assert row["company"] == "Acme"
    assert row["status"] == "Draft"
    assert row["applied_on"] is None
    assert row["url_key"] == "jobs.lever.co/acme/x"
    assert row["notion_dirty"] == 1
    assert db.get(row["id"]) == row


def test_applied_sets_date_once(db):
    row = db.create({"company": "A"})
    row = db.update(row["id"], {"status": "Applied"})
    assert row["applied_on"] == date.today().isoformat()
    db.update(row["id"], {"applied_on": "2026-01-02"})
    row = db.update(row["id"], {"status": "Interview"})
    row = db.update(row["id"], {"status": "Applied"})
    assert row["applied_on"] == "2026-01-02"


def test_update_marks_dirty_and_rejects_bad_status(db):
    row = db.create({"company": "A"})
    with db.connect() as c:
        c.execute("UPDATE applications SET notion_dirty = 0 WHERE id = ?", (row["id"],))
    assert db.update(row["id"], {"notes": "hi"})["notion_dirty"] == 1
    with pytest.raises(ValueError):
        db.update(row["id"], {"status": "Ghosted"})
    assert db.update(999, {"notes": "x"}) is None


def test_list_search_and_filter(db):
    db.create({"company": "Acme", "role": "Backend Engineer", "status": "Applied"})
    db.create({"company": "Globex", "role": "Data Scientist", "job_id": "R100_5"})
    db.create({"company": "Initech", "role": "Backend Intern", "status": "Rejected"})
    assert {r["company"] for r in db.list(q="backend")} == {"Acme", "Initech"}
    assert {r["company"] for r in db.list(q="backend acme")} == {"Acme"}
    assert [r["company"] for r in db.list(status="Rejected")] == ["Initech"]
    # LIKE wildcards are escaped
    assert [r["company"] for r in db.list(q="R100_5")] == ["Globex"]
    assert db.list(q="%") == []


def test_find_duplicates(db):
    a = db.create({"company": "Acme", "role": "SWE", "job_id": "123",
                   "url": "https://boards.greenhouse.io/acme/jobs/123"})
    assert db.find_duplicates(url="https://boards.greenhouse.io/acme/jobs/123?gh_src=li")[0]["match"] == "same link"
    assert db.find_duplicates(company="ACME", job_id="123")[0]["match"] == "same company and job ID"
    assert db.find_duplicates(company="acme", role="swe")[0]["match"] == "same company and role"
    assert db.find_duplicates(company="Other", job_id="123") == []
    assert db.find_duplicates(url="https://boards.greenhouse.io/acme/jobs/999") == []
    # an application is not its own duplicate
    assert db.find_duplicates(url=a["url"], exclude_id=a["id"]) == []
    # multiple reasons -> one entry
    assert len(db.find_duplicates(url=a["url"], company="Acme", job_id="123", role="SWE")) == 1


def test_delete(db):
    row = db.create({"company": "A"})
    assert db.delete(row["id"]) is True
    assert db.delete(row["id"]) is False
