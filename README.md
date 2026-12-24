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

Run `migrations/001_applications.sql` and `migrations/002_outreach.sql` once
each, in that order, in the Supabase SQL Editor. Then:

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

Works with Greenhouse, Lever and Workday (multi-page, "Autofill with
Resume", drop-downs and date pickers), and generically with other forms.
Workday needs an account per company: the run pauses on the sign-in page.

When it pauses, answer in the dashboard (optionally "remember" the answer in
`profile.json`) or directly in the browser, then click **Continue**.

Settings: `APPLYPILOT_MODEL` (default `claude-sonnet-5-6`), `APPLYPILOT_EFFORT`.

## Referral outreach

**Referrals** (top right, or the link on each application) mails people at
the company, one by one, from your Gmail:

1. Pick the application (fills `{company}`, `{role}`, `{job_link}`) and a
   resume to attach, and write or pick a template.
2. Paste addresses or upload a CSV. Invalid and duplicate addresses are
   flagged; `{name}` is taken from the address only for clear `first.last@`
   forms, otherwise type it in. A mail with any unfilled placeholder is blocked.
3. **Preview mails**, edit any of them, then **Send all**. Each mail goes to a
   single person (no Cc/Bcc), 45 s apart, at most 20 a day
   (`OUTREACH_DELAY_SECONDS`, `OUTREACH_DAILY_LIMIT`). You're warned before
   mailing someone again.
4. Sent mails are tracked per application; mark replies by hand.

Gmail setup (once):

1. In Google Cloud Console create a project, enable the **Gmail API**, and set
   up the OAuth consent screen (External, add yourself as a test user).
2. Create an OAuth client ID of type **Desktop app**; put its ID and secret in
   `.env` as `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` and restart.
3. Click **Connect Gmail** and approve. ApplyPilot asks only for
   `gmail.send` (it can send as you, not read your mail). The token is kept
   in `data/gmail_token.json` (git-ignored); **Disconnect** deletes and revokes it.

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
| `app/outreach.py`, `app/gmail.py`, `app/sender.py` | Referral mails: parsing, templates, Gmail, sending queue |
| `app/templates`, `app/static` | Dashboard (table + board, run card) and Referrals page |
| `migrations/` | SQL to run in the Supabase SQL Editor |
| `resumes/` | Your resumes, uploaded from the dashboard or copied in (git-ignored) |
| `data/` | Browser profile and Gmail token (git-ignored) |

## Status

- [x] Stage 1: tracker dashboard
- [x] Stage 2: Supabase as the only database, board view, follow-ups, CSV export
- [x] Stage 3: Greenhouse / Lever filler
- [x] Stage 4: Workday + other sites
- [x] Stage 5: Referral outreach (Gmail)
