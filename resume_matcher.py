"""
Resume Matcher

Reads all resumes in ./Resumes (pdf or docx), extracts a keyword profile and
your stated years of experience, then scores each job's description against
that profile — separately from the manual PROFILE keyword scoring in
dashboard.py. This catches skills/tools your resumes mention that the
hardcoded keyword list might miss.

Also extracts the job's REQUIRED experience (e.g. "5+ years", "3-5 years")
and flags a mismatch against your actual experience.

Requires: pip install pypdf python-docx
"""

import os
import re
import glob

import config

RESUME_FOLDER = "Resumes"

# Common resume "noise" words to ignore when building your keyword set
STOPWORDS = {
    "the", "and", "for", "with", "a", "an", "of", "to", "in", "on", "at",
    "is", "are", "as", "by", "or", "from", "this", "that", "your", "you",
    "our", "we", "will", "be", "role", "team", "work", "experience", "years",
}


def _extract_text_pdf(path):
    try:
        from pypdf import PdfReader
    except ImportError:
        print("pypdf not installed — run: pip install pypdf")
        return ""
    try:
        reader = PdfReader(path)
        return " ".join(page.extract_text() or "" for page in reader.pages)
    except Exception as e:
        print(f"  Could not read {path}: {e}")
        return ""


def _extract_text_docx(path):
    try:
        import docx
    except ImportError:
        print("python-docx not installed — run: pip install python-docx")
        return ""
    try:
        d = docx.Document(path)
        return " ".join(p.text for p in d.paragraphs)
    except Exception as e:
        print(f"  Could not read {path}: {e}")
        return ""


def load_resume_texts():
    """Reads every resume in the Resumes folder. Returns dict {filename: text}."""
    if not os.path.isdir(RESUME_FOLDER):
        print(f"'{RESUME_FOLDER}' folder not found — create it and add your resumes.")
        return {}

    extractors = {
        ".pdf": _extract_text_pdf,
        ".docx": _extract_text_docx,
    }
    texts = {}
    for path in glob.glob(os.path.join(RESUME_FOLDER, "*")):
        filename = os.path.basename(path)
        extractor = extractors.get(os.path.splitext(filename)[1].lower())
        if extractor:
            texts[filename] = extractor(path)
    return texts


def build_keyword_profile(text, top_n=80):
    """Extracts meaningful multi-word and single-word technical/skill terms
    from resume text via simple frequency counting (no ML — transparent and
    easy for you to sanity-check)."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9\+\#\.]{1,}", text.lower())
    words = [w for w in words if w not in STOPWORDS and len(w) > 2]

    freq = {}
    for w in words:
        freq[w] = freq.get(w, 0) + 1

    # Keep terms that appear more than once (likely real skills, not one-off noise)
    keywords = {w: c for w, c in freq.items() if c >= 2}
    sorted_kw = sorted(keywords.items(), key=lambda x: -x[1])[:top_n]
    return dict(sorted_kw)


def extract_required_experience(jd_text):
    """Finds patterns like '5+ years', '3-5 years', 'minimum 4 years' in a JD."""
    text = jd_text.lower()
    patterns = [
        r"(\d+)\s*\+\s*years",
        r"(\d+)\s*-\s*(\d+)\s*years",
        r"minimum\s*(\d+)\s*years",
        r"at least\s*(\d+)\s*years",
    ]
    for pat in patterns:
        match = re.search(pat, text)
        if match:
            nums = [int(g) for g in match.groups() if g]
            return min(nums) if nums else None
    return None


def has_keyword(keyword, text):
    """Whole-word match, plural allowed: 'tam' must not hit 'stamina'."""
    return keyword in text and bool(
        re.search(rf"(?<!\w){re.escape(keyword)}s?(?!\w)", text)
    )


def score_against_resume(job_text, resume_keywords):
    """Returns (score, matched_keywords) for how well a job's text overlaps
    with your resume's keyword profile."""
    job_text_lower = job_text.lower()
    matched = []
    score = 0
    for kw, weight in resume_keywords.items():
        if has_keyword(kw, job_text_lower):
            score += min(weight, 5)  # cap per-keyword contribution
            matched.append(kw)
    return score, matched


def experience_fit_flag(required_years):
    """Returns a human-readable flag comparing JD requirement to your experience."""
    if required_years is None:
        return "Not specified"
    yours = config.cfg()["experience"]["years"]
    if required_years <= yours:
        return f"✅ Fits ({required_years}yr req vs your {yours}yr)"
    elif required_years <= yours + 1:
        return f"⚠️ Slight stretch ({required_years}yr req vs your {yours}yr)"
    else:
        return f"❌ Above your level ({required_years}yr req vs your {yours}yr)"


# Build once at import time so dashboard.py doesn't re-read files on every rerun
_resume_texts = None          # {filename: text}
_resume_profiles = None       # {filename: {keyword: count}}
_combined_keywords = None     # merged, for backwards-compat scoring


def get_resume_texts(force_reload=False):
    """Returns {filename: raw_text} for every resume — used by ai_matcher.py
    which needs full text, not just the keyword frequency profile."""
    global _resume_texts
    if _resume_texts is None or force_reload:
        _resume_texts = load_resume_texts()
    return _resume_texts


def get_resume_profiles(force_reload=False):
    """Returns {filename: keyword_profile_dict} for every resume found."""
    global _resume_texts, _resume_profiles
    if _resume_profiles is None or force_reload:
        _resume_texts = load_resume_texts()
        _resume_profiles = {
            fname: build_keyword_profile(text) for fname, text in _resume_texts.items() if text
        }
    return _resume_profiles


def get_resume_keywords(force_reload=False):
    """Backwards-compat: merged keyword profile across all resumes."""
    global _combined_keywords
    profiles = get_resume_profiles(force_reload)
    if _combined_keywords is None or force_reload:
        merged = {}
        for kws in profiles.values():
            for k, v in kws.items():
                merged[k] = merged.get(k, 0) + v
        _combined_keywords = merged
    return _combined_keywords


def best_matching_resume(job_text, force_reload=False):
    """Scores the job text against EACH resume individually and returns
    (best_filename, best_score, all_scores_dict) so the dashboard can show
    which specific resume fits best, with per-resume scores for a hover/tooltip."""
    profiles = get_resume_profiles(force_reload)
    if not profiles:
        return None, 0, {}

    all_scores = {}
    for fname, kws in profiles.items():
        score, _ = score_against_resume(job_text, kws)
        all_scores[fname] = score

    best_filename = max(all_scores, key=all_scores.get) if all_scores else None
    best_score = all_scores.get(best_filename, 0)
    return best_filename, best_score, all_scores


if __name__ == "__main__":
    profiles = get_resume_profiles()
    print(f"Found {len(profiles)} resume(s) in '{RESUME_FOLDER}':\n")
    for fname, kws in profiles.items():
        print(f"{fname}: {len(kws)} keywords extracted")
        for k, v in list(kws.items())[:10]:
            print(f"   {k}: {v}")
        print()
