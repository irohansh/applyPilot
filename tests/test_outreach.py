"""Recipient parsing, templates and the Gmail message builder (no network)."""

import base64
import email
import json

import pytest

from app import outreach as ot
from app.gmail import Gmail, GmailError, build_message


# ---- names from addresses -------------------------------------------------------------

@pytest.mark.parametrize("addr, name", [
    ("jane.doe@acme.com", "Jane"),
    ("jane_doe@acme.com", "Jane"),
    ("jane-van-dyke@acme.com", "Jane"),
    ("Jane.Doe+jobs@acme.com", "Jane"),
    ("jdoe@acme.com", ""),             # could be anyone
    ("jane@acme.com", ""),             # one word: not clearly a person
    ("j.doe@acme.com", ""),            # initial
    ("hr.team@acme.com", ""),          # role words
    ("careers@acme.com", ""),
    ("talent.acquisition@acme.com", ""),
    ("john.smith2@acme.com", ""),      # digits
    ("a.b.c.d@acme.com", ""),
])
def test_name_from_email(addr, name):
    assert ot.name_from_email(addr) == name


def test_first_name():
    assert ot.first_name("Dr. Jane Doe") == "Jane"
    assert ot.first_name("Jane") == "Jane"
    assert ot.first_name("") == ""


# ---- parsing -------------------------------------------------------------------------

def test_parse_mixed_list():
    text = """Jane Doe <Jane.Doe@acme.com>, Bob Roy <bob@acme.com>
    raj.kumar@acme.com
    sam@acme.com, Sam Lee
    careers@acme.com
    not-an-email@
    bad@@acme.com
    jane.doe@acme.com
    """
    rs = ot.parse_recipients(text)
    by = {(r.email, r.duplicate): r for r in rs}
    assert by[("jane.doe@acme.com", False)].name == "Jane Doe" and by[("jane.doe@acme.com", False)].name_source == "given"
    assert by[("bob@acme.com", False)].name == "Bob Roy"
    assert by[("raj.kumar@acme.com", False)].name == "Raj" and by[("raj.kumar@acme.com", False)].name_source == "address"
    assert by[("sam@acme.com", False)].name == "Sam Lee"
    assert by[("careers@acme.com", False)].name == ""
    assert by[("jane.doe@acme.com", True)].error == "Listed more than once"
    invalid = [r for r in rs if not r.valid]
    assert {r.email for r in invalid} == {"not-an-email@", "bad@@acme.com"}


def test_parse_csv_with_headers():
    text = "Name,Email,Company\nJane Doe,jane@acme.com,Acme\n,raj.kumar@acme.com,Acme\nNo Mail,,Acme\n"
    rs = ot.parse_recipients(text)
    assert [(r.email, r.name, r.valid) for r in rs] == [
        ("jane@acme.com", "Jane Doe", True), ("raj.kumar@acme.com", "Raj", True), ("", "", False)]


def test_parse_semicolon_csv_and_limit():
    rs = ot.parse_recipients("email;first name\njane@acme.com;Jane\n")
    assert (rs[0].email, rs[0].name) == ("jane@acme.com", "Jane")
    many = "\n".join(f"p{i}@acme.com" for i in range(500))
    assert len(ot.parse_recipients(many)) == 2 * ot.MAX_RECIPIENTS


# ---- templates -----------------------------------------------------------------------

APP = {"company": "Acme", "role": "Backend Engineer", "url": "https://jobs.lever.co/acme/123"}
TPL_SUBJECT = "Referral for {role} at {company}"
TPL_BODY = "Hi {name},\n\nI'm applying for {role}: {job_link}\n"


def test_render_fills_everything():
    ctx = ot.context(APP, "Jane Doe")
    s, b = ot.render(TPL_SUBJECT, ctx), ot.render(TPL_BODY, ctx)
    assert s == "Referral for Backend Engineer at Acme"
    assert b == "Hi Jane,\n\nI'm applying for Backend Engineer: https://jobs.lever.co/acme/123\n"
    assert ot.problems(s, b) == []


def test_unfilled_placeholders_block():
    ctx = ot.context({"company": "Acme"}, "")      # no name, no role, no link
    s, b = ot.render(TPL_SUBJECT, ctx), ot.render(TPL_BODY + "{typo}", ctx)
    assert ot.unfilled(s + b) == ["job_link", "name", "role", "typo"]
    assert ot.problems(s, b) == ["Unfilled: {job_link}, {name}, {role}, {typo}"]


def test_problems_basic():
    assert "Subject is empty" in ot.problems("", "x")
    assert "Subject must be one line" in ot.problems("a\nBcc: x@y.z", "x")
    assert "Body is empty" in ot.problems("s", "  ")


# ---- Gmail ---------------------------------------------------------------------------

def test_build_message_single_recipient_with_attachment(tmp_path):
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 resume")
    msg = build_message("jane@acme.com", "Hello", "Body text", cv)
    parsed = email.message_from_bytes(msg.as_bytes())
    assert parsed["To"] == "jane@acme.com" and parsed["Cc"] is None and parsed["Bcc"] is None
    parts = list(parsed.walk())
    att = [p for p in parts if p.get_filename() == "cv.pdf"][0]
    assert att.get_content_type() == "application/pdf" and att.get_payload(decode=True) == b"%PDF-1.4 resume"
    assert any(p.get_content_type() == "text/plain" and "Body text" in p.get_payload(decode=True).decode() for p in parts)


def test_build_message_rejects_header_injection():
    with pytest.raises(GmailError):
        build_message("jane@acme.com", "Hi\nBcc: everyone@x.com", "b")
    with pytest.raises(GmailError):
        build_message("jane@acme.com\nBcc: x@y.z", "Hi", "b")


class FakeResp:
    def __init__(self, status, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


def gmail_with(resp, tmp_path):
    sess = FakeSession(resp)
    g = Gmail("cid", "secret", tmp_path / "token.json", session_factory=lambda: sess)
    return g, sess


def test_send_posts_raw_message(tmp_path):
    g, sess = gmail_with(FakeResp(200, {"id": "m-1"}), tmp_path)
    assert g.send("jane@acme.com", "Hi", "Body") == "m-1"
    url, body = sess.calls[0]
    assert url == "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
    raw = base64.urlsafe_b64decode(body["raw"] + "==")
    assert b"To: jane@acme.com" in raw and b"Subject: Hi" in raw


@pytest.mark.parametrize("resp, retryable, auth", [
    (FakeResp(401), False, True),
    (FakeResp(429), True, False),
    (FakeResp(403, {"error": {"message": "User rate limit exceeded"}}), True, False),
    (FakeResp(500), True, False),
    (FakeResp(400, {"error": {"message": "Invalid To header"}}), False, False),
    (ConnectionError("down"), True, False),
])
def test_send_errors(tmp_path, resp, retryable, auth):
    g, _ = gmail_with(resp, tmp_path)
    with pytest.raises(GmailError) as ei:
        g.send("jane@acme.com", "Hi", "Body")
    assert (ei.value.retryable, ei.value.auth) == (retryable, auth)


def test_status_token_file_and_disconnect(tmp_path, monkeypatch):
    g = Gmail("", "", tmp_path / "t.json")
    assert not g.configured and not g.connected
    g = Gmail("cid", "shh-secret", tmp_path / "t.json")
    assert g.configured and not g.connected and "shh-secret" not in repr(g)
    g._save(json.dumps({"refresh_token": "r-token", "token": "a"}))
    assert g.connected and (tmp_path / "t.json").stat().st_mode & 0o777 == 0o600
    revoked = []
    import requests
    monkeypatch.setattr(requests, "post", lambda url, params=None, timeout=None: revoked.append((url, params)))
    g.disconnect()
    assert not g.connected and not (tmp_path / "t.json").exists()
    assert revoked == [("https://oauth2.googleapis.com/revoke", {"token": "r-token"})]


def test_config_problems(tmp_path):
    cid = "123-abc.apps.googleusercontent.com"
    assert Gmail(cid, "GOCSPX-secret", tmp_path / "t").config_problem() == ""
    assert "contains the client ID" in Gmail(cid, cid, tmp_path / "t").config_problem()
    assert "should end with" in Gmail("GOCSPX-x", "GOCSPX-y", tmp_path / "t").config_problem()
    assert "Set GMAIL_CLIENT_ID" in Gmail("", "", tmp_path / "t").config_problem()
    with pytest.raises(GmailError, match="contains the client ID"):
        Gmail(cid, cid, tmp_path / "t").connect()
