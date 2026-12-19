"""Deterministic tests for the Gmail-sync bug fixes. No network, no Gmail.
Run: python test_gmail_sync.py   (also works under pytest if installed)
"""
import os
import tempfile

import ai_matcher
import gmail_tracker as g
import job_scraper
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


def test_ai_none_is_not_overridden_by_keywords():
    orig = ai_matcher.is_available, ai_matcher.ai_classify_email
    ai_matcher.is_available = lambda: True
    try:
        ai_matcher.ai_classify_email = lambda s, b: "none"
        assert g.classify_email("Newsletter", "Tips for your next interview") is None
        ai_matcher.ai_classify_email = lambda s, b: None  # call failed -> keywords
        assert g.classify_email("Invite", "Your interview") == "interviewing"
    finally:
        ai_matcher.is_available, ai_matcher.ai_classify_email = orig


def test_sync_keeps_changes_saved_while_it_runs():
    orig = (job_scraper.DATA_FILE, g.get_gmail_service, g.get_message_text, g.classify_email)
    job_scraper.DATA_FILE = os.path.join(tempfile.mkdtemp(), "jobs.json")

    class Gmail:
        def users(self): return self
        def messages(self): return self
        def list(self, **_): return self
        def execute(self): return {"messages": [{"id": "1"}]}

    def read_mail(_service, _id):
        job_scraper.mark_applied("CRED_1")  # user clicks while the sync is reading mail
        return "Update from Stripe", "careers@stripe.com", ""

    try:
        job_scraper.save({"jobs": JOBS, "last_run": None})
        g.get_gmail_service, g.get_message_text = Gmail, read_mail
        g.classify_email = lambda s, b: "interviewing"
        assert g.sync_gmail_status(verbose=False) == 1
        jobs = job_scraper.load_existing()["jobs"]
        assert jobs["CRED_1"]["status"] == "applied"
        assert jobs["Stripe_1"]["status"] == "interviewing"
    finally:
        (job_scraper.DATA_FILE, g.get_gmail_service, g.get_message_text, g.classify_email) = orig


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print("ok:", fn.__name__)
    print(f"ALL PASS ({len(fns)} tests)")
