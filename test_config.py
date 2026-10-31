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


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"ALL PASS ({len(fns)} tests)")
