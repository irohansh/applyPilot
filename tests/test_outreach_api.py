"""Outreach API + sender against the local Supabase stack; Gmail is faked."""

import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.gmail import GmailError
from app.main import create_app
from app.sender import Sender

GH = "https://job-boards.greenhouse.io/acme/jobs/123"
TPL = {"name": "Referral", "subject": "Referral for {role} at {company}",
       "body": "Hi {name},\nI'm applying for {role}: {job_link}\nThanks!"}


class FakeGmail:
    configured = True

    def __init__(self, connected=True, fail=None):
        self.connected = connected
        self.fail = fail or {}
        self.sent = []

    def send(self, to, subject, body, attachment=None):
        if to in self.fail:
            raise self.fail[to]
        self.sent.append({"to": to, "subject": subject, "body": body,
                          "attachment": attachment.name if attachment else None})
        return f"msg-{len(self.sent)}"

    def disconnect(self):
        self.connected = False

    def config_problem(self):
        return ""


@pytest.fixture
def setup(settings, db):
    def make(gmail=None, daily=20):
        gmail = gmail or FakeGmail()
        sender = Sender(db, gmail, settings.resumes_dir, daily_limit=daily, delay_seconds=0.05)
        object.__setattr__(settings, "outreach_daily_limit", daily)
        app = create_app(settings, db=db, extra_hosts={"testserver"}, gmail=gmail, sender=sender)
        c = TestClient(app)
        c.__enter__()
        c.gmail, c.sender = gmail, sender
        made.append(c)
        return c
    made = []
    yield make
    for c in made:
        c.sender.stop()
        c.sender.join(5)
        c.__exit__(None, None, None)


def app_row(db, **kw):
    return db.create({"company": "Acme", "role": "Backend Engineer", "url": GH, "status": "Applied", **kw})


def wait_idle(c, timeout=10):
    end = time.time() + timeout
    while c.sender.running and time.time() < end:
        time.sleep(0.05)
    assert not c.sender.running


def mails(c, app_id, recipients):
    r = c.post("/api/outreach/preview", json={"application_id": app_id, "subject": TPL["subject"],
                                              "body": TPL["body"], "recipients": recipients})
    assert r.status_code == 200, r.text
    return [{"id": str(uuid.uuid4()), **{k: m[k] for k in ("email", "name", "subject", "body")}} for m in r.json()["mails"]], r.json()["mails"]


def test_templates_crud(setup):
    c = setup()
    t = c.post("/api/templates", json=TPL).json()
    assert c.get("/api/templates").json()[0]["name"] == "Referral"
    t2 = c.put(f"/api/templates/{t['id']}", json={**TPL, "name": "Renamed"}).json()
    assert t2["id"] == t["id"] and t2["name"] == "Renamed"
    assert c.post("/api/templates", json={**TPL, "subject": "a\nBcc: x@y.z"}).status_code == 422
    assert c.delete(f"/api/templates/{t['id']}").status_code == 204
    assert c.delete(f"/api/templates/{t['id']}").status_code == 404


def test_parse_flags_previous_contacts(setup, db):
    c = setup()
    db.add_outreach([{"email": "Jane.Doe@acme.com", "subject": "s", "body": "b", "status": "sent",
                      "sent_at": datetime.now(timezone.utc).isoformat()}])
    r = c.post("/api/outreach/parse", json={"text": "jane.doe@acme.com\nraj.kumar@acme.com\nbad@"}).json()
    assert [x["email"] for x in r["recipients"]] == ["jane.doe@acme.com", "raj.kumar@acme.com", "bad@"]
    assert list(r["previous"]) == ["jane.doe@acme.com"]


def test_preview_renders_and_blocks(setup, db):
    c = setup()
    a = app_row(db)
    _, out = mails(c, a["id"], [{"email": "jane.doe@acme.com", "name": "Jane Doe"}, {"email": "hr@acme.com", "name": ""}])
    assert out[0]["subject"] == "Referral for Backend Engineer at Acme" and out[0]["body"].startswith("Hi Jane,")
    assert GH in out[0]["body"] and out[0]["problems"] == []
    assert out[1]["problems"] == ["Unfilled: {name}"]
    # no application: company/role/link unfilled
    r = c.post("/api/outreach/preview", json={"subject": TPL["subject"], "body": TPL["body"],
                                              "recipients": [{"email": "jane.doe@acme.com", "name": "Jane"}]}).json()
    assert r["mails"][0]["problems"] == ["Unfilled: {company}, {job_link}, {role}"]


def test_send_queues_and_sends_individually_with_resume(setup, db):
    c = setup()
    a = app_row(db)
    ms, _ = mails(c, a["id"], [{"email": "jane.doe@acme.com", "name": "Jane"}, {"email": "raj.kumar@acme.com", "name": "Raj"}])
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "resume": "swe.pdf", "mails": ms})
    assert r.status_code == 202 and r.json()["queued"] == 2
    wait_idle(c)
    assert [m["to"] for m in c.gmail.sent] == ["jane.doe@acme.com", "raj.kumar@acme.com"]
    assert all(m["attachment"] == "swe.pdf" for m in c.gmail.sent)
    rows = c.get(f"/api/outreach?application_id={a['id']}").json()
    assert {r["status"] for r in rows} == {"sent"} and all(r["gmail_message_id"] and r["sent_at"] for r in rows)
    assert c.sender.snapshot()["message"] == "Done: 2 sent."

    # retrying the same request (same ids) doesn't send again
    c.post("/api/outreach/send", json={"application_id": a["id"], "resume": "swe.pdf", "mails": ms,
                                       "confirm_repeat": [m["email"] for m in ms]})
    wait_idle(c)
    assert len(c.gmail.sent) == 2 and len(c.get("/api/outreach").json()) == 2


def test_send_rejects_unfilled_duplicates_and_unconfirmed_repeats(setup, db):
    c = setup()
    a = app_row(db)
    ms, _ = mails(c, a["id"], [{"email": "hr@acme.com", "name": ""}])
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ms})
    assert r.status_code == 422 and "Unfilled: {name}" in r.json()["detail"]
    ok, _ = mails(c, a["id"], [{"email": "jane.doe@acme.com", "name": "Jane"}])
    r = c.post("/api/outreach/send", json={"mails": ok + [{**ok[0], "id": str(uuid.uuid4())}]})
    assert r.status_code == 422 and "listed twice" in r.json()["detail"]

    db.add_outreach([{"email": "jane.doe@acme.com", "subject": "s", "body": "b", "status": "replied",
                      "sent_at": (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()}])
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ok})
    assert r.status_code == 409 and r.json()["kind"] == "repeat" and list(r.json()["previous"]) == ["jane.doe@acme.com"]
    assert c.gmail.sent == []
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ok, "confirm_repeat": ["Jane.Doe@acme.com"]})
    assert r.status_code == 202
    wait_idle(c)
    assert [m["to"] for m in c.gmail.sent] == ["jane.doe@acme.com"]


def test_daily_limit(setup, db):
    c = setup(daily=2)
    a = app_row(db)
    db.add_outreach([{"email": "old@acme.com", "subject": "s", "body": "b", "status": "sent",
                      "sent_at": datetime.now(timezone.utc).isoformat()}])
    ms, _ = mails(c, a["id"], [{"email": f"p{i}.lee@acme.com", "name": "P"} for i in range(2)])
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ms})
    assert r.status_code == 409 and "1 left today" in r.json()["detail"]
    r = c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ms[:1]})
    assert r.status_code == 202
    wait_idle(c)
    assert c.get("/api/gmail/status").json()["sent_today"] == 2


def test_sender_stops_at_limit_and_on_auth_errors(setup, db):
    c = setup(daily=1)
    db.add_outreach([{"email": f"q{i}@acme.com", "subject": "s", "body": "b", "status": "queued"} for i in range(3)])
    c.sender.start()
    wait_idle(c)
    assert len(c.gmail.sent) == 1 and "Daily limit of 1 reached. 2 mail(s) stay queued" in c.sender.snapshot()["message"]

    c2 = setup(gmail=FakeGmail(fail={"q1@acme.com": GmailError("revoked", auth=True)}), daily=20)
    c2.sender.start()
    wait_idle(c2)
    assert "Stopped: revoked" in c2.sender.snapshot()["message"]
    statuses = {r["email"]: r["status"] for r in db.list_outreach()}
    assert list(statuses.values()).count("queued") >= 1      # kept for later


def test_failed_send_is_recorded_and_retryable(setup, db):
    c = setup(gmail=FakeGmail(fail={"bad.addr@acme.com": GmailError("Gmail refused the mail (HTTP 400): Invalid To")}))
    a = app_row(db)
    ms, _ = mails(c, a["id"], [{"email": "bad.addr@acme.com", "name": "B"}, {"email": "good.one@acme.com", "name": "G"}])
    c.post("/api/outreach/send", json={"application_id": a["id"], "mails": ms})
    wait_idle(c)
    rows = {r["email"]: r for r in c.get("/api/outreach").json()}
    assert rows["bad.addr@acme.com"]["status"] == "failed" and "Invalid To" in rows["bad.addr@acme.com"]["error"]
    assert rows["good.one@acme.com"]["status"] == "sent"
    # mark replied / undo / retry rules
    good, bad = rows["good.one@acme.com"]["id"], rows["bad.addr@acme.com"]["id"]
    r = c.patch(f"/api/outreach/{good}", json={"status": "replied"})
    assert r.status_code == 200 and r.json()["replied_at"]
    assert c.patch(f"/api/outreach/{good}", json={"status": "sent"}).json()["replied_at"] is None
    assert c.patch(f"/api/outreach/{good}", json={"status": "queued"}).status_code == 409
    c.gmail.fail.clear()
    assert c.patch(f"/api/outreach/{bad}", json={"status": "queued"}).json()["error"] == ""
    c.post("/api/outreach/resume")
    wait_idle(c)
    assert db.get_outreach(bad)["status"] == "sent"


def test_cancel_queued_and_gmail_state(setup, db):
    c = setup(gmail=FakeGmail(connected=False))
    db.add_outreach([{"email": "q@acme.com", "subject": "s", "body": "b", "status": "queued"}])
    s = c.get("/api/gmail/status").json()
    assert s["connected"] is False and s["queued"] == 1 and s["daily_limit"] == 20
    assert c.post("/api/outreach/resume").status_code == 409
    ms = [{"id": str(uuid.uuid4()), "email": "x.y@acme.com", "name": "X", "subject": "s", "body": "b"}]
    assert c.post("/api/outreach/send", json={"mails": ms}).status_code == 409   # Gmail not connected
    assert c.post("/api/outreach/cancel-queued").json() == {"cancelled": 1}
    assert db.list_outreach()[0]["status"] == "cancelled"


def test_outreach_tables_locked_down(stack):
    import httpx
    from tests import pgstack
    for table in ("outreach", "email_templates"):
        r = httpx.get(f"{pgstack.BASE_URL}/{table}", headers={"Authorization": f"Bearer {pgstack.ANON_KEY}"})
        assert r.status_code in (401, 403) and r.json()["code"] == "42501"


def test_page_renders(setup):
    c = setup()
    r = c.get("/outreach")
    assert r.status_code == 200 and "Referrals" in r.text and "{job_link}" in r.text
    assert "sb_secret_" not in r.text


def test_missing_outreach_tables_name_migration_002(settings):
    import httpx
    from tests.conftest import mock_db
    def handler(request):
        return httpx.Response(404, json={"code": "PGRST205", "message": "Could not find the table 'public.outreach' in the schema cache"})
    from app.db import NotMigrated
    with pytest.raises(NotMigrated, match="002_outreach.sql"):
        mock_db(handler).list_outreach()
    def handler2(request):
        return httpx.Response(404, json={"code": "PGRST202", "message": "Could not find the function public.search_applications"})
    with pytest.raises(NotMigrated, match="001_applications.sql"):
        mock_db(handler2).health()
