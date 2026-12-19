"""Central configuration: role weights, location filter, experience, AI provider.

Reads config.yaml if present, deep-merged over DEFAULT below, so a fresh clone
with no config.yaml still works. config.yaml is gitignored and per-machine;
config.example.yaml documents the shape. The Settings tab writes it via save().
No app modules are imported here, so every module can import config freely.
"""
import os
import copy
import threading

try:
    import yaml
except ImportError:  # pragma: no cover - yaml ships in requirements
    yaml = None

CONFIG_FILE = "config.yaml"

DEFAULT = {
    "location": {
        # Matched case-insensitively on a word boundary against a job's location.
        "patterns": [
            "india", "bengaluru", "bangalore", "mumbai", "pune", "hyderabad",
            "gurugram", "gurgaon", "new delhi", "delhi", "noida", "chennai",
            "kolkata", "ahmedabad", "kochi", "cochin", "coimbatore", "jaipur",
            "indore", "remote[ ,/-]+india",
        ],
    },
    "experience": {"years": 5},
    "roles": {
        "core_keywords": {
            "technical account manager": 10, "tam": 8,
            "solutions consultant": 10, "solution consultant": 10,
            "solutions engineer": 9, "solution engineer": 9,
            "solutions architect": 10, "solution architect": 10,
            "technical architect": 8, "integration engineer": 10,
            "integration consultant": 9, "pre-sales": 8, "presales": 8,
            "forward deployed engineer": 9, "fde": 7,
            "applied ai engineer": 10, "implementation": 7,
            "post-sales": 8, "post sales": 8, "customer success": 6,
            "value engineer": 9, "value engineering": 9, "payments": 9,
            "fintech": 8, "upi": 10, "autopay": 10,
            "recurring payments": 8, "ai consultant": 7, "applied ai": 6,
            "agentic": 6,
        },
        "seniority_penalty_keywords": {
            "director": -15, "vp": -15, "vice president": -15,
            "head of": -12, "principal": -8, "staff": -5,
        },
        "seniority_bonus_keywords": {"senior": 3, "associate": 2},
    },
    "ai": {
        "provider": "gemini",  # gemini | openai
        "gemini": {
            "models": [
                "gemini-3.5-flash-lite", "gemini-3.1-flash-lite",
                "gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-3-flash",
            ],
        },
        # Any OpenAI-compatible endpoint: OpenAI, Groq, OpenRouter, Together,
        # Ollama, or Gemini's OpenAI-compat URL. Key comes from OPENAI_API_KEY.
        "openai": {
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
        },
    },
}

_lock = threading.RLock()
_cfg = None


def _merge(base, override):
    """Deep-merge: nested dicts merge; lists, scalars and keyword maps replace
    (merging a keyword map would bring back keywords the user deleted)."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict) and not key.endswith("_keywords"):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def cfg(reload=False):
    """Return the current config (cached). Treat the result as read-only."""
    global _cfg
    with _lock:
        if _cfg is None or reload:
            loaded = {}
            if yaml and os.path.exists(CONFIG_FILE):
                with open(CONFIG_FILE, encoding="utf-8") as f:
                    loaded = yaml.safe_load(f) or {}
            _cfg = _merge(DEFAULT, loaded)
        return _cfg


def save(new_cfg):
    """Write config.yaml and refresh the cache."""
    if not yaml:
        raise RuntimeError("PyYAML not installed — run: pip install pyyaml")
    global _cfg
    with _lock:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            yaml.safe_dump(new_cfg, f, sort_keys=False, allow_unicode=True)
        _cfg = _merge(DEFAULT, new_cfg)
