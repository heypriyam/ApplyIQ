"""Deterministic tests for the Gmail-sync bug fixes. No network, no Gmail.
Run: python test_gmail_sync.py   (also works under pytest if installed)
"""
import gmail_tracker as g
from ai_matcher import _parse_category

JOBS = {
    "Stripe_1": {"company": "Stripe", "title": "Solutions Architect", "status": "not_applied"},
    "Databricks_1": {"company": "Databricks", "title": "Solutions Architect", "status": "applied"},
    "Databricks_2": {"company": "Databricks", "title": "Field Engineer", "status": "not_applied"},
    "CRED_1": {"company": "CRED", "title": "Backend Engineer", "status": "not_applied"},
}


def test_substring_company_not_matched():
    # bug 5: 'cred' must not match 'credentials'
    key, _ = g.match_job("Your credentials expire", "noreply@example.com", "", JOBS)
    assert key is None


def test_single_company_match():
    key, _ = g.match_job("Update from Stripe", "careers@stripe.com", "", JOBS)
    assert key == "Stripe_1"


def test_ambiguous_multijob_company_skipped():
    # bug 1: don't guess which of several same-company postings
    key, reason = g.match_job("News from Databricks", "no-reply@databricks.com", "", JOBS)
    assert key is None and reason == "ambiguous"


def test_title_narrows_ambiguity():
    key, _ = g.match_job(
        "Databricks - Field Engineer interview", "x@databricks.com",
        "We'd like to interview you", JOBS,
    )
    assert key == "Databricks_2"


def test_transition_guard():
    # bug 3: only forward moves or a rejection
    assert g.allow_transition("not_applied", "interviewing") is True
    assert g.allow_transition("interviewing", "rejected") is True
    assert g.allow_transition("interviewing", "applied") is False   # no backward
    assert g.allow_transition("rejected", "applied") is False       # no resurrect
    assert g.allow_transition("applied", "applied") is False        # no-op


def test_classifier_parsing_tolerant():
    # bug 6: JSON mime-type wraps the word in quotes
    assert _parse_category('"applied"') == "applied"
    assert _parse_category('{"category": "rejected"}') == "rejected"
    assert _parse_category("none") is None
    assert _parse_category("this is a newsletter") is None


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"ALL PASS ({len(fns)} tests)")
