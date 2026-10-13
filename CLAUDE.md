# CLAUDE.md

Job-search dashboard: scrape jobs → score against resumes → track application
status from Gmail. Local Streamlit app, single user, no git, no tests.

## Run
```
streamlit run dashboard.py        # the dashboard
python job_scraper.py             # refresh jobs_data.json from job boards
python gmail_tracker.py           # sync application status from Gmail (read-only)
python ai_matcher.py              # diagnostic: check Gemini key + a live call
```
Python 3.12. Installed: streamlit, pandas, google-genai, google-api-python-client,
pydantic 2. **pytest is NOT installed.**

## Layout
- `dashboard.py` — Streamlit UI, metrics, filters, pagination, AI-match batching.
- `job_scraper.py` — fetch jobs (Greenhouse, Lever, RSS, Remotive/RemoteOK/Jobicy) → `jobs_data.json`.
- `resume_matcher.py` + `matching.py` — keyword scoring of jobs against `Resumes/*.pdf|docx`.
- `ai_matcher.py` — optional Gemini scoring + email classification; multi-model
  rate-limit fallback; caches to `ai_cache.json`. Falls back to keywords if no key.
- `gmail_tracker.py` — read-only Gmail → classify email → write `status` into `jobs_data.json`.

## Data
`jobs_data.json` = `{jobs: {key: {company,title,location,link,source,status,...}}, last_run}`.
~4200 jobs, 36 companies (32 have many jobs each). status ∈
not_applied | applied | interviewing | rejected.

## Secrets — do not commit or share
`.env` (GEMINI_API_KEY), `token.json` (Gmail OAuth), `client_secret.json`.
If this ever becomes a git repo, gitignore these first.

## Gotchas
- `files/` is a stale duplicate of the whole app with its own data files. Ignore it; edit the root copy.
- `tmp1jt0x02x` is a leftover temp file from an interrupted save.
- Gmail sync matches email→job by company name only and keeps the *last* job per
  company, so multi-job companies get the wrong job updated. No dedup, no backward-
  transition guard, writes status directly. (This is the target of the email-agent work.)
- `ai_matcher` requests JSON mime-type but the classify prompt asks for a bare word —
  verify the Gemini path actually returns a usable value before trusting it.
