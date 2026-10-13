"""Job scoring and dataframe preparation for the Streamlit dashboard."""

import pandas as pd
import streamlit as st

from job_scraper import is_india_location
from resume_matcher import (
    best_matching_resume,
    experience_fit_flag,
    extract_required_experience,
    get_resume_keywords,
    score_against_resume,
)

TARGET_ROLE_TERMS = (
    "technical account manager", "senior technical account manager", "tam",
    "solutions consultant", "solution consultant", "solutions architect",
    "solution architect", "integration engineer", "integration consultant",
    "solutions engineer", "solution engineer", "applied ai engineer",
    "forward deployed engineer", "fde", "customer engineer",
    "implementation consultant",
)
JOB_FIELDS = (
    "id", "company", "title", "location", "content_snippet", "link",
    "status", "source",
)
PROFILE = {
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
}
PROFILE_SCORE_DENOMINATOR = sum(PROFILE["core_keywords"].values()) + sum(
    PROFILE["seniority_bonus_keywords"].values()
)


def job_key(job: dict) -> str:
    return f"{job.get('company', '')}_{job.get('id', '')}"


def job_text(job: dict) -> str:
    return f"{job.get('title', '')} {job.get('content_snippet', '')}".strip()


def is_target_role(title: str) -> bool:
    title = (title or "").lower()
    return any(term in title for term in TARGET_ROLE_TERMS)


def score_job(job: dict) -> tuple[int, list[str], list[str]]:
    text = job_text(job).lower()
    matched, breakdown = [], []
    score = 0
    for group in ("core_keywords", "seniority_penalty_keywords", "seniority_bonus_keywords"):
        for keyword, weight in PROFILE[group].items():
            if keyword in text:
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
    rows = []
    for cached_job in jobs:
        job = dict(zip(JOB_FIELDS, cached_job))
        if not is_india_location(job.get("location", "")):
            continue
        score, matched, breakdown = score_job(job)
        rows.append({
            "key": job_key(job), "Score": score,
            "Profile Denominator": PROFILE_SCORE_DENOMINATOR,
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