# Architecture

Open this file in VS Code and press **Ctrl+Shift+V** to see the diagram.
If it shows raw code instead of a picture, install the extension
"Markdown Preview Mermaid Support" (bierner.markdown-mermaid), then reopen the preview.

```mermaid
flowchart TD
    subgraph Sources["External sources"]
        JB[Greenhouse / Lever / RSS / Remotive]
        GM[Gmail API read-only]
        GEM[Gemini API]
    end
    JB -->|run_scrape| SCR[job_scraper.py]
    SCR -->|write| JD[(jobs_data.json)]
    UI[dashboard.py Streamlit UI] -->|load_jobs| JD
    UI -->|keyword score| MM[matching.py + resume_matcher.py]
    MM -->|read PDFs/DOCX| RES[(Resumes/)]
    UI -->|optional AI score| AIM[ai_matcher.py]
    UI -->|Sync Gmail button| GT[gmail_tracker.py]
    GT -->|get_message_text| GM
    GT -->|classify_email| AIM
    AIM -. fallback .-> KW[keyword rules]
    AIM <-->|cache| AC[(ai_cache.json)]
    AIM --> GEM
    GT -->|write status| JD
```

## Request flow — "Sync Gmail" click
`dashboard.py:402` → `sync_gmail_status()` → read last 200 emails →
match company by name → `classify_email()` (Gemini, else keywords) →
write `status` into `jobs_data.json`.
