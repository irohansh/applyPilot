"""FastAPI app: dashboard + JSON API. Run with `python -m app`."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from .config import Settings, load_settings
from .db import STATUSES, Database
from .jobs import clean_http_url, parse_job_url
from .run_state import RunState

HERE = Path(__file__).resolve().parent
RESUME_SUFFIXES = {".pdf", ".docx"}
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

Status = Literal["Draft", "Applied", "OA", "Interview", "Offer", "Rejected"]
assert set(Status.__args__) == set(STATUSES)


class ApplicationIn(BaseModel):
    company: str = Field("", max_length=300)
    role: str = Field("", max_length=300)
    job_id: str = Field("", max_length=200)
    url: str = Field("", max_length=2000)
    resume: str = Field("", max_length=300)
    status: Status = "Draft"
    applied_on: date | None = None
    notes: str = Field("", max_length=10_000)
    force: bool = False  # create even if it looks like a duplicate

    @field_validator("url")
    @classmethod
    def _http_only(cls, v):
        return v if v is None else clean_http_url(v)


class ApplicationPatch(BaseModel):
    company: str | None = Field(None, max_length=300)
    role: str | None = Field(None, max_length=300)
    job_id: str | None = Field(None, max_length=200)
    url: str | None = Field(None, max_length=2000)
    resume: str | None = Field(None, max_length=300)
    status: Status | None = None
    applied_on: date | None = None
    notes: str | None = Field(None, max_length=10_000)

    @field_validator("url")
    @classmethod
    def _http_only(cls, v):
        return v if v is None else clean_http_url(v)


class RunCheckIn(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)
    resume: str = Field(..., min_length=1, max_length=300)

    @field_validator("url")
    @classmethod
    def _http_only(cls, v):
        return v if v is None else clean_http_url(v)


def create_app(settings: Settings | None = None, *, extra_hosts: set[str] = frozenset()) -> FastAPI:
    settings = settings or load_settings()
    db = Database(settings.db_path)
    run = RunState()
    allowed_hosts = LOCAL_HOSTS | set(extra_hosts)

    app = FastAPI(title="ApplyPilot", docs_url="/api/docs", redoc_url=None)
    app.state.db = db
    app.state.run = run
    app.state.settings = settings
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Blocks DNS-rebinding (Host) and other websites posting to this
        # local server (Origin), since there is no login.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in allowed_hosts:
            return PlainTextResponse("Forbidden host", status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin and (urlsplit(origin).hostname or "") not in allowed_hosts:
                return PlainTextResponse("Forbidden origin", status_code=403)
        return await call_next(request)

    def list_resumes() -> list[dict]:
        d = settings.resumes_dir
        if not d.is_dir():
            return []
        return [
            {"name": p.name, "size": p.stat().st_size}
            for p in sorted(d.iterdir(), key=lambda p: p.name.lower())
            if p.is_file() and p.suffix.lower() in RESUME_SUFFIXES
        ]

    # ---- pages ------------------------------------------------------------

    @app.get("/")
    def dashboard(request: Request):
        return templates.TemplateResponse(
            request, "index.html", {"statuses": STATUSES, "resumes": list_resumes()}
        )

    # ---- applications -----------------------------------------------------

    @app.get("/api/applications")
    def list_applications(q: str = "", status: str = ""):
        if status and status not in STATUSES:
            raise HTTPException(400, f"status must be one of {STATUSES}")
        return db.list(q=q, status=status)

    @app.post("/api/applications", status_code=201)
    def create_application(body: ApplicationIn):
        data = body.model_dump(exclude={"force"})
        info = parse_job_url(data["url"])
        data["company"] = data["company"] or info.company
        data["job_id"] = data["job_id"] or info.job_id
        if not body.force:
            dups = db.find_duplicates(url=data["url"], company=data["company"],
                                      job_id=data["job_id"], role=data["role"])
            if dups:
                return JSONResponse(status_code=409, content={
                    "detail": "Possible duplicate application", "duplicates": dups})
        return db.create(data)

    @app.get("/api/applications/{app_id}")
    def get_application(app_id: int):
        row = db.get(app_id)
        if row is None:
            raise HTTPException(404, "Not found")
        return row

    @app.patch("/api/applications/{app_id}")
    def update_application(app_id: int, body: ApplicationPatch):
        row = db.update(app_id, body.model_dump(exclude_unset=True))
        if row is None:
            raise HTTPException(404, "Not found")
        return row

    @app.delete("/api/applications/{app_id}", status_code=204)
    def delete_application(app_id: int):
        if not db.delete(app_id):
            raise HTTPException(404, "Not found")

    @app.get("/api/duplicates")
    def duplicates(url: str = "", company: str = "", job_id: str = "", role: str = "",
                   exclude_id: int | None = None):
        return db.find_duplicates(url=url, company=company, job_id=job_id, role=role,
                                  exclude_id=exclude_id)

    # ---- resumes & run ----------------------------------------------------

    @app.get("/api/resumes")
    def resumes():
        return list_resumes()

    @app.post("/api/run/check")
    def run_check(body: RunCheckIn):
        """Pre-flight for a run: parse the link, check the resume, warn on duplicates."""
        if body.resume not in {r["name"] for r in list_resumes()}:
            raise HTTPException(400, "Unknown resume; put the file in resumes/")
        url = body.url
        info = parse_job_url(url)
        dups = db.find_duplicates(url=url, company=info.company, job_id=info.job_id)
        return {"job": info.to_dict(), "duplicates": dups}

    @app.get("/api/run")
    def run_status():
        return run.snapshot()

    return app
