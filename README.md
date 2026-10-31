# Job Match Dashboard

Scrapes jobs from company boards and remote-job APIs, scores them against your
resumes, and tracks your application status — in a local Streamlit dashboard.
Optionally uses Gemini for smarter matching and reads Gmail (read-only) to update
status automatically.

> Runs **locally on your own machine**. Your data (jobs, cache, Gmail token, API
> key) stays on your disk — none of it is in this repo.

## Quick start (works with zero API keys)

```bash
git clone https://github.com/heypriyam/job-dashboard.git
cd job-dashboard
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# add your resumes (PDF or DOCX) so matching has something to score against:
mkdir Resumes && cp /path/to/your_resume.pdf Resumes/

python -m streamlit run dashboard.py
```

That's it. The app scrapes jobs on first run. On a fresh clone it shows a
**⚙️ Finish setup** panel where you can upload resumes and paste a Gemini key
right in the browser — or set them up via the files below. Once configured, the
panel disappears and stays out of your way.

## Optional: Gemini AI matching

Gives every job a 0–100 semantic match score against each resume instead of
keyword overlap.

1. Get a free key: https://aistudio.google.com/apikey
2. `cp .env.example .env` and paste your key into it.
3. Restart the app. (No key → it silently stays on keyword matching.)

## Optional: Gmail status sync (read-only)

Scans recent mail and moves a job to *applied / interviewing / rejected* when it
finds a matching message. **Read-only** — it can't send, delete, or change mail.

Each person needs their own Google credentials (a one-time, ~15-min setup):

1. https://console.cloud.google.com/apis/credentials → create a project.
2. Enable the **Gmail API** (APIs & Services → Library).
3. Create credentials → **OAuth client ID** → *Desktop app*.
4. Download the JSON, rename it `client_secret.json`, put it in this folder.
5. Add your own email as a **test user** on the OAuth consent screen.
6. Click **📧 Sync Gmail** in the app — a browser window asks you to log in once.
   This creates `token.json` locally and reuses it afterwards.

(Full steps are also in the docstring of `gmail_tracker.py`.)

## Notes / current limits

- **Tuned to one profile.** The role scoring (`matching.py`), the India-only
  location filter (`job_scraper.py`), and years-of-experience (`resume_matcher.py`)
  are hardcoded. A different role or country needs those edited for now.
- **Single user, local.** State lives in `jobs_data.json` on your machine; run
  your own copy rather than sharing one instance.
- `.env`, `token.json`, `client_secret.json`, `ai_cache.json`, `jobs_data.json`
  and `Resumes/` are gitignored — they never leave your machine.

## Tests

```bash
python test_gmail_sync.py
```
