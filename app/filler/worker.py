"""The browser worker: one thread owns Playwright and a persistent, headed
Chromium profile (data/browser-profile, so logins persist). The dashboard
talks to it through a command queue.

Run loop, per page:
  blockers (login / CAPTCHA) → pause
  no form yet → open it (Lever /apply, or an Apply button outside the form)
  resolve + fill empty fields → anything needing the user → pause
  validation errors → refill, stop after 2 tries
  Next (clearly not a submit) → click; the same page 3 times → stop
  Submit present → review: the user clicks Submit; we watch for confirmation

It never clicks a submit button and never touches CAPTCHAs.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error as PwError
from playwright.sync_api import sync_playwright

from .. import profile as prof
from ..config import Settings
from ..db import DatabaseError
from ..jobs import parse_job_url
from ..resume_text import ResumeError, resume_text
from ..run_state import RunState
from . import browser as br
from .answers import ASK_MESSAGES, Decision, Resolver
from .classify import Field, norm, standard_key, standard_value
from .llm import Answerer

log = logging.getLogger("applypilot.worker")

MAX_ERROR_TRIES = 2
MAX_SAME_PAGE = 2
MAX_FILL_TRIES = 2


class Stopped(Exception):
    pass


class Busy(Exception):
    pass


@dataclass
class Job:
    url: str
    resume_path: Path
    resume_name: str
    application_id: str | None
    ats: str = "other"


class BrowserWorker:
    def __init__(self, settings: Settings, db, run: RunState, *, answerer_factory=None):
        self.settings = settings
        self.db = db
        self.run = run
        self._answerer_factory = answerer_factory or self._default_answerer
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._active = threading.Event()
        self._ctx = None
        self._page = None
        self._lock = threading.Lock()

    # ---- API side (called from request threads) --------------------------------------

    @property
    def busy(self) -> bool:
        return self._active.is_set()

    def start(self, job: Job) -> None:
        with self._lock:
            if self._active.is_set():
                raise Busy("A run is already in progress")
            self._active.set()
            self.run.reset(phase="running", url=job.url, resume=job.resume_name,
                           application_id=job.application_id)
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._main, name="browser-worker", daemon=True)
                self._thread.start()
            self._q.put(("start", job))

    def cont(self, answers: dict | None = None, remember: list[str] | None = None) -> None:
        self._q.put(("continue", answers or {}, set(remember or [])))

    def stop(self) -> None:
        self._q.put(("stop",))

    def applied(self, message: str = "Saved as Applied.") -> None:
        self._q.put(("applied", message))

    def call_in_browser(self, fn, timeout: float = 30.0):
        """Run fn(page) on the worker thread while it waits for you. In-process
        only (used by tests to act as the user); not exposed over HTTP."""
        box: queue.Queue = queue.Queue()
        self._q.put(("call", fn, box))
        ok, value = box.get(timeout=timeout)
        if not ok:
            raise value
        return value

    def shutdown(self) -> None:
        if self._thread and self._thread.is_alive():
            self._q.put(("shutdown",))
            self._thread.join(timeout=10)

    # ---- worker thread ---------------------------------------------------------------

    def _default_answerer(self):
        s = self.settings
        return Answerer(s.anthropic_key, s.model, s.effort) if s.anthropic_key else None

    def _main(self) -> None:
        try:
            with sync_playwright() as pw:
                self._pw = pw
                while True:
                    cmd = self._q.get()
                    if cmd[0] == "shutdown":
                        break
                    if cmd[0] == "start":
                        try:
                            self._run(cmd[1])
                        finally:
                            self._active.clear()
                self._close_ctx()
        except Exception as e:   # Playwright failed to start, etc.
            log.exception("browser worker crashed")
            self.run.pause("error", f"Browser worker failed: {type(e).__name__}: {e}")
            self._active.clear()

    def _context(self):
        if self._ctx is None:
            d = self.settings.browser_profile_dir
            d.mkdir(parents=True, exist_ok=True)
            size = {"viewport": {"width": 1280, "height": 1000}} if self.settings.headless else {"no_viewport": True}
            self._ctx = self._pw.chromium.launch_persistent_context(
                str(d), headless=self.settings.headless, **size)
            self._ctx.on("close", lambda *_: setattr(self, "_ctx", None))
        return self._ctx

    def _close_ctx(self) -> None:
        if self._ctx is not None:
            try:
                self._ctx.close()
            except PwError:
                pass
            self._ctx = None

    # ---- commands while running --------------------------------------------------------

    def _drain(self) -> None:
        """Non-blocking: honour Stop while working."""
        while True:
            try:
                cmd = self._q.get_nowait()
            except queue.Empty:
                return
            if cmd[0] in ("stop", "shutdown"):
                if cmd[0] == "shutdown":
                    self._q.put(cmd)
                raise Stopped("Stopped by you.")
            if cmd[0] == "applied":
                raise _Done(cmd[1])
            if cmd[0] == "call":
                self._do_call(cmd, self._page)

    def _wait(self, page, *, timeout: float | None = None):
        """Block until the user acts. Returns the command tuple or None on timeout."""
        waited = 0.0
        while timeout is None or waited < timeout:
            if page.is_closed():
                raise Stopped("The browser tab was closed.")
            try:
                cmd = self._q.get(timeout=0.5)
            except queue.Empty:
                waited += 0.5
                continue
            if cmd[0] in ("stop", "shutdown"):
                if cmd[0] == "shutdown":
                    self._q.put(cmd)
                raise Stopped("Stopped by you.")
            if cmd[0] == "call":
                self._do_call(cmd, page)
                continue
            if cmd[0] in ("continue", "applied"):
                return cmd
        return None

    @staticmethod
    def _do_call(cmd, page) -> None:
        try:
            cmd[2].put((True, cmd[1](page)))
        except Exception as e:  # handed back to the caller
            cmd[2].put((False, e))

    # ---- the run ---------------------------------------------------------------------

    def _run(self, job: Job) -> None:
        run = self.run
        page = None
        try:
            profile = prof.load_profile(self.settings.profile_path)
            if not profile:
                run.log("profile.json is missing or empty; standard fields will need you.", "warn")
            resume = resume_text(job.resume_path)
            answerer = self._answerer_factory()
            if answerer is None:
                run.log("No ANTHROPIC_API_KEY: custom questions will need you.", "warn")
            ctx = self._context()
            page = ctx.new_page()
            self._page = page
            page.bring_to_front()
            run.log(f"Opening {job.url}")
            page.goto(job.url, wait_until="domcontentloaded", timeout=45000)
            self._settle(page)
            st = _RunVars(profile=profile, resolver=Resolver(profile, resume, job.resume_path, answerer, run.log))
            while True:
                outcome = self._page_loop(page, job, st)
                if outcome == "review":
                    if self._review(page, job):
                        return
                    # the user pressed Continue during review: go through the page again
                    continue
        except _Done as e:
            run.pause("applied", str(e) or "Saved as Applied.")
        except Stopped as e:
            run.pause("stopped", f"{e} The browser stays open; finish by hand and use Mark as applied if you submit.")
            run.log(str(e), "warn")
        except (ResumeError, prof.ProfileError) as e:
            run.pause("error", str(e))
            run.log(str(e), "error")
        except _Fail as e:
            run.pause("error", str(e) + " The browser stays open; you can finish by hand.")
            run.log(str(e), "error")
        except PwError as e:
            if page is not None and page.is_closed():
                run.pause("stopped", "The browser tab was closed.")
            else:
                msg = str(e).splitlines()[0][:200]
                run.pause("error", f"Browser error: {msg}")
                run.log(f"Browser error: {msg}", "error")

    def _settle(self, page) -> None:
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except PwError:
            pass
        page.wait_for_timeout(300)

    def _page_loop(self, page, job: Job, st: "_RunVars") -> str:
        run = self.run
        while True:
            self._drain()
            sc = br.scan(page)
            self._job_info(job, sc)
            if not st.resolver.job_page and sc.title:
                st.resolver.job_page = {"title": sc.title, "url": job.url}

            if sc.password and not any(f.kind != "file" for f in sc.fields if standard_key(f) != "email"):
                self._pause_user(page, st, "Please log in (or create the account) in the browser, then click Continue.", [])
                continue
            if sc.captcha:
                self._pause_user(page, st, "A CAPTCHA or human check is showing. Solve it in the browser, then click Continue.", [])
                continue

            nav0 = br.classify_buttons(sc)
            only_files = sc.fields and all(f.kind == "file" for f in sc.fields)
            if not sc.fields and st.pages:
                # A step without fields after the form started: Workday's Review page, or an info step.
                if nav0.submit:
                    return "review"
                if nav0.next:
                    sig = sc.signature()
                    st.next_clicks[sig] += 1
                    if st.next_clicks[sig] > MAX_SAME_PAGE:
                        raise _Fail(f"The same page came back after {MAX_SAME_PAGE} tries.")
                    run.log(f"Clicking “{nav0.next[0].text}”")
                    br.click(sc, nav0.next[0])
                    self._settle(page)
                    continue
            if not sc.fields or (only_files and not (nav0.next or nav0.submit or nav0.unsure)):
                if self._open_form(page, job, sc, st):
                    continue
                self._pause_user(page, st, "I couldn't find the application form. Open it in the browser, then click Continue.", [])
                continue

            sig = sc.signature()
            if sig != st.page_sig:
                st.page_sig = sig
                st.pages += 1
                run.set(page=st.pages)
                run.log(f"Page {st.pages}: {len(sc.fields)} fields")

            pending = self._fill_page(page, sc, st)
            if pending:
                self._pause_user(page, st, "Some fields need you. Answer below or in the browser, then click Continue.", pending)
                continue

            sc = br.scan(page)
            errs = [e for e in sc.errors if e.get("text") or e.get("fid")]
            if errs:
                st.error_tries[sig] += 1
                summary = "; ".join(sorted({e["text"] for e in errs if e.get("text")}))[:300] or "fields marked invalid"
                if st.error_tries[sig] > MAX_ERROR_TRIES:
                    raise _Fail(f"Errors persist after {MAX_ERROR_TRIES} tries: {summary}")
                run.log(f"Page shows errors ({summary}); trying again.", "warn")
                for e in errs:
                    st.decided.pop(e.get("fid"), None)
                    st.filled.discard(e.get("fid"))
                continue

            nav = br.classify_buttons(sc)
            if nav.submit:
                return "review"
            if nav.unsure:
                b = nav.unsure[0]
                self._pause_user(page, st, f"I'm not sure whether “{b.text}” submits the application, so I won't click it. "
                                           "If it's only the next step, click it yourself, then click Continue.", [])
                continue
            if nav.next:
                st.next_clicks[sig] += 1
                if st.next_clicks[sig] > MAX_SAME_PAGE:
                    raise _Fail(f"The same page came back after {MAX_SAME_PAGE} tries.")
                run.log(f"Clicking “{nav.next[0].text}”")
                br.click(sc, nav.next[0])
                self._settle(page)
                continue
            self._pause_user(page, st, "I can't find a Next or Submit button on this page. Move to the next step in the browser, then click Continue.", [])

    def _open_form(self, page, job: Job, sc, st: "_RunVars") -> bool:
        st.open_tries += 1
        if st.open_tries > 4:
            return False
        u = urlsplit(page.url)
        if u.netloc.endswith("lever.co") and not u.path.rstrip("/").endswith("/apply") \
                and re.fullmatch(r"/[^/]+/[0-9a-f-]{36}/?", u.path):
            self.run.log("Opening the Lever application form")
            page.goto(page.url.split("?")[0].rstrip("/") + "/apply", wait_until="domcontentloaded")
            self._settle(page)
            return True
        b = br.find_apply(sc)
        if b:
            self.run.log(f"Clicking “{b.text}”")
            pages_before = len(page.context.pages)
            br.click(sc, b)
            self._settle(page)
            if len(page.context.pages) > pages_before:   # opened in a new tab: follow it
                new = page.context.pages[-1]
                page.goto(new.url, wait_until="domcontentloaded")
                new.close()
                self._settle(page)
            return True
        return False

    # ---- fields ------------------------------------------------------------------------

    def _fill_page(self, page, sc, st: "_RunVars") -> list[dict]:
        run = self.run
        fields = {f.fid: f for f in sc.fields}

        # Fields we filled that came back empty: retry, then give up and ask.
        for fid in list(st.filled):
            f = fields.get(fid)
            if f and not f.filled and f.kind != "file":
                st.filled.discard(fid)
                st.fill_tries[fid] += 1
                st.decided.pop(fid, None)

        # Site defaults (e.g. Country preset to the US) that disagree with profile.json: correct once.
        for f in sc.fields:
            if f.filled and f.fid not in st.corrected and f.kind in ("select", "dropdown", "combobox"):
                key = standard_key(f)
                want = standard_value(key, st.profile) if key in ("country", "state") else ""
                st.corrected.add(f.fid)
                if want and norm(want) not in norm(str(f.value)):
                    run.log(f"“{_short(f.label, 50)}” was preset to {_short(f.value, 40)}; using your profile.")
                    f.value = ""
                    st.decided.pop(f.fid, None)

        todo = [f for f in sc.fields if not f.filled and f.fid not in st.decided and f.fid not in st.files_done]
        for f in todo:
            if f.kind in ("combobox", "dropdown") and not f.options and standard_key(f) != "city":
                f.options = br.read_options(page, sc, f)
        if todo:
            st.decided.update(st.resolver.resolve(todo))

        pending = []
        for f in sc.fields:
            if f.filled or f.fid in st.files_done:
                continue
            d = st.decided.get(f.fid)
            if d is None:
                continue
            if f.fid in st.user_answers:
                d = st.user_answers[f.fid]
            if d.action == "fill" and st.fill_tries[f.fid] >= MAX_FILL_TRIES:
                d = Decision(f.fid, "ask", kind="question", reason="I couldn't fill this automatically. Please fill it in the browser.")
            if d.action == "fill":
                hints = [prof.get(st.profile, "location.state"), prof.get(st.profile, "location.country")] \
                    if standard_key(f) == "city" else []
                ok = False
                for _ in range(MAX_FILL_TRIES):
                    ok = br.fill(page, sc, f, d.value, hints=hints)
                    if ok:
                        break
                if ok:
                    st.filled.add(f.fid)
                    if f.kind == "file":
                        st.files_done.add(f.fid)
                    shown = Path(str(d.value)).name if f.kind == "file" else _short(d.value)
                    run.log(f"Filled “{_short(f.label, 70)}” = {shown}  ({d.source})")
                else:
                    st.fill_tries[f.fid] = MAX_FILL_TRIES
                    st.user_answers.pop(f.fid, None)
                    run.log(f"Couldn't fill “{_short(f.label, 70)}” after {MAX_FILL_TRIES} tries.", "warn")
                    pending.append(self._attention(f, Decision(f.fid, "ask", kind="question",
                                   reason=f"I couldn't fill this automatically (wanted: {_short(d.value, 60)}). "
                                          "Please fill it in the browser.")))
            elif d.action == "skip":
                if f.fid not in st.logged_skip:
                    st.logged_skip.add(f.fid)
                    run.log(f"Left blank: “{_short(f.label, 70)}” ({d.reason})")
            elif d.action == "ask":
                if not f.required and f.fid in st.acked:
                    continue      # you've seen it and chose to leave it
                pending.append(self._attention(f, d))
        return pending

    @staticmethod
    def _attention(f: Field, d: Decision) -> dict:
        answerable = d.kind in ("question", "restricted") and f.kind not in ("file", "checkbox")
        return {"fid": f.fid, "label": f.label, "kind": d.kind, "required": f.required,
                "reason": d.reason or ASK_MESSAGES.get(d.kind, ""), "field_kind": f.kind,
                "options": f.options[:300], "answerable": answerable,
                "rememberable": answerable and d.kind == "question"}

    def _pause_user(self, page, st: "_RunVars", reason: str, items: list[dict]) -> None:
        self.run.pause("paused", reason, items)
        self.run.log(f"Paused: {reason}", "warn")
        cmd = self._wait(page)
        if cmd and cmd[0] == "applied":
            raise _Done(cmd[1])
        self.run.pause("running", "")
        if cmd and cmd[0] == "continue":
            self._apply_answers(page, st, items, cmd[1], cmd[2])
        for it in items:
            st.acked.add(it["fid"])
        page.bring_to_front()
        self._settle(page)

    def _apply_answers(self, page, st: "_RunVars", items: list[dict], answers: dict, remember: set) -> None:
        if not answers:
            return
        sc = br.scan(page)
        fields = {f.fid: f for f in sc.fields}
        by_fid = {it["fid"]: it for it in items}
        for fid, value in answers.items():
            it, f = by_fid.get(fid), fields.get(fid)
            if not it or not f or not it["answerable"]:
                continue
            if value in ("", [], None):
                continue
            d = st.resolver._from_value(f, value, "your answer")
            if d is None:
                self.run.log(f"Your answer for “{_short(f.label, 60)}” doesn't match its options.", "warn")
                continue
            st.user_answers[fid] = d
            st.decided[fid] = d
            st.fill_tries[fid] = 0
            if fid in remember and it["rememberable"]:
                try:
                    prof.remember_answer(self.settings.profile_path, f.label, d.value)
                    st.profile = prof.load_profile(self.settings.profile_path)
                    st.resolver.profile = st.profile
                    self.run.log(f"Saved your answer to “{_short(f.label, 60)}” in profile.json for next time.")
                except (OSError, ValueError, prof.ProfileError) as e:
                    self.run.log(f"Couldn't save to profile.json: {e}", "warn")

    # ---- review & confirmation -----------------------------------------------------------

    def _review(self, page, job: Job) -> bool:
        """True when the run is over (applied, or the browser was closed)."""
        run = self.run
        form_url = page.url
        run.pause("review", "Ready for review. Check every field in the browser, then click Submit yourself. "
                            "I'll notice the confirmation page (or use Mark as applied).")
        run.log("Ready for review: you click Submit.")
        while True:
            try:
                cmd = self._wait(page, timeout=1.5)
            except Stopped as e:
                if "closed" in str(e) and not self._ctx_pages():
                    run.pause("review", "The browser was closed. If you submitted, click Mark as applied.")
                    return True
                if "closed" in str(e):
                    page = self._ctx_pages()[-1]
                    continue
                raise
            if cmd and cmd[0] == "applied":
                run.pause("applied", cmd[1])
                return True
            if cmd and cmd[0] == "continue":
                return False
            for p in self._ctx_pages():
                if br.is_confirmation(p, form_url):
                    self._mark_applied(job)
                    return True

    def _ctx_pages(self):
        return [p for p in (self._ctx.pages if self._ctx else []) if not p.is_closed()]

    def _mark_applied(self, job: Job) -> None:
        run = self.run
        run.log("Confirmation page detected.")
        if not job.application_id:
            run.pause("applied", "Submitted.")
            return
        try:
            row = self.db.update(job.application_id, {"status": "Applied"}) or {}
            run.pause("applied", f"Saved as Applied. Follow-up on {row.get('follow_up_on') or 'not set'}.")
            run.log(f"Marked Applied; follow-up {row.get('follow_up_on')}.")
        except DatabaseError as e:
            run.pause("review", f"Submitted, but saving failed: {e.message} Click Mark as applied to retry.")
            run.log(f"Couldn't save Applied: {e.message}", "error")

    # ---- job info ----------------------------------------------------------------------

    def _job_info(self, job: Job, sc) -> None:
        if self.run.role or not sc.title:
            return
        company = role = ""
        m = re.match(r"^\s*Job Application for (.+?) at (.+?)\s*$", sc.title)
        if m:
            role, company = m.group(1), m.group(2)
        elif urlsplit(sc.url).netloc.endswith("lever.co") and " - " in sc.title:
            company, role = (x.strip() for x in sc.title.split(" - ", 1))
        elif urlsplit(sc.url).netloc.endswith("myworkdayjobs.com") and "/job/" in sc.url \
                and not re.search(r"^(workday|sign in|create account|just a moment)", sc.title, re.I):
            role = sc.title.strip()
        if not role:
            return
        self.run.set(company=company, role=role)
        if not job.application_id:
            return
        try:
            cur = self.db.get(job.application_id) or {}
            changes = {}
            if not cur.get("role"):
                changes["role"] = role[:300]
            compact = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower())
            guessed = parse_job_url(job.url).company      # what the link alone suggested
            if company and (not cur.get("company") or cur["company"] == guessed
                            or compact(company).startswith(compact(cur["company"]))):
                if cur.get("company") != company:
                    changes["company"] = company[:300]
            if changes:
                self.db.update(job.application_id, changes)
                self.run.log(f"Saved company/role from the page: {company} · {role}")
        except DatabaseError as e:
            self.run.log(f"Couldn't save company/role: {e.message}", "warn")


class _Fail(Exception):
    pass


class _Done(Exception):
    """You marked the application as applied from the dashboard."""


class _RunVars:
    def __init__(self, profile: dict, resolver: Resolver):
        self.profile = profile
        self.resolver = resolver
        self.decided: dict[str, Decision] = {}
        self.user_answers: dict[str, Decision] = {}
        self.filled: set[str] = set()
        self.files_done: set[str] = set()
        self.acked: set[str] = set()
        self.corrected: set[str] = set()
        self.logged_skip: set[str] = set()
        self.fill_tries: Counter = Counter()
        self.error_tries: Counter = Counter()
        self.next_clicks: Counter = Counter()
        self.page_sig = ""
        self.pages = 0
        self.open_tries = 0


def _short(v, n: int = 60) -> str:
    s = ", ".join(map(str, v)) if isinstance(v, list) else str(v)
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"
