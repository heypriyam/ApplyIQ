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


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"ALL PASS ({len(fns)} tests)")
