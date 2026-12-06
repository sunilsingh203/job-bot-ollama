"""Autopilot experiment: feeds (fake HTTP), relevance, storing, answers, daily limit."""

from __future__ import annotations

import json

import httpx
import pytest

from jobbot.autopilot.apply import auto_approve, remaining_today
from jobbot.autopilot.discover import probe
from jobbot.autopilot.fetch import Relevance, fetch_all, load_companies, store_job
from jobbot.autopilot.filler import (
    CONFIRM_RE,
    ProfileAnswers,
    apply_url,
    pick_option,
)
from jobbot.autopilot.sources import Feeds, SourceError, html_to_text
from jobbot.config import AutopilotSettings, ConfigError, Profile
from jobbot.db import JobStore
from jobbot.models import Decision, Job

LIBRARY = ["software_dev", "devops_cloud"]

GREENHOUSE = {
    "jobs": [
        {
            "id": 11,
            "title": "Software Engineer - Backend",
            "company_name": "Acme",
            "location": {"name": "Bengaluru, India"},
            "content": "&lt;p&gt;Build &lt;b&gt;Java&lt;/b&gt; services.&lt;/p&gt;",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/11",
            "first_published": "2026-12-01T10:00:00-04:00",
        },
        {
            "id": 12,
            "title": "Senior Software Engineer",
            "company_name": "Acme",
            "location": {"name": "Bengaluru, India"},
            "content": "x",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/12",
        },
        {
            "id": 13,
            "title": "Software Engineer",
            "company_name": "Acme",
            "location": {"name": "Austin, TX"},
            "content": "x",
            "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/13",
        },
    ]
}
LEVER = [
    {
        "id": "abc",
        "text": "Java Developer",
        "categories": {"location": "Pune"},
        "country": "IN",
        "workplaceType": "onsite",
        "descriptionPlain": "Spring Boot, 0-2 years.",
        "lists": [{"text": "You will", "content": "<li>ship code</li>"}],
        "hostedUrl": "https://jobs.lever.co/zeta/abc",
        "createdAt": 1764547200000,
    }
]
REMOTIVE = {
    "jobs": [
        {
            "id": 7,
            "title": "Backend Developer",
            "company_name": "Remoteco",
            "candidate_required_location": "Worldwide",
            "description": "<p>Python</p>",
            "url": "https://remotive.com/remote-jobs/7",
        },
        {
            "id": 8,
            "title": "Backend Developer",
            "company_name": "USonly",
            "candidate_required_location": "USA",
            "description": "<p>Python</p>",
            "url": "https://remotive.com/remote-jobs/8",
        },
    ]
}


def fake_feeds(routes: dict[str, object]) -> Feeds:
    def handler(request: httpx.Request) -> httpx.Response:
        for prefix, body in routes.items():
            if str(request.url).startswith(prefix):
                if isinstance(body, int):
                    return httpx.Response(body)
                return httpx.Response(200, content=json.dumps(body).encode())
        return httpx.Response(404)

    return Feeds(delay_s=0, client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


@pytest.fixture
def settings():
    return AutopilotSettings(sources=["greenhouse", "lever", "remotive"])


# ------------------------------------------------------------------ sources


def test_html_to_text_unescapes_and_strips_tags():
    assert html_to_text("&lt;p&gt;Hi &lt;b&gt;there&lt;/b&gt;&lt;/p&gt;") == "Hi\nthere"
    assert html_to_text(None) == ""


def test_greenhouse_jobs_are_parsed_and_prefiltered(settings):
    feeds = fake_feeds({"https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE})
    jobs = list(feeds.greenhouse("acme", Relevance(settings)))
    assert [j.job_key for j in jobs] == ["acme:11"]  # senior + US job dropped
    job = jobs[0]
    assert job.platform == "greenhouse" and job.easy_apply is True
    assert "Java" in job.description and "<" not in job.description
    assert job.posted_at == "2026-12-01"


def test_lever_adds_country_and_lists(settings):
    feeds = fake_feeds({"https://api.lever.co/v0/postings/zeta": LEVER})
    (job,) = list(feeds.lever("zeta", Relevance(settings)))
    assert job.location == "Pune (India)"
    assert "ship code" in job.description
    assert job.url == "https://jobs.lever.co/zeta/abc"


def test_remote_feed_keeps_only_jobs_open_to_india(settings):
    feeds = fake_feeds({"https://remotive.com/api/remote-jobs": REMOTIVE})
    jobs = list(feeds.remotive(Relevance(settings)))
    assert [j.company for j in jobs] == ["Remoteco"]
    assert jobs[0].easy_apply is False


def test_missing_board_is_a_source_error():
    feeds = fake_feeds({})
    with pytest.raises(SourceError, match="404"):
        list(feeds.greenhouse("nope", lambda j: True))


# ------------------------------------------------------------------ relevance


@pytest.mark.parametrize(
    ("title", "location", "remote", "kept"),
    [
        ("Software Engineer", "Hyderabad", False, True),
        ("SDE 1", "Bangalore, India", False, True),
        ("DevOps Engineer", "Remote - APAC", True, True),
        ("Java Developer", "Remote", True, True),
        ("Senior Software Engineer", "Pune", False, False),
        ("Engineering Manager", "Pune", False, False),
        ("Account Executive", "Mumbai", False, False),
        ("Software Engineer", "Remote - USA", True, False),
        ("Software Engineer", "London", False, False),
        ("Software Engineer", "San Francisco, Seattle, US-Remote", True, False),
        ("Software Development Engineer 3", "Bengaluru", False, False),
        ("Software Development Engineer - IV", "Hyderabad, India", False, False),
        ("Java Developer, 6-12 years of experience", "Remote - India", True, False),
        ("Software Engineer I (Remote Eligible)", "Remote - Anywhere in the World", True, True),
    ],
)
def test_relevance(title, location, remote, kept):
    job = Job(title=title, location=location, remote=remote, description="x")
    assert Relevance(AutopilotSettings())(job) is kept


# ------------------------------------------------------------------ storing


def test_fetch_all_stores_new_jobs_once(store, settings):
    routes = {
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE,
        "https://api.lever.co/v0/postings/zeta": LEVER,
        "https://remotive.com/api/remote-jobs": REMOTIVE,
    }
    companies = {"greenhouse": ["acme"], "lever": ["zeta"]}
    first = fetch_all(store, fake_feeds(routes), settings, companies, notify=lambda m: None)
    assert first.new == 3
    assert store.counts() == {"new": 3}
    row = store.get_by_key("lever", "zeta:abc")
    assert row["company"] == "Zeta" and row["search_name"] == "auto:lever"
    again = fetch_all(store, fake_feeds(routes), settings, companies, notify=lambda m: None)
    assert again.new == 0 and again.seen == 3


def test_fetch_all_skips_a_failing_feed_and_continues(store, settings):
    routes = {
        "https://boards-api.greenhouse.io": 500,
        "https://remotive.com/api/remote-jobs": REMOTIVE,
    }
    msgs: list[str] = []
    stats = fetch_all(
        store, fake_feeds(routes), settings, {"greenhouse": ["acme"]}, notify=msgs.append
    )
    assert stats.by_source["greenhouse/acme"].error
    assert stats.new == 1
    assert any("skipped" in m for m in msgs)


def test_fetch_all_respects_cap(store, settings):
    settings.max_new_per_run = 1
    routes = {"https://remotive.com/api/remote-jobs": REMOTIVE}
    stats = fetch_all(store, fake_feeds(routes), settings, {}, notify=lambda m: None)
    assert stats.new == 1 and stats.stopped_at_cap


def test_same_description_is_a_duplicate(store):
    a = Job(platform="lever", job_key="a:1", title="Dev", description="same text")
    b = Job(platform="greenhouse", job_key="b:1", title="Dev", description="same text")
    assert store_job(store, a) == "new"
    assert store_job(store, b) == "duplicate"
    assert store_job(store, a) is None


def test_load_companies(tmp_path):
    (tmp_path / "companies.yaml").write_text("lever: [zeta, zeta, cred]\n", encoding="utf-8")
    assert load_companies(tmp_path) == {"lever": ["zeta", "cred"]}
    (tmp_path / "companies.yaml").write_text("monster: [x]\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="unknown platform"):
        load_companies(tmp_path)


def test_probe_counts_india_jobs():
    feeds = fake_feeds({"https://boards-api.greenhouse.io/v1/boards/acme/jobs": GREENHOUSE})
    (hit,) = probe(feeds, "acme")
    assert (hit.platform, hit.jobs, hit.india_jobs) == ("greenhouse", 3, 2)


# ------------------------------------------------------------------ answers


def make_profile(**extra) -> Profile:
    return Profile.model_validate(
        {
            "name": "Test Person",
            "total_experience_years": 0.8,
            "current_location": "Pune, India",
            "notice_period_days": 30,
            "expected_ctc_lpa": 8,
            "email": "test@example.com",
            "phone": "+91 90000 00000",
            **extra,
        }
    )


@pytest.mark.parametrize(
    ("label", "answer"),
    [
        ("First Name*", "Test"),
        ("Last Name", "Person"),
        ("Full name", "Test Person"),
        ("Email", "test@example.com"),
        ("Phone", "+91 90000 00000"),
        ("What is your notice period?", "30 days"),
        ("Expected CTC", "8 LPA"),
        ("Total experience (years)", "0.8"),
        ("Are you willing to relocate?", "Yes"),
        ("Current location", "Pune, India"),
        ("LinkedIn Profile", None),  # not in the profile: never invented
        ("Current CTC", None),
        ("Do you have a relative working at Acme?", None),
    ],
)
def test_answers_come_only_from_profile(label, answer):
    assert ProfileAnswers(make_profile()).answer(label) == answer


def test_custom_answers_win():
    p = make_profile(custom_answers=[{"match": "relative.*working", "answer": "No"}])
    assert ProfileAnswers(p).answer("Do you have a relative working at Acme?") == "No"


def test_pick_option():
    opts = ["Select...", "Yes", "No"]
    assert pick_option(opts, "yes") == "Yes"
    assert pick_option(["Immediate", "30 days", "60 days"], "30 days") == "30 days"
    assert pick_option(["Bachelor's Degree", "Master's Degree"], "bachelor") == "Bachelor's Degree"
    assert pick_option(opts, "maybe") is None


def test_apply_url():
    assert apply_url("lever", "https://jobs.lever.co/z/1") == "https://jobs.lever.co/z/1/apply"
    assert apply_url("ashby", "https://jobs.ashbyhq.com/s/1/") == (
        "https://jobs.ashbyhq.com/s/1/application"
    )
    gh = "https://job-boards.greenhouse.io/a/jobs/1"
    assert apply_url("greenhouse", gh) == gh


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("Thank you for applying to Acme!", True),
        ("Your application has been submitted.", True),
        ("We've received your application", True),
        ("Thank you for your interest in joining our team.", False),  # common in job ads
    ],
)
def test_confirmation_text(text, match):
    assert bool(CONFIRM_RE.search(text)) is match


# ------------------------------------------------------------------ approve + limit


def _pending(store: JobStore, key: str, platform: str, score: int) -> int:
    job = Job(platform=platform, job_key=key, title="Dev", description=f"jd {key}", easy_apply=True)
    store_job(store, job)
    row = store.get_by_key(platform, key)
    d = Decision(decision="apply", stage="llm", reason="fit", resume_id="software_dev", score=score)
    store.save_decision(row["id"], d)
    return row["id"]


def test_auto_approve_only_form_jobs_above_threshold(store):
    hi = _pending(store, "a:1", "lever", 85)
    lo = _pending(store, "a:2", "lever", 60)
    indeed = _pending(store, "jk1", "indeed", 95)
    assert auto_approve(store, 80, LIBRARY, notify=lambda m: None) == 1
    assert store.get(hi)["status"] == "approved"
    assert store.get(lo)["status"] == "pending_review"
    assert store.get(indeed)["status"] == "pending_review"


def test_fill_and_apply_events_and_daily_limit(store):
    job_id = _pending(store, "a:1", "greenhouse", 90)
    store.approve(job_id, known_resume_ids=LIBRARY)
    s = AutopilotSettings(daily_apply_limit=2)
    assert remaining_today(store, s) == 2
    assert [r["id"] for r in store.approved_for(["greenhouse"], 10)] == [job_id]
    store.record_filled(job_id, "filled 6 | resume ok")
    assert remaining_today(store, s) == 1
    row = store.record_applied(job_id)
    assert row["status"] == "applied"
    assert store.approved_for(["greenhouse"], 10) == []


def test_unattended_picks_only_untried_jobs(store):
    a = _pending(store, "a:1", "lever", 90)
    b = _pending(store, "a:2", "lever", 90)
    for job_id in (a, b):
        store.approve(job_id, known_resume_ids=LIBRARY)
    store.record_filled(a, "needs you: Gender")
    assert [r["id"] for r in store.approved_for(["lever"], 10, untried_only=True)] == [b]
    assert len(store.approved_for(["lever"], 10)) == 2  # attended mode still sees both


@pytest.mark.parametrize(
    ("complete", "submit", "captcha", "clicked", "expected"),
    [
        (False, True, False, True, "left"),  # missing answers: never submitted
        (True, False, False, True, "left"),  # auto_submit off
        (True, True, True, True, "left"),  # CAPTCHA: never solved
        (True, True, False, False, "left"),  # no Submit button
        (True, True, False, True, "confirmed"),
    ],
)
def test_unattended_submit_rules(monkeypatch, complete, submit, captcha, clicked, expected):
    from jobbot.autopilot import apply as mod

    clicks: list[bool] = []
    monkeypatch.setattr(mod, "captcha_showing", lambda page: captcha)
    monkeypatch.setattr(mod, "click_submit", lambda page: clicks.append(True) or clicked)
    monkeypatch.setattr(mod, "wait_for_confirmation", lambda page, url, t: "confirmed")
    assert mod._unattended_submit(None, "u", complete, submit, lambda m: None) == expected
    assert bool(clicks) == (complete and submit and not captcha)


def test_keka_jobs_carry_experience_and_country():
    data = [
        {
            "id": 5,
            "title": "Java Developer",
            "description": "<p>Spring</p>",
            "jobLocations": [{"city": "Pune", "state": "MH", "countryName": "India"}],
            "experience": "0 - 2 Years",
            "publishedOn": "2026-12-01T05:00:00Z",
        }
    ]
    feeds = fake_feeds({"https://cars24.keka.com/careers/api/jobs/default/active": data})
    (job,) = list(feeds.keka("cars24", Relevance(AutopilotSettings())))
    assert job.location == "Pune, MH, India"
    assert job.description.startswith("Experience: 0 - 2 Years")
    assert job.url == "https://cars24.keka.com/careers/jobdetails/5"
    assert job.easy_apply is False  # Keka's own form: applied by hand (manual list)


# ------------------------------------------------------------------ excel


def test_excel_export_lists_applied_and_needs_you(store, tmp_path):
    from openpyxl import load_workbook

    from jobbot.autopilot.excel import SUBMITTED_BY_BOT, export_applications

    done = _pending(store, "a:1", "greenhouse", 90)
    store.approve(done, known_resume_ids=LIBRARY)
    store.record_filled(done, "filled 8 | resume ok")
    store.record_applied(done, f"{SUBMITTED_BY_BOT} | filled 8 | resume ok")
    stuck = _pending(store, "a:2", "lever", 88)
    store.approve(stuck, known_resume_ids=LIBRARY)
    store.record_filled(stuck, "filled 5 | resume ok | needs you: Gender")
    store.conn.execute(  # scraped text that looks like a formula must stay text
        "UPDATE jobs SET company = '=HYPERLINK(\"http://x\")', url = ? WHERE id = ?",
        ("https://job-boards.greenhouse.io/acme/jobs/1", done),
    )
    store.conn.commit()

    path = export_applications(store, tmp_path, notify=lambda m: None)
    assert path == tmp_path / "applications.xlsx"
    wb = load_workbook(path)
    applied = list(wb["Applied"].iter_rows(min_row=2, values_only=True))
    assert len(applied) == 1
    row = applied[0]
    assert row[1] == '=HYPERLINK("http://x")'  # stored as text, not a formula
    assert wb["Applied"].cell(row=2, column=2).data_type == "s"
    assert row[7] == "Autopilot"
    assert wb["Applied"].cell(row=2, column=9).hyperlink.target.startswith("https://")
    needs = list(wb["Needs you"].iter_rows(min_row=2, values_only=True))
    assert [r[7] for r in needs] == [stuck]
    assert "Gender" in needs[0][5]


def test_excel_export_when_file_is_locked(store, tmp_path, monkeypatch):
    from jobbot.autopilot import excel

    real_replace = excel.os.replace

    def locked(src, dst):
        if str(dst).endswith("applications.xlsx"):
            raise PermissionError("in use")
        return real_replace(src, dst)

    monkeypatch.setattr(excel.os, "replace", locked)
    msgs: list[str] = []
    path = excel.export_applications(store, tmp_path, notify=msgs.append)
    assert path.name.startswith("applications-") and path.exists()
    assert "open in Excel" in msgs[0]
