"""Pure helpers of the review page (no Streamlit)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from jobbot.dashboard.view import (
    bulk_message,
    counts_line,
    job_card,
    md_escape,
    resume_choices,
    safe_indeed_url,
)
from jobbot.db import BulkResult, JobStore
from jobbot.models import Decision, Job
from jobbot.resumes.library import ResumeEntry, ResumeLibrary


def library() -> ResumeLibrary:
    return ResumeLibrary(
        role_tracks={"sde": "Software dev", "java": "Java", "devops": "DevOps"},
        resumes=[
            ResumeEntry(id="software_dev", file="sd.pdf", roles=["sde", "java"]),
            ResumeEntry(id="devops_cloud", file="dc.pdf", roles=["devops"]),
        ],
        base_dir=Path("."),
    )


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def decided_row(store, *, resume="software_dev", track="java", url=None, jk="a"):
    store.upsert_listing(
        Job(
            title="Java Developer",
            company="Acme",
            location="Pune",
            description="",
            platform="indeed",
            job_key=jk,
            easy_apply=True,
            remote=False,
            url=url or f"https://in.indeed.com/viewjob?jk={jk}",
        ),
        snippet=None,
        search_name="s",
    )
    job_id = store.get_by_key("indeed", jk)["id"]
    store.set_description(job_id, f"Full JD text {jk}")
    store.save_decision(
        job_id,
        Decision(
            decision="apply",
            stage="llm",
            reason="Good Java fit",
            resume_id=resume,
            role_track=track,
            score=88,
        ),
    )
    return store.get(job_id)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://in.indeed.com/viewjob?jk=1", "https://in.indeed.com/viewjob?jk=1"),
        ("https://indeed.com/viewjob?jk=1", "https://indeed.com/viewjob?jk=1"),
        ("https://www.indeed.com/x", "https://www.indeed.com/x"),
        ("http://in.indeed.com/viewjob?jk=1", None),
        ("javascript:alert(1)", None),
        ("https://indeed.com.evil.com/x", None),
        ("https://evilindeed.com/x", None),
        ("https://in.indeed.com@evil.com/x", None),
        ("https://user:pw@in.indeed.com/x", None),
        ("https://[::1/x", None),
        # review F-1: browsers read a backslash as "/", so this would open evil.com
        (r"https://evil.com\.indeed.com/x", None),
        (r"https://evil.com\@in.indeed.com/x", None),
        ("https://evil.com%2f.indeed.com/x", None),
        ("https://evil.com%2F@in.indeed.com/x", None),
        ("https://in.indeed .com/x", None),
        ("https://in.indeed.com:443/viewjob?jk=1", "https://in.indeed.com:443/viewjob?jk=1"),
        ("https://IN.Indeed.com/x", "https://IN.Indeed.com/x"),
        ("  https://in.indeed.com/x  ", "https://in.indeed.com/x"),
        ("", None),
        (None, None),
    ],
)
def test_safe_indeed_url(url, expected):
    assert safe_indeed_url(url) == expected


def _unescape(text: str) -> str:
    return re.sub(r"\\(.)", r"\1", text)


def test_md_escape_neutralises_links_images_html():
    raw = "![x](http://evil/x.png) [click](http://evil) <b>hi</b> :red[alert] *bold* `code`"
    escaped = md_escape(raw)
    for pattern in ("![", "](", "<b>", ":red[", "*bold*", "`code`"):
        assert pattern not in escaped
    assert _unescape(escaped) == raw  # the reader still sees the original text
    assert md_escape("line one\nline  two") == "line one line two"


def test_job_card_fields_and_role_track(store):
    card = job_card(decided_row(store), library())
    assert (card.title, card.company, card.location) == ("Java Developer", "Acme", "Pune")
    assert card.easy_apply is True and card.remote is False
    assert card.score == 88 and card.reason == "Good Java fit"
    assert card.resume_id == card.bot_resume_id == "software_dev"
    assert card.role_track == "java"
    assert card.description == "Full JD text a"
    assert card.link == card.raw_url == "https://in.indeed.com/viewjob?jk=a"
    assert card.warnings == []


def test_job_card_unsafe_url_has_no_link(store):
    card = job_card(decided_row(store, url="http://evil.example/x"), library())
    assert card.link is None and card.raw_url == "http://evil.example/x"


def test_job_card_warnings(store):
    gone = job_card(decided_row(store, resume="old_one", jk="g"), library())
    assert gone.warnings == ["Resume 'old_one' is not in the library; pick another."]
    none = job_card(decided_row(store, resume=None, jk="n"), library())
    assert none.warnings == ["No resume chosen; pick one before approving."]
    wrong_track = job_card(decided_row(store, resume="devops_cloud", jk="w"), library())
    assert wrong_track.warnings == ["Resume 'devops_cloud' doesn't serve the 'java' track."]
    no_library = job_card(decided_row(store, resume="old_one", jk="x"), None)
    assert no_library.warnings == []  # the page shows the library error instead


def test_job_card_uses_override(store):
    row = decided_row(store)
    store.change_resume(row["id"], "devops_cloud", known_resume_ids={"devops_cloud"})
    card = job_card(store.get(row["id"]), library())
    assert card.resume_id == "devops_cloud" and card.bot_resume_id == "software_dev"


def test_resume_choices_all_with_track_warning():
    choices = resume_choices(library(), "devops")
    assert [c.id for c in choices] == ["software_dev", "devops_cloud"]  # every resume (Q-5)
    assert [c.serves_track for c in choices] == [False, True]
    assert choices[0].label == "software_dev (doesn't serve devops)"
    assert choices[1].label == "devops_cloud"
    assert all(c.serves_track for c in resume_choices(library(), None))
    assert all(c.serves_track for c in resume_choices(library(), "none"))


def test_counts_line():
    assert counts_line({}) == "No jobs yet."
    line = counts_line({"skipped": 2, "pending_review": 3, "weird": 1})
    assert line == "6 jobs | pending_review: 3 | skipped: 2 | weird: 1"


def test_bulk_message():
    assert bulk_message("approved", BulkResult(done=[1, 2])) == "approved 2, refused 0"
    result = BulkResult(done=[1], refused={7: "job #7 is now `rejected`; can't approve it"})
    assert bulk_message("approved", result) == (
        "approved 1, refused 1: job #7 is now `rejected`; can't approve it"
    )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://job-boards.greenhouse.io/acme/jobs/1", True),
        ("https://job-boards.eu.greenhouse.io/groww/jobs/1", True),
        ("https://jobs.lever.co/zeta/abc", True),
        ("https://jobs.ashbyhq.com/sarvam/x", True),
        ("https://remoteOK.com/remote-jobs/1", True),
        ("https://in.indeed.com/viewjob?jk=1", True),
        ("https://evil.com/greenhouse.io", False),
        ("https://greenhouse.io.evil.com/x", False),
        ("https://evil.com\.lever.co/x", False),
        ("http://jobs.lever.co/zeta/abc", False),
        ("https://user@jobs.lever.co/x", False),
    ],
)
def test_safe_job_url(url, expected):
    from jobbot.dashboard.view import safe_job_url

    assert (safe_job_url(url) == url) is expected
