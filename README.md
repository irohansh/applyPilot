# ApplyPilot

Local job-application tracker and assistant. The web dashboard is the
tracker; Supabase (Postgres) is the only database. No application records
are stored on disk.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # set SUPABASE_URL and SUPABASE_SECRET_KEY (git-ignored)
```

Run `migrations/001_applications.sql` once in the Supabase SQL Editor, then:

```bash
.venv/bin/python -m app       # http://127.0.0.1:8765
```

The secret key is used only by the backend (`app/db.py`). It never reaches
the browser, logs or git. The table has Row Level Security on with no
policies, so publishable/anon keys can't read or write it.

## Tests

```bash
.venv/bin/python -m pytest -q            # local; starts a throwaway Postgres + PostgREST with podman
.venv/bin/python -m pytest -m live -q    # against your real project; cleans up its [pytest] rows
```

## Layout

| Path | Purpose |
|---|---|
| `app/db.py` | All database access (supabase-py), error classification |
| `app/jobs.py` | Job-link parsing (ATS, company, job ID) and canonical URL keys |
| `app/main.py` | FastAPI routes, CSV export, local-only request guard |
| `app/run_state.py` | Progress of the current filler run (shown on the dashboard) |
| `app/templates`, `app/static` | Dashboard: table + board views, filters, detail dialog |
| `migrations/` | SQL to run in the Supabase SQL Editor |
| `resumes/` | Your resumes, uploaded from the dashboard or copied in (git-ignored) |
| `data/` | Later: the filler's browser profile (git-ignored) |

## Status

- [x] Stage 1: tracker dashboard
- [x] Stage 2: Supabase as the only database, board view, follow-ups, CSV export
- [ ] Stage 3: Greenhouse / Lever filler
- [ ] Stage 4: Workday + other sites
- [ ] Stage 5: Referral outreach (Gmail)
