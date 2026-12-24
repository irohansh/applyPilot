"""Run endpoints with a fake browser worker, against the local Supabase stack."""

import pytest
from fastapi.testclient import TestClient

from app.filler.worker import Busy
from app.main import create_app
from app.run_state import RunState

GH = "https://job-boards.greenhouse.io/acme/jobs/123"


class FakeWorker:
    def __init__(self):
        self.run = RunState()
        self.busy = False
        self.jobs, self.conts, self.stops, self.applieds = [], [], 0, []

    def start(self, job):
        if self.busy:
            raise Busy("A run is already in progress")
        self.busy = True
        self.jobs.append(job)
        self.run.reset(phase="running", url=job.url, resume=job.resume_name, application_id=job.application_id)

    def cont(self, answers, remember):
        self.conts.append((answers, remember))

    def stop(self):
        self.stops += 1

    def applied(self, msg):
        self.applieds.append(msg)

    def shutdown(self):
        pass


@pytest.fixture
def run_client(settings, db):
    w = FakeWorker()
    app = create_app(settings, db=db, extra_hosts={"testserver"}, worker=w)
    with TestClient(app) as c:
        c.worker = w
        yield c


def test_start_saves_draft_and_starts(run_client, db):
    r = run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    assert r.status_code == 200, r.text
    job = run_client.worker.jobs[0]
    row = db.get(job.application_id)
    assert row["status"] == "Draft" and row["company"] == "acme" and row["job_id"] == "123"
    assert row["resume"] == "swe.pdf" and job.resume_path.name == "swe.pdf" and job.ats == "greenhouse"
    assert r.json()["phase"] == "running"


def test_start_rejects_unknown_resume_and_busy(run_client):
    assert run_client.post("/api/run/start", json={"url": GH, "resume": "nope.pdf"}).status_code == 400
    assert run_client.post("/api/run/start", json={"url": "javascript:alert(1)", "resume": "swe.pdf"}).status_code == 422
    assert run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"}).status_code == 200
    r = run_client.post("/api/run/start", json={"url": GH + "9", "resume": "swe.pdf"})
    assert r.status_code == 409 and "already in progress" in r.json()["detail"]


def test_duplicate_warning_force_and_draft_reuse(run_client, db):
    applied = db.create({"company": "acme", "job_id": "123", "url": GH, "status": "Applied"})
    r = run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    assert r.status_code == 409 and r.json()["kind"] == "duplicate"
    assert [d["id"] for d in r.json()["duplicates"]] == [applied["id"]]
    assert run_client.worker.jobs == []
    r = run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf", "force": True})
    assert r.status_code == 200
    first_draft = run_client.worker.jobs[0].application_id
    assert first_draft != applied["id"]

    # a second run on the same link reuses that Draft instead of adding another
    run_client.worker.busy = False
    r = run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf", "force": True})
    assert run_client.worker.jobs[1].application_id == first_draft
    assert len(db.list(q="acme")) == 2


def test_start_blocked_when_supabase_down(settings, down_client):
    r = down_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    assert r.status_code == 503 and r.json()["kind"] == "unavailable"


def test_continue_stop_and_mark_applied(run_client, db):
    assert run_client.post("/api/run/continue", json={}).status_code == 409      # not waiting
    assert run_client.post("/api/run/stop").status_code == 409                   # nothing running
    assert run_client.post("/api/run/mark-applied").status_code == 409           # no application

    run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    w = run_client.worker
    w.run.pause("paused", "Some fields need you", [{"fid": "f1"}])
    r = run_client.post("/api/run/continue", json={"answers": {"f1": "LinkedIn", "f2": ["a", "b"]}, "remember": ["f1"]})
    assert r.status_code == 200 and w.conts == [({"f1": "LinkedIn", "f2": ["a", "b"]}, ["f1"])]
    assert run_client.post("/api/run/stop").status_code == 200 and w.stops == 1

    r = run_client.post("/api/run/mark-applied")
    assert r.status_code == 200 and r.json()["status"] == "Applied" and r.json()["follow_up_on"]
    snap = run_client.get("/api/run").json()
    assert snap["phase"] == "applied" and r.json()["follow_up_on"] in snap["pause_reason"]
    assert w.applieds and db.get(w.jobs[0].application_id)["status"] == "Applied"


def test_mark_applied_after_delete(run_client, db):
    run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    db.delete(run_client.worker.jobs[0].application_id)
    assert run_client.post("/api/run/mark-applied").status_code == 404


def test_continue_validates_payload(run_client):
    run_client.post("/api/run/start", json={"url": GH, "resume": "swe.pdf"})
    run_client.worker.run.pause("paused", "x", [])
    assert run_client.post("/api/run/continue", json={"answers": {"f": 5}}).status_code == 422
    assert run_client.post("/api/run/continue", json={"answers": {f"f{i}": "x" for i in range(201)}}).status_code == 422
