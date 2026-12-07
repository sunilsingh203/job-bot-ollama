"""Closed postings (company job API) and knock-out questions (your own answers rule you out)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

from jobbot import cli
from jobbot.autopilot.answers import ANSWERS_FILE, QUESTIONS_FILE, AnswerBank, QuestionLog
from jobbot.autopilot.fetch import store_job
from jobbot.autopilot.filler import Field, ProfileAnswers
from jobbot.autopilot.knockout import knockouts, polarity
from jobbot.autopilot.liveness import (
    CHECKED_FILE,
    CLOSED_REASON,
    RECHECK_HOURS,
    SWEEP_PER_CYCLE,
    CheckedLog,
    still_open,
    sweep_closed,
)
from jobbot.autopilot.sources import SourceError
from jobbot.config import AutopilotSettings, Profile, Settings
from jobbot.db import JobStore, ReviewError
from jobbot.models import Decision, Job

PAST = "2000-01-01T00:00:00"


def profile(**extra) -> Profile:
    return Profile.model_validate(
        {"name": "Test Person", "total_experience_years": 0.8, "email": "t@example.com", **extra}
    )


def field(idx, label, *, tag="input", type_="text", name=None, option="", options=()) -> Field:
    return Field(idx=idx, tag=tag, type=type_, name=name or f"f{idx}", label=label, option=option,
                 required=True, value="", combobox=False, options=list(options))  # fmt: skip


def yes_no(idx: int, label: str) -> list[Field]:
    return [
        field(idx, label, type_="radio", name=f"q{idx}", option="Yes"),
        field(idx + 1, label, type_="radio", name=f"q{idx}", option="No"),
    ]


# --------------------------------------------------------------------------- knock-outs


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Yes", "yes"),
        ("No", "no"),
        ("No, I will not require sponsorship", "no"),
        ("I will require sponsorship", "yes"),
        ("I am not authorized to work in the US", "no"),
        ("I don't need sponsorship", "no"),
        ("0.8", None),
        ("Bengaluru", None),
    ],
)
def test_polarity(text, expected):
    assert polarity(text) == expected


US = "Are you legally authorized to work in the United States?"
SPONSOR = "Will you now or in the future require sponsorship for an employment visa?"
WITHOUT = "Can you work in the US without visa sponsorship?"
RELOCATE = "Are you willing to relocate to Berlin?"
CLEARANCE = (  # seen on a live "Remote" form, 2026-12-08
    "This position requires an active Top Secret US Security Clearance. "
    "Do you currently maintain an active clearance?"
)


@pytest.mark.parametrize(
    ("description", "locked"),
    [
        ("Remote. Must hold an active Top Secret clearance.", True),
        ("You will need a U.S. security clearance to start.", True),
        ("TS/SCI preferred.", True),
        ("Security clearance needed for our India defence clients.", False),  # says India
        ("Build CI/CD pipelines. AWS certification is a plus.", False),
    ],
)
def test_clearance_jobs_are_region_locked(description, locked):
    from jobbot.autopilot.fetch import Relevance

    job = Job(platform="ashby", job_key="s:1", title="QA Engineer", location="Remote",
              description=description, remote=True)  # fmt: skip
    assert Relevance.region_locked(job) is locked


@pytest.mark.parametrize(
    ("label", "saved", "ruled_out"),
    [
        (US, "No", True),
        (US, "Yes", False),
        (US, None, False),  # no answer: never guessed
        (SPONSOR, "Yes", True),
        (SPONSOR, "No", False),
        (WITHOUT, "No", True),  # "without": No is the bad answer here
        (WITHOUT, "Yes", False),
        ("Are you authorized to work in the US without sponsorship?", "No", True),
        (RELOCATE, "No", True),
        (RELOCATE, "Yes", False),
        ("Do you have 3+ years of experience with Java?", "Yes", False),  # your answer wins
        ("Do you have 3+ years of experience with Java?", "No", True),
        (CLEARANCE, "No", True),
        (CLEARANCE, "Yes", False),
    ],
)
def test_your_answer_decides(tmp_path, label, saved, ruled_out):
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    if saved:
        bank.set(label, saved, ["Yes", "No"])
    found = knockouts(yes_no(0, label), ProfileAnswers(profile(), bank))
    assert bool(found) is ruled_out, found
    if ruled_out:
        assert found[0].startswith(label)


@pytest.mark.parametrize(
    ("label", "ruled_out"),
    [
        ("Do you have 3+ years of experience with Java?", True),
        ("Do you have at least 2 years of professional experience?", True),
        ("Have you worked 5 or more years in a startup?", True),
        ("Do you have 2+ years of experience? (preferred)", False),  # not a requirement
        ("How many years of experience do you have?", False),  # not a yes/no question
        ("Do you have 0+ years of experience?", False),
    ],
)
def test_years_asked_against_profile_experience(label, ruled_out):
    found = knockouts(yes_no(0, label), ProfileAnswers(profile(), None))
    assert bool(found) is ruled_out, found


def test_profile_facts_count_and_india_questions_pass():
    p = profile(authorized_to_work_in_india=True, needs_visa_sponsorship=False)
    fields = [
        *yes_no(0, "Are you legally authorized to work in India?"),
        *yes_no(2, "Do you require visa sponsorship to work in India?"),
    ]
    assert knockouts(fields, ProfileAnswers(p, None)) == []
    p = profile(open_to_relocate=False)
    assert knockouts(yes_no(0, RELOCATE), ProfileAnswers(p, None))  # your profile says no


def test_select_and_text_fields():
    sel = field(0, SPONSOR, tag="select", type_="select-one",
                options=["Select...", "Yes, I will", "No, I will not"])  # fmt: skip
    p = profile(needs_visa_sponsorship=True)
    # the profile rule only covers India sponsorship questions: no answer, no knock-out
    assert knockouts([sel], ProfileAnswers(p, None)) == []
    txt = field(1, "Do you have 4+ years of experience with Kubernetes?")
    assert knockouts([txt], ProfileAnswers(profile(), None))


# --------------------------------------------------------------------------- liveness


class FakeFeeds:
    """Company job APIs: postings in `open_keys` exist, `errors` fail, the rest are gone."""

    def __init__(self, open_keys=(), errors=()):
        self.open_keys, self.errors, self.calls = set(open_keys), set(errors), []

    def one_job(self, platform, slug, job_id):
        key = f"{slug}:{job_id}"
        self.calls.append(key)
        if key in self.errors:
            raise SourceError("HTTP 500")
        if key in self.open_keys:
            return Job(platform=platform, job_key=key, title="x", description="d")
        return None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_still_open():
    feeds = FakeFeeds(open_keys={"acme:1"}, errors={"acme:3"})
    assert still_open(feeds, "lever", "acme:1") is True
    assert still_open(feeds, "lever", "acme:2") is False
    assert still_open(feeds, "lever", "acme:3") is None  # network/server trouble: unknown
    assert still_open(feeds, "workday", "acme:1") is None  # no such API
    assert still_open(feeds, "greenhouse", "no-colon") is None


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def add(store: JobStore, platform: str, key: str, *, approve: bool = False) -> int:
    store_job(store, Job(platform=platform, job_key=key, title=f"Dev {key}",
                         description=f"jd {key}", easy_apply=platform != "workday"))  # fmt: skip
    job_id = store.get_by_key(platform, key)["id"]
    d = Decision(decision="apply", stage="llm", reason="fit", resume_id="software_dev", score=90)
    store.save_decision(job_id, d)
    if approve:
        store.approve(job_id, known_resume_ids=["software_dev"])
    return job_id


def test_sweep_moves_closed_postings_to_skipped(store, tmp_path):
    live = add(store, "lever", "acme:1")
    gone = add(store, "greenhouse", "acme:2", approve=True)
    unsure = add(store, "ashby", "acme:3")
    other = add(store, "workday", "big:R1")  # manual list, no job API: never asked
    feeds = FakeFeeds(open_keys={"acme:1"}, errors={"acme:3"})
    st = sweep_closed(store, feeds, data_dir=tmp_path, notify=lambda m: None)
    assert (st.checked, st.closed, st.unknown) == (3, 1, 1)
    assert store.get(gone)["status"] == "skipped" and store.get(gone)["error"] == CLOSED_REASON
    assert store.get(live)["status"] == "pending_review"
    assert store.get(unsure)["status"] == "pending_review"
    assert store.get(other)["status"] == "manual"
    assert str(live) in json.loads((tmp_path / CHECKED_FILE).read_text())
    # a posting seen open is not asked about again the same day; an unsure one is
    feeds.calls.clear()
    sweep_closed(store, feeds, data_dir=tmp_path, notify=lambda m: None)
    assert feeds.calls == ["acme:3"]


def test_sweep_limit(store, tmp_path):
    for n in range(5):
        add(store, "lever", f"acme:{n}")
    feeds = FakeFeeds(open_keys={f"acme:{n}" for n in range(5)})
    assert sweep_closed(store, feeds, limit=2, notify=lambda m: None).checked == 2
    assert len(feeds.calls) == 2


def test_sweep_checks_at_most_the_per_cycle_number_by_default(store):
    keys = [f"acme:{n}" for n in range(SWEEP_PER_CYCLE + 1)]
    for key in keys:
        add(store, "lever", key)
    feeds = FakeFeeds(open_keys=set(keys))
    assert sweep_closed(store, feeds, notify=lambda m: None).checked == SWEEP_PER_CYCLE


def test_open_posting_is_asked_again_after_recheck_hours(tmp_path):
    t0 = datetime(2026, 12, 8, 9, 0, 0)
    first = CheckedLog(tmp_path / CHECKED_FILE, now=t0)
    first.mark(7)
    first.save({7})
    window = timedelta(hours=RECHECK_HOURS)
    almost = CheckedLog(tmp_path / CHECKED_FILE, now=t0 + window - timedelta(minutes=1))
    later = CheckedLog(tmp_path / CHECKED_FILE, now=t0 + window + timedelta(minutes=1))
    assert not almost.due(7) and later.due(7)


def test_bot_skip_and_undo(store):
    job_id = add(store, "lever", "acme:1", approve=True)
    store.record_skipped(job_id, CLOSED_REASON)
    assert store.get(job_id)["status"] == "skipped"
    row = store.undo_bot_skipped(job_id)
    assert row["status"] == "pending_review" and row["error"] is None
    llm_skip = add(store, "lever", "acme:2")
    with pytest.raises(ReviewError):
        store.undo_bot_skipped(llm_skip)  # pending_review: nothing to undo
    with pytest.raises(ReviewError):
        store.record_skipped(add(store, "workday", "big:R1"), "x")  # manual: not allowed


# --------------------------------------------------------------------------- apply run


class FakeCtx:
    def __init__(self, fields):
        self.fields, self.pages = fields, []

    def new_page(self):
        page = FormPage(self.fields)
        self.pages.append(page)
        return page


class FormPage:
    url = "https://jobs.lever.co/acme/1/apply"

    def __init__(self, fields):
        self.fields, self.values, self.closed = fields, {}, False

    def goto(self, url, **kw):
        self.url = url

    def wait_for_timeout(self, ms):
        pass

    def inner_text(self, selector, timeout=None):
        return "Apply for this job. Submit application"

    def get_by_role(self, role, name=None):
        return SimpleNamespace(count=lambda: 1)

    def evaluate(self, js):
        return [vars(f) for f in self.fields]

    def fill(self, selector, value):
        self.values[selector] = value

    def check(self, selector):
        self.values[selector] = True

    def select_option(self, selector, label):
        self.values[selector] = label

    def set_input_files(self, selector, path):
        self.values[selector] = str(path)

    def locator(self, selector):
        return SimpleNamespace(blur=lambda: None)

    def input_value(self, selector):
        return self.values.get(selector, "")

    def close(self):
        self.closed = True

    def is_closed(self):
        return self.closed


@pytest.fixture
def library(tmp_path):
    from jobbot.resumes.library import ResumeLibrary

    (tmp_path / "cv.pdf").write_bytes(b"%PDF")
    return ResumeLibrary.model_validate(
        {"role_tracks": {"sde": "x"}, "base_dir": tmp_path,
         "resumes": [{"id": "software_dev", "file": "cv.pdf", "roles": ["sde"]}]}
    )  # fmt: skip


def run_apply(store, library, ctx, feeds, tmp_path, monkeypatch, bank=None):
    from jobbot.autopilot import apply as mod

    monkeypatch.setattr(mod, "human_pause", lambda a, b: None)
    log = QuestionLog(tmp_path / QUESTIONS_FILE)
    stats = mod.apply_approved(ctx, store, library, profile(), AutopilotSettings(),
                               unattended=True, bank=bank, questions=log, feeds=feeds,
                               notify=lambda m: None)  # fmt: skip
    return stats, log


def test_closed_posting_is_never_opened(store, library, tmp_path, monkeypatch):
    job_id = add(store, "lever", "acme:1", approve=True)
    ctx = FakeCtx([])
    stats, _ = run_apply(store, library, ctx, FakeFeeds(), tmp_path, monkeypatch)
    assert (stats.closed, stats.skipped) == (1, 0) and ctx.pages == []
    assert store.get(job_id)["status"] == "skipped"


def test_knocked_out_job_is_skipped_unfilled(store, library, tmp_path, monkeypatch):
    job_id = add(store, "lever", "acme:1", approve=True)
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    bank.set(US, "No", ["Yes", "No"])
    fields = [field(0, "Full name"), *yes_no(1, US)]
    ctx = FakeCtx(fields)
    stats, log = run_apply(store, library, ctx, FakeFeeds({"acme:1"}), tmp_path, monkeypatch,
                           bank=bank)  # fmt: skip
    assert (stats.not_eligible, stats.filled, stats.skipped) == (1, 0, 0)
    page = ctx.pages[0]
    assert page.values == {} and page.closed  # nothing typed, tab closed
    row = store.get(job_id)
    assert row["status"] == "skipped" and row["error"].startswith("not eligible: " + US)
    assert str(job_id) not in log.jobs
    # nothing counted against the daily limit
    from jobbot.autopilot.apply import remaining_today

    assert remaining_today(store, AutopilotSettings()) == AutopilotSettings().daily_apply_limit


def test_eligible_job_is_filled(store, library, tmp_path, monkeypatch):
    job_id = add(store, "lever", "acme:1", approve=True)
    bank = AnswerBank(tmp_path / ANSWERS_FILE)
    bank.set(US, "Yes", ["Yes", "No"])
    ctx = FakeCtx([field(0, "Full name"), *yes_no(1, US)])
    stats, _ = run_apply(store, library, ctx, FakeFeeds({"acme:1"}), tmp_path, monkeypatch,
                         bank=bank)  # fmt: skip
    assert (stats.filled, stats.not_eligible, stats.skipped) == (1, 0, 0)
    assert ctx.pages[0].values['[data-jobbot="0"]'] == "Test Person"
    assert store.get(job_id)["status"] == "approved"  # filled; waits (auto_submit is off)


# --------------------------------------------------------------------------- CLI


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    s = Settings(data_dir=tmp_path, config_dir=tmp_path / "config")
    monkeypatch.setattr(cli, "load_settings", lambda: s)
    monkeypatch.setattr(cli, "console", Console(width=400, color_system=None))
    return s


def test_cli_sweep_and_undo(settings, monkeypatch):
    with JobStore(settings.data_dir / "jobs.db") as store:
        job_id = add(store, "lever", "acme:1")
    monkeypatch.setattr(cli, "Feeds", lambda delay_s: FakeFeeds())
    out = CliRunner().invoke(cli.app, ["auto", "sweep"])
    assert out.exit_code == 0, out.output
    assert "1 closed of 1 checked" in out.output
    out = CliRunner().invoke(cli.app, ["auto", "undo", str(job_id)])
    assert out.exit_code == 0, out.output
    assert "back in the review queue" in out.output
    with JobStore(settings.data_dir / "jobs.db") as store:
        assert store.get(job_id)["status"] == "pending_review"
