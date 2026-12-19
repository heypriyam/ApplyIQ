"""
ApplyIQ — Streamlit dashboard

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
import os
import re
from concurrent.futures import ThreadPoolExecutor
import threading

import pandas as pd
import streamlit as st

from job_scraper import (
    STORE_LOCK, compile_location_patterns, load_existing, mark_applied, run_scrape, save,
)
from resume_matcher import get_resume_texts
import ai_matcher
import config
from matching import add_resume_scores, apply_filters, build_base_dataframe


PAGE_SIZES = (20, 50, 100)
AUTO_REFRESH_SECONDS = 30 * 60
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
                width="stretch",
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
            "🤖 Gemini AI matching not configured — using keyword-only matching. "
            "Add GEMINI_API_KEY to a .env file to enable it (see README)."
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
    with STORE_LOCK:
        existing = load_existing()

        if key not in existing.get("jobs", {}):
            st.error("This job no longer exists in the tracking file.")
            return

        existing["jobs"][key]["status"] = status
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


def render_setup() -> None:
    """Show upload/key controls only for what isn't configured yet. A machine
    that already has a key (in .env) and resumes sees nothing — it just works."""
    key_set = ai_matcher.is_available()
    has_resumes = bool(get_resume_texts())
    if key_set and has_resumes:
        return

    with st.expander("⚙️ Finish setup", expanded=True):
        if not key_set:
            provider = config.cfg()["ai"]["provider"]
            env = "OPENAI_API_KEY" if provider == "openai" else "GEMINI_API_KEY"
            where = (
                "https://platform.openai.com/api-keys" if provider == "openai"
                else "https://aistudio.google.com/apikey"
            )
            st.markdown(
                f"**{provider.title()} API key** (optional — enables AI matching). "
                f"Get one at {where}"
            )
            entered = st.text_input(
                f"Paste your {env}", type="password", key="ai_key_input"
            )
            if entered:
                os.environ[env] = entered.strip()
                ai_matcher._client = None  # force a rebuild with the new key
                ai_matcher._openai_client = None
                st.success(
                    f"{env} set for this session. "
                    "Add it to a .env file to keep it across restarts."
                )
                st.rerun()

        if not has_resumes:
            st.markdown(
                "**Resumes** — upload PDF/DOCX files to score jobs against yours."
            )
            uploads = st.file_uploader(
                "Upload resume(s)",
                type=["pdf", "docx"],
                accept_multiple_files=True,
                key="resume_uploader",
            )
            if uploads:
                os.makedirs("Resumes", exist_ok=True)
                for f in uploads:
                    with open(os.path.join("Resumes", f.name), "wb") as out:
                        out.write(f.getbuffer())
                get_resume_texts(force_reload=True)
                st.success(f"Saved {len(uploads)} resume(s).")
                st.rerun()


def render_jobs() -> None:
    st.title("🎯 ApplyIQ")
    st.caption("Intelligent job matching and application tracking.")

    render_setup()

    existing = load_existing()  # read the store once; reused below for last_run
    jobs = list(existing.get("jobs", {}).values())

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
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("No outbound Gemini requests have been made in this session.")


def _dict_to_lines(d: dict) -> str:
    return "\n".join(f"{k}: {v}" for k, v in d.items())


def _lines_to_dict(text: str) -> dict:
    """Parse 'keyword: weight' lines into {keyword: int}. Bad lines are skipped."""
    out = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, _, value = line.rpartition(":")
        key = key.strip()
        try:
            out[key] = int(value.strip())
        except ValueError:
            continue
    return out


def render_settings() -> None:
    st.subheader("Settings")
    st.caption("Edits are saved to config.yaml on this machine and take effect immediately.")
    c = config.cfg(reload=True)

    with st.form("settings_form"):
        years = st.number_input(
            "Your years of experience", min_value=0, max_value=40,
            value=int(c["experience"]["years"]),
        )
        locations = st.text_area(
            "Location filter — one pattern per line (regex allowed)",
            "\n".join(c["location"]["patterns"]), height=140,
        )
        provider = st.selectbox(
            "AI provider", ["gemini", "openai"],
            index=0 if c["ai"]["provider"] == "gemini" else 1,
        )
        gemini_models = st.text_area(
            "Gemini models — ordered fallback, one per line",
            "\n".join(c["ai"]["gemini"]["models"]), height=120,
        )
        openai_base = st.text_input(
            "OpenAI-compatible base URL", c["ai"]["openai"]["base_url"]
        )
        openai_model = st.text_input(
            "OpenAI-compatible model", c["ai"]["openai"]["model"]
        )
        st.markdown("**Role keywords** — `keyword: weight` per line")
        core = st.text_area("Core role keywords", _dict_to_lines(c["roles"]["core_keywords"]), height=240)
        penalty = st.text_area("Seniority penalties", _dict_to_lines(c["roles"]["seniority_penalty_keywords"]))
        bonus = st.text_area("Seniority bonuses", _dict_to_lines(c["roles"]["seniority_bonus_keywords"]))
        submitted = st.form_submit_button("💾 Save settings")

    if submitted:
        patterns = [l.strip() for l in locations.splitlines() if l.strip()]
        try:
            compile_location_patterns(patterns)
        except re.error as exc:
            st.error(f"Not saved: the location filter has an invalid pattern ({exc}).")
            return
        config.save({
            "location": {"patterns": patterns},
            "experience": {"years": int(years)},
            "roles": {
                "core_keywords": _lines_to_dict(core),
                "seniority_penalty_keywords": _lines_to_dict(penalty),
                "seniority_bonus_keywords": _lines_to_dict(bonus),
            },
            "ai": {
                "provider": provider,
                "gemini": {"models": [m.strip() for m in gemini_models.splitlines() if m.strip()]},
                "openai": {"base_url": openai_base.strip(), "model": openai_model.strip()},
            },
        })
        ai_matcher._client = None
        ai_matcher._openai_client = None
        st.cache_data.clear()  # scores depend on role weights + location
        st.success("Saved. Scores will recompute on the next view.")
        st.rerun()

    # Offer the key for the active provider if it isn't set.
    if not ai_matcher.is_available():
        env = "OPENAI_API_KEY" if c["ai"]["provider"] == "openai" else "GEMINI_API_KEY"
        key = st.text_input(f"Set {env} for this session", type="password", key="settings_key")
        if key:
            os.environ[env] = key.strip()
            ai_matcher._client = None
            ai_matcher._openai_client = None
            st.rerun()


def render_footer() -> None:
    st.divider()
    st.caption(
        "ApplyIQ · built by Priyam Chandra — "
        "[LinkedIn](https://linkedin.com/in/priyam-chandra) · "
        "[GitHub](https://github.com/heypriyam/ApplyIQ) · questions welcome."
    )


@st.fragment(run_every="10s")
def render_dashboard() -> None:
    jobs_tab, settings_tab, telemetry_tab = st.tabs(["Jobs", "Settings", "API Telemetry"])
    with jobs_tab:
        render_jobs()
    with settings_tab:
        render_settings()
    with telemetry_tab:
        render_api_telemetry()
    render_footer()


def main() -> None:
    st.set_page_config(
        page_title="ApplyIQ",
        page_icon="🎯",
        layout="wide",
    )
    render_dashboard()


if __name__ == "__main__":
    main()
