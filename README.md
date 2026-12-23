# ApplyPilot

Local job-application assistant: a dashboard, SQLite tracking, Notion sync, and
(later stages) a Playwright form filler that stops before final Submit.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env          # secrets live here; .env is git-ignored
cp ~/path/to/resume.pdf resumes/
.venv/bin/python -m app       # http://127.0.0.1:8765
```

Tests: `.venv/bin/python -m pytest -q`

## Layout

| Path | Purpose |
|---|---|
| `app/db.py` | SQLite schema (versioned migrations), CRUD, duplicate detection |
| `app/jobs.py` | Job-link parsing (ATS, company, job ID) and canonical URL keys |
| `app/main.py` | FastAPI routes + local-only request guard |
| `app/run_state.py` | Progress of the current filler run (shown on the dashboard) |
| `app/templates`, `app/static` | Dashboard (plain HTML/CSS/JS) |
| `data/` | SQLite DB and, later, the browser profile (git-ignored) |
| `resumes/` | Your resumes (git-ignored) |

## Status

- [x] Stage 1 – database + dashboard
- [ ] Stage 2 – Notion sync
- [ ] Stage 3 – Greenhouse / Lever filler
- [ ] Stage 4 – Workday + other sites
- [ ] Stage 5 – Referral outreach (Gmail)
