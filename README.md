# 🎯 Job Match Dashboard

A local Streamlit app that **finds jobs, scores them against your resumes, and
tracks your applications** — with optional Gemini AI matching and read-only
Gmail status sync.

It scrapes ~100 company career boards plus several remote-job APIs, keeps only
roles you can work from India, scores each against a configurable profile and
your actual resumes, and lets you track status (applied / interviewing /
rejected) by hand or automatically from your inbox.

> **Runs entirely on your own machine.** Your resumes, job data, Gemini key and
> Gmail token stay on your disk — none of it is committed to this repo.

---

## ✨ Features

- **Multi-source scraping** — Greenhouse (100+ boards), Lever, plus Remotive,
  RemoteOK, Jobicy, RSS feeds, and (optionally) Adzuna, deduplicated into one list.
- **Two-layer scoring** — a fast, transparent keyword/profile score for every
  job, and (optional) a Gemini 0–100 semantic score of each resume against the
  job's real requirements.
- **Resume-aware** — reads every PDF/DOCX in `Resumes/`, tells you which resume
  version fits a job best and which requirements are missing.
- **Application tracking** — set status manually, or let the read-only Gmail
  sync move a job forward when it finds a matching email.
- **Safe Gmail sync** — matches an email to exactly one posting (never guesses
  among a company's many roles) and only ever moves status *forward* or to
  *rejected* — a late "application received" can't undo an interview.
- **Progressive setup** — a fresh clone shows a browser panel to upload resumes
  and paste an API key; once configured it disappears and the app just works.
- **Resilient** — works with zero API keys (keyword-only), survives rate limits
  with multi-model fallback, and caches AI results for 7 days.

---

## 🏗️ Architecture

See **[ARCHITECTURE.md](ARCHITECTURE.md)** for the detailed diagrams (system map
+ the Gmail decision flow). The high-level picture:

```mermaid
flowchart TD
    subgraph ext["External sources"]
        BOARDS["Greenhouse / Lever / RSS / Remotive / RemoteOK / Jobicy"]
        GMAIL["Gmail API (read-only)"]
        GEMINI["Gemini API"]
    end

    BOARDS -->|run_scrape| SCRAPER[job_scraper.py]
    SCRAPER -->|India-only, atomic write| DATA[(jobs_data.json)]

    subgraph app["Streamlit app (dashboard.py)"]
        SETUP["render_setup()\nupload resumes / paste key\n(only if not configured)"]
        JOBS["render_jobs()\nmetrics · filters · pages"]
    end

    DATA --> JOBS
    JOBS -->|keyword score| MATCH[matching.py]
    MATCH -->|resume profiles| RESUME[resume_matcher.py]
    RESUME -->|read PDF/DOCX| FILES[(Resumes/)]
    JOBS -->|optional AI score| AI[ai_matcher.py]
    AI <-->|7-day cache| CACHE[(ai_cache.json)]
    AI --> GEMINI

    JOBS -->|Sync Gmail| TRACK[gmail_tracker.py]
    TRACK --> GMAIL
    TRACK -->|classify_email| AI
    TRACK -->|match_job + allow_transition| DATA
```

---

## 🚀 Quick start (works with zero API keys)

```bash
git clone https://github.com/heypriyam/job-dashboard.git
cd job-dashboard
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m streamlit run dashboard.py
```

On first run the app scrapes jobs and opens with keyword-only matching. A fresh
clone shows a **⚙️ Finish setup** panel where you can **upload resumes** and
**paste a Gemini key** right in the browser. Both are optional — you can also set
them up with the files below. Once done, the panel disappears.

---

## 🔑 Optional: Gemini AI matching

Gives every job a 0–100 semantic score against each resume instead of keyword
overlap, and powers smarter email classification.

1. Get a free key: <https://aistudio.google.com/apikey>
2. Either paste it into the in-app setup panel, **or** `cp .env.example .env`
   and put it there (persists across restarts).
3. No key → the app silently stays on keyword matching.

## 🌐 Optional: Adzuna job source (more India roles)

The built-in sources skew remote-first. Adzuna adds India-based listings matched
to your configured target roles. Free `app_id` + `app_key` from
<https://developer.adzuna.com/>, added to `.env` as `ADZUNA_APP_ID` /
`ADZUNA_APP_KEY`. Without them, Adzuna is simply skipped.

---

## 📧 Optional: Gmail status sync (read-only)

Scans recent mail and advances a job to *applied / interviewing / rejected* when
it finds a matching message. **Read-only** — it cannot send, delete or modify
mail. Each person needs their own Google credentials (one-time, ~15 min):

1. <https://console.cloud.google.com/apis/credentials> → create a project.
2. Enable the **Gmail API** (APIs & Services → Library).
3. Create credentials → **OAuth client ID** → *Desktop app*.
4. Download the JSON, rename it `client_secret.json`, place it in this folder.
5. Add your own email as a **test user** on the OAuth consent screen.
6. Click **📧 Sync Gmail** — a browser asks you to log in once; this creates
   `token.json` locally and reuses it afterwards.

(These steps are also in the docstring of [gmail_tracker.py](gmail_tracker.py).)

---

## ⚙️ Configuration (Settings tab or `config.yaml`)

Role weights, the location filter, your years of experience, and the AI provider
all live in **`config.yaml`** (deep-merged over built-in defaults, so a fresh
clone works with no file). Edit it two ways:

- **In the app** — the **Settings** tab edits everything in the browser and saves
  to `config.yaml`; scores recompute immediately.
- **By hand** — copy `config.example.yaml` to `config.yaml` and edit.

`config.yaml` is gitignored (per-machine); `config.example.yaml` is the template.

### AI provider

`config.yaml → ai.provider` is `gemini` (default) or `openai`:

- **gemini** — native Google GenAI with multi-model fallback. Key: `GEMINI_API_KEY`.
- **openai** — any **OpenAI-compatible** endpoint via `ai.openai.base_url` +
  `ai.openai.model`. Works with OpenAI, Groq, OpenRouter, Together, local Ollama,
  or Gemini's OpenAI-compat URL. Key: `OPENAI_API_KEY`.

```yaml
ai:
  provider: openai
  openai:
    base_url: https://api.groq.com/openai/v1   # example: Groq
    model: llama-3.3-70b-versatile
```

## 🧠 How matching works

| Layer | File | What it does |
|-------|------|--------------|
| Keyword / profile | `matching.py` | Scores title + description against a weighted role profile (TAM, Solutions, etc.) with seniority bonuses/penalties. Fast, transparent, always on. |
| Resume keywords | `resume_matcher.py` | Builds a frequency keyword profile per resume; flags required-years mismatches. |
| AI semantic | `ai_matcher.py` | Gemini scores each resume 0–100 against the JD's real must-haves, lists matched/missing requirements. Cached 7 days, keyed on JD **and** resume content. |

The Gmail classifier is deterministic-first: keyword rules, upgraded by Gemini
when available (`_parse_category` tolerates the quoted/JSON reply the model
returns).

---

## 📁 Project structure

```
dashboard.py         Streamlit UI: setup panel, Settings tab, metrics, filters, AI batching
config.py            Central config (roles/location/experience/AI provider) over config.yaml
job_scraper.py       Fetch jobs from all sources → jobs_data.json (atomic write)
matching.py          Keyword/profile scoring + dataframe + filters (the live scoring layer)
resume_matcher.py    Read PDF/DOCX resumes, build keyword profiles, experience-fit flags
ai_matcher.py        Provider-agnostic AI (Gemini native + OpenAI-compatible) + email classify
gmail_tracker.py     Read-only Gmail → classify → safe status update (match_job, allow_transition)
config.example.yaml  Template for config.yaml
test_gmail_sync.py   Offline tests for the Gmail-sync logic
test_config.py       Offline tests for config loading + AI provider routing
```

---

## ✅ Tests

```bash
python test_gmail_sync.py      # Gmail-sync logic (6 offline assert tests)
python test_config.py          # config loading + AI provider routing (6 offline tests)
```

---

## ⚙️ Configuration & current limits

- **Configurable profile.** Role weights, location filter, and years-of-experience
  are driven by `config.yaml` / the Settings tab — defaults target TAM/Solutions
  roles in India, change them for any role or country.
- **Single user, local.** State lives in `jobs_data.json` on your machine. Run
  your own copy; don't host one instance for several people.
- **Add companies** by finding a board's Greenhouse/Lever token and adding it to
  the dicts in `job_scraper.py`.
- **Not committed** (gitignored, per-machine): `.env`, `token.json`,
  `client_secret.json`, `ai_cache.json`, `jobs_data.json`, `Resumes/`.

---

## 🗺️ Roadmap

- [x] Move role / location / experience into a `config.yaml` + Settings tab.
- [x] Provider-agnostic AI layer (Gemini native + OpenAI-compatible).
- [ ] Optional hosted demo (no Gmail, no login, nothing stored).

---

## 📄 License

MIT.
