"""
Job Match Dashboard — Streamlit

Run:
    python -m streamlit run dashboard.py

The dashboard:
- Loads tracked jobs and refreshes the scrape when the stored scrape is older
  than 30 minutes.
- Calculates the fast keyword/profile score for all jobs.
- Calculates resume matching only for jobs that survive the filters.
- Runs Gemini AI matching only when explicitly requested.
- Caches AI results through ai_matcher.py.
- Tracks application status locally.
"""

import datetime as dt
from concurrent.futures import ThreadPoolExecutor
import threading

import pandas as pd
import streamlit as st

from job_scraper import is_india_location, load_existing, mark_applied, run_scrape
from resume_matcher import (
    best_matching_resume,
    experience_fit_flag,
    extract_required_experience,
    get_resume_texts,
    get_resume_keywords,
    score_against_resume,
)
import ai_matcher
from matching import (
    add_resume_scores,
    apply_filters,
    build_base_dataframe,
    job_key,
    job_text,
)


PAGE_SIZES = (20, 50, 100)
AUTO_REFRESH_SECONDS = 30 * 60
TARGET_ROLE_TERMS = (
    "technical account manager",
    "senior technical account manager",
    "tam",
    "solutions consultant",
    "solution consultant",
    "solutions architect",
    "solution architect",
    "integration engineer",
    "integration consultant",
    "solutions engineer",
    "solution engineer",
    "applied ai engineer",
    "forward deployed engineer",
    "fde",
    "customer engineer",
    "implementation consultant",
)
AI_BATCH_EXECUTOR = ThreadPoolExecutor(max_workers=1)
AI_BATCH_LOCK = threading.Lock()
AI_BATCH_STATUS = {
    "running": False,
    "completed": 0,
    "failed": 0,
    "total": 0,
}
REFRESH_EXECUTOR = ThreadPoolExecutor(max_workers=1)
REFRESH_LOCK = threading.Lock()
REFRESH_STATUS = {
    "running": False,
    "started": False,
    "new_jobs": 0,
    "error": "",
}
JOB_CACHE_FIELDS = (
    "id",
    "company",
    "title",
    "location",
    "content_snippet",
    "link",
    "status",
    "source",
)

PROFILE = {
    "core_keywords": {
        "technical account manager": 10,
        "tam": 8,
        "solutions consultant": 10,
        "solution consultant": 10,
        "solutions engineer": 9,
        "solution engineer": 9,
        "solutions architect": 10,
        "solution architect": 10,
        "technical architect": 8,
        "integration engineer": 10,
        "integration consultant": 9,
        "pre-sales": 8,
        "presales": 8,
        "forward deployed engineer": 9,
        "fde": 7,
        "applied ai engineer": 10,
        "implementation": 7,
        "post-sales": 8,
        "post sales": 8,
        "customer success": 6,
        "value engineer": 9,
        "value engineering": 9,
        "payments": 9,
        "fintech": 8,
        "upi": 10,
        "autopay": 10,
        "recurring payments": 8,
        "ai consultant": 7,
        "applied ai": 6,
        "agentic": 6,
    },
    "seniority_penalty_keywords": {
        "director": -15,
        "vp": -15,
        "vice president": -15,
        "head of": -12,
        "principal": -8,
        "staff": -5,
    },
    "seniority_bonus_keywords": {
        "senior": 3,
        "associate": 2,
    },
}

# The profile denominator is the highest possible positive score from the
# configured profile. Seniority penalties are deliberately excluded because
# they reduce fit rather than representing a skill to earn.
PROFILE_SCORE_DENOMINATOR = (
    sum(PROFILE["core_keywords"].values())
    + sum(PROFILE["seniority_bonus_keywords"].values())
)


def _legacy_job_key(job: dict) -> str:
    return f"{job.get('company', '')}_{job.get('id', '')}"


def _legacy_job_text(job: dict) -> str:
    return f"{job.get('title', '')} {job.get('content_snippet', '')}".strip()


def _legacy_score_job(job: dict) -> tuple[int, list[str], list[str]]:
    """Return the profile score, skill matches, and seniority adjustments."""
    text = _legacy_job_text(job).lower()

    matched = []
    breakdown = []
    score = 0
    for keyword, weight in PROFILE["core_keywords"].items():
        if keyword in text:
            score += weight
            matched.append(keyword)
            breakdown.append(f"{keyword} (+{weight})")

    for keyword, weight in PROFILE["seniority_penalty_keywords"].items():
        if keyword in text:
            score += weight
            breakdown.append(f"{keyword} ({weight})")

    for keyword, weight in PROFILE["seniority_bonus_keywords"].items():
        if keyword in text:
            score += weight
            breakdown.append(f"{keyword} (+{weight})")

    return max(score, 0), matched, breakdown


def _legacy_summarize(job: dict) -> str:
    text = job.get("content_snippet", "").replace("\n", " ").strip()
    if not text:
        return "No description available — click the link for full details."

    sentences = [s.strip() for s in text.split(". ") if s.strip()]
    summary = ". ".join(sentences[:3])
    return summary + ("..." if len(sentences) > 3 else "")


def load_jobs() -> list[dict]:
    """Load the last saved data immediately; refresh happens in a worker."""
    return list(load_existing().get("jobs", {}).values())


def _run_refresh_worker() -> None:
    try:
        jobs, new_count = run_scrape(verbose=False)
        with REFRESH_LOCK:
            REFRESH_STATUS["new_jobs"] = new_count

    except Exception as exc:
        with REFRESH_LOCK:
            REFRESH_STATUS["error"] = str(exc)
    finally:
        with REFRESH_LOCK:
            REFRESH_STATUS["running"] = False


def start_background_refresh() -> bool:
    """Queue one refresh without blocking the Streamlit interface."""
    with REFRESH_LOCK:
        if REFRESH_STATUS["running"]:
            return False
        REFRESH_STATUS.update(
            running=True,
            started=True,
            new_jobs=0,
            error="",
        )
    REFRESH_EXECUTOR.submit(_run_refresh_worker)
    return True


def render_refresh_control() -> None:
    with REFRESH_LOCK:
        status = REFRESH_STATUS.copy()

    if st.button("↻ Refresh jobs in background", key="refresh_jobs"):
        if not start_background_refresh():
            st.info("A job refresh is already running in the background.")

    if status["running"]:
        st.caption("Refreshing job sources in the background…")
    elif status["error"]:
        st.warning(f"Last background refresh failed: {status['error']}")
    elif status["started"]:
        st.caption(f"Last refresh found {status['new_jobs']} new job(s).")


@st.cache_data(show_spinner=False)
def _legacy_build_base_dataframe(jobs: tuple) -> pd.DataFrame:
    """Build only the cheap profile-score layer.

    Resume matching is intentionally excluded so every widget interaction
    does not recompute expensive resume scoring for thousands of jobs.
    """
    rows = []

    for cached_job in jobs:
        # main() sends immutable tuples so Streamlit can cache this function.
        # Rebuild the record before using dictionary access below.
        job = dict(zip(JOB_CACHE_FIELDS, cached_job))

        # Existing cache files can contain historic global jobs.  Hide them
        # immediately; future scrapes are also filtered in job_scraper.py.
        if not is_india_location(job.get("location", "")):
            continue

        score, matched, profile_breakdown = _legacy_score_job(job)

        rows.append(
            {
                "key": job_key(job),
                "Score": score,
                "Profile Denominator": PROFILE_SCORE_DENOMINATOR,
                "Profile Breakdown": ", ".join(profile_breakdown),
                "Title": job.get("title", ""),
                "Company": job.get("company", ""),
                "Location": job.get("location", ""),
                "Matched": ", ".join(matched),
                "Link": job.get("link", ""),
                "Source": job.get("source", "direct company careers"),
                "Status": job.get("status", "not_applied"),
                "Summary": _legacy_summarize(job),
                "_jd_text": _legacy_job_text(job),
            }
        )

    if not rows:
        return pd.DataFrame()

    return (
        pd.DataFrame(rows)
        .sort_values("Score", ascending=False, kind="stable")
        .reset_index(drop=True)
    )


def _legacy_add_resume_scores(filtered: pd.DataFrame) -> pd.DataFrame:
    """Add resume scores only to the jobs currently being displayed."""
    if filtered.empty:
        return filtered.copy()

    resume_keywords = get_resume_keywords()
    resume_denominator = sum(
        min(weight, 5) for weight in resume_keywords.values()
    )
    rows = []

    for row in filtered.to_dict("records"):
        jd_text = row["_jd_text"]

        resume_score, resume_matched = score_against_resume(
            jd_text,
            resume_keywords,
        )
        best_resume, best_resume_score, all_resume_scores = best_matching_resume(
            jd_text
        )

        required_years = extract_required_experience(jd_text)
        sorted_scores = sorted(
            all_resume_scores.items(),
            key=lambda item: item[1],
            reverse=True,
        )

        row.update(
            {
                "Resume Score": resume_score,
                "Resume Denominator": resume_denominator,
                "Best Resume": best_resume or "No resume found",
                "Best Resume Score": best_resume_score,
                "Resume Tooltip": (
                    "\n".join(
                        f"{name}: {score} pts"
                        for name, score in sorted_scores
                    )
                    or "No resumes found"
                ),
                "Combined Score": row["Score"] + resume_score,
                "Resume Matched": ", ".join(resume_matched[:15]),
                "Resume Breakdown": ", ".join(
                    f"{keyword} (+{min(resume_keywords[keyword], 5)})"
                    for keyword in resume_matched[:15]
                ),
                "Experience Fit": experience_fit_flag(required_years),
            }
        )
        rows.append(row)

    return (
        pd.DataFrame(rows)
        .sort_values("Combined Score", ascending=False, kind="stable")
        .reset_index(drop=True)
    )


def _legacy_apply_filters(
    df: pd.DataFrame,
    min_score: int,
    company: str,
    status: str,
) -> pd.DataFrame:
    filtered = df[df["Score"] >= min_score]

    if company != "All":
        filtered = filtered[filtered["Company"] == company]

    status_value = {
        "Not Applied": "not_applied",
        "Applied": "applied",
        "Interviewing": "interviewing",
        "Rejected": "rejected",
    }.get(status)
    if status_value:
        filtered = filtered[filtered["Status"] == status_value]

    return filtered


def _set_status_filter(status: str) -> None:
    """Callback used by the summary buttons above the filters."""
    st.session_state["status_filter"] = status
    st.session_state["job_page"] = 1


def render_metrics(df: pd.DataFrame) -> None:
    counts = df["Status"].value_counts().to_dict()

    categories = (
        ("All", "All", len(df)),
        ("Applied", "Applied", counts.get("applied", 0)),
        ("Interviewing", "Interviewing", counts.get("interviewing", 0)),
        ("Rejected", "Rejected", counts.get("rejected", 0)),
        ("Pending", "Not Applied", counts.get("not_applied", 0)),
    )
    cols = st.columns(len(categories))
    for col, (label, status, count) in zip(cols, categories):
        with col:
            st.button(
                f"{label} ({count})",
                key=f"category_{status}",
                on_click=_set_status_filter,
                args=(status,),
                use_container_width=True,
            )

    st.caption("Click a category to filter the roles below.")


def render_gmail_sync() -> None:
    if not st.button("📧 Sync Gmail", key="sync_gmail"):
        return

    try:
        from gmail_tracker import sync_gmail_status

        with st.spinner("Checking Gmail for application updates..."):
            updates = sync_gmail_status(verbose=False)

        st.success(f"{updates} status update(s) found.")
        st.rerun()
    except FileNotFoundError as exc:
        st.error(str(exc))
    except Exception as exc:
        st.error(f"Gmail sync failed: {exc}")


def render_filters(df: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    search = st.text_input(
        "Search roles",
        placeholder="Job title, company, location, or skill…",
        key="job_search",
    ).strip()

    col1, col2, col3, col4 = st.columns(4)

    with col1:
        min_score = st.slider(
            "Minimum match score",
            min_value=0,
            max_value=50,
            value=10,
            key="min_match_score",
        )

    with col2:
        companies = ["All"] + sorted(
            value for value in df["Company"].dropna().unique() if value
        )
        company = st.selectbox(
            "Company",
            companies,
            key="company_filter",
        )

    with col3:
        status = st.selectbox(
            "Status",
            ["All", "Not Applied", "Applied", "Interviewing", "Rejected"],
            key="status_filter",
        )

    with col4:
        order_by = st.selectbox(
            "Order by",
            [
                "Profile signal (high to low)",
                "AI match score (high to low)",
                "Job title (A to Z)",
                "Company (A to Z)",
                "Location (A to Z)",
            ],
            key="order_by",
        )

    filtered = apply_filters(df, min_score, company, status).copy()

    if search:
        searchable = (
            filtered["Title"].fillna("")
            + " "
            + filtered["Company"].fillna("")
            + " "
            + filtered["Location"].fillna("")
            + " "
            + filtered["Summary"].fillna("")
            + " "
            + filtered["Matched"].fillna("")
        ).str.contains(search, case=False, regex=False)
        filtered = filtered.loc[searchable].copy()

    sort_options = {
        "Profile signal (high to low)": ("Score", False),
        "Job title (A to Z)": ("Title", True),
        "Company (A to Z)": ("Company", True),
        "Location (A to Z)": ("Location", True),
    }
    if order_by != "AI match score (high to low)":
        sort_column, ascending = sort_options[order_by]
        filtered = filtered.sort_values(
            sort_column, ascending=ascending, kind="stable"
        )
    return filtered, order_by


def _run_ai_matching_batch(
    jobs: list[dict], resume_texts: dict, force_refresh: bool = False
) -> None:
    """Worker thread: match jobs one at a time so API usage stays bounded."""
    try:
        for job in jobs:
            result = ai_matcher.ai_score_against_resumes(
                job["key"], job["Title"], job["_jd_text"], resume_texts,
                force_refresh=force_refresh,
            )
            with AI_BATCH_LOCK:
                if result:
                    AI_BATCH_STATUS["completed"] += 1
                else:
                    AI_BATCH_STATUS["failed"] += 1
    finally:
        with AI_BATCH_LOCK:
            AI_BATCH_STATUS["running"] = False


def queue_ai_matching_records(
    jobs: list[dict], resume_texts: dict, force_refresh: bool = False
) -> bool:
    """Queue non-blocking matching without using Streamlit from a worker."""
    if not force_refresh:
        cached_keys = set(
            ai_matcher.get_cached_ai_results(jobs, resume_texts)
        )
        jobs = [job for job in jobs if job.get("key") not in cached_keys]
    if not jobs or not resume_texts:
        return False
    with AI_BATCH_LOCK:
        if AI_BATCH_STATUS["running"]:
            return False
        AI_BATCH_STATUS.update(
            running=True,
            completed=0,
            failed=0,
            total=len(jobs),
        )

    AI_BATCH_EXECUTOR.submit(
        _run_ai_matching_batch,
        jobs,
        resume_texts,
        force_refresh,
    )
    return True


def start_ai_matching_batch(jobs: pd.DataFrame, force_refresh: bool = False) -> None:
    """Start non-blocking matching for all selected India-based jobs."""
    if jobs.empty:
        st.warning("No jobs match the current filters.")
        return

    resume_texts = get_resume_texts()
    if not resume_texts:
        st.error("No resumes were loaded. Check the Resumes folder.")
        return

    with AI_BATCH_LOCK:
        if AI_BATCH_STATUS["running"]:
            st.info("AI matching is already running in the background.")
            return

    if not queue_ai_matching_records(
        jobs.to_dict("records"), resume_texts, force_refresh
    ):
        st.info("No unmatched target roles are available in the current filters.")


def render_ai_section(
    filtered: pd.DataFrame,
    ai_on: bool,
    matched_count: int,
    filtered_count: int,
) -> None:
    if not ai_on:
        st.caption(
            "🤖 Gemini AI matching not configured — using keyword-only matching."
        )
        return

    with AI_BATCH_LOCK:
        batch_status = AI_BATCH_STATUS.copy()
    request_stats = ai_matcher.get_request_stats()
    cache_stats = ai_matcher.get_match_cache_stats()
    unmatched_count = max(filtered_count - matched_count, 0)

    st.write(f"**AI matches available:** {matched_count} / {filtered_count}")
    last_call = request_stats["last_call_at"] or "none this session"
    st.caption(
        f"Gemini API calls this session: {request_stats['count']} · "
        f"Last call: {last_call}"
    )
    st.caption(
        f"Persisted AI matches: {cache_stats['count']} · "
        f"Latest generated match: {cache_stats['latest'] or 'none'}"
    )
    force_refresh = st.checkbox(
        "Force fresh Gemini calls (ignore 7-day cache)",
        key="force_ai_refresh",
    )
    if not force_refresh and unmatched_count == 0:
        st.caption("All filtered jobs already have AI matches.")
    if batch_status["running"]:
        st.info(
            f"AI matching in background: {batch_status['completed']} of "
            f"{batch_status['total']} completed "
            f"({batch_status['failed']} failed)."
        )
    else:
        st.caption(
            "🤖 AI scores are cached for 7 days and compare every resume "
            "version with the job requirements."
        )

    button_label = (
        "✨ Refresh Gemini matches"
        if force_refresh
        else f"✨ Match {unmatched_count} unmatched jobs"
    )
    if st.button(
        button_label,
        key="run_ai_matching",
        type="primary",
    ):
        start_ai_matching_batch(filtered, force_refresh)


def save_status(key: str, status: str) -> None:
    existing = load_existing()

    if key not in existing.get("jobs", {}):
        st.error("This job no longer exists in the tracking file.")
        return

    existing["jobs"][key]["status"] = status

    from job_scraper import save

    save(existing)


def paginate(df: pd.DataFrame) -> tuple[pd.DataFrame, int, int]:
    """Render a small, responsive page of roles instead of thousands at once."""
    if df.empty:
        return df, 0, 0

    controls, info = st.columns((1, 2))
    with controls:
        page_size = st.selectbox(
            "Roles per page",
            PAGE_SIZES,
            key="page_size",
        )

    page_count = max(1, (len(df) + page_size - 1) // page_size)
    current_page = min(st.session_state.get("job_page", 1), page_count)
    page_key = f"job_page_input_{page_count}"
    with info:
        page = st.number_input(
            "Page",
            min_value=1,
            max_value=page_count,
            value=current_page,
            step=1,
            key=page_key,
        )
    st.session_state["job_page"] = page

    start = (page - 1) * page_size
    return df.iloc[start : start + page_size], page, page_count


def render_job(row: pd.Series, ai_results: dict, ai_on: bool) -> None:
    status_badges = {
        "applied": "✅ Applied — ",
        "interviewing": "🎯 Interviewing — ",
        "rejected": "❌ Rejected — ",
        "not_applied": "",
    }

    badge = status_badges.get(row["Status"], "")
    ai_result = ai_results.get(row["key"])
    if ai_result:
        score_label = f"AI match {ai_result.get('best_score', 0)}/100"
    else:
        score_label = f"Keyword signal {row['Combined Score']} pts"

    with st.expander(
        f"{badge}{score_label} — "
        f"{row['Title']} @ {row['Company']}"
    ):
        st.write(f"**Location:** {row['Location']}")
        st.caption(f"Source: {row['Source']}")

        # The keyword signal is a transparent fallback.  The AI score is the
        # meaningful 0-100 score because it evaluates JD requirements against
        # each complete resume version.
        st.write(
            f"**Profile keyword signal:** {row['Score']} points"
        )
        st.caption(
            "Profile breakdown: "
            f"{row['Profile Breakdown'] or 'No configured profile terms matched.'}"
        )
        st.write(
            f"**Resume keyword overlap:** {row['Resume Score']} points"
        )
        st.caption(
            "Resume breakdown: "
            f"{row['Resume Breakdown'] or 'No resume keywords matched.'}"
        )

        if ai_result:
            per_resume = ai_result.get("per_resume", {})
            ranked = sorted(
                per_resume.items(),
                key=lambda item: item[1].get("score", 0),
                reverse=True,
            )

            tooltip = "\n".join(
                f"{name}: {data.get('score', 0)} — {data.get('reasoning', '')}"
                for name, data in ranked
            ) or "No data"

            st.write(
                f"**Experience fit (AI):** "
                f"{ai_result.get('experience_fit', 'Not specified')}"
            )
            st.markdown(
                f"**Best-matching resume (AI):** "
                f"{ai_result.get('best_resume', 'Unknown')} "
                f"({ai_result.get('best_score', 0)}/100)",
                help=tooltip,
            )
            if ai_result.get("model"):
                st.caption(f"AI model used: {ai_result['model']}")

            if ranked:
                st.caption(
                    f"Why: {ranked[0][1].get('reasoning', '')}"
                )
                best_resume_data = ranked[0][1]
                matched_requirements = best_resume_data.get(
                    "matched_requirements", []
                )
                missing_requirements = best_resume_data.get(
                    "missing_requirements", []
                )
                if matched_requirements:
                    st.write(
                        "**Requirements supported by this resume:** "
                        + "; ".join(matched_requirements)
                    )
                if missing_requirements:
                    st.write(
                        "**Requirements to check:** "
                        + "; ".join(missing_requirements)
                    )
        else:
            st.write(f"**Experience fit:** {row['Experience Fit']}")
            st.write(f"**Keyword match:** {row['Matched'] or 'None'}")
            st.markdown(
                f"**Best-matching resume:** {row['Best Resume']} "
                f"({row['Best Resume Score']} pts)",
                help=row["Resume Tooltip"],
            )
            st.write(
                f"**Resume overlap:** "
                f"{row['Resume Matched'] or 'No strong overlap detected'}"
            )
            if ai_on:
                st.caption(
                    "Keyword-based — run AI matching above for semantic scoring."
                )

        st.write("**Summary:**")
        st.write(row["Summary"])

        col1, col2, col3 = st.columns([1, 1, 1.4])

        with col1:
            st.link_button("🔗 Open & Apply", row["Link"])

        with col2:
            if row["Status"] == "applied":
                st.button(
                    "✅ Marked applied",
                    disabled=True,
                    key=f"applied_{row['key']}",
                )
            elif st.button(
                "Mark as Applied",
                key=f"mark_{row['key']}",
            ):
                mark_applied(row["key"])
                st.rerun()

        with col3:
            statuses = [
                "not_applied",
                "applied",
                "interviewing",
                "rejected",
            ]

            current = row["Status"]
            if current not in statuses:
                current = "not_applied"

            new_status = st.selectbox(
                "Set status",
                statuses,
                index=statuses.index(current),
                key=f"status_{row['key']}",
                label_visibility="collapsed",
            )

            if new_status != row["Status"] and st.button(
                "Save status",
                key=f"save_status_{row['key']}",
            ):
                save_status(row["key"], new_status)
                st.rerun()


def render_jobs() -> None:
    st.title("🎯 Job Match Dashboard")

    jobs = load_jobs()

    if not jobs:
        st.warning("No jobs found yet. The first background refresh has started.")
        start_background_refresh()
        return

    # Tuple makes the cached dataframe input deterministic.
    jobs_key = tuple(
        (
            job.get("id", ""),
            job.get("company", ""),
            job.get("title", ""),
            job.get("location", ""),
            job.get("content_snippet", ""),
            job.get("link", ""),
            job.get("status", "not_applied"),
            job.get("source", "direct company careers"),
        )
        for job in jobs
    )

    df = build_base_dataframe(jobs_key)

    if df.empty:
        st.warning("No India-based jobs found in the current data.")
        return

    render_metrics(df)

    with st.container():
        render_refresh_control()
        render_gmail_sync()

    st.divider()

    ai_on = ai_matcher.is_available()

    new_count = st.session_state.pop("last_new_count", 0)
    if new_count:
        st.toast(f"🔔 {new_count} new job(s) found!", icon="🔔")
        st.success(f"**{new_count} new listing(s)** added.")

    existing = load_existing()
    st.caption(
        f"Last scrape: {existing.get('last_run', 'never')} · "
        f"Next scrape check occurs on the next app rerun."
    )

    filtered, order_by = render_filters(df)

    # Cached AI scores are read without making network calls.  That makes it
    # possible to order the full filtered result set while the worker continues
    # matching jobs in the background.
    if ai_on:
        ai_results = ai_matcher.get_cached_ai_results(
            filtered.to_dict("records"),
            get_resume_texts(),
        )
    else:
        ai_results = {}

    if ai_on:
        st.caption(
            f"AI scores available for {len(ai_results)} of "
            f"{len(filtered)} filtered roles."
        )

    filtered = filtered.copy()
    filtered.loc[:, "AI Match Score"] = filtered["key"].map(
        lambda key: ai_results.get(key, {}).get("best_score", -1)
    )
    if order_by == "AI match score (high to low)":
        filtered = filtered.sort_values(
            "AI Match Score", ascending=False, kind="stable"
        )

    st.subheader(f"Showing {len(filtered)} of {len(df)} India-based roles")

    page_df, page, page_count = paginate(filtered)
    if not page_df.empty:
        st.caption(f"Page {page} of {page_count}")

    # Keep the button above expensive resume rendering so a click does not
    # require rebuilding resume scores for every job first.
    render_ai_section(filtered, ai_on, len(ai_results), len(filtered))

    # Resume matching is only needed for jobs actually displayed.
    display_df = add_resume_scores(page_df)

    # A compact tile layout keeps several jobs visible across the screen.
    # The expanded card still contains the full description and actions.
    for start in range(0, len(display_df), 3):
        columns = st.columns(3)
        for column, (_, row) in zip(
            columns,
            display_df.iloc[start : start + 3].iterrows(),
        ):
            with column:
                render_job(row, ai_results, ai_on)

    st.divider()
    st.caption(
        "Open & Apply takes you to the real application page. "
        "You submit the application yourself; this dashboard only tracks status."
    )

    # Start the automatic refresh only after this run has rendered saved jobs.
    last_run = existing.get("last_run")
    refresh_due = not last_run or (
        dt.datetime.now() - dt.datetime.fromisoformat(last_run)
    ).total_seconds() >= AUTO_REFRESH_SECONDS
    with REFRESH_LOCK:
        needs_refresh = not REFRESH_STATUS["started"] or refresh_due
    if needs_refresh:
        start_background_refresh()


def render_api_telemetry() -> None:
    st.subheader("Gemini API Telemetry")
    stats = ai_matcher.get_request_stats()
    cache = ai_matcher.get_match_cache_stats()
    with AI_BATCH_LOCK:
        batch = AI_BATCH_STATUS.copy()

    metrics = st.columns(4)
    metrics[0].metric("API calls this session", stats["count"])
    metrics[1].metric("Cached AI matches", cache["count"])
    metrics[2].metric(
        "Batch progress",
        f"{batch['completed']} / {batch['total']}"
        if batch["total"]
        else "Idle",
    )
    metrics[3].metric("Failed requests", batch["failed"])

    st.write(f"**Last API call:** {stats['last_call_at'] or 'None this session'}")
    st.write(f"**Last model:** {stats['last_model'] or 'None'}")
    st.write(f"**Latest cached match:** {cache['latest'] or 'None'}")

    recent = stats["recent_calls"]
    if recent:
        st.dataframe(
            pd.DataFrame(recent[::-1]),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("No outbound Gemini requests have been made in this session.")


@st.fragment(run_every="10s")
def render_dashboard() -> None:
    jobs_tab, telemetry_tab = st.tabs(["Jobs", "API Telemetry"])
    with jobs_tab:
        render_jobs()
    with telemetry_tab:
        render_api_telemetry()


def main() -> None:
    st.set_page_config(
        page_title="Job Match Dashboard",
        page_icon="🎯",
        layout="wide",
    )
    render_dashboard()


if __name__ == "__main__":
    main()
