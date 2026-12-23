"""Database layer against a real Postgres + PostgREST running the migration."""

import uuid
from datetime import date, timedelta

import pytest

from app import db as dbmod

TODAY = date.today().isoformat()
IN_7 = (date.today() + timedelta(days=7)).isoformat()


def test_health(db):
    assert db.health() == {"ok": True}


def test_create_and_get(db):
    row = db.create({"company": " Acme ", "role": "SWE", "url": "https://jobs.lever.co/acme/x?utm_a=1"})
    uuid.UUID(row["id"])
    assert row["company"] == "Acme"
    assert row["status"] == "Draft"
    assert row["applied_on"] is None and row["follow_up_on"] is None
    assert row["url_key"] == "jobs.lever.co/acme/x"
    assert db.get(row["id"]) == row
    assert db.get(str(uuid.uuid4())) is None


def test_create_retry_with_same_id_does_not_duplicate(db):
    app_id = str(uuid.uuid4())
    first = db.create({"company": "Acme", "role": "SWE"}, app_id=app_id)
    again = db.create({"company": "Acme", "role": "SWE (edited before retry)"}, app_id=app_id)
    assert again["id"] == first["id"] == app_id
    assert again["created_at"] == first["created_at"]
    assert again["role"] == "SWE (edited before retry)"
    assert len(db.list()) == 1


def test_applied_sets_date_and_follow_up(db):
    row = db.create({"company": "A"})
    row = db.update(row["id"], {"status": "Applied"})
    assert row["applied_on"] == TODAY
    assert row["follow_up_on"] == IN_7


def test_follow_up_is_7_days_after_applied_date(db):
    row = db.create({"company": "A", "status": "Applied", "applied_on": "2026-12-01"})
    assert row["follow_up_on"] == "2026-12-08"


def test_existing_follow_up_is_kept(db):
    row = db.create({"company": "A", "follow_up_on": "2027-01-15"})
    row = db.update(row["id"], {"status": "Applied"})
    assert row["follow_up_on"] == "2027-01-15"
    row = db.create({"company": "B", "status": "Applied", "follow_up_on": "2027-02-01"})
    assert row["follow_up_on"] == "2027-02-01"


def test_cleared_follow_up_stays_cleared_while_applied(db):
    row = db.create({"company": "A", "status": "Applied"})
    row = db.update(row["id"], {"follow_up_on": None})
    assert row["follow_up_on"] is None
    row = db.update(row["id"], {"status": "Applied", "notes": "x"})  # not a transition
    assert row["follow_up_on"] is None


def test_applied_date_kept_on_reapply(db):
    row = db.create({"company": "A", "status": "Applied", "applied_on": "2026-01-02"})
    db.update(row["id"], {"status": "Interview"})
    row = db.update(row["id"], {"status": "Applied"})
    assert row["applied_on"] == "2026-01-02"


def test_update_validation_and_missing(db):
    row = db.create({"company": "A"})
    with pytest.raises(ValueError):
        db.update(row["id"], {"status": "Ghosted"})
    assert db.update(str(uuid.uuid4()), {"notes": "x"}) is None
    with pytest.raises(dbmod.Rejected):     # enforced by the table's CHECK constraint too
        db.update(row["id"], {"notes": "x" * 10_001})


def test_updated_at_moves(db):
    row = db.create({"company": "A"})
    later = db.update(row["id"], {"notes": "n"})
    assert later["updated_at"] > row["updated_at"]


def test_search_and_filters(db):
    db.create({"company": "Acme", "role": "Backend Engineer", "status": "Applied",
               "applied_on": "2026-12-01", "follow_up_on": "2026-12-08", "resume": "swe.pdf"})
    db.create({"company": "Globex", "role": "Data Scientist", "job_id": "R100_5", "status": "Interview",
               "applied_on": "2026-12-10", "follow_up_on": "2026-12-26", "notes": "100% remote",
               "resume": "ds.pdf"})
    db.create({"company": "Initech", "role": "Backend Intern", "resume": "swe.pdf"})
    names = lambda **f: sorted(r["company"] for r in db.list(today=date(2026, 12, 23), **f))
    assert names(q="backend") == ["Acme", "Initech"]
    assert names(q="backend acme") == ["Acme"]
    assert names(q="R100_5") == ["Globex"]
    assert names(q="R1005") == []                 # _ is not a wildcard
    assert names(q="100%") == ["Globex"]
    assert names(statuses=["Applied", "Interview"]) == ["Acme", "Globex"]
    assert names(follow_up="overdue") == ["Acme"]
    assert names(follow_up="week") == ["Globex"]
    assert names(follow_up="none") == ["Initech"]
    assert names(applied_from=date(2026, 12, 5)) == ["Globex"]
    assert names(applied_to=date(2026, 12, 5)) == ["Acme"]
    assert names(resume="swe.pdf") == ["Acme", "Initech"]
    with pytest.raises(ValueError):
        db.list(follow_up="bogus")
    with pytest.raises(ValueError):
        db.list(statuses=["Ghosted"])


def test_list_pages_past_1000_rows(db, monkeypatch):
    monkeypatch.setattr(dbmod, "PAGE", 7)   # exercise paging without inserting 1000+ rows
    ids = {db.create({"company": f"C{i}"})["id"] for i in range(16)}
    assert {r["id"] for r in db.list()} == ids


def test_find_duplicates(db):
    a = db.create({"company": "Acme", "role": "SWE", "job_id": "123",
                   "url": "https://boards.greenhouse.io/acme/jobs/123"})
    dup = lambda **k: [d["match"] for d in db.find_duplicates(**k)]
    assert dup(url="https://boards.greenhouse.io/acme/jobs/123?gh_src=li") == ["same link"]
    assert dup(company="ACME", job_id="123") == ["same company and job ID"]
    assert dup(job_id="123") == ["same job ID"]
    assert dup(company="acme", role="swe") == ["same company and role"]
    assert dup(company="Other", job_id="123") == []
    assert dup(url="https://boards.greenhouse.io/acme/jobs/999") == []
    assert dup(url=a["url"], exclude_id=a["id"]) == []
    both = db.find_duplicates(url=a["url"], company="Acme", job_id="123", role="SWE")
    assert len(both) == 1 and both[0]["id"] == a["id"] and both[0]["company"] == "Acme"


def test_delete(db):
    row = db.create({"company": "A"})
    assert db.delete(row["id"]) is True
    assert db.delete(row["id"]) is False


def test_secret_key_bypasses_rls_but_anon_is_blocked(db):
    import httpx
    from . import pgstack
    db.create({"company": "Private"})
    r = httpx.get(pgstack.BASE_URL + "/applications",
                  headers={"Authorization": f"Bearer {pgstack.ANON_KEY}"})
    assert r.status_code in (401, 403) and r.json()["code"] == "42501"
    r = httpx.post(pgstack.BASE_URL + "/rpc/search_applications", json={},
                   headers={"Authorization": f"Bearer {pgstack.ANON_KEY}"})
    assert r.status_code in (401, 403)
