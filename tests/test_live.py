"""Opt-in checks against the real Supabase project in .env.

    .venv/bin/python -m pytest -m live

Creates rows whose notes start with [pytest] and deletes them afterwards."""

import uuid

import pytest

from app.config import load_settings
from app.db import Database

pytestmark = pytest.mark.live


@pytest.fixture
def live_db():
    s = load_settings()
    if not (s.supabase_url and s.supabase_key):
        pytest.skip("SUPABASE_URL / SUPABASE_SECRET_KEY not set")
    db = Database(s.supabase_url, s.supabase_key)
    created = []
    yield db, created
    for app_id in created:
        db.delete(app_id)
    leftovers = [r for r in db.list(q="[pytest]") if r["notes"].startswith("[pytest]")]
    for r in leftovers:
        db.delete(r["id"])


def test_live_round_trip(live_db):
    db, created = live_db
    assert db.health() == {"ok": True}
    tag = uuid.uuid4().hex[:8]
    app_id = str(uuid.uuid4())
    row = db.create({"company": f"PytestCo-{tag}", "role": "SWE", "notes": "[pytest] live check",
                     "url": f"https://boards.greenhouse.io/pytest{tag}/jobs/1"}, app_id=app_id)
    created.append(row["id"])
    assert db.create({"company": f"PytestCo-{tag}", "role": "SWE", "notes": "[pytest] retry"},
                     app_id=app_id)["id"] == app_id
    assert [r["id"] for r in db.list(q=f"PytestCo-{tag}")] == [app_id]
    assert db.find_duplicates(company=f"pytestco-{tag}", role="swe")[0]["id"] == app_id
    row = db.update(app_id, {"status": "Applied"})
    assert row["applied_on"] and row["follow_up_on"]
    assert db.delete(app_id)
    created.remove(app_id)
