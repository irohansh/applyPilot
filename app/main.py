"""FastAPI app: tracker dashboard + JSON API. Run with `python -m app`."""

from __future__ import annotations

import csv
import io
import itertools
import os
import re
import tempfile
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator, Literal
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, field_validator

from .config import Settings, load_settings
from .db import STATUSES, Database, DatabaseError
from .jobs import clean_http_url, parse_job_url
from .filler.worker import BrowserWorker, Busy, Job
from . import outreach as ot
from .gmail import Gmail, GmailError
from .sender import Sender, start_of_today
from .run_state import RunState

HERE = Path(__file__).resolve().parent
RESUME_SUFFIXES = {".pdf", ".docx"}
RESUME_MAGIC = {".pdf": b"%PDF-", ".docx": b"PK\x03\x04"}   # .docx is a zip
RESUME_MAX_BYTES = 10 * 1024 * 1024
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
CSV_COLUMNS = ("company", "role", "status", "applied_on", "follow_up_on", "job_id", "url",
               "resume", "notes", "created_at", "updated_at", "id")

Status = Literal["Draft", "Applied", "OA", "Interview", "Offer", "Rejected"]
FollowUp = Literal["", "overdue", "week", "none"]
assert set(Status.__args__) == set(STATUSES)


class _UrlMixin(BaseModel):
    @field_validator("url", check_fields=False)
    @classmethod
    def _http_only(cls, v):
        return v if v is None else clean_http_url(v)


class ApplicationIn(_UrlMixin):
    # Set by the browser (crypto.randomUUID) when the form opens, so Retry
    # after a save that actually went through can't create a second row.
    id: UUID | None = None
    company: str = Field("", max_length=300)
    role: str = Field("", max_length=300)
    job_id: str = Field("", max_length=200)
    url: str = Field("", max_length=2000)
    resume: str = Field("", max_length=300)
    status: Status = "Draft"
    applied_on: date | None = None
    follow_up_on: date | None = None
    notes: str = Field("", max_length=10_000)
    force: bool = False  # create even if it looks like a duplicate


class ApplicationPatch(_UrlMixin):
    company: str | None = Field(None, max_length=300)
    role: str | None = Field(None, max_length=300)
    job_id: str | None = Field(None, max_length=200)
    url: str | None = Field(None, max_length=2000)
    resume: str | None = Field(None, max_length=300)
    status: Status | None = None
    applied_on: date | None = None
    follow_up_on: date | None = None
    notes: str | None = Field(None, max_length=10_000)


class RunCheckIn(_UrlMixin):
    url: str = Field(..., min_length=1, max_length=2000)
    resume: str = Field(..., min_length=1, max_length=300)


class RunStartIn(RunCheckIn):
    force: bool = False   # start even though it looks like a duplicate


class TemplateIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    subject: str = Field("", max_length=300, pattern=r"^[^\r\n]*$")
    body: str = Field("", max_length=20_000)


class ParseIn(BaseModel):
    text: str = Field(..., max_length=200_000)


class RecipientIn(BaseModel):
    email: str = Field(..., max_length=320)
    name: str = Field("", max_length=200)


class PreviewIn(BaseModel):
    application_id: UUID | None = None
    subject: str = Field(..., max_length=300)
    body: str = Field(..., max_length=20_000)
    recipients: list[RecipientIn] = Field(..., max_length=ot.MAX_RECIPIENTS)


class MailIn(BaseModel):
    id: UUID                      # from the browser, so a retried Send can't double-send
    email: str = Field(..., max_length=320)
    name: str = Field("", max_length=200)
    subject: str = Field(..., max_length=300)
    body: str = Field(..., max_length=20_000)


class SendIn(BaseModel):
    application_id: UUID | None = None
    resume: str = Field("", max_length=300)
    mails: list[MailIn] = Field(..., min_length=1, max_length=ot.MAX_RECIPIENTS)
    confirm_repeat: list[str] = Field(default_factory=list, max_length=ot.MAX_RECIPIENTS)


class OutreachPatch(BaseModel):
    status: Literal["replied", "sent", "queued", "cancelled"]


class RunContinueIn(BaseModel):
    answers: dict[str, str | list[str]] = Field(default_factory=dict, max_length=200)
    remember: list[str] = Field(default_factory=list, max_length=200)


def _csv_cell(v) -> str:
    """Neutralise spreadsheet formulas (CSV injection) in exported text."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def create_app(settings: Settings | None = None, *, db: Database | None = None,
               extra_hosts: set[str] = frozenset(), worker=None, gmail=None, sender=None) -> FastAPI:
    settings = settings or load_settings()
    db = db or Database(settings.supabase_url, settings.supabase_key)
    gmail = gmail or Gmail(settings.gmail_client_id, settings.gmail_client_secret, settings.gmail_token_path)
    sender = sender or Sender(db, gmail, settings.resumes_dir, daily_limit=settings.outreach_daily_limit,
                              delay_seconds=settings.outreach_delay_seconds)
    connect_state = {"running": False, "error": ""}
    run = worker.run if worker is not None else RunState()
    worker = worker or BrowserWorker(settings, db, run)
    allowed_hosts = LOCAL_HOSTS | set(extra_hosts)

    @asynccontextmanager
    async def lifespan(app):
        yield
        worker.shutdown()
        sender.stop()

    app = FastAPI(title="ApplyPilot", docs_url="/api/docs", redoc_url=None, lifespan=lifespan)
    app.state.db = db
    app.state.run = run
    app.state.worker = worker
    app.state.gmail = gmail
    app.state.sender = sender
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

    @app.exception_handler(DatabaseError)
    async def database_error(request: Request, exc: DatabaseError):
        return JSONResponse(status_code=exc.http_status,
                            content={"detail": exc.message, "kind": exc.kind})

    def list_resumes() -> list[dict]:
        d = settings.resumes_dir
        if not d.is_dir():
            return []
        return [
            {"name": p.name, "size": p.stat().st_size}
            for p in sorted(d.iterdir(), key=lambda p: p.name.lower())
            if p.is_file() and p.suffix.lower() in RESUME_SUFFIXES
        ]

    def safe_resume_name(raw: str) -> str:
        """Basename only, conservative characters, allowed extension."""
        name = Path(raw.replace("\\", "/")).name
        stem, suffix = os.path.splitext(name)
        suffix = suffix.lower()
        if suffix not in RESUME_SUFFIXES:
            raise HTTPException(400, "Resume must be a .pdf or .docx file")
        stem = re.sub(r"[^A-Za-z0-9 ._()-]+", "_", stem).strip(" ._")[:100]
        if not stem:
            raise HTTPException(400, "Resume file name is empty")
        return stem + suffix

    def search_filters(q, status, follow_up, applied_from, applied_to, resume) -> dict:
        bad = [s for s in status if s not in STATUSES]
        if bad:
            raise HTTPException(400, f"status must be one of {STATUSES}")
        return dict(q=q, statuses=status, follow_up=follow_up, applied_from=applied_from,
                    applied_to=applied_to, resume=resume)

    # ---- pages ----------------------------------------------------------------

    @app.get("/")
    def dashboard(request: Request):
        return templates.TemplateResponse(
            request, "index.html", {"statuses": STATUSES, "resumes": list_resumes()}
        )

    # ---- health -----------------------------------------------------------------

    @app.get("/api/health")
    def health():
        return db.health()

    # ---- applications -------------------------------------------------------------

    @app.get("/api/applications")
    def list_applications(q: str = "", status: list[str] = Query([]), follow_up: FollowUp = "",
                          applied_from: date | None = None, applied_to: date | None = None,
                          resume: str = ""):
        return db.list(**search_filters(q, status, follow_up, applied_from, applied_to, resume))

    @app.post("/api/applications", status_code=201)
    def create_application(body: ApplicationIn):
        data = body.model_dump(exclude={"force", "id"})
        app_id = str(body.id) if body.id else None
        info = parse_job_url(data["url"])
        data["company"] = data["company"] or info.company
        data["job_id"] = data["job_id"] or info.job_id
        if not body.force:
            dups = db.find_duplicates(url=data["url"], company=data["company"],
                                      job_id=data["job_id"], role=data["role"], exclude_id=app_id)
            if dups:
                return JSONResponse(status_code=409, content={
                    "detail": "Possible duplicate application", "duplicates": dups})
        return db.create(data, app_id=app_id)

    @app.get("/api/applications/{app_id}")
    def get_application(app_id: UUID):
        row = db.get(str(app_id))
        if row is None:
            raise HTTPException(404, "Not found")
        return row

    @app.patch("/api/applications/{app_id}")
    def update_application(app_id: UUID, body: ApplicationPatch):
        row = db.update(str(app_id), body.model_dump(exclude_unset=True))
        if row is None:
            raise HTTPException(404, "Not found")
        return row

    @app.delete("/api/applications/{app_id}", status_code=204)
    def delete_application(app_id: UUID):
        if not db.delete(str(app_id)):
            raise HTTPException(404, "Not found")

    @app.get("/api/duplicates")
    def duplicates(url: str = "", company: str = "", job_id: str = "", role: str = "",
                   exclude_id: UUID | None = None):
        return db.find_duplicates(url=url, company=company, job_id=job_id, role=role,
                                  exclude_id=str(exclude_id) if exclude_id else None)

    @app.get("/api/export.csv")
    def export_csv(q: str = "", status: list[str] = Query([]), follow_up: FollowUp = "",
                   applied_from: date | None = None, applied_to: date | None = None,
                   resume: str = ""):
        filters = search_filters(q, status, follow_up, applied_from, applied_to, resume)
        rows = db.iter_search(**filters)
        first = next(rows, None)  # fail before streaming starts if Supabase is down

        def generate() -> Iterator[str]:
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(CSV_COLUMNS)
            yield "﻿" + buf.getvalue()  # BOM so Excel reads UTF-8
            if first is None:
                return
            for row in itertools.chain([first], rows):
                buf.seek(0)
                buf.truncate()
                w.writerow([_csv_cell(row.get(c)) for c in CSV_COLUMNS])
                yield buf.getvalue()

        name = f"applications-{date.today().isoformat()}.csv"
        return StreamingResponse(generate(), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---- referral outreach ------------------------------------------------------------

    @app.get("/outreach")
    def outreach_page(request: Request):
        return templates.TemplateResponse(request, "outreach.html", {
            "resumes": list_resumes(), "placeholders": ot.PLACEHOLDERS})

    @app.get("/api/gmail/status")
    def gmail_status():
        out = {"configured": gmail.configured, "connected": gmail.connected,
               "config_problem": gmail.config_problem(),
               "connecting": connect_state["running"], "connect_error": connect_state["error"],
               "daily_limit": settings.outreach_daily_limit, "delay_seconds": settings.outreach_delay_seconds,
               "sender": sender.snapshot()}
        try:
            out["sent_today"] = sender.sent_today()
            out["queued"] = len(db.list_outreach(statuses=["queued"]))
            out["db_ready"] = True
        except DatabaseError as e:
            out.update(sent_today=None, queued=None, db_ready=False, db_error=e.message)
        return out

    @app.post("/api/gmail/connect", status_code=202)
    def gmail_connect():
        if problem := gmail.config_problem():
            raise HTTPException(400, problem)
        if connect_state["running"]:
            return {"ok": True}

        def flow():
            connect_state.update(running=True, error="")
            try:
                gmail.connect()
            except GmailError as e:
                connect_state["error"] = e.message
            except Exception as e:     # browser closed, timeout, ...
                connect_state["error"] = f"Connecting failed ({type(e).__name__})"
            finally:
                connect_state["running"] = False
        threading.Thread(target=flow, name="gmail-connect", daemon=True).start()
        return {"ok": True}

    @app.post("/api/gmail/disconnect")
    def gmail_disconnect():
        if sender.running:
            raise HTTPException(409, "Stop sending first.")
        gmail.disconnect()
        return {"ok": True}

    @app.get("/api/templates")
    def list_templates():
        return db.list_templates()

    @app.post("/api/templates", status_code=201)
    def create_template(body: TemplateIn):
        return db.save_template(body.model_dump())

    @app.put("/api/templates/{template_id}")
    def update_template(template_id: UUID, body: TemplateIn):
        return db.save_template(body.model_dump(), template_id=str(template_id))

    @app.delete("/api/templates/{template_id}", status_code=204)
    def delete_template(template_id: UUID):
        if not db.delete_template(str(template_id)):
            raise HTTPException(404, "Template not found")

    def previous_by_email(emails: list[str]) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for row in db.previous_contacts(emails):
            out.setdefault(row["email"], []).append(row)
        return out

    @app.post("/api/outreach/parse")
    def parse_recipients(body: ParseIn):
        recips = ot.parse_recipients(body.text)
        if len([r for r in recips if r.valid and not r.duplicate]) > ot.MAX_RECIPIENTS:
            raise HTTPException(422, f"At most {ot.MAX_RECIPIENTS} recipients at a time")
        good = [r.email for r in recips if r.valid and not r.duplicate]
        return {"recipients": [r.to_dict() for r in recips], "previous": previous_by_email(good)}

    def application_or_404(app_id: UUID | None) -> dict | None:
        if app_id is None:
            return None
        a = db.get(str(app_id))
        if a is None:
            raise HTTPException(404, "Application not found")
        return a

    @app.post("/api/outreach/preview")
    def preview(body: PreviewIn):
        a = application_or_404(body.application_id)
        prev = previous_by_email([r.email.strip().lower() for r in body.recipients])
        mails = []
        for r in body.recipients:
            email = r.email.strip().lower()
            ctx = ot.context(a, r.name)
            subject, text = ot.render(body.subject, ctx), ot.render(body.body, ctx)
            probs = ([] if ot.valid_email(email) else ["Not a valid email address"]) + ot.problems(subject, text)
            mails.append({"email": email, "name": r.name, "subject": subject, "body": text,
                          "problems": probs, "previous": prev.get(email, [])})
        return {"mails": mails}

    @app.post("/api/outreach/send", status_code=202)
    def send(body: SendIn):
        if not gmail.connected:
            raise HTTPException(409, "Connect Gmail first.")
        db.outreach_health()
        a = application_or_404(body.application_id)
        if body.resume and body.resume not in {r["name"] for r in list_resumes()}:
            raise HTTPException(400, "Unknown resume; upload it first")
        seen, bad = set(), []
        for m in body.mails:
            email = m.email.strip().lower()
            probs = ([] if ot.valid_email(email) else ["not a valid address"]) + ot.problems(m.subject, m.body)
            if email in seen:
                probs.append("listed twice")
            seen.add(email)
            if probs:
                bad.append(f"{email}: {'; '.join(probs)}")
        if bad:
            raise HTTPException(422, "Fix these first: " + " | ".join(bad[:5]))
        prev = previous_by_email(sorted(seen))
        unconfirmed = sorted(set(prev) - {e.strip().lower() for e in body.confirm_repeat})
        if unconfirmed:
            return JSONResponse(status_code=409, content={
                "detail": "You've mailed some of these people before.", "kind": "repeat",
                "previous": {e: prev[e] for e in unconfirmed}})
        used = db.count_sent_since(start_of_today())
        left = settings.outreach_daily_limit - used
        if len(body.mails) > left:
            raise HTTPException(409, f"Daily limit is {settings.outreach_daily_limit}: "
                                     f"{max(left, 0)} left today, you're sending {len(body.mails)}.")
        rows = db.add_outreach([{
            "id": str(m.id), "application_id": a["id"] if a else None, "email": m.email, "name": m.name,
            "subject": m.subject, "body": m.body, "resume": body.resume, "status": "queued"} for m in body.mails])
        sender.start()
        return {"queued": len(rows), "delay_seconds": settings.outreach_delay_seconds}

    @app.get("/api/outreach")
    def list_outreach(application_id: UUID | None = None):
        return db.list_outreach(application_id=str(application_id) if application_id else None)

    @app.patch("/api/outreach/{outreach_id}")
    def patch_outreach(outreach_id: UUID, body: OutreachPatch):
        cur = db.get_outreach(str(outreach_id))
        if cur is None:
            raise HTTPException(404, "Mail not found")
        allowed = {"sent": {"replied"}, "replied": {"sent"}, "failed": {"queued"}, "queued": {"cancelled"},
                   "cancelled": {"queued"}}
        if body.status not in allowed.get(cur["status"], set()):
            raise HTTPException(409, f"Can't change a {cur['status']} mail to {body.status}.")
        changes = {"status": body.status}
        if body.status == "replied":
            changes["replied_at"] = datetime.now(timezone.utc).isoformat()
        elif cur["status"] == "replied":
            changes["replied_at"] = None
        if body.status == "queued":
            changes["error"] = ""
        return db.update_outreach(str(outreach_id), changes)

    @app.post("/api/outreach/resume", status_code=202)
    def resume_sending():
        if not gmail.connected:
            raise HTTPException(409, "Connect Gmail first.")
        sender.start()
        return sender.snapshot()

    @app.post("/api/outreach/stop")
    def stop_sending():
        sender.stop()
        return {"ok": True}

    @app.post("/api/outreach/cancel-queued")
    def cancel_queued():
        sender.stop()
        sender.join(timeout=5)
        n = 0
        for row in db.list_outreach(statuses=["queued"]):
            db.update_outreach(row["id"], {"status": "cancelled"})
            n += 1
        return {"cancelled": n}

    # ---- resumes & run ----------------------------------------------------------------

    @app.get("/api/resumes")
    def resumes():
        return list_resumes()

    @app.post("/api/resumes", status_code=201)
    async def upload_resume(file: UploadFile = File(...), replace: bool = Form(False)):
        """Save an uploaded resume into resumes/ (the only thing this app writes
        there). Checks type by content, caps size, never overwrites silently."""
        name = safe_resume_name(file.filename or "")
        data = await file.read(RESUME_MAX_BYTES + 1)
        if len(data) > RESUME_MAX_BYTES:
            raise HTTPException(413, "Resume is larger than 10 MB")
        if not data.startswith(RESUME_MAGIC[Path(name).suffix]):
            raise HTTPException(400, f"That file isn't a valid {Path(name).suffix} document")
        d = settings.resumes_dir
        d.mkdir(parents=True, exist_ok=True)
        target = d / name
        if target.exists() and not replace:
            raise HTTPException(409, f"{name} already exists")
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, target)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return {"name": name, "resumes": list_resumes()}

    @app.post("/api/run/check")
    def run_check(body: RunCheckIn):
        """Pre-flight for a run: Supabase must be reachable (so the result can
        be saved), the resume must exist, and duplicates are flagged."""
        if body.resume not in {r["name"] for r in list_resumes()}:
            raise HTTPException(400, "Unknown resume; upload it first")
        db.health()
        info = parse_job_url(body.url)
        dups = db.find_duplicates(url=body.url, company=info.company, job_id=info.job_id)
        return {"job": info.to_dict(), "duplicates": dups}

    @app.post("/api/run/start")
    def run_start(body: RunStartIn):
        """Start filling: Supabase must be reachable (a Draft is saved first),
        and you're warned about duplicates unless force is set."""
        if worker.busy:
            raise HTTPException(409, "A run is already in progress. Stop it first.")
        if body.resume not in {r["name"] for r in list_resumes()}:
            raise HTTPException(400, "Unknown resume; upload it first")
        db.health()
        info = parse_job_url(body.url)
        dups = db.find_duplicates(url=body.url, company=info.company, job_id=info.job_id)
        draft = next((d for d in dups if d["status"] == "Draft" and d["match"] == "same link"), None)
        others = [d for d in dups if d is not draft]
        if others and not body.force:
            return JSONResponse(status_code=409, content={
                "detail": "You may have applied to this job already.", "kind": "duplicate", "duplicates": others})
        if draft:
            app_id = draft["id"]
            if draft.get("resume") != body.resume:
                db.update(app_id, {"resume": body.resume})
        else:
            app_id = db.create({"company": info.company, "job_id": info.job_id, "url": body.url,
                                "resume": body.resume, "status": "Draft"})["id"]
        try:
            worker.start(Job(url=body.url, resume_path=settings.resumes_dir / body.resume,
                             resume_name=body.resume, application_id=app_id, ats=info.ats))
        except Busy as e:
            raise HTTPException(409, str(e))
        return run.snapshot()

    @app.post("/api/run/continue")
    def run_continue(body: RunContinueIn):
        if run.phase not in ("paused", "review"):
            raise HTTPException(409, "The run isn't waiting for you.")
        worker.cont(body.answers, body.remember)
        return {"ok": True}

    @app.post("/api/run/stop")
    def run_stop():
        if not worker.busy:
            raise HTTPException(409, "No run in progress.")
        worker.stop()
        return {"ok": True}

    @app.post("/api/run/mark-applied")
    def run_mark_applied():
        app_id = run.application_id
        if not app_id:
            raise HTTPException(409, "This run has no saved application.")
        row = db.update(app_id, {"status": "Applied"})
        if row is None:
            raise HTTPException(404, "The application was deleted from the tracker.")
        msg = f"Saved as Applied. Follow-up on {row.get('follow_up_on') or 'not set'}."
        run.pause("applied", msg)
        run.log("Marked Applied from the dashboard.")
        if worker.busy:
            worker.applied(msg)
        return row

    @app.get("/api/run")
    def run_status():
        return run.snapshot()

    return app
