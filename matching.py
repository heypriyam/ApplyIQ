"""Job scoring and dataframe preparation for the Streamlit dashboard."""

import pandas as pd
import streamlit as st

import config
from job_scraper import is_india_location
from resume_matcher import (
    best_matching_resume,
    experience_fit_flag,
    extract_required_experience,
    get_resume_keywords,
    has_keyword,
    score_against_resume,
)

JOB_FIELDS = (
    "id", "company", "title", "location", "content_snippet", "link",
    "status", "source",
)


def profile_denominator(roles: dict) -> int:
    """Highest positive score possible; penalties are excluded on purpose."""
    return sum(roles["core_keywords"].values()) + sum(
        roles["seniority_bonus_keywords"].values()
    )


def job_key(job: dict) -> str:
    return f"{job.get('company', '')}_{job.get('id', '')}"


def job_text(job: dict) -> str:
    return f"{job.get('title', '')} {job.get('content_snippet', '')}".strip()


def score_job(job: dict) -> tuple[int, list[str], list[str]]:
    roles = config.cfg()["roles"]
    text = job_text(job).lower()
    matched, breakdown = [], []
    score = 0
    for group in ("core_keywords", "seniority_penalty_keywords", "seniority_bonus_keywords"):
        for keyword, weight in roles[group].items():
            if has_keyword(keyword, text):
                score += weight
                breakdown.append(f"{keyword} ({weight:+})")
                if group == "core_keywords":
                    matched.append(keyword)
    return max(score, 0), matched, breakdown


def summarize(job: dict) -> str:
    text = job.get("content_snippet", "").replace("\n", " ").strip()
    if not text:
        return "No description available — click the link for full details."
    sentences = [part.strip() for part in text.split(". ") if part.strip()]
    return ". ".join(sentences[:3]) + ("..." if len(sentences) > 3 else "")


@st.cache_data(show_spinner=False)
def build_base_dataframe(jobs: tuple) -> pd.DataFrame:
    denominator = profile_denominator(config.cfg()["roles"])
    rows = []
    for cached_job in jobs:
        job = dict(zip(JOB_FIELDS, cached_job))
        if not is_india_location(job.get("location", "")):
            continue
        score, matched, breakdown = score_job(job)
        rows.append({
            "key": job_key(job), "Score": score,
            "Profile Denominator": denominator,
            "Profile Breakdown": ", ".join(breakdown),
            "Title": job.get("title", ""), "Company": job.get("company", ""),
            "Location": job.get("location", ""), "Matched": ", ".join(matched),
            "Link": job.get("link", ""),
            "Source": job.get("source", "direct company careers"),
            "Status": job.get("status", "not_applied"),
            "Summary": summarize(job), "_jd_text": job_text(job),
        })
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows).sort_values(
        "Score", ascending=False, kind="stable"
    ).reset_index(drop=True)


def add_resume_scores(filtered: pd.DataFrame) -> pd.DataFrame:
    if filtered.empty:
        return filtered.copy()
    keywords = get_resume_keywords()
    denominator = sum(min(weight, 5) for weight in keywords.values())
    rows = []
    for row in filtered.to_dict("records"):
        text = row["_jd_text"]
        resume_score, resume_matched = score_against_resume(text, keywords)
        best, best_score, all_scores = best_matching_resume(text)
        row.update({
            "Resume Score": resume_score, "Resume Denominator": denominator,
            "Best Resume": best or "No resume found", "Best Resume Score": best_score,
            "Resume Tooltip": "\n".join(
                f"{name}: {score} pts" for name, score in sorted(
                    all_scores.items(), key=lambda item: item[1], reverse=True
                )
            ) or "No resumes found",
            "Combined Score": row["Score"] + resume_score,
            "Resume Matched": ", ".join(resume_matched[:15]),
            "Resume Breakdown": ", ".join(
                f"{keyword} (+{min(keywords[keyword], 5)})"
                for keyword in resume_matched[:15]
            ),
            "Experience Fit": experience_fit_flag(extract_required_experience(text)),
        })
        rows.append(row)
    return pd.DataFrame(rows).sort_values(
        "Combined Score", ascending=False, kind="stable"
    ).reset_index(drop=True)


def apply_filters(df: pd.DataFrame, min_score: int, company: str, status: str):
    filtered = df[df["Score"] >= min_score]
    if company != "All":
        filtered = filtered[filtered["Company"] == company]
    status_value = {
        "Not Applied": "not_applied", "Applied": "applied",
        "Interviewing": "interviewing", "Rejected": "rejected",
    }.get(status)
    return filtered if not status_value else filtered[filtered["Status"] == status_value]