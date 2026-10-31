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
- `dashboard.py` — Streamlit UI (Jobs/Settings/Telemetry tabs), setup panel, AI batching.
- `config.py` — central config (roles/location/experience/AI provider) read from
  `config.yaml` deep-merged over `DEFAULT`. `cfg()` is cached; `save()` writes yaml.
  `config.yaml` is gitignored; `config.example.yaml` is the template.
- `job_scraper.py` — fetch jobs (Greenhouse, Lever, RSS, Remotive/RemoteOK/Jobicy) → `jobs_data.json`.
  Location filter is config-driven via `_location_regex()`.
- `resume_matcher.py` + `matching.py` — keyword scoring of jobs against `Resumes/*.pdf|docx`.
  Role weights + experience come from `config.cfg()`.
- `ai_matcher.py` — provider-agnostic: `_generate()` dispatches to native Gemini
  (`_generate_with_fallback`) or an OpenAI-compatible endpoint (`_generate_openai`),
  chosen by `config.ai.provider`. Caches to `ai_cache.json`. Falls back to keywords if no key.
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
- Gmail sync: `match_job` matches on a whole-word company name and refuses to guess
  when several same-company postings match (narrows by job title if it can); else skips.
  `allow_transition` only records forward moves or a rejection — no backwards/resurrect.
  Both are pure functions, tested in `test_gmail_sync.py` (`python test_gmail_sync.py`).
- `ai_matcher._parse_category` tolerates the JSON-wrapped/quoted word the classify
  prompt gets back (the response_mime_type is JSON), so the Gemini path now works.
