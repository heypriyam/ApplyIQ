"""
Multi-ATS Job Scraper — Greenhouse + Lever (public APIs, no login)

Covers two of the most common ATS platforms used by tech/fintech/SaaS
companies. This is NOT a whole-web crawler — that isn't reliably buildable
(every ATS has a different structure, and scraping LinkedIn/Indeed directly
violates their ToS and risks your account/IP). This covers 25+ real
companies across the two platforms most relevant to your target roles —
add more anytime by finding their token (see comments below).

Run standalone:
  python job_scraper.py

Or import run_scrape() from dashboard.py to trigger it on a timer.

Requires: pip install requests
"""

import requests
import json
import os
import datetime
import re
import html
import hashlib
import xml.etree.ElementTree as ET
import time
import tempfile
import threading

import config

DATA_FILE = "jobs_data.json"
# Hold this across every load-change-save of DATA_FILE so no writer drops another's change.
STORE_LOCK = threading.RLock()

# --- Curated Greenhouse boards (token = slug in the public board URL) ---
# Greenhouse has no cross-company search API.  These 100 prominent technology,
# AI, SaaS, fintech, and India-relevant employers widen coverage; inactive or
# migrated boards are ignored harmlessly during a refresh.
GREENHOUSE_COMPANIES = {
    "razorpaysoftwareprivatelimited": "Razorpay",
    "stripe": "Stripe",
    "adyen": "Adyen",
    "celonis": "Celonis",
    "figma": "Figma",
    "brex": "Brex",
    "airtable": "Airtable",
    "databricks": "Databricks",
    "elastic": "Elastic",
    "gitlab": "GitLab",
    "mongodb": "MongoDB",
    "twilio": "Twilio",
    "asana": "Asana",
    "airbnb": "Airbnb",
    "affirm": "Affirm",
    "algolia": "Algolia",
    "amplitude": "Amplitude",
    "anthropic": "Anthropic",
    "braze": "Braze",
    "canva": "Canva",
    "chime": "Chime",
    "circle": "Circle",
    "cloudflare": "Cloudflare",
    "cockroachlabs": "Cockroach Labs",
    "coinbase": "Coinbase",
    "confluent": "Confluent",
    "contentful": "Contentful",
    "datadog": "Datadog",
    "digitalocean": "DigitalOcean",
    "doordash": "DoorDash",
    "dropbox": "Dropbox",
    "duolingo": "Duolingo",
    "eventbrite": "Eventbrite",
    "fivetran": "Fivetran",
    "gong": "Gong",
    "gopuff": "Gopuff",
    "gusto": "Gusto",
    "hashicorp": "HashiCorp",
    "heap": "Heap",
    "highspot": "Highspot",
    "hubspot": "HubSpot",
    "huggingface": "Hugging Face",
    "instacart": "Instacart",
    "intercom": "Intercom",
    "klaviyo": "Klaviyo",
    "labelbox": "Labelbox",
    "lyft": "Lyft",
    "miro": "Miro",
    "mixpanel": "Mixpanel",
    "newrelic": "New Relic",
    "nextdoor": "Nextdoor",
    "niantic": "Niantic",
    "notion": "Notion",
    "nuro": "Nuro",
    "okta": "Okta",
    "opendoor": "Opendoor",
    "pagerduty": "PagerDuty",
    "perplexity": "Perplexity",
    "pinterest": "Pinterest",
    "plaid": "Plaid",
    "postman": "Postman",
    "reddit": "Reddit",
    "robinhood": "Robinhood",
    "runway": "Runway",
    "scaleai": "Scale AI",
    "sentry": "Sentry",
    "snowflake": "Snowflake",
    "squarespace": "Squarespace",
    "thoughtspot": "ThoughtSpot",
    "tripadvisor": "Tripadvisor",
    "udemy": "Udemy",
    "webflow": "Webflow",
    "weightsandbiases": "Weights & Biases",
    "zapier": "Zapier",
    "zendesk": "Zendesk",
    "zoom": "Zoom",
    "browserstack": "BrowserStack",
    "chargebee": "Chargebee",
    "cred": "CRED",
    "freshworks": "Freshworks",
    "groww": "Groww",
    "highradius": "HighRadius",
    "inmobi": "InMobi",
    "meesho": "Meesho",
    "swiggy": "Swiggy",
    "urbancompany": "Urban Company",
    "cohere": "Cohere",
    "elevenlabs": "ElevenLabs",
    "mistral": "Mistral AI",
    "togetherai": "Together AI",
    "appliedintuition": "Applied Intuition",
    "dataminr": "Dataminr",
    "docusign": "DocuSign",
    "drift": "Drift",
    "gitbook": "GitBook",
    "looker": "Looker",
    "loom": "Loom",
    "marqeta": "Marqeta",
    "mercury": "Mercury",
    "monday": "monday.com",
    "ramp": "Ramp",
    "samsara": "Samsara",
    "slack": "Slack",
    "splunk": "Splunk",
    "twitch": "Twitch",
    "wise": "Wise",
}

# Lever's legacy postings endpoint currently returns 404 for these boards.
# Keep the source disabled until current board tokens/endpoints are verified.
LEVER_COMPANIES = {}

GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
LEVER_API = "https://api.lever.co/v0/postings/{token}?mode=json"
RSS_SOURCES = {
    "We Work Remotely": "https://weworkremotely.com/remote-jobs.rss",
    "Startup Jobs": "https://startup.jobs/feeds/jobs?workplace=remote",
}
JOBICY_API = "https://jobicy.com/api/v2/remote-jobs?count=200"
REMOTE_OK_API = "https://remoteok.com/api"
REMOTIVE_API = "https://remotive.com/api/remote-jobs"
# Adzuna India search. Needs a free app_id + app_key from developer.adzuna.com,
# set as ADZUNA_APP_ID / ADZUNA_APP_KEY. Optional — skipped if unset.
ADZUNA_API = "https://api.adzuna.com/v1/api/jobs/in/search/1"
MAX_JOB_DESCRIPTION_CHARS = 20_000

# Location patterns come from config (Settings tab / config.yaml). Compile once
# per distinct pattern set so the regex is not rebuilt for every job.
_location_regex_cache = {}


def compile_location_patterns(patterns):
    """Raises re.error if the patterns don't form a valid regex."""
    return re.compile(r"\b(" + "|".join(patterns) + r")\b", re.IGNORECASE)


def _location_regex():
    patterns = tuple(config.cfg()["location"]["patterns"])
    regex = _location_regex_cache.get(patterns)
    if regex is None:
        regex = compile_location_patterns(patterns)
        _location_regex_cache[patterns] = regex
    return regex


def is_india_location(location):
    """Return True only for postings whose location matches the configured
    patterns (named for the India default, but driven by config)."""
    return bool(_location_regex().search(location or ""))


def clean_job_text(text):
    """Preserve the JD while converting simple HTML into searchable text."""
    unescaped = html.unescape(text or "")
    without_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", without_tags).strip()[:MAX_JOB_DESCRIPTION_CHARS]


def get_json_with_retries(url, attempts=3):
    """Fetch a public ATS endpoint without discarding a transient timeout."""
    last_error = None
    for attempt in range(attempts):
        try:
            response = requests.get(url, timeout=20)
            if response.status_code == 200:
                return response.json()
            # A board may have moved off Greenhouse or used a different token.
            # This is expected for a large candidate list, not a scrape error.
            if response.status_code in (404, 410):
                return None
            response.raise_for_status()
        except requests.RequestException as exc:
            last_error = exc
            status_code = getattr(exc.response, "status_code", 0)
            if attempt < attempts - 1 and (not status_code or status_code >= 500):
                time.sleep(2 ** attempt)
            else:
                break
    if last_error:
        raise last_error
    return None


def fetch_rss_jobs(source_name, feed_url):
    """Load a public RSS feed without accessing a logged-in job portal."""
    try:
        response = requests.get(
            feed_url,
            timeout=20,
            headers={"User-Agent": "JobMatchDashboard/1.0"},
        )
        response.raise_for_status()
        root = ET.fromstring(response.content)
        jobs = []
        for item in root.findall(".//item"):
            title = clean_job_text(item.findtext("title", ""))
            link = item.findtext("link", "").strip()
            description = clean_job_text(item.findtext("description", ""))
            identifier = item.findtext("guid", "").strip() or link or title
            # RSS feeds rarely have a structured location field.  Only accept
            # an explicit India location; generic 'remote' is not enough.
            location_match = re.search(
                r"(?:location|region)\s*[:|-]\s*([^|.]{1,80})",
                description,
                re.IGNORECASE,
            )
            location = location_match.group(1).strip() if location_match else ""
            jobs.append({
                "id": f"rss_{hashlib.sha1(identifier.encode()).hexdigest()[:16]}",
                "title": title,
                "company": source_name,
                "location": location,
                "link": link,
                "content_snippet": description,
                "source": source_name.lower().replace(" ", "_"),
                "fetched_at": datetime.datetime.now().isoformat(),
            })
        return jobs
    except Exception as exc:
        print(f"  [{source_name}/rss] error: {exc}")
        return []


def fetch_jobicy_jobs():
    """Fetch Jobicy's public structured remote-jobs feed."""
    try:
        data = get_json_with_retries(JOBICY_API)
        return [
            {
                "id": f"jobicy_{job.get('id')}",
                "title": job.get("jobTitle", ""),
                "company": job.get("companyName", "Jobicy employer"),
                "location": job.get("jobGeo", ""),
                "link": job.get("url", ""),
                "content_snippet": clean_job_text(job.get("jobDescription", "")),
                "source": "jobicy",
                "fetched_at": datetime.datetime.now().isoformat(),
            }
            for job in (data or {}).get("jobs", [])
        ]
    except Exception as exc:
        print(f"  [Jobicy/api] error: {exc}")
        return []


def fetch_remote_ok_jobs():
    """Fetch Remote OK's public JSON feed and retain the canonical URL."""
    try:
        data = get_json_with_retries(REMOTE_OK_API)
        return [
            {
                "id": f"remoteok_{job.get('id') or job.get('slug')}",
                "title": job.get("position", ""),
                "company": job.get("company", "Remote OK employer"),
                "location": job.get("location", ""),
                "link": job.get("url", ""),
                "content_snippet": clean_job_text(job.get("description", "")),
                "source": "remote_ok",
                "fetched_at": datetime.datetime.now().isoformat(),
            }
            for job in (data or [])
            if isinstance(job, dict) and (job.get("position") or job.get("id"))
        ]
    except Exception as exc:
        print(f"  [Remote OK/api] error: {exc}")
        return []


def fetch_remotive_jobs():
    """Fetch Remotive's public jobs API with source attribution preserved."""
    try:
        data = get_json_with_retries(REMOTIVE_API)
        return [
            {
                "id": f"remotive_{job.get('id')}",
                "title": job.get("title", ""),
                "company": job.get("company_name", "Remotive employer"),
                "location": job.get("candidate_required_location", ""),
                "link": job.get("url", ""),
                "content_snippet": clean_job_text(job.get("description", "")),
                "source": "remotive",
                "fetched_at": datetime.datetime.now().isoformat(),
            }
            for job in (data or {}).get("jobs", [])
        ]
    except Exception as exc:
        print(f"  [Remotive/api] error: {exc}")
        return []


def fetch_greenhouse(token, company_name):
    try:
        data = get_json_with_retries(GREENHOUSE_API.format(token=token))
        if not data:
            return []
        jobs = []
        for job in data.get("jobs", []):
            jobs.append({
                "id": f"gh_{job.get('id')}",
                "title": job.get("title", ""),
                "company": company_name,
                "location": job.get("location", {}).get("name", ""),
                "link": job.get("absolute_url", ""),
                "content_snippet": clean_job_text(job.get("content") or ""),
                "source": "greenhouse",
                "fetched_at": datetime.datetime.now().isoformat(),
            })
        return jobs
    except Exception as e:
        print(f"  [{company_name}/greenhouse] error: {e}")
        return []


def fetch_lever(token, company_name):
    try:
        data = get_json_with_retries(LEVER_API.format(token=token))
        if not data:
            return []
        jobs = []
        for job in data:
            jobs.append({
                "id": f"lv_{job.get('id')}",
                "title": job.get("text", ""),
                "company": company_name,
                "location": job.get("categories", {}).get("location", ""),
                "link": job.get("hostedUrl", ""),
                "content_snippet": clean_job_text(job.get("descriptionPlain") or ""),
                "source": "lever",
                "fetched_at": datetime.datetime.now().isoformat(),
            })
        return jobs
    except Exception as e:
        print(f"  [{company_name}/lever] error: {e}")
        return []


def fetch_adzuna_jobs():
    """Fetch India jobs from Adzuna, one query per configured target role so
    results match the profile. Optional source: returns [] if no API key."""
    app_id = os.environ.get("ADZUNA_APP_ID")
    app_key = os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        return []
    role_phrases = [kw for kw in config.cfg()["roles"]["core_keywords"] if " " in kw][:8]
    jobs = []
    for what in role_phrases or ["solutions consultant"]:
        url = (
            f"{ADZUNA_API}?app_id={app_id}&app_key={app_key}"
            f"&results_per_page=50&what={requests.utils.quote(what)}"
        )
        try:
            data = get_json_with_retries(url)
        except Exception as exc:
            print(f"  [Adzuna/{what}] error: {exc}")
            continue
        for job in (data or {}).get("results", []):
            jobs.append({
                "id": f"adzuna_{job.get('id')}",
                "title": job.get("title", ""),
                "company": (job.get("company") or {}).get("display_name", "Adzuna employer"),
                "location": (job.get("location") or {}).get("display_name", ""),
                "link": job.get("redirect_url", ""),
                "content_snippet": clean_job_text(job.get("description", "")),
                "source": "adzuna",
                "fetched_at": datetime.datetime.now().isoformat(),
            })
    return jobs


def load_existing():
    if os.path.exists(DATA_FILE):
        with STORE_LOCK, open(DATA_FILE, "r") as f:
            data = json.load(f)
        jobs = data.get("jobs", {})
        # Backwards-compat: older script version stored jobs as a list.
        # Convert it to the dict format {company_id: job} the rest of the code expects.
        if isinstance(jobs, list):
            converted = {}
            for j in jobs:
                key = f"{j.get('company', 'unknown')}_{j.get('id', j.get('title', ''))}"
                converted[key] = j
            data["jobs"] = converted
        return data
    return {"jobs": {}, "last_run": None}


def save(data):
    directory = os.path.dirname(DATA_FILE) or "."
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, delete=False
    ) as temp:
        json.dump(data, temp, indent=2)
        temp.flush()
        os.fsync(temp.fileno())
        temp_path = temp.name
    try:
        with STORE_LOCK:  # Windows can't replace a file another thread is reading
            os.replace(temp_path, DATA_FILE)
    except OSError:
        os.unlink(temp_path)
        raise


def run_scrape(verbose=True):
    """Runs a full scrape. Preserves 'status' (applied/not_applied) on jobs
    that already existed. Returns (all_jobs_list, new_count)."""
    existing = load_existing()
    existing_jobs = existing.get("jobs", {})  # keyed by f"{company}_{id}"

    new_count = 0
    closed_keys = set()

    def ingest(fetch_fn, companies, label):
        nonlocal new_count
        for token, name in companies.items():
            if verbose:
                print(f"Fetching {name} ({label})...")
            fetched = fetch_fn(token, name)
            # shortcut: an empty result also means "fetch failed", so a board with no
            # openings left is never pruned; upgrade when fetchers report errors.
            if fetched:
                open_keys = {f"{j['company']}_{j['id']}" for j in fetched}
                closed_keys.update(
                    key for key, j in existing_jobs.items()
                    if j.get("company") == name and j.get("source") == label.lower()
                    and key not in open_keys
                )
            for j in fetched:
                if not is_india_location(j.get("location", "")):
                    continue
                key = f"{j['company']}_{j['id']}"
                if key not in existing_jobs:
                    j["status"] = "not_applied"
                    new_count += 1
                else:
                    j["status"] = existing_jobs[key].get("status", "not_applied")
                existing_jobs[key] = j

    ingest(fetch_greenhouse, GREENHOUSE_COMPANIES, "Greenhouse")
    ingest(fetch_lever, LEVER_COMPANIES, "Lever")

    for source_name, feed_url in RSS_SOURCES.items():
        if verbose:
            print(f"Fetching {source_name} (RSS)...")
        for job in fetch_rss_jobs(source_name, feed_url):
            if not is_india_location(job.get("location", "")):
                continue
            key = f"{job['company']}_{job['id']}"
            if key not in existing_jobs:
                job["status"] = "not_applied"
                new_count += 1
            else:
                job["status"] = existing_jobs[key].get("status", "not_applied")
            existing_jobs[key] = job

    public_sources = (
        ("Jobicy", fetch_jobicy_jobs),
        ("Remote OK", fetch_remote_ok_jobs),
        ("Remotive", fetch_remotive_jobs),
        ("Adzuna", fetch_adzuna_jobs),
    )
    for source_name, fetch_jobs in public_sources:
        if verbose:
            print(f"Fetching {source_name} (public API)...")
        for job in fetch_jobs():
            if not is_india_location(job.get("location", "")):
                continue
            key = f"{job['company']}_{job['id']}"
            if key not in existing_jobs:
                job["status"] = "not_applied"
                new_count += 1
            else:
                job["status"] = existing_jobs[key].get("status", "not_applied")
            existing_jobs[key] = job

    # A dashboard action (for example, marking a job as applied) can happen
    # while this network-bound scrape is running. Reload before saving so that
    # the refresh never overwrites a status change made in the UI.
    with STORE_LOCK:
        latest_jobs = load_existing().get("jobs", {})
        for key, job in existing_jobs.items():
            latest = latest_jobs.get(key, {})
            for field in (
                "status",
                "applied_at",
                "status_updated_at",
                "status_source_subject",
            ):
                if field in latest:
                    job[field] = latest[field]

        # Closed postings go, unless you applied: that history is worth keeping.
        existing_jobs = {
            key: job for key, job in {**latest_jobs, **existing_jobs}.items()
            if key not in closed_keys or job.get("status", "not_applied") != "not_applied"
        }
        result = {
            "jobs": existing_jobs,
            "last_run": datetime.datetime.now().isoformat(),
        }
        save(result)

    if verbose:
        print(f"\nDone. {len(existing_jobs)} total jobs tracked, {new_count} new this run.")

    return list(existing_jobs.values()), new_count


def mark_applied(job_key):
    """Call this when the user clicks 'Applied' in the dashboard."""
    with STORE_LOCK:
        existing = load_existing()
        if job_key in existing.get("jobs", {}):
            existing["jobs"][job_key]["status"] = "applied"
            existing["jobs"][job_key]["applied_at"] = datetime.datetime.now().isoformat()
            save(existing)
            return True
    return False


if __name__ == "__main__":
    print(f"Running scrape — {datetime.datetime.now().isoformat()}\n")
    run_scrape()
