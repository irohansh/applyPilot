import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app

from . import pgstack

FAKE_KEY = "sb_secret_TEST_KEY_MUST_NOT_LEAK_123"


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch):
    """Connection-failure diagnosis looks hosts up; keep tests off the network."""
    monkeypatch.setattr("app.db._resolves", lambda host: True)


@pytest.fixture
def settings(tmp_path):
    resumes = tmp_path / "resumes"
    resumes.mkdir()
    (resumes / "swe.pdf").write_bytes(b"%PDF-1.4 test")
    (resumes / "notes.txt").write_text("ignored")
    return Settings(resumes_dir=resumes, profile_path=tmp_path / "profile.json",
                    host="127.0.0.1", port=0,
                    supabase_url="https://example.supabase.co", supabase_key=FAKE_KEY)


# ---- local Postgres + PostgREST (real SQL, real supabase-py) ---------------

@pytest.fixture(scope="session")
def stack():
    if not pgstack.available():
        pytest.skip("podman not installed; database tests need a local Postgres")
    pgstack.start()
    yield
    pgstack.stop()


@pytest.fixture
def db(stack):
    pgstack.wipe()
    return Database(pgstack.BASE_URL, pgstack.SERVICE_KEY, transport=pgstack.RestPrefixTransport())


@pytest.fixture
def client(settings, db):
    app = create_app(settings, db=db, extra_hosts={"testserver"})
    with TestClient(app) as c:
        yield c


# ---- canned HTTP responses (failure modes) -----------------------------------

def mock_db(handler, key: str = FAKE_KEY) -> Database:
    return Database("https://example.supabase.co", key, transport=httpx.MockTransport(handler))


@pytest.fixture
def down_client(settings):
    """App whose Supabase is unreachable."""
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)
    app = create_app(settings, db=mock_db(handler), extra_hosts={"testserver"})
    with TestClient(app) as c:
        yield c
