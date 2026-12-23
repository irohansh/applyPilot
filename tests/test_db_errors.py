"""Failure modes, using canned HTTP responses through the real supabase-py client."""

import logging

import httpx
import pytest

from app import db as dbmod

from .conftest import FAKE_KEY, mock_db


def respond(status, body=None, text=None):
    def handler(request):
        if text is not None:
            return httpx.Response(status, text=text)
        return httpx.Response(status, json=body)
    return handler


def raises(exc):
    def handler(request):
        raise exc("boom", request=request)
    return handler


@pytest.mark.parametrize("handler, error", [
    (raises(httpx.ConnectError), dbmod.Unavailable),
    (raises(httpx.ConnectTimeout), dbmod.Unavailable),
    (raises(httpx.ReadTimeout), dbmod.Unavailable),
    (respond(503, text="<html>Service Unavailable</html>"), dbmod.Unavailable),
    (respond(540, text="Project paused"), dbmod.Unavailable),
    (respond(502, {"message": "upstream"}), dbmod.Unavailable),
    (respond(429, {"message": "slow down"}), dbmod.Unavailable),
    (respond(401, {"message": "Invalid API key"}), dbmod.AuthFailed),
    (respond(401, {"message": "Unregistered API key"}), dbmod.AuthFailed),
    (respond(403, {"code": "42501", "message": "permission denied for table applications"}), dbmod.AuthFailed),
    (respond(404, {"code": "PGRST205", "message": "Could not find the table"}), dbmod.NotMigrated),
    (respond(404, {"code": "PGRST202", "message": "Could not find the function"}), dbmod.NotMigrated),
    (respond(400, {"code": "23514", "message": "violates check constraint"}), dbmod.Rejected),
])
def test_errors_are_classified(handler, error):
    db = mock_db(handler)
    for call in (db.health, lambda: db.create({"company": "A"}), lambda: db.list(),
                 lambda: db.find_duplicates(url="https://a.com/x")):
        with pytest.raises(error) as ei:
            call()
        assert FAKE_KEY not in str(ei.value)
        assert ei.value.message


def test_not_configured():
    for db in (dbmod.Database("", FAKE_KEY), dbmod.Database("https://x.supabase.co", "")):
        with pytest.raises(dbmod.NotConfigured):
            db.health()


def test_unavailable_message_mentions_pause():
    with pytest.raises(dbmod.Unavailable) as ei:
        mock_db(raises(httpx.ConnectError)).health()
    assert "paused" in ei.value.message


def test_unknown_project_host_says_check_url(monkeypatch):
    monkeypatch.setattr("app.db._resolves", lambda host: host == "supabase.co")
    with pytest.raises(dbmod.Unavailable) as ei:
        mock_db(raises(httpx.ConnectError)).health()
    assert "SUPABASE_URL" in ei.value.message and "example.supabase.co" in ei.value.message
    assert FAKE_KEY not in ei.value.message


def test_offline_keeps_generic_message(monkeypatch):
    monkeypatch.setattr("app.db._resolves", lambda host: False)
    with pytest.raises(dbmod.Unavailable) as ei:
        mock_db(raises(httpx.ConnectError)).health()
    assert "paused" in ei.value.message


def test_no_automatic_retries_of_writes():
    calls = []
    def handler(request):
        calls.append(request.method)
        return httpx.Response(503, text="down")
    with pytest.raises(dbmod.Unavailable):
        mock_db(handler).create({"company": "A"})
    assert calls == ["POST"]


def test_secret_key_only_in_auth_headers_and_never_logged(caplog):
    seen = []
    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=[])
    caplog.set_level(logging.DEBUG)
    for name in ("httpx", "httpcore", "postgrest", "supabase"):
        caplog.set_level(logging.DEBUG, logger=name)
    db = mock_db(handler)
    db.list()
    db.find_duplicates(url="https://a.com/x")
    for r in seen:
        assert FAKE_KEY not in str(r.url)
        assert FAKE_KEY not in r.content.decode()
        assert r.headers["apikey"] == FAKE_KEY
    assert FAKE_KEY not in caplog.text
    assert FAKE_KEY not in repr(db.__dict__.get("_client"))
