"""
Gmail Status Tracker (read-only)

Scans your Gmail inbox for emails from/about companies in your tracked job
list and classifies them as: applied confirmation, interview invite, or
rejection — then updates the job's status in jobs_data.json.

=== ONE-TIME SETUP (you have to do this part — Google requires it) ===
1. Go to https://console.cloud.google.com/apis/credentials
2. Create a project (or use an existing one).
3. Enable the "Gmail API" for that project (APIs & Services > Library).
4. Create credentials > OAuth client ID > Application type: Desktop app.
5. Download the JSON file, rename it to `client_secret.json`, and place it
   in the same folder as this script.
6. Run this script once: `python gmail_tracker.py`
   — a browser window will open asking you to log in and grant read-only
   Gmail access. This creates a `token.json` that's reused after that
   (no need to log in again unless it expires).

This only requests READ-ONLY access (gmail.readonly scope) — it cannot send,
delete, or modify your emails.

Requires:
  pip install google-auth-oauthlib google-auth-httplib2 google-api-python-client
"""

import os
import json
import re
import base64
import datetime
import tempfile

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
DATA_FILE = "jobs_data.json"
TOKEN_FILE = "token.json"
CREDS_FILE = "client_secret.json"

# Keyword rules for classifying email content
REJECTION_KEYWORDS = [
    "unfortunately", "not moving forward", "other candidates",
    "will not be proceeding", "decided not to", "unable to move forward",
    "not selected",
]
INTERVIEW_KEYWORDS = [
    "interview", "schedule a call", "next round", "assessment",
    "technical round", "hiring manager", "connect for a call",
]
APPLIED_CONFIRMATION_KEYWORDS = [
    "application received", "thank you for applying", "we have received your application",
    "application confirmation", "successfully submitted",
]


def get_gmail_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDS_FILE):
                raise FileNotFoundError(
                    f"'{CREDS_FILE}' not found. Follow the setup steps in this file's "
                    "docstring to create it from Google Cloud Console."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def get_message_text(service, msg_id):
    msg = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
    payload = msg.get("payload", {})

    def extract_parts(part):
        text = ""
        if part.get("mimeType") == "text/plain" and "data" in part.get("body", {}):
            text += base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="ignore")
        for sub in part.get("parts", []):
            text += extract_parts(sub)
        return text

    body_text = extract_parts(payload)
    headers = {h["name"]: h["value"] for h in payload.get("headers", [])}
    subject = headers.get("Subject", "")
    sender = headers.get("From", "")
    return subject, sender, body_text


def classify_email(subject, body):
    """Tries Gemini-based semantic classification first (catches unusual
    phrasing keyword rules would miss); falls back to keyword rules if
    AI isn't configured or the call fails."""
    try:
        import ai_matcher
        if ai_matcher.is_available():
            ai_result = ai_matcher.ai_classify_email(subject, body)
            if ai_result is not None:
                return ai_result
    except ImportError:
        pass

    text = f"{subject} {body}".lower()
    if any(kw in text for kw in REJECTION_KEYWORDS):
        return "rejected"
    if any(kw in text for kw in INTERVIEW_KEYWORDS):
        return "interviewing"
    if any(kw in text for kw in APPLIED_CONFIRMATION_KEYWORDS):
        return "applied"
    return None


def load_jobs():
    if not os.path.exists(DATA_FILE):
        return {}
    with open(DATA_FILE, "r") as f:
        return json.load(f)


def save_jobs(data):
    directory = os.path.dirname(DATA_FILE) or "."
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, delete=False
    ) as temp:
        json.dump(data, temp, indent=2)
        temp.flush()
        os.fsync(temp.fileno())
        temp_path = temp.name
    os.replace(temp_path, DATA_FILE)


def sync_gmail_status(days_back=30, verbose=True):
    """Scans recent Gmail for status updates matching tracked companies."""
    data = load_jobs()
    jobs = data.get("jobs", {})
    if not jobs:
        if verbose:
            print("No tracked jobs yet — run job_scraper.py first.")
        return 0

    service = get_gmail_service()

    companies = {j["company"].lower(): key for key, j in jobs.items()}
    query = f"newer_than:{days_back}d"
    results = service.users().messages().list(userId="me", q=query, maxResults=200).execute()
    messages = results.get("messages", [])

    updates = 0
    for m in messages:
        subject, sender, body = get_message_text(service, m["id"])
        matched_company = None
        for company_name, job_key in companies.items():
            # crude but effective: company name appears in subject or sender domain
            if company_name in sender.lower() or company_name in subject.lower():
                matched_company = job_key
                break
        if not matched_company:
            continue

        status = classify_email(subject, body)
        if status:
            current = jobs[matched_company].get("status")
            if current != status:
                jobs[matched_company]["status"] = status
                jobs[matched_company]["status_updated_at"] = datetime.datetime.now().isoformat()
                jobs[matched_company]["status_source_subject"] = subject
                updates += 1
                if verbose:
                    print(f"Updated {matched_company} -> {status} (from: '{subject}')")

    data["jobs"] = jobs
    save_jobs(data)

    if verbose:
        print(f"\nGmail sync complete. {updates} status update(s) applied.")
    return updates


if __name__ == "__main__":
    sync_gmail_status()
