# ApplyIQ

Intelligent job matching and application tracking. ApplyIQ aggregates roles from
company career boards and remote-job APIs, scores each against your resumes using
either keyword matching or an LLM, and tracks your applications — optionally
updating their status straight from your Gmail inbox.

It runs on your own machine as a Streamlit app. Your resumes, job data, API keys
and Gmail token are stored on your disk and never committed to the repo. If you turn
on AI matching, resume text, job descriptions and email excerpts are sent to the AI
provider you choose.

---

# Architecture Overview

```mermaid
flowchart TD
    subgraph ext["External sources"]
        BOARDS["Greenhouse / RSS\nRemotive / RemoteOK / Jobicy / Adzuna"]
        GMAIL["Gmail API (read-only)"]
        GEMINI["Gemini API"]
        OAI["OpenAI-compatible API"]
    end

    BOARDS -->|run_scrape, location filter, atomic write| SCRAPER[job_scraper.py]
    SCRAPER --> DATA[(jobs_data.json)]

    subgraph app["Streamlit app — dashboard.py"]
        SETUP["Setup panel (upload resume / paste key)"]
        JOBS["Jobs tab (metrics, filters, pages)"]
        SETTINGS["Settings tab"]
    end

    CONF["config.py / config.yaml"]
    SETTINGS -->|save| CONF
    CONF -->|roles · location · experience · provider| app
    CONF --> SCRAPER

    DATA --> JOBS
    JOBS -->|keyword / profile score| MATCH[matching.py]
    MATCH --> RESUME[resume_matcher.py]
    RESUME --> FILES[(Resumes/)]
    JOBS -->|semantic score| AI["ai_matcher.py"]
    AI <-->|7-day cache| CACHE[(ai_cache.json)]
    AI -->|provider=gemini| GEMINI
    AI -->|provider=openai| OAI

    JOBS -->|Sync Gmail| TRACK[gmail_tracker.py]
    TRACK --> GMAIL
    TRACK -->|match_job + allow_transition| DATA
```

### Core Architecture Layers

## Presentation Layer

* Streamlit UI with three tabs: **Jobs**, **Settings**, **API Telemetry**
* Progressive setup panel — shows resume upload + API-key fields only when
  nothing is configured yet, then disappears
* Keyword/profile scoring on every job; resume + AI scoring only for the
  visible page, so the UI stays responsive over thousands of listings

## Ingestion Layer

* Multi-source scraping: Greenhouse (100+ boards tried, inactive ones skipped),
  Remotive, RemoteOK, Jobicy, RSS feeds, and optional Adzuna
* Location filter and per-source deduplication into a single store
* Atomic writes (temp file + `os.replace`) that re-merge UI status changes, so a
  background refresh never clobbers an application status

## Matching & Intelligence Layer

* Transparent keyword/profile scoring with configurable role weights and
  seniority bonuses/penalties
* Resume keyword profiles from PDF/DOCX, plus required-experience-fit flags
* Provider-agnostic LLM scoring: native Gemini (multi-model fallback) or any
  OpenAI-compatible endpoint; 7-day content-keyed cache and global rate limiting

## Application Tracking Layer

* Read-only Gmail scan classifies each email and advances a job's status
* Matches an email to exactly one posting (never guesses among a company's many
  roles) and only moves status forward or to rejected

```mermaid
flowchart TD
    START["Email"] --> MATCH{"match_job():\nwhole-word company match"}
    MATCH -->|no company| SKIP1["skip"]
    MATCH -->|1 job| CLASSIFY
    MATCH -->|several jobs| NARROW{"job title in email?"}
    NARROW -->|exactly 1| CLASSIFY
    NARROW -->|0 or many| SKIP2["skip — ambiguous"]
    CLASSIFY["classify_email()\nLLM → keyword fallback"] --> CAT{category?}
    CAT -->|none| SKIP3["skip"]
    CAT -->|applied/interviewing/rejected| TRANS{"allow_transition()?"}
    TRANS -->|forward or rejection| APPLY["update status"]
    TRANS -->|backward / resurrect| SKIP4["skip — protect status"]
    APPLY --> SAVE[(jobs_data.json)]
```

## Configuration Layer

* `config.py` reads `config.yaml` deep-merged over built-in defaults
* The Settings tab edits roles, location, experience, and AI provider in the
  browser and saves `config.yaml`; score cache clears on save
* `config.yaml` is per-machine (gitignored); `config.example.yaml` is the template

## Data & Caching Layer

* `jobs_data.json` — the tracked job store (company, title, status, …)
* `ai_cache.json` — persisted LLM match results, keyed on JD + resume content
* All per-machine and gitignored

---

# Key Features

* Aggregates Greenhouse boards, remote-job APIs and RSS feeds into one deduplicated, filterable list
* Two-layer scoring: fast keyword/profile + optional LLM semantic match (0–100)
* Resume-aware — tells you which resume version fits best and what's missing
* Safe, read-only Gmail status sync with one-job matching and forward-only transitions
* Provider-agnostic AI: Gemini or any OpenAI-compatible endpoint
* Config-driven profile (roles, location, experience) via a Settings tab
* Works with zero API keys (keyword-only) and degrades gracefully
* Runs locally; resume and email text leaves your machine only if you enable AI matching

---

# Tech Stack

| Layer          | Technologies                                                        |
| -------------- | ------------------------------------------------------------------- |
| UI             | Streamlit, pandas                                                   |
| Ingestion      | requests; Greenhouse, Remotive, RemoteOK, Jobicy, RSS, Adzuna |
| Matching       | Keyword profiles, pypdf, python-docx                                |
| AI             | Gemini (google-genai) or any OpenAI-compatible endpoint (openai)    |
| Email          | Gmail API (read-only), google-auth                                  |
| Configuration  | PyYAML (`config.yaml` + Settings tab)                               |

---

# Repository Structure

```text
dashboard.py          Streamlit UI: setup panel, Jobs/Settings/Telemetry tabs
config.py             Central config over config.yaml (roles, location, experience, AI provider)
config.example.yaml   Config template
job_scraper.py        Fetch + dedup jobs from all sources -> jobs_data.json
matching.py           Keyword/profile scoring, dataframe, filters
resume_matcher.py     Resume parsing + keyword profiles + experience-fit
ai_matcher.py         Provider-agnostic AI (Gemini + OpenAI-compatible) + email classify
gmail_tracker.py      Read-only Gmail -> classify -> safe status update
test_config.py        Offline tests: config, AI routing, cache, Adzuna
test_gmail_sync.py    Offline tests: Gmail matching + transitions
requirements.txt      Python dependencies
.env.example          Template for optional API keys
```

Per-machine files are gitignored and never committed: `.env`, `token.json`,
`client_secret.json`, `config.yaml`, `jobs_data.json`, `ai_cache.json`, `Resumes/`.

---

# Getting Started

## Prerequisites

* Python 3.12
* One or more resumes (PDF or DOCX)
* (Optional) a Gemini or OpenAI-compatible API key for AI matching
* (Optional) Google OAuth credentials for Gmail status sync

## Quick start (works with zero API keys)

```bash
git clone https://github.com/heypriyam/applyiq.git
cd applyiq
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m streamlit run dashboard.py
```

On a fresh clone the app shows a **⚙️ Finish setup** panel to upload resumes and
paste an API key in the browser. Both are optional — it runs keyword-only without
them. Once configured, the panel disappears.

## Optional: AI matching

Set `ai.provider` in `config.yaml` (or the Settings tab):

* **gemini** — native Google GenAI, key `GEMINI_API_KEY`. Free key:
  <https://aistudio.google.com/apikey>
* **openai** — any OpenAI-compatible endpoint (OpenAI, Groq, OpenRouter, Together,
  Ollama, Gemini's compat URL) via `ai.openai.base_url` + `model`, key `OPENAI_API_KEY`

## Optional: Gmail status sync (read-only)

1. <https://console.cloud.google.com/apis/credentials> → create a project
2. Enable the **Gmail API**
3. Create credentials → **OAuth client ID** → *Desktop app*
4. Download the JSON, rename it `client_secret.json`, place it in this folder
5. Add your email as a **test user** on the OAuth consent screen
6. Click **📧 Sync Gmail** — a browser asks you to log in once (creates `token.json`)

## Optional: Adzuna source (more India roles)

Free `app_id` + `app_key` from <https://developer.adzuna.com/>, set as
`ADZUNA_APP_ID` / `ADZUNA_APP_KEY` in `.env`. Skipped if unset.

---

# Tests

```bash
python test_gmail_sync.py      # Gmail-sync logic
python test_config.py          # config, AI routing, cache, Adzuna
```

---

# Limitations

* Single user, local — state lives in `jobs_data.json`; run your own copy
* Defaults target Technical Account Manager / Solutions roles in India; change
  them in the Settings tab for any role or country
* Avoids LinkedIn/Indeed scraping on purpose (ToS); uses public APIs only

---

# License

**PolyForm Noncommercial License 1.0.0** — see [LICENSE.md](LICENSE.md).

Free to use, modify, and contribute for any **noncommercial** purpose (personal use,
study, hobby projects, nonprofits, education, government). **Selling or other
commercial use is not permitted.** Copyright © 2026 Priyam Chandra; all rights
reserved beyond this license. For a commercial license, contact
priyamchandr@gmail.com.
