"""Pure helpers for the review page: no Streamlit import, easy to test.

Scraped job text and LLM reasons are untrusted (spec BR-14). The page shows them with
`st.text` / `st.dataframe` (plain text). Where Streamlit renders Markdown (widget and expander
labels, alert boxes), text goes through `md_escape` first. The only link is a job's own
`https://*.indeed.com` URL (`safe_indeed_url`).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from jobbot.db import BulkResult, effective_resume, row_decision
from jobbot.resumes.library import ResumeLibrary

INDEED_HOST = "indeed.com"
# The whole netloc must be a plain host name (optionally with a port). This refuses "\\", "%",
# "@", whitespace and other characters that browsers read differently from `urlsplit`
# (e.g. `https://evil.com\.indeed.com` opens evil.com).
_PLAIN_NETLOC = re.compile(r"[a-z0-9.-]+(:[0-9]{1,5})?")

# Characters with a meaning in (Streamlit-flavoured) Markdown or HTML. ":" also stops Streamlit's
# ":emoji:" and ":color[...]" directives.
_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:=\"'&])")

# Status order for the header counts; unknown statuses are added after these.
STATUS_ORDER = (
    "pending_review",
    "approved",
    "rejected",
    "manual",
    "applied",
    "new",
    "skipped",
    "filtered_out",
    "duplicate",
    "failed",
    "filling",
    "ready_to_submit",
)
# Role tracks that mean "no track" (the LLM found none, or there is no decision).
_NO_TRACK = (None, "", "none")


# Job sites whose links the dashboard may show (autopilot experiment adds the public feeds).
JOB_HOSTS = (
    INDEED_HOST,
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "smartrecruiters.com",
    "keka.com",
    "himalayas.app",
    "remotive.com",
    "remoteok.com",
    "jobicy.com",
    "weworkremotely.com",
    "linkedin.com",
    "naukri.com",
    "wellfound.com",
    "glassdoor.co.in",
    "glassdoor.com",
    "instahyre.com",
    "foundit.in",
)


def safe_indeed_url(url: str | None) -> str | None:
    """The URL if it is an ``https://`` link to indeed.com or a subdomain, else None."""
    return _safe_url(url, (INDEED_HOST,))


def safe_job_url(url: str | None) -> str | None:
    """The URL if it is an ``https://`` link to a known job site (`JOB_HOSTS`), else None."""
    return _safe_url(url, JOB_HOSTS)


def _safe_url(url: str | None, hosts: tuple[str, ...]) -> str | None:
    if not url:
        return None
    url = url.strip()
    if "\\" in url or any(ch.isspace() for ch in url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme != "https" or host is None:
        return None
    if not _PLAIN_NETLOC.fullmatch(parts.netloc.lower()):  # also refuses user:pw@
        return None
    if not any(host == h or host.endswith("." + h) for h in hosts):
        return None
    return url


def md_escape(text: str) -> str:
    """Make text safe for a place where Streamlit renders Markdown.

    Whitespace (including newlines) collapses to single spaces, then every Markdown/HTML
    character is backslash-escaped, so links, images, HTML and directives show as literal text.
    """
    return _MD_SPECIAL.sub(r"\\\1", " ".join(text.split()))


@dataclass(frozen=True)
class JobCard:
    id: int
    title: str
    company: str
    location: str
    easy_apply: bool | None
    remote: bool | None
    score: int | None
    reason: str
    resume_id: str | None  # the effective resume (the developer's override, else the bot's)
    bot_resume_id: str | None
    role_track: str | None
    description: str
    link: str | None  # safe Indeed URL, or None
    raw_url: str | None
    warnings: list[str] = field(default_factory=list)


def _flag(value: int | None) -> bool | None:
    return None if value is None else bool(value)


def job_card(row: sqlite3.Row, library: ResumeLibrary | None) -> JobCard:
    """Everything a review card shows (BR-3), with warnings about the resume."""
    decision = row_decision(row) or {}
    role_track = decision.get("role_track")
    resume = effective_resume(row)
    warnings: list[str] = []
    if resume is None:
        warnings.append("No resume chosen; pick one before approving.")
    elif library is not None:
        entry = library.get(resume)
        if entry is None:
            warnings.append(f"Resume '{resume}' is not in the library; pick another.")
        elif role_track not in _NO_TRACK and role_track not in entry.roles:
            warnings.append(f"Resume '{resume}' doesn't serve the '{role_track}' track.")
    return JobCard(
        id=row["id"],
        title=row["title"],
        company=row["company"],
        location=row["location"],
        easy_apply=_flag(row["easy_apply"]),
        remote=_flag(row["remote"]),
        score=row["score"],
        reason=row["reason"] or "",
        resume_id=resume,
        bot_resume_id=row["resume_id"],
        role_track=role_track,
        description=row["description"] or "",
        link=safe_job_url(row["url"]),
        raw_url=row["url"],
        warnings=warnings,
    )


@dataclass(frozen=True)
class ResumeChoice:
    id: str
    label: str
    serves_track: bool


def resume_choices(library: ResumeLibrary, role_track: str | None) -> list[ResumeChoice]:
    """Every resume in the library (Q-5), marked when it doesn't serve the job's role track."""
    choices = []
    for entry in library.resumes:
        serves = role_track in _NO_TRACK or role_track in entry.roles
        label = entry.id if serves else f"{entry.id} (doesn't serve {role_track})"
        choices.append(ResumeChoice(entry.id, label, serves))
    return choices


def counts_line(counts: Mapping[str, int]) -> str:
    """One line with the job count per status, in pipeline order (BR-11)."""
    if not counts:
        return "No jobs yet."
    known = [s for s in STATUS_ORDER if s in counts]
    other = sorted(s for s in counts if s not in STATUS_ORDER)
    total = sum(counts.values())
    parts = [f"{s}: {counts[s]}" for s in (*known, *other)]
    return f"{total} jobs | " + " | ".join(parts)


def yes_no(value: bool | None) -> str:
    return {True: "yes", False: "no", None: "?"}[value]


def bulk_message(verb: str, result: BulkResult) -> str:
    """E.g. "approved 2, refused 1: job #7 is now `rejected`; can't approve it"."""
    message = f"{verb} {len(result.done)}, refused {len(result.refused)}"
    if result.refused:
        message += ": " + "; ".join(result.refused.values())
    return message


# Apply assist: the profile answers shown with copy buttons in the Manual tab.
ANSWER_KEYS = (
    ("Full name", "name"),
    ("First name", "first_name"),
    ("Last name", "last_name"),
    ("Email", "email"),
    ("Phone", "phone"),
    ("Current location", "current_location"),
    ("LinkedIn", "linkedin_url"),
    ("GitHub", "github_url"),
    ("Portfolio", "portfolio_url"),
    ("Current company", "current_company"),
    ("Current title", "current_title"),
    ("Total experience (years)", "experience"),
    ("Notice period", "notice_period"),
    ("Current CTC", "current_ctc"),
    ("Expected CTC", "expected_ctc"),
    ("Highest degree", "highest_degree"),
    ("Graduation year", "graduation_year"),
    ("Authorised to work in India", "authorized_india"),
    ("Willing to relocate", "relocate"),
)


def ready_answers(profile) -> list[tuple[str, str]]:
    """(label, answer) for every profile field that has a value, then custom answers.
    Only facts from profile.yaml; empty ones are left out (never guessed)."""
    from jobbot.autopilot.filler import ProfileAnswers  # lazy: keeps view.py import light

    answers = ProfileAnswers(profile)
    out = [(label, v) for label, key in ANSWER_KEYS if (v := answers.value(key))]
    out += [(f"Q: {p.pattern}", a) for p, a in answers.custom]
    return out
