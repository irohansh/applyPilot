# ApplyPilot

Local job-application tracker and assistant. The web dashboard is the
tracker; Supabase (Postgres) is the only database. No application records
are stored on disk.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/playwright install chromium
cp .env.example .env          # SUPABASE_URL, SUPABASE_SECRET_KEY, ANTHROPIC_API_KEY (git-ignored)
cp profile.example.json profile.json   # your details (git-ignored)
```

Run `migrations/001_applications.sql` once in the Supabase SQL Editor, then:

```bash
.venv/bin/python -m app       # http://127.0.0.1:8765
```

## Filling an application

Paste a job link, pick a resume and click **Start**. A Chrome window opens
(its profile lives in `data/browser-profile/`, so logins persist), clicks
Apply and fills the form page by page:

- Standard fields (name, email, phone, location, links, resume) come from
  `profile.json`; custom questions are answered by Claude from your profile
  and resume only. Every Claude answer must quote its source, or it's dropped.
- Salary, work authorization and sponsorship come **only** from
  `profile.json`; if it doesn't cover the question, the run pauses and asks.
- Sensitive questions (gender, ethnicity, disability, veteran status, …) are
  left blank. Consent/terms boxes, login and CAPTCHAs pause for you.
- It stops on the final page. **You** click Submit; the confirmation page
  marks the application Applied (or use **Mark as applied**).

When it pauses, answer in the dashboard (optionally "remember" the answer in
`profile.json`) or directly in the browser, then click **Continue**.

Settings: `APPLYPILOT_MODEL` (default `claude-sonnet-5-6`), `APPLYPILOT_EFFORT`.

The secret key is used only by the backend (`app/db.py`). It never reaches
the browser, logs or git. The table has Row Level Security on with no
policies, so publishable/anon keys can't read or write it.

## Tests

```bash
.venv/bin/python -m pytest -q            # local; starts a throwaway Postgres + PostgREST with podman
.venv/bin/python -m pytest -m live -q    # real Supabase (cleans up its [pytest] rows) + one tiny Claude call
```

## Layout

| Path | Purpose |
|---|---|
| `app/db.py` | All database access (supabase-py), error classification |
| `app/jobs.py` | Job-link parsing (ATS, company, job ID) and canonical URL keys |
| `app/main.py` | FastAPI routes, CSV export, local-only request guard |
| `app/filler/` | Browser worker, field scanning, answer rules, Claude calls |
| `app/profile.py`, `app/resume_text.py` | profile.json and resume text |
| `app/run_state.py` | Progress of the current filler run (shown on the dashboard) |
| `app/templates`, `app/static` | Dashboard: table + board views, filters, detail dialog |
| `migrations/` | SQL to run in the Supabase SQL Editor |
| `resumes/` | Your resumes, uploaded from the dashboard or copied in (git-ignored) |
| `data/` | The filler's browser profile (git-ignored) |

## Status

- [x] Stage 1: tracker dashboard
- [x] Stage 2: Supabase as the only database, board view, follow-ups, CSV export
- [x] Stage 3: Greenhouse / Lever filler
- [ ] Stage 4: Workday + other sites
- [ ] Stage 5: Referral outreach (Gmail)
