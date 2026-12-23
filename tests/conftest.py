import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    resumes = tmp_path / "resumes"
    resumes.mkdir()
    (resumes / "swe.pdf").write_bytes(b"%PDF-1.4 test")
    (resumes / "notes.txt").write_text("ignored")
    return Settings(
        db_path=tmp_path / "data" / "test.db",
        resumes_dir=resumes,
        profile_path=tmp_path / "profile.json",
        host="127.0.0.1",
        port=0,
    )


@pytest.fixture
def db(settings):
    return Database(settings.db_path)


@pytest.fixture
def client(settings):
    app = create_app(settings, extra_hosts={"testserver"})
    with TestClient(app) as c:
        yield c
