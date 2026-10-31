# Architecture

Open this file in VS Code and press **Ctrl+Shift+V** to preview, or view it on
GitHub (both render Mermaid). If VS Code shows raw code, install the extension
"Markdown Preview Mermaid Support" (bierner.markdown-mermaid).

## System map

```mermaid
flowchart TD
    subgraph ext["External sources"]
        BOARDS["Greenhouse (100+) / Lever / RSS\nRemotive / RemoteOK / Jobicy"]
        GMAIL["Gmail API (read-only)"]
        GEMINI["Gemini API"]
        OAI["OpenAI-compatible API"]
    end

    BOARDS -->|run_scrape, India-only filter| SCRAPER[job_scraper.py]
    SCRAPER -->|atomic temp-swap write| DATA[(jobs_data.json)]

    subgraph app["Streamlit app — dashboard.py"]
        SETUP["render_setup()\nshows only if key/resumes missing"]
        JOBS["render_jobs()\nmetrics · filters · pagination"]
        SETTINGS["render_settings()\nroles · location · experience · provider"]
        TEL["render_api_telemetry()"]
    end

    CONF["config.py\n(config.yaml over DEFAULT)"]
    SETTINGS -->|save| CONF
    SETUP -. writes .-> FILES[(Resumes/)]
    SETUP -. sets .-> ENVKEY["API key (session)"]

    CONF -->|roles / location| MATCH
    CONF -->|experience| RESUME
    CONF -->|patterns| SCRAPER
    CONF -->|provider / model| AI

    DATA -->|load_existing| JOBS
    JOBS -->|build_base_dataframe / score_job| MATCH[matching.py]
    MATCH --> RESUME[resume_matcher.py]
    RESUME -->|pypdf / python-docx| FILES
    JOBS -->|ai_score_against_resumes| AI["ai_matcher.py\nGemini native | OpenAI-compatible"]
    AI <-->|7-day cache| CACHE[(ai_cache.json)]
    AI -->|provider=gemini| GEMINI
    AI -->|provider=openai| OAI["OpenAI-compatible endpoint\n(OpenAI/Groq/OpenRouter/Ollama)"]
    ENVKEY --> AI

    JOBS -->|"📧 Sync Gmail"| TRACK[gmail_tracker.py]
    TRACK -->|get_message_text| GMAIL
    TRACK -->|classify_email| AI
    TRACK -->|match_job + allow_transition| DATA
```

## Request flow — "Sync Gmail" click (the safe pipeline)

This is the path that was hardened: match to exactly one job, classify, then only
apply a legal status change. Email bodies are untrusted input, never instructions.

```mermaid
flowchart TD
    START["Email (subject, sender, body)"] --> MATCH{"match_job():\nwhole-word company match"}
    MATCH -->|no company| SKIP1["skip — no_company_match"]
    MATCH -->|1 job| CLASSIFY
    MATCH -->|several jobs| NARROW{"job title in email?"}
    NARROW -->|exactly 1| CLASSIFY
    NARROW -->|0 or many| SKIP2["skip — ambiguous\n(never guess which posting)"]

    CLASSIFY["classify_email()\nGemini _parse_category → keyword fallback"] --> CAT{category?}
    CAT -->|none| SKIP3["skip — not a status email"]
    CAT -->|applied / interviewing / rejected| TRANS{"allow_transition(current, new)?"}

    TRANS -->|"forward move, or rejection"| APPLY["update status + timestamp + source subject"]
    TRANS -->|"backward, resurrect rejected, or same"| SKIP4["skip — protect existing status"]

    APPLY --> SAVE[(jobs_data.json\natomic write)]
```

## Request flow — opening the dashboard

```mermaid
flowchart LR
    A["main() → render_dashboard()\n(fragment, reruns every 10s)"] --> B["render_setup()\nearly-return if configured"]
    B --> C["load_jobs()"]
    C --> D["build_base_dataframe()\nkeyword score + India filter (cached)"]
    D --> E["render_filters()"]
    E --> F["read cached AI scores (no network)"]
    F --> G["paginate → add_resume_scores (visible page only)"]
    G --> H["render_job() cards"]
```

## Key design choices

- **Resume scoring is deferred to the visible page** — scoring thousands of jobs
  on every widget change would be slow, so only the current page is scored.
- **AI scores are read from cache without network calls**, so the UI stays
  responsive while a background worker matches more jobs.
- **Writes are atomic** (temp file + `os.replace`) and the scraper re-reads and
  re-merges status fields before saving, so a refresh never clobbers a status
  change made in the UI.
- **Gemini calls are globally rate-limited** across threads with per-model
  cooldowns and multi-model fallback.
