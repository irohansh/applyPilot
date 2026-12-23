import csv
import io
import uuid
from datetime import date, timedelta
from pathlib import Path

from .conftest import FAKE_KEY


def test_dashboard_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "ApplyPilot" in r.text
    assert "swe.pdf" in r.text and "notes.txt" not in r.text
    for s in ("Draft", "Applied", "OA", "Interview", "Offer", "Rejected"):
        assert f'data-status="{s}"' in r.text
    assert 'id="board-view"' in r.text and 'id="export-btn"' in r.text
    assert "notion" not in r.text.lower()


def test_secret_never_reaches_the_browser(settings, down_client):
    assert FAKE_KEY not in repr(settings)
    page = down_client.get("/").text
    assert FAKE_KEY not in page and "sb_secret" not in page
    static = Path(__file__).resolve().parent.parent / "app" / "static"
    for f in static.iterdir():
        assert "sb_secret" not in f.read_text() and "SUPABASE" not in f.read_text()
    for path in ("/api/health", "/api/applications", "/api/export.csv"):
        assert FAKE_KEY not in down_client.get(path).text


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True}


def test_crud_flow(client):
    r = client.post("/api/applications", json={
        "role": "SWE", "url": "https://boards.greenhouse.io/acme/jobs/42", "resume": "swe.pdf"})
    assert r.status_code == 201, r.text
    app = r.json()
    assert (app["company"], app["job_id"]) == ("acme", "42")  # filled from the link

    r = client.patch(f"/api/applications/{app['id']}", json={"status": "Applied", "company": "Acme Inc"})
    body = r.json()
    assert body["status"] == "Applied"
    assert body["applied_on"] == date.today().isoformat()
    assert body["follow_up_on"] == (date.today() + timedelta(days=7)).isoformat()

    assert [a["id"] for a in client.get("/api/applications", params={"q": "acme"}).json()] == [app["id"]]
    assert client.get("/api/applications", params={"status": "Offer"}).json() == []
    two = client.get("/api/applications", params=[("status", "Applied"), ("status", "Offer")]).json()
    assert len(two) == 1
    assert client.get("/api/applications", params={"status": "Bogus"}).status_code == 400
    assert client.get("/api/applications", params={"follow_up": "bogus"}).status_code == 422

    assert client.delete(f"/api/applications/{app['id']}").status_code == 204
    assert client.get(f"/api/applications/{app['id']}").status_code == 404
    assert client.get("/api/applications/not-a-uuid").status_code == 422


def test_retry_with_same_id_is_idempotent(client):
    app_id = str(uuid.uuid4())
    body = {"id": app_id, "company": "Acme", "role": "SWE", "url": "https://jobs.lever.co/acme/abc"}
    assert client.post("/api/applications", json=body).status_code == 201
    # The first save went through but the browser never saw the answer; Retry
    # re-sends the same ID. It must not be blocked as a duplicate of itself.
    r = client.post("/api/applications", json={**body, "notes": "retry"})
    assert r.status_code == 201, r.text
    rows = client.get("/api/applications").json()
    assert len(rows) == 1 and rows[0]["id"] == app_id and rows[0]["notes"] == "retry"


def test_duplicate_warning_and_force(client):
    body = {"company": "Acme", "role": "SWE", "url": "https://jobs.lever.co/acme/abc"}
    assert client.post("/api/applications", json=body).status_code == 201
    r = client.post("/api/applications", json={**body, "url": body["url"] + "?lever-source=li"})
    assert r.status_code == 409
    assert r.json()["duplicates"][0]["match"] == "same link"
    assert client.post("/api/applications", json={**body, "force": True}).status_code == 201


def test_validation(client):
    assert client.post("/api/applications", json={"status": "Ghosted"}).status_code == 422
    assert client.patch(f"/api/applications/{uuid.uuid4()}", json={"status": "Applied"}).status_code == 404
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "data:text/html,x"):
        assert client.post("/api/applications", json={"url": bad}).status_code == 422


def test_export_csv(client):
    client.post("/api/applications", json={"company": "Acme", "role": "SWE", "status": "Applied",
                                           "notes": "line1\nline2, with comma"})
    client.post("/api/applications", json={"company": "=HYPERLINK(\"http://evil\")", "role": "x"})
    client.post("/api/applications", json={"company": "Globex", "role": "DS", "status": "Rejected"})
    r = client.get("/api/export.csv")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    assert r.text.startswith("﻿")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
    assert len(rows) == 3
    by = {row["role"]: row for row in rows}
    assert by["SWE"]["notes"] == "line1\nline2, with comma"
    assert by["x"]["company"].startswith("'=")           # formula neutralised
    filtered = list(csv.DictReader(io.StringIO(
        client.get("/api/export.csv", params={"status": "Rejected"}).text.lstrip("﻿"))))
    assert [x["company"] for x in filtered] == ["Globex"]
    empty = client.get("/api/export.csv", params={"q": "nomatch"}).text.lstrip("﻿")
    assert empty.strip().startswith("company,role,status")


def test_run_check(client):
    client.post("/api/applications", json={"company": "acme", "job_id": "42", "role": "SWE"})
    r = client.post("/api/run/check", json={
        "url": "https://boards.greenhouse.io/acme/jobs/42", "resume": "swe.pdf"})
    assert r.status_code == 200
    assert r.json()["job"]["ats"] == "greenhouse"
    assert r.json()["duplicates"][0]["match"] == "same company and job ID"
    assert client.post("/api/run/check", json={"url": "https://x.com", "resume": "../.env"}).status_code == 400
    for bad in ("javascript:alert(1)", "file:///etc/passwd"):
        assert client.post("/api/run/check", json={"url": bad, "resume": "swe.pdf"}).status_code == 422


def test_supabase_down(down_client):
    r = down_client.get("/api/health")
    assert r.status_code == 503 and r.json()["kind"] == "unavailable"
    assert "paused" in r.json()["detail"]
    # Starting an application is blocked while Supabase is unreachable.
    r = down_client.post("/api/run/check", json={"url": "https://boards.greenhouse.io/a/jobs/1",
                                                 "resume": "swe.pdf"})
    assert r.status_code == 503
    # Saves fail loudly (the dashboard keeps the form open with Retry).
    r = down_client.post("/api/applications", json={"company": "Acme"})
    assert r.status_code == 503 and r.json()["kind"] == "unavailable"
    assert down_client.get("/api/applications").status_code == 503
    assert down_client.get("/api/export.csv").status_code == 503


def test_no_application_data_written_to_disk(client, tmp_path):
    root = Path(__file__).resolve().parent.parent
    before = {p for p in root.rglob("*") if ".venv" not in p.parts and ".git" not in p.parts
              and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts}
    client.post("/api/applications", json={"company": "DiskCheckCorp", "role": "SWE"})
    client.get("/api/export.csv")
    after = {p for p in root.rglob("*") if ".venv" not in p.parts and ".git" not in p.parts
             and "__pycache__" not in p.parts and ".pytest_cache" not in p.parts}
    assert after == before


def test_run_status_idle(client):
    r = client.get("/api/run").json()
    assert r["phase"] == "idle" and r["events"] == []


def test_local_only_guard(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 403
    r = client.post("/api/applications", json={"company": "X"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    r = client.post("/api/applications", json={"company": "X"}, headers={"origin": "http://127.0.0.1:8765"})
    assert r.status_code == 201
