"""Offline tests for config loading and the AI provider router. No network.
Run: python test_config.py   (also works under pytest)
"""
import config
import job_scraper
import ai_matcher


def _set_config(override):
    """Force a specific config in-process without touching config.yaml."""
    config._cfg = config._merge(config.DEFAULT, override)


def test_defaults_present():
    c = config.cfg(reload=True)
    assert c["experience"]["years"] == 5
    assert "india" in c["location"]["patterns"]
    assert c["ai"]["provider"] == "gemini"
    assert c["roles"]["core_keywords"]["tam"] == 8


def test_merge_overrides_scalar_and_list():
    merged = config._merge(config.DEFAULT, {"experience": {"years": 9}})
    assert merged["experience"]["years"] == 9
    assert merged["roles"]["core_keywords"]["tam"] == 8  # untouched section kept


def test_location_filter_follows_config():
    _set_config({"location": {"patterns": ["berlin", "munich"]}})
    assert job_scraper.is_india_location("Berlin, Germany") is True
    assert job_scraper.is_india_location("Bangalore, India") is False  # default list replaced
    _set_config({})  # restore for other tests


def test_location_whole_word():
    _set_config({"location": {"patterns": ["pune"]}})
    assert job_scraper.is_india_location("Pune") is True
    assert job_scraper.is_india_location("Neptune") is False  # not a substring match
    _set_config({})


def test_generate_dispatches_to_openai(monkeypatch=None):
    _set_config({"ai": {"provider": "openai"}})
    ai_matcher._generate_openai = lambda prompt: ("STUB_OUTPUT", "stub-model")
    assert ai_matcher._generate("hello") == ("STUB_OUTPUT", "stub-model")
    _set_config({})  # back to gemini default


def test_is_available_openai_needs_key():
    import os
    _set_config({"ai": {"provider": "openai"}})
    os.environ.pop("OPENAI_API_KEY", None)
    assert ai_matcher.is_available() is False   # no key -> not available
    _set_config({})


def test_adzuna_skips_without_keys():
    import os
    os.environ.pop("ADZUNA_APP_ID", None)
    os.environ.pop("ADZUNA_APP_KEY", None)
    assert job_scraper.fetch_adzuna_jobs() == []


def test_adzuna_maps_results():
    import os
    os.environ["ADZUNA_APP_ID"] = "x"
    os.environ["ADZUNA_APP_KEY"] = "y"
    payload = {"results": [{
        "id": 123, "title": "Solutions Consultant",
        "company": {"display_name": "Acme"},
        "location": {"display_name": "Bengaluru, India"},
        "redirect_url": "http://x", "description": "<p>Great role</p>",
    }]}
    orig = job_scraper.get_json_with_retries
    job_scraper.get_json_with_retries = lambda url, attempts=3: payload
    try:
        jobs = job_scraper.fetch_adzuna_jobs()
        assert any(
            j["id"] == "adzuna_123" and j["company"] == "Acme" and j["source"] == "adzuna"
            for j in jobs
        )
        assert "Great role" in jobs[0]["content_snippet"]  # HTML stripped
    finally:
        job_scraper.get_json_with_retries = orig
        os.environ.pop("ADZUNA_APP_ID")
        os.environ.pop("ADZUNA_APP_KEY")


def test_cache_save_is_atomic_roundtrip():
    import tempfile, os
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ai_cache.json")
    old = ai_matcher.CACHE_FILE
    ai_matcher.CACHE_FILE = path
    try:
        ai_matcher._save_cache({"k": {"value": 1}})
        assert ai_matcher._load_cache() == {"k": {"value": 1}}
    finally:
        ai_matcher.CACHE_FILE = old


def test_corrupt_cache_recovers():
    import tempfile, os
    d = tempfile.mkdtemp()
    path = os.path.join(d, "ai_cache.json")
    with open(path, "w") as f:
        f.write('{"half": {"value": 1}, "trunc')  # truncated mid-write
    old = ai_matcher.CACHE_FILE
    ai_matcher.CACHE_FILE = path
    try:
        assert ai_matcher._load_cache() == {}          # no crash
        assert os.path.exists(path + ".corrupt")        # bad file set aside, not lost
    finally:
        ai_matcher.CACHE_FILE = old


def test_locked_cache_is_not_wiped():
    import builtins, os, tempfile
    old, real_open = ai_matcher.CACHE_FILE, builtins.open
    ai_matcher.CACHE_FILE = os.path.join(tempfile.mkdtemp(), "ai_cache.json")

    def locked(path, *args, **kwargs):
        if path == ai_matcher.CACHE_FILE:
            raise PermissionError(13, "locked")
        return real_open(path, *args, **kwargs)

    try:
        ai_matcher._save_cache({"old": {"value": 1}})
        builtins.open = locked
        ai_matcher._cache_set("new", 2)  # must neither raise nor overwrite
        builtins.open = real_open
        assert ai_matcher._load_cache() == {"old": {"value": 1}}
    finally:
        builtins.open = real_open
        ai_matcher.CACHE_FILE = old


def test_deleted_keywords_stay_deleted():
    merged = config._merge(config.DEFAULT, {"roles": {"core_keywords": {"nurse": 10}}})
    assert merged["roles"]["core_keywords"] == {"nurse": 10}
    assert merged["roles"]["seniority_bonus_keywords"]  # untouched map keeps defaults


def test_keyword_whole_word():
    from resume_matcher import has_keyword
    assert not has_keyword("tam", "stamina")
    assert has_keyword("solutions engineer", "two solutions engineers wanted")
    assert has_keyword("c++", "knows c++, java")


def test_invalid_location_pattern_raises():
    import re
    try:
        job_scraper.compile_location_patterns(["india", "(remote"])
    except re.error:
        return
    assert False, "expected re.error"


def test_scrape_prunes_closed_jobs_only():
    import os, tempfile
    names = ("DATA_FILE", "GREENHOUSE_COMPANIES", "RSS_SOURCES", "fetch_greenhouse",
             "fetch_jobicy_jobs", "fetch_remote_ok_jobs", "fetch_remotive_jobs", "fetch_adzuna_jobs")
    orig = {n: getattr(job_scraper, n) for n in names}

    def job(company, id_, status="not_applied", source="greenhouse"):
        return {"company": company, "id": id_, "status": status, "source": source, "location": "India"}

    stored = [job("Up", "open"), job("Up", "closed"), job("Up", "closed_applied", "applied"),
              job("Up", "other", source="remotive"), job("Down", "x")]
    try:
        job_scraper.DATA_FILE = os.path.join(tempfile.mkdtemp(), "jobs.json")
        job_scraper.GREENHOUSE_COMPANIES = {"up": "Up", "down": "Down"}
        job_scraper.RSS_SOURCES = {}
        for n in names[4:]:
            setattr(job_scraper, n, lambda: [])
        # "down" returns nothing, as a failed fetch does: its jobs must survive
        job_scraper.fetch_greenhouse = lambda token, name: [job("Up", "open")] if token == "up" else []
        job_scraper.save({"jobs": {f"{j['company']}_{j['id']}": j for j in stored}, "last_run": None})
        job_scraper.run_scrape(verbose=False)
        assert set(job_scraper.load_existing()["jobs"]) == {
            "Up_open", "Up_closed_applied", "Up_other", "Down_x"}
    finally:
        for n, v in orig.items():
            setattr(job_scraper, n, v)


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"ALL PASS ({len(fns)} tests)")
