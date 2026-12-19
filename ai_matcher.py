"""
AI Matcher — Gemini-powered semantic scoring

Upgrades the keyword-based matching in resume_matcher.py and gmail_tracker.py
with actual semantic understanding via Gemini. Falls back silently to
keyword matching if no API key is set or the API call fails — the dashboard
will keep working either way.

=== SETUP ===
1. Get a Gemini API key: https://aistudio.google.com/apikey
2. Set it as an environment variable (don't hardcode it in this file):

   Windows (PowerShell):   $env:GEMINI_API_KEY="your-key-here"
   Windows (permanent):    setx GEMINI_API_KEY "your-key-here"   (restart terminal after)
   Mac/Linux:              export GEMINI_API_KEY="your-key-here"

   Or create a `.env` file in this folder with:
     GEMINI_API_KEY=your-key-here
   (requires: pip install python-dotenv — loaded automatically below if present)

Requires: pip install google-genai
"""

import os
import json
import hashlib
import datetime
import threading
import time
import re
import tempfile

import config

CACHE_FILE = "ai_cache.json"
# Keep the high-daily-quota models first.  Override the ordered fallback list
# with GEMINI_MODELS="model-a,model-b" if your AI Studio account differs.
MODEL_CANDIDATES = tuple(
    model.strip()
    for model in os.environ.get(
        "GEMINI_MODELS",
        "gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
        "gemini-2.5-flash-lite,gemini-2.5-flash,gemini-3-flash",
    ).split(",")
    if model.strip()
)
MODEL_NAME = MODEL_CANDIDATES[0] if MODEL_CANDIDATES else ""
CACHE_MAX_AGE_DAYS = 7
MATCHING_PROMPT_VERSION = "requirements-v3"
# Gemini's free-tier limit reported by the API is 15 generate requests/minute.
# Leave a small buffer so normal queue processing does not trigger 429 errors.
MAX_REQUESTS_PER_MINUTE = 15
MIN_REQUEST_INTERVAL_SECONDS = 60 / MAX_REQUESTS_PER_MINUTE + 0.25
MAX_RATE_LIMIT_RETRIES = 4

# Load .env if python-dotenv is available (optional convenience)
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

_client = None
_openai_client = None
_cache_lock = threading.RLock()
_request_lock = threading.Lock()
_last_request_at = 0.0
_request_stats = {
    "count": 0,
    "last_call_at": None,
    "last_model": None,
    "recent_calls": [],
}
_model_lock = threading.Lock()
_model_cooldowns = {}  # {model_name: monotonic timestamp}


def is_available(verbose=False):
    """True if the configured provider has a key and its SDK installed. Pass
    verbose=True to print exactly which check failed instead of failing silently."""
    provider = config.cfg()["ai"]["provider"]
    if provider == "openai":
        if not os.environ.get("OPENAI_API_KEY"):
            if verbose:
                print("[ai_matcher] OPENAI_API_KEY not set — needed for the 'openai' provider.")
            return False
        try:
            import openai  # noqa
        except ImportError:
            if verbose:
                print("[ai_matcher] openai SDK not installed — run: pip install openai")
            return False
        return True

    # gemini (default)
    if not os.environ.get("GEMINI_API_KEY"):
        if verbose:
            print("[ai_matcher] GEMINI_API_KEY not set — check your .env file or environment variable.")
        return False
    try:
        import google.genai  # noqa
    except ImportError:
        if verbose:
            print("[ai_matcher] google-genai SDK not installed — run: pip install google-genai")
        return False
    if verbose:
        print("[ai_matcher] Key set and SDK installed — should be available.")
    return True


def _gemini_models():
    return config.cfg()["ai"]["gemini"]["models"] or list(MODEL_CANDIDATES)


def _get_client():
    global _client
    if _client is None:
        from google import genai
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


def _wait_for_request_slot():
    """Globally pace Gemini calls, including calls from worker threads."""
    global _last_request_at
    with _request_lock:
        wait_seconds = max(
            0.0,
            MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_request_at),
        )
        if wait_seconds:
            time.sleep(wait_seconds)
        _last_request_at = time.monotonic()


def get_request_stats():
    """Return Gemini calls made by this running dashboard process."""
    with _request_lock:
        return _request_stats.copy()


def _rate_limit_delay(error, attempt):
    """Use Gemini's requested retry delay when it is present in the error."""
    message = str(error)
    match = re.search(r"retryDelay[^0-9]*(\d+(?:\.\d+)?)s", message)
    requested = float(match.group(1)) if match else 0
    return max(requested, MIN_REQUEST_INTERVAL_SECONDS * (attempt + 1)) + 0.5


class AllModelsRateLimited(Exception):
    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__(f"All configured Gemini models are rate limited; retry in {retry_after:.0f}s.")


def _available_models():
    """Prefer models not cooling down; keep the configured order stable."""
    now = time.monotonic()
    with _model_lock:
        ready = [
            model for model in _gemini_models()
            if _model_cooldowns.get(model, 0) <= now
        ]
    return ready


def _cool_down_model(model, delay):
    with _model_lock:
        _model_cooldowns[model] = time.monotonic() + delay


def _soonest_model_retry():
    with _model_lock:
        future_times = list(_model_cooldowns.values())
    return max(1.0, min(future_times, default=time.monotonic()) - time.monotonic())


def _generate_with_fallback(prompt):
    """Generate with the next available model when one reaches a quota limit."""
    available = _available_models()
    if not available:
        raise AllModelsRateLimited(_soonest_model_retry())

    for model in available:
        try:
            _wait_for_request_slot()
            with _request_lock:
                _request_stats["count"] += 1
                _request_stats["last_call_at"] = datetime.datetime.now().isoformat()
                _request_stats["last_model"] = model
                _request_stats["recent_calls"].append({
                    "timestamp": _request_stats["last_call_at"],
                    "model": model,
                })
                _request_stats["recent_calls"] = _request_stats["recent_calls"][-20:]
            response = _get_client().models.generate_content(
                model=model,
                contents=prompt,
                config={
                    "response_mime_type": "application/json",
                    "temperature": 0,
                },
            )
            return response, model
        except Exception as exc:
            is_rate_limited = "429" in str(exc) or "RESOURCE_EXHAUSTED" in str(exc)
            if not is_rate_limited:
                raise
            delay = _rate_limit_delay(exc, 0)
            _cool_down_model(model, delay)
            print(
                f"Gemini quota reached for {model}; trying the next configured model."
            )

    raise AllModelsRateLimited(_soonest_model_retry())


def _record_call(model):
    with _request_lock:
        _request_stats["count"] += 1
        _request_stats["last_call_at"] = datetime.datetime.now().isoformat()
        _request_stats["last_model"] = model
        _request_stats["recent_calls"].append(
            {"timestamp": _request_stats["last_call_at"], "model": model}
        )
        _request_stats["recent_calls"] = _request_stats["recent_calls"][-20:]


def _generate_openai(prompt):
    """Generate via any OpenAI-compatible endpoint (OpenAI, Groq, OpenRouter,
    Together, Ollama, Gemini's compat URL). Returns (text, model)."""
    global _openai_client
    conf = config.cfg()["ai"]["openai"]
    if _openai_client is None:
        from openai import OpenAI
        _openai_client = OpenAI(
            api_key=os.environ.get("OPENAI_API_KEY"),
            base_url=conf.get("base_url") or None,
        )
    model = conf.get("model", "gpt-4o-mini")
    _wait_for_request_slot()
    _record_call(model)
    response = _openai_client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
    )
    return (response.choices[0].message.content or ""), model


def _generate(prompt):
    """Return (text, model). Dispatches on the configured AI provider."""
    if config.cfg()["ai"]["provider"] == "openai":
        return _generate_openai(prompt)
    response, model = _generate_with_fallback(prompt)
    return response.text, model


def _cache_key(*parts):
    raw = "||".join(str(p) for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _load_cache(strict=False):
    """strict=True raises when the file is locked, so a writer never saves over it."""
    with _cache_lock:
        if not os.path.exists(CACHE_FILE):
            return {}
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except OSError:
            if strict:
                raise
            return {}
        except ValueError as exc:  # bad JSON or bad UTF-8
            # A crash or an interrupted write can leave the cache half-written.
            # Never take the app down over a cache: set the bad file aside and
            # rebuild. (_save_cache now writes atomically so this is rare.)
            try:
                os.replace(CACHE_FILE, CACHE_FILE + ".corrupt")
                print(f"[ai_matcher] {CACHE_FILE} was unreadable ({exc}); "
                      f"moved to {CACHE_FILE}.corrupt, rebuilding.")
            except OSError:
                pass
            return {}


def _save_cache(cache):
    with _cache_lock:
        directory = os.path.dirname(CACHE_FILE) or "."
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, delete=False, suffix=".tmp"
        ) as tmp:
            json.dump(cache, tmp, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = tmp.name
        try:
            os.replace(tmp_path, CACHE_FILE)  # atomic: readers never see a partial file
        except OSError:
            os.unlink(tmp_path)
            raise


def _cache_get(key):
    cache = _load_cache()
    entry = cache.get(key)
    if not entry:
        return None
    cached_at = datetime.datetime.fromisoformat(entry["cached_at"])
    if (datetime.datetime.now() - cached_at).days > CACHE_MAX_AGE_DAYS:
        return None
    return entry["value"]


def _cache_set(key, value):
    try:
        with _cache_lock:
            cache = _load_cache(strict=True)
            cache[key] = {"value": value, "cached_at": datetime.datetime.now().isoformat()}
            _save_cache(cache)
    except OSError as exc:
        print(f"[ai_matcher] result not cached, {CACHE_FILE} is locked: {exc}")


def _target_roles():
    return ", ".join(config.cfg()["roles"]["core_keywords"])


def _resume_match_cache_key(job_key, job_text, resume_texts):
    """Return the stable cache key for a JD/resume-set comparison."""
    resume_names = sorted(resume_texts)
    return _cache_key(
        "resume_match",
        MATCHING_PROMPT_VERSION,
        _target_roles(),
        job_key,
        job_text,
        "|".join(resume_names),
        "|".join(resume_texts[name] for name in resume_names),
    )


def get_cached_ai_results(jobs, resume_texts):
    """Return already-computed AI results for records with key and _jd_text.

    This never calls Gemini, so it is safe to use while the background worker
    is matching other jobs.
    """
    if not resume_texts:
        return {}

    cache = _load_cache()
    results = {}
    for job in jobs:
        key = _resume_match_cache_key(
            job["key"], job["_jd_text"], resume_texts
        )
        entry = cache.get(key)
        if not entry:
            continue
        cached_at = datetime.datetime.fromisoformat(entry["cached_at"])
        if (datetime.datetime.now() - cached_at).days <= CACHE_MAX_AGE_DAYS:
            results[job["key"]] = entry["value"]
    return results


def get_match_cache_stats():
    """Return persistent semantic-match coverage and its newest timestamp."""
    cache = _load_cache()
    matches = [
        entry for entry in cache.values()
        if isinstance(entry.get("value"), dict)
        and "best_score" in entry["value"]
    ]
    return {
        "count": len(matches),
        "latest": max(
            (entry.get("cached_at") for entry in matches),
            default=None,
        ),
    }


def ai_score_against_resumes(
    job_key, job_title, job_text, resume_texts, force_refresh=False
):
    """
    Scores a job against every resume using Gemini's semantic understanding.

    resume_texts: dict {filename: full_resume_text}

    Returns: {
        "best_resume": filename,
        "best_score": int,
        "per_resume": {filename: {"score": int, "reasoning": str}},
        "experience_fit": str,
    }
    Returns None if AI matching isn't available or the call fails
    (caller should fall back to keyword matching).
    """
    if not is_available() or not resume_texts:
        return None

    # Include the JD and resume contents in the key.  A title or filename can
    # stay the same while the requirements or resume version changes.
    cache_key = _resume_match_cache_key(job_key, job_text, resume_texts)
    cached = _cache_get(cache_key)
    if cached and not force_refresh:
        return cached

    resumes_block = "\n\n".join(
        f"--- RESUME: {name} ---\n{text[:8000]}" for name, text in resume_texts.items()
    )

    prompt = f"""You are evaluating candidate resumes against a job description for a job search assistant.

JOB TITLE: {job_title}
JOB DESCRIPTION:
{job_text[:12000]}

CANDIDATE'S RESUMES (multiple variants of the same person):
{resumes_block}

The candidate is targeting jobs described by these role and domain keywords:
{_target_roles()}

First identify the job's real must-have requirements from the JD. For EACH
resume, score the evidence against those requirements on a 0-100 scale. Do
not award points for a keyword alone: require relevant, evidenced experience.
Treat transferable experience fairly. Identify both the requirements clearly
supported by the resume and the material requirements that are missing or
unclear. Also assess whether the candidate's experience level fits. Return no
more than five matched requirements and five missing requirements per resume.

Respond with ONLY valid JSON in this exact structure, no markdown fences:
{{
  "per_resume": {{
    "<resume filename>": {{
      "score": <int 0-100>,
      "reasoning": "<one concise sentence>",
      "matched_requirements": ["<requirement with evidence>", "..."],
      "missing_requirements": ["<material missing or unclear requirement>", "..."]
    }},
    ...
  }},
  "experience_fit": "<one sentence: does their experience level fit the JD's requirement>"
}}"""

    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            raw, model_used = _generate(prompt)
            raw = raw.strip()
            # Strip markdown fences if the model added them anyway
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            # Some SDK versions add a short non-JSON prefix despite the
            # response_mime_type request. Parse the object itself if present.
            first_brace = raw.find("{")
            last_brace = raw.rfind("}")
            if first_brace >= 0 and last_brace > first_brace:
                raw = raw[first_brace : last_brace + 1]
            parsed = json.loads(raw)

            per_resume = parsed.get("per_resume", {})
            best_resume = max(per_resume, key=lambda k: per_resume[k].get("score", 0)) if per_resume else None
            best_score = per_resume.get(best_resume, {}).get("score", 0) if best_resume else 0

            result = {
                "best_resume": best_resume,
                "best_score": best_score,
                "per_resume": per_resume,
                "experience_fit": parsed.get("experience_fit", "Not assessed"),
                "model": model_used,
            }
            _cache_set(cache_key, result)
            return result
        except AllModelsRateLimited as exc:
            if attempt < MAX_RATE_LIMIT_RETRIES:
                delay = exc.retry_after
                print(
                    f"All Gemini models are rate limited for '{job_title}'; "
                    f"retrying in {delay:.0f}s."
                )
                time.sleep(delay)
                continue
            print(f"AI matching failed for '{job_title}': {exc}")
            return None
        except json.JSONDecodeError as exc:
            if attempt < 1:
                print(
                    f"Gemini returned invalid JSON for '{job_title}'; retrying once."
                )
                continue
            print(f"AI matching failed for '{job_title}': {exc}")
            return None
        except Exception as exc:
            print(f"AI matching failed for '{job_title}': {exc}")
            return None


def _parse_category(text):
    """Pull the email category out of the model's reply. Tolerates quotes,
    punctuation, and JSON wrapping (the response_mime_type is JSON, so a bare
    word comes back as `"applied"`). Returns None for 'none'/no match."""
    raw = (text or "").strip().lower()
    return next((c for c in ("applied", "interviewing", "rejected") if c in raw), None)


def ai_classify_email(subject, body):
    """
    Classifies an email as 'applied', 'interviewing', 'rejected', or 'none'
    using semantic understanding (catches phrasing keyword rules would miss).
    Returns None only if AI isn't available or the call fails.
    """
    if not is_available():
        return None

    cache_key = _cache_key("email_classify", subject, body[:200])
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    prompt = f"""Classify this job-application-related email into exactly one category:
"applied" (confirms an application was received/submitted)
"interviewing" (invites to an interview, assessment, or next round)
"rejected" (declines the candidate / says not moving forward)
"none" (doesn't fit any of the above — e.g. a newsletter, unrelated email)

SUBJECT: {subject}
BODY (truncated): {body[:1000]}

Respond with ONLY one word: applied, interviewing, rejected, or none."""

    try:
        text, _ = _generate(prompt)
        final = _parse_category(text) or "none"
        _cache_set(cache_key, final)
        return final
    except Exception as e:
        print(f"AI email classification failed: {e}")
        return None


if __name__ == "__main__":
    print("=== ai_matcher.py diagnostic ===\n")
    available = is_available(verbose=True)
    print()

    if not available:
        print("Fix the issue above, then re-run this script to test the actual API call.")
    else:
        print("Running a live test call to Gemini...")
        try:
            client = _get_client()
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents="Reply with exactly one word: OK"
            )
            print(f"SUCCESS — model responded: '{response.text.strip()}'")
            print(f"Model used: {MODEL_NAME}")
        except Exception as e:
            print(f"API call FAILED: {e}")
            print("\nCommon causes: invalid API key, model name not available on your account/tier, "
                  "or region restrictions. Check the key at https://aistudio.google.com/apikey")
