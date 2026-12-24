"""Form filler end to end in headless Chromium, against local copies of
Greenhouse- and Lever-style forms. Claude and Supabase are faked."""

import functools
import http.server
import json
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.filler.llm import LlmAnswer
from app.filler.worker import BrowserWorker, Job
from app.run_state import RunState

FORMS = Path(__file__).parent / "fixtures" / "forms"

PROFILE = {
    "first_name": "Test", "last_name": "User", "email": "test.user@example.com", "phone": "+91 90000 00000",
    "location": {"city": "Gurugram", "state": "Haryana", "country": "India"},
    "current_company": "Initech",
    "links": {"linkedin": "https://linkedin.com/in/test-user", "github": "https://github.com/test-user"},
    "work_authorization": {"India": "Yes, Indian citizen", "United States": ""},
    "requires_sponsorship": {"India": "No", "United States": ""},
    "salary_expectation": "12 LPA",
    "pronouns": "they/them",
    "custom_answers": [{"question": "How did you hear about this job?", "answer": "LinkedIn"}],
}
RESUME_TEXT = "Test User\nSkills: Python (3 years), Go\nLanguages: English, Hindi\nB.Tech, graduating 2027"


# ---- fakes ----------------------------------------------------------------------

class FakeAnswerer:
    """Answers like a well-behaved model, from a table keyed by question text."""
    def __init__(self, general=None, restricted=None):
        self.general_table = general or {}
        self.restricted_table = restricted or {}
        self.calls = []

    def _answer(self, table, fields):
        out = []
        for f in fields:
            row = next((v for k, v in table.items() if k.lower() in f["question"].lower()), None)
            topic, answer, evidence, choices = row if row else ("other", "", "", [])
            out.append(LlmAnswer(id=f["id"], topic=topic, answer=answer, choices=choices, evidence=evidence))
        return out

    def general(self, fields, profile, resume, job_page=None):
        self.calls.append(("general", fields, profile, resume))
        self.job_page = job_page
        return self._answer(self.general_table, fields)

    def restricted(self, fields, answers, job_page=None):
        self.calls.append(("restricted", fields, answers, None))
        return self._answer(self.restricted_table, fields)


class FakeDb:
    def __init__(self):
        self.rows = {"app-1": {"id": "app-1", "company": "acme", "role": "", "status": "Draft"}}
        self.updates = []

    def get(self, app_id):
        return dict(self.rows.get(app_id, {})) or None

    def update(self, app_id, data):
        self.updates.append((app_id, dict(data)))
        self.rows[app_id].update(data)
        if data.get("status") == "Applied":
            self.rows[app_id]["follow_up_on"] = "2027-01-01"
        return dict(self.rows[app_id])


# ---- fixtures -------------------------------------------------------------------

@pytest.fixture(scope="module")
def site():
    handler = functools.partial(_QuietHandler, directory=str(FORMS))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def env(tmp_path):
    resumes = tmp_path / "resumes"
    resumes.mkdir()
    resume = resumes / "cv.pdf"
    resume.write_bytes(b"%PDF-1.4 fake")
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps(PROFILE))
    settings = Settings(resumes_dir=resumes, profile_path=profile, host="127.0.0.1", port=0,
                        browser_profile_dir=tmp_path / "browser", headless=True)
    return settings, resume


@pytest.fixture
def make_worker(env, monkeypatch):
    workers = []
    monkeypatch.setattr("app.filler.worker.resume_text", lambda path: RESUME_TEXT)

    def make(answerer=None, db=None):
        settings, resume = env
        db = db or FakeDb()
        w = BrowserWorker(settings, db, RunState(), answerer_factory=lambda: answerer)
        w.db_fake, w.resume = db, resume
        workers.append(w)
        return w
    yield make
    for w in workers:
        w.shutdown()


def start(w, url):
    w.start(Job(url=url, resume_path=w.resume, resume_name=w.resume.name, application_id="app-1"))


def wait_phase(w, *phases, timeout=40, after=None):
    """Wait for one of the phases; with after=snapshot, only a newer pause counts."""
    end = time.time() + timeout
    min_id = after["pause_id"] if after else -1
    while time.time() < end:
        snap = w.run.snapshot()
        if snap["phase"] in phases and snap["pause_id"] > min_id:
            return snap
        time.sleep(0.1)
    raise AssertionError(f"phase {w.run.snapshot()['phase']!r}, wanted {phases}; events: "
                         + "\n".join(e["message"] for e in w.run.snapshot()["events"]))


def values(w, selectors: dict) -> dict:
    js = """(sels) => Object.fromEntries(Object.entries(sels).map(([k, s]) => {
        const e = document.querySelector(s);
        if (!e) return [k, null];
        if (e.type === 'file') return [k, e.files.length ? e.files[0].name : ''];
        if (e.type === 'checkbox' || e.type === 'radio') return [k, e.checked];
        if (e.getAttribute('role') === 'combobox') return [k, e.parentElement.querySelector('.select__single-value').textContent];
        if (e.tagName === 'SELECT') return [k, e.value ? e.selectedOptions[0].text : ''];
        return [k, e.value];
    }))"""
    return w.call_in_browser(lambda page: page.evaluate(js, selectors))


GH_ANSWERS = dict(
    general={"years of Python": ("other", "3", "Python (3 years)", []),
             "2+2": ("other", "", "", [])},
    restricted={"authorized to work in India": ("work_authorization", "Yes", "Yes, Indian citizen", []),
                "sponsorship": ("sponsorship", "No", "No", [])},
)


# ---- Greenhouse-style --------------------------------------------------------------

def test_greenhouse_fill_pause_review_confirm(site, make_worker):
    ans = FakeAnswerer(**GH_ANSWERS)
    w = make_worker(ans)
    start(w, f"{site}/gh_form.html")
    snap = wait_phase(w, "paused")

    v = values(w, {
        "first": "#first_name", "last": "#last_name", "email": "#email", "phone": "#phone",
        "country": "#country", "city": "#candidate-location", "resume": "#resume", "cover": "#cover_letter",
        "li": "#q_li", "years": "#q_years", "auth": "#q_auth", "spon_yes": "input[name=q_spon][value='1']",
        "spon_no": "input[name=q_spon][value='0']", "salary": "#q_salary", "why": "#q_why", "hear": "#q_hear",
        "inject": "#q_inject", "gender": "#gender", "veteran": "#veteran", "gdpr": "#gdpr",
        "preferred": "#preferred_name"})
    assert v == {
        "first": "Test", "last": "User", "email": "test.user@example.com", "phone": "+91 90000 00000",
        "country": "India +91", "city": "Gurugram, Haryana, India", "resume": "cv.pdf", "cover": "",
        "li": "https://linkedin.com/in/test-user", "years": "3", "auth": "Yes", "spon_yes": False,
        "spon_no": True, "salary": "12 LPA", "why": "", "hear": "LinkedIn", "inject": "",
        "gender": "", "veteran": "", "gdpr": False, "preferred": ""}

    # Only the essay and the consent box need the user.
    kinds = {a["label"]: a["kind"] for a in snap["attention"]}
    assert kinds == {"Why do you want to work at Acme?": "question",
                     "By checking this box, I agree to allow Acme Corp to store and process my data.": "consent"}
    assert w.run.snapshot()["company"] == "Acme Corp" and w.run.snapshot()["role"] == "Backend Engineer"

    # Claude: general questions never include restricted/sensitive/consent ones,
    # and never see restricted or sensitive profile entries.
    general = [c for c in ans.calls if c[0] == "general"]
    asked = {f["question"] for c in general for f in c[1]}
    assert not any(k in q.lower() for q in asked for k in ("salary", "sponsorship", "authorized", "gender", "veteran", "agree"))
    for c in general:
        assert not {"salary_expectation", "work_authorization", "requires_sponsorship", "pronouns"} & set(c[2])
        assert c[3] == RESUME_TEXT
    restricted = [c for c in ans.calls if c[0] == "restricted"]
    assert restricted and all(c[3] is None for c in restricted)            # no resume
    assert set().union(*(set(c[2]) for c in restricted)) <= {"work_authorization", "requires_sponsorship", "nationality"}

    # You: tick consent in the browser, answer the essay in the dashboard.
    why = next(a["fid"] for a in snap["attention"] if a["kind"] == "question")
    w.call_in_browser(lambda page: page.check("#gdpr"))
    w.cont({why: "I like databases."})
    wait_phase(w, "review")
    assert values(w, {"why": "#q_why"})["why"] == "I like databases."
    assert w.call_in_browser(lambda page: page.evaluate("window.__submitted")) is False   # never submitted

    # You click Submit; the confirmation page marks it Applied.
    w.call_in_browser(lambda page: page.click("button[type=submit]"))
    snap = wait_phase(w, "applied")
    assert ("app-1", {"status": "Applied"}) in w.db_fake.updates
    assert "2027-01-01" in snap["pause_reason"]
    assert ("app-1", {"role": "Backend Engineer", "company": "Acme Corp"}) in w.db_fake.updates


def test_unsupported_or_invalid_claude_answers_are_discarded(site, make_worker):
    ans = FakeAnswerer(
        general={"years of Python": ("other", "7", "Python (7 years)", []),       # quote not in resume
                 "2+2": ("other", "4", "4", [])},                                  # quote not in sources
        restricted={"authorized to work in India": ("work_authorization", "Maybe", "Yes, Indian citizen", []),
                    "sponsorship": ("sponsorship", "No", "No", [])})
    w = make_worker(ans)
    start(w, f"{site}/gh_form.html")
    snap = wait_phase(w, "paused")
    v = values(w, {"years": "#q_years", "inject": "#q_inject", "auth": "#q_auth"})
    assert v == {"years": "", "inject": "", "auth": ""}
    kinds = {a["label"]: a["kind"] for a in snap["attention"]}
    assert kinds["How many years of Python experience do you have?"] == "question"
    assert kinds["Are you legally authorized to work in India?"] == "restricted"
    msgs = " ".join(e["message"] for e in snap["events"])
    assert "Discarded an unsupported answer" in msgs and "matched no option" in msgs


def test_without_claude_custom_questions_wait_for_you(site, make_worker):
    w = make_worker(None)
    start(w, f"{site}/gh_form.html")
    snap = wait_phase(w, "paused")
    kinds = {a["label"]: a["kind"] for a in snap["attention"]}
    assert kinds["How many years of Python experience do you have?"] == "question"
    assert kinds["Are you legally authorized to work in India?"] == "restricted"
    v = values(w, {"first": "#first_name", "salary": "#q_salary", "hear": "#q_hear"})
    assert v == {"first": "Test", "salary": "12 LPA", "hear": "LinkedIn"}   # profile + custom answers still work


def test_restricted_missing_from_profile_always_asks(site, make_worker, env):
    settings, _ = env
    p = dict(PROFILE, salary_expectation="")
    settings.profile_path.write_text(json.dumps(p))
    # A careless model would reuse the India answer for the US; it never gets asked.
    ans = FakeAnswerer(restricted={"sponsorship": ("sponsorship", "No", "No", [])})
    w = make_worker(ans)
    start(w, f"{site}/restricted.html")
    snap = wait_phase(w, "paused")
    kinds = {a["label"]: (a["kind"], a["required"]) for a in snap["attention"]}
    # optional, but salary/sponsorship are only answered from profile.json: ask
    assert kinds == {"Expected salary": ("restricted", False),
                     "Do you require visa sponsorship to work in the United States?": ("restricted", False)}
    assert ans.calls == []
    assert values(w, {"spon": "#spon"})["spon"] == ""
    assert all(a["rememberable"] is False for a in snap["attention"])


# ---- Lever-style ------------------------------------------------------------------

def test_lever_job_page_to_review(site, make_worker):
    ans = FakeAnswerer(general={
        "languages do you speak": ("other", "", "Languages: English, Hindi", ["English", "Hindi"]),
        "enrolled in a degree": ("other", "Yes", "graduating 2027", []),
        "heard about": ("other", "", "", []),
        "proudest": ("other", "", "", [])})
    w = make_worker(ans)
    start(w, f"{site}/lever_job.html")
    snap = wait_phase(w, "paused")
    v = values(w, {"name": "input[name=name]", "email": "input[name=email]", "loc": "input[name=location]",
                   "org": "input[name=org]", "gh": "input[name='urls[GitHub]']", "resume": "#resume-upload-input",
                   "en": "input[value=English]", "hi": "input[value=Hindi]", "fr": "input[value=French]",
                   "yes": "input[name='cards[b][field0]'][value=Yes]", "hear": "select", "proud": "textarea"})
    assert v == {"name": "Test User", "email": "test.user@example.com", "loc": "Gurugram", "org": "Initech",
                 "gh": "https://github.com/test-user", "resume": "cv.pdf", "en": True, "hi": True, "fr": False,
                 "yes": True, "hear": "", "proud": ""}
    kinds = {a["label"]: a["kind"] for a in snap["attention"]}
    assert kinds == {"Please tell us how you heard about this opportunity.": "question",
                     "Do you consent to Acme processing your data for this application?": "consent"}
    hear = next(a for a in snap["attention"] if a["kind"] == "question")
    assert hear["options"] == ["LinkedIn", "Job board"] and hear["rememberable"]

    # Continue without ticking consent: it's required, so it asks again.
    w.cont({hear["fid"]: "Job board"})
    snap = wait_phase(w, "paused", after=snap)
    assert [a["kind"] for a in snap["attention"]] == ["consent"]
    w.call_in_browser(lambda page: page.check("input[value='Yes, I consent']"))
    w.cont()
    wait_phase(w, "review")
    assert values(w, {"hear": "select"})["hear"] == "Job board"
    assert w.call_in_browser(lambda page: page.evaluate("window.__submitted")) is False
    w.call_in_browser(lambda page: page.click("#btn-submit"))
    wait_phase(w, "applied")


def test_remember_answer_saves_to_profile(site, make_worker, env):
    settings, _ = env
    ans = FakeAnswerer(general={"languages do you speak": ("other", "", "Languages: English, Hindi", ["English"]),
                                "enrolled in a degree": ("other", "Yes", "graduating 2027", [])})
    w = make_worker(ans)
    start(w, f"{site}/lever_job.html")
    snap = wait_phase(w, "paused")
    hear = next(a for a in snap["attention"] if "heard about" in a["label"])
    w.call_in_browser(lambda page: page.check("input[value='Yes, I consent']"))
    w.cont({hear["fid"]: "LinkedIn"}, remember=[hear["fid"]])
    wait_phase(w, "review")
    saved = json.loads(settings.profile_path.read_text())["custom_answers"]
    assert {"question": "Please tell us how you heard about this opportunity.", "answer": "LinkedIn"} in saved
    assert saved[0]["question"] == "How did you hear about this job?"     # existing answers kept


# ---- stops and pauses ------------------------------------------------------------------

def test_repeating_page_stops(site, make_worker):
    w = make_worker(FakeAnswerer())
    start(w, f"{site}/repeat.html")
    snap = wait_phase(w, "error")
    assert "same page came back" in snap["pause_reason"]


def test_persistent_errors_stop_after_two_tries(site, make_worker):
    w = make_worker(FakeAnswerer())
    start(w, f"{site}/invalid.html")
    snap = wait_phase(w, "error")
    assert "Errors persist after 2 tries" in snap["pause_reason"]


def test_login_pauses(site, make_worker):
    w = make_worker(FakeAnswerer())
    start(w, f"{site}/login.html")
    snap = wait_phase(w, "paused")
    assert "log in" in snap["pause_reason"]


def test_captcha_pauses(site, make_worker):
    w = make_worker(FakeAnswerer())
    start(w, f"{site}/captcha.html")
    snap = wait_phase(w, "paused")
    assert "CAPTCHA" in snap["pause_reason"]


def test_unsure_button_is_not_clicked(site, make_worker):
    w = make_worker(FakeAnswerer())
    start(w, f"{site}/unsure.html")
    snap = wait_phase(w, "paused")
    assert "not sure whether “Continue” submits" in snap["pause_reason"]
    assert w.call_in_browser(lambda page: page.evaluate("window.__submitted")) is False


def test_stop_and_mark_applied(site, make_worker):
    w = make_worker(FakeAnswerer(**GH_ANSWERS))
    start(w, f"{site}/gh_form.html")
    wait_phase(w, "paused")
    w.stop()
    snap = wait_phase(w, "stopped")
    assert "Stopped by you" in snap["pause_reason"]
    assert not w.busy
    # a new run can start afterwards, and Mark as applied ends it
    start(w, f"{site}/gh_form.html")
    wait_phase(w, "paused")
    w.applied("Saved as Applied. Follow-up on 2027-01-01.")
    snap = wait_phase(w, "applied")
    assert "2027-01-01" in snap["pause_reason"]


# ---- Workday-style ---------------------------------------------------------------------

def test_workday_multi_page_flow(site, make_worker):
    ans = FakeAnswerer(
        general={"Hear About Us": ("other", "LinkedIn", "LinkedIn", []),
                 "Graduation Date": ("other", "2027-07", "graduating 2027", []),
                 "Phone Device Type": ("other", "", "", [])},
        restricted={"legally authorized": ("work_authorization", "Yes", "Yes, Indian citizen", []),
                    "sponsorship": ("sponsorship", "No", "No", [])})
    w = make_worker(ans)
    start(w, f"{site}/wd_job.html")

    # Apply → "Autofill with Resume" → sign-in page: that's yours.
    snap = wait_phase(w, "paused")
    assert "log in" in snap["pause_reason"]
    w.call_in_browser(lambda p: (p.fill("#em", "t@example.com"), p.fill("#pw", "pw"), p.click("button:has-text('Sign In')"),
                                 p.wait_for_url("**/wd_upload.html")))
    w.cont()

    # Upload page → My Information: only Phone Device Type is unknown.
    snap = wait_phase(w, "paused", after=snap)
    kinds = {a["label"]: a["kind"] for a in snap["attention"]}
    assert kinds == {"Phone Device Type": "question", "Postal Code": "question"}   # not in this profile
    v = w.call_in_browser(lambda p: p.evaluate("""() => ({hear: hear.textContent, country: country.textContent,
        fn: fn.value, ln: ln.value, city: city.value, state: state.textContent, zip: zip.value, phone: phone.value,
        url: location.pathname})"""))
    assert v == {"hear": "LinkedIn", "country": "India", "fn": "Test", "ln": "User", "city": "Gurugram",
                 "state": "Haryana", "zip": "", "phone": "+91 90000 00000", "url": "/wd_info.html"}
    msgs = " ".join(e["message"] for e in snap["events"])
    assert "Filled “Select file” = cv.pdf" in msgs                     # resume uploaded on the autofill page
    assert "was preset to United States of America" in msgs
    assert ans.job_page["title"] == "Intern - Data Analytics"
    ptype = next(a for a in snap["attention"] if a["label"] == "Phone Device Type")
    assert ptype["options"] == ["Mobile", "Landline"] and ptype["answerable"]


def test_workday_questions_disclosures_review(site, make_worker, env):
    settings, _ = env
    settings.profile_path.write_text(json.dumps(dict(PROFILE, location=dict(PROFILE["location"], postal_code="122001"),
                                                     phone_device_type="Mobile")))
    ans = FakeAnswerer(
        general={"Hear About Us": ("other", "LinkedIn", "LinkedIn", []),
                 "Graduation Date": ("other", "2027-07", "graduating 2027", []),
                 "Phone Device Type": ("other", "Mobile", "Mobile", [])},
        restricted={"legally authorized": ("work_authorization", "Yes", "Yes, Indian citizen", []),
                    "sponsorship": ("sponsorship", "No", "No", [])})
    w = make_worker(ans)
    start(w, f"{site}/wd_upload.html")

    # Upload → My Information → Application Questions → Voluntary Disclosures (pause)
    snap = wait_phase(w, "paused")
    kinds = {a["label"]: (a["kind"], a["required"]) for a in snap["attention"]}
    assert kinds == {
        "Please select the veteran status which most accurately describes your status": ("sensitive", True),
        "I have read and consent to the terms and conditions": ("consent", True)}
    q = w.call_in_browser(lambda p: p.evaluate("JSON.parse(sessionStorage.getItem('wdq'))"))
    assert q == {"auth": "Yes", "spon": "No", "m": "07", "y": "2027"}
    assert w.call_in_browser(lambda p: p.evaluate("gender.textContent")) == "Select One"   # sensitive: blank
    msgs = " ".join(e["message"] for e in snap["events"])
    assert "Clicking “Save and Continue”" in msgs and "Page 4" in msgs

    # You answer the sensitive one and the terms in the browser → Review: stops at Submit.
    w.call_in_browser(lambda p: (p.click("#vet"), p.click("li[role=option] >> text=I do not wish to self-identify"),
                                 p.check("#terms")))
    w.cont()
    wait_phase(w, "review", after=snap)
    assert w.call_in_browser(lambda p: p.evaluate("location.pathname")) == "/wd_review.html"
    assert w.call_in_browser(lambda p: p.evaluate("window.__submitted")) is False
    w.call_in_browser(lambda p: p.click("button:has-text('Submit')"))
    wait_phase(w, "applied")
