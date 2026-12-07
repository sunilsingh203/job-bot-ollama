"""The review page, run in-process with Streamlit's AppTest (no server, browser or network)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from jobbot.db import JobStore
from jobbot.models import Decision, Job

TIMEOUT_S = 60  # the first run imports Streamlit and pandas

RESUMES_YAML = """
role_tracks:
  sde: Software development
  java: Java backend
  devops: Cloud / DevOps
resumes:
  - id: software_dev
    file: software_dev.pdf
    roles: [sde, java]
  - id: devops_cloud
    file: devops_cloud.pdf
    roles: [devops]
"""


def page(db_path: str, resumes_dir: str, list_limit: int) -> None:
    # Runs as its own script inside AppTest, so it imports what it needs.
    from pathlib import Path

    from jobbot.dashboard.app import render

    render(Path(db_path), Path(resumes_dir), list_limit=list_limit)


@pytest.fixture
def resumes_dir(tmp_path) -> Path:
    folder = tmp_path / "resumes"
    folder.mkdir()
    (folder / "resumes.yaml").write_text(RESUMES_YAML, encoding="utf-8")
    for name in ("software_dev.pdf", "devops_cloud.pdf"):
        (folder / name).write_bytes(b"%PDF-1.4 dummy")
    return folder


@pytest.fixture
def db_path(tmp_path) -> Path:
    return tmp_path / "data" / "jobs.db"


def add_job(
    db_path: Path,
    jk: str,
    status: str = "pending_review",
    *,
    score: int = 80,
    resume: str | None = "software_dev",
    track: str = "java",
    title: str | None = None,
    description: str | None = None,
    reason: str = "Good fit",
    url: str | None = None,
) -> int:
    with JobStore(db_path) as store:
        store.upsert_listing(
            Job(
                title=title or f"Developer {jk}",
                company=f"Company {jk}",
                location="Pune",
                description="",
                platform="indeed",
                job_key=jk,
                easy_apply=status != "manual",
                remote=False,
                url=url or f"https://in.indeed.com/viewjob?jk={jk}",
            ),
            snippet=None,
            search_name="s",
        )
        job_id = store.get_by_key("indeed", jk)["id"]
        store.set_description(job_id, description or f"JD for {jk}")
        if status == "new":
            return job_id
        if status == "failed":
            store.mark_failed(job_id, f"bad json for {jk}")
            return job_id
        apply = status not in ("skipped", "filtered_out")
        store.save_decision(
            job_id,
            Decision(
                decision="apply" if apply else "skip",
                stage="filter" if status == "filtered_out" else "llm",
                reason=reason if apply else f"skip reason {jk}",
                resume_id=resume if apply else None,
                role_track=track,
                score=score,
            ),
        )
    return job_id


def app(db_path: Path, resumes_dir: Path, list_limit: int = 200) -> AppTest:
    at = AppTest.from_function(
        page,
        kwargs={"db_path": str(db_path), "resumes_dir": str(resumes_dir), "list_limit": list_limit},
        default_timeout=TIMEOUT_S,
    )
    at.run()
    assert not at.exception, at.exception
    return at


def plain(text: str) -> str:
    """Undo md_escape, for checking messages shown in alert boxes."""
    return re.sub(r"\\(.)", r"\1", text)


def flash(at: AppTest) -> list[str]:
    return [plain(e.value) for e in (*at.success, *at.error)]


def texts(at: AppTest) -> list[str]:
    return [t.value for t in at.text]


def status_of(db_path: Path, job_id: int) -> str:
    with JobStore(db_path) as store:
        return store.get(job_id)["status"]


def click(at: AppTest, key: str) -> AppTest:
    at.button(key=key).click().run()
    assert not at.exception, at.exception
    return at


# ------------------------------------------------------------------ AC-1, AC-11


def test_queue_lists_pending_in_score_order_with_fields(db_path, resumes_dir):
    low = add_job(db_path, "low", score=65)
    high = add_job(db_path, "high", score=95, reason="Strong Java match")
    add_job(db_path, "man", "manual")
    add_job(db_path, "skp", "skipped")
    at = app(db_path, resumes_dir)

    selects = [c for c in at.checkbox if c.key and c.key.startswith("sel-")]
    assert [c.key for c in selects] == [f"sel-{high}", f"sel-{low}"]
    assert plain(selects[0].label) == f"#{high} Developer high @ Company high"
    shown = texts(at)
    assert "Pune | Easily apply: yes | remote: no" in shown
    assert "Score: 95 | resume: software_dev | role track: java" in shown
    assert "Reason: Strong Java match" in shown
    assert "JD for high" in shown  # inside the collapsed "Description" expander
    assert [e.label for e in at.expander].count("Description") == 2
    links = [b.proto.url for b in at.get("link_button")]
    assert "https://in.indeed.com/viewjob?jk=high" in links
    assert at.selectbox(key=f"resume-{high}").value == "software_dev"


def test_header_counts_match_store(db_path, resumes_dir):
    for i, status in enumerate(["pending_review", "pending_review", "manual", "skipped", "new"]):
        add_job(db_path, f"j{i}", status)
    at = app(db_path, resumes_dir)
    with JobStore(db_path) as store:
        counts = store.counts()
    assert counts == {"pending_review": 2, "manual": 1, "skipped": 1, "new": 1}
    assert "5 jobs | pending_review: 2 | manual: 1 | new: 1 | skipped: 1" in texts(at)
    assert [t.label for t in at.tabs] == [
        "Review (2)",
        "Manual (1)",
        "History",
        "Skipped / filtered / failed (1)",
    ]


# ------------------------------------------------------------------ AC-2, AC-3, AC-4 (UI side)


def test_approve_button(db_path, resumes_dir):
    job_id = add_job(db_path, "a")
    at = click(app(db_path, resumes_dir), f"approve-{job_id}")
    assert status_of(db_path, job_id) == "approved"
    assert flash(at) == [f"Approved job #{job_id} with resume software_dev."]
    assert not [c for c in at.checkbox if c.key == f"sel-{job_id}"]  # left the queue
    assert "Review (0)" in [t.label for t in at.tabs]


def test_reject_button_with_note(db_path, resumes_dir):
    job_id = add_job(db_path, "a")
    at = app(db_path, resumes_dir)
    at.text_input(key=f"note-{job_id}").input("needs Go")
    click(at, f"reject-{job_id}")
    with JobStore(db_path) as store:
        row = store.get(job_id)
        [event] = store.history()
    assert row["status"] == "rejected" and row["review_note"] == "needs Go"
    assert event["note"] == "needs Go"
    assert flash(at) == [f"Rejected job #{job_id}."]


def test_approve_with_other_resume_and_save_resume(db_path, resumes_dir):
    a = add_job(db_path, "a")
    b = add_job(db_path, "b")
    at = app(db_path, resumes_dir)
    labels = at.selectbox(key=f"resume-{a}").options
    assert labels == ["software_dev", "devops_cloud (doesn't serve java)"]  # every resume (Q-5)

    at.selectbox(key=f"resume-{b}").select("devops_cloud")
    click(at, f"resume-save-{b}")
    at.selectbox(key=f"resume-{a}").select("devops_cloud")
    click(at, f"approve-{a}")
    with JobStore(db_path) as store:
        ra, rb = store.get(a), store.get(b)
    assert ra["status"] == "approved" and ra["review_resume_id"] == "devops_cloud"
    assert ra["resume_id"] == "software_dev"  # the bot's choice is kept
    assert rb["status"] == "pending_review" and rb["review_resume_id"] == "devops_cloud"
    assert "Resume 'devops_cloud' doesn't serve the 'java' track." in [
        plain(w.value) for w in at.warning
    ]


# ------------------------------------------------------------------ AC-5


def test_bulk_approve_reports_refused(db_path, resumes_dir):
    ids = [add_job(db_path, k, score=90 - i) for i, k in enumerate("abc")]
    at = app(db_path, resumes_dir)
    at.checkbox(key="select-all").check().run()
    assert all(at.checkbox(key=f"sel-{i}").value for i in ids)
    with JobStore(db_path) as store:  # rejected in another tab after the page loaded
        store.reject(ids[1])
    click(at, "bulk-approve")
    assert [status_of(db_path, i) for i in ids] == ["approved", "rejected", "approved"]
    assert flash(at) == [
        f"approved 2, refused 1: job #{ids[1]} is now `rejected`; can't approve it"
    ]


def test_bulk_reject_with_note_and_nothing_selected(db_path, resumes_dir):
    a, b = add_job(db_path, "a"), add_job(db_path, "b")
    at = click(app(db_path, resumes_dir), "bulk-reject")
    assert flash(at) == ["Select at least one job first."]
    at.checkbox(key=f"sel-{a}").check()
    at.text_input(key="bulk-note").input("not now")
    click(at, "bulk-reject")
    assert status_of(db_path, a) == "rejected" and status_of(db_path, b) == "pending_review"
    assert flash(at) == ["rejected 1, refused 0"]


# ------------------------------------------------------------------ AC-6 (UI), AC-8, AC-9


def test_history_tab_lists_events_newest_first_and_undo(db_path, resumes_dir):
    a, b = add_job(db_path, "a"), add_job(db_path, "b")
    with JobStore(db_path) as store:
        store.approve(a, known_resume_ids=None)
        store.reject(b, note="far")
    at = app(db_path, resumes_dir)
    frame = at.dataframe[0].value
    assert list(frame["job"]) == [b, a]
    assert list(frame["action"]) == ["reject", "approve"]
    assert list(frame["change"]) == ["pending_review -> rejected", "pending_review -> approved"]
    assert list(frame["resume"]) == ["software_dev", "software_dev"]
    assert list(frame["note"]) == ["far", ""]
    assert all(frame["time"])

    click(at, f"undo-{a}")
    assert status_of(db_path, a) == "pending_review"
    assert flash(at) == [f"Job #{a} is back in the review queue."]
    assert list(at.dataframe[0].value["action"])[0] == "undo"


def test_manual_tab_mark_applied_and_undo(db_path, resumes_dir):
    job_id = add_job(db_path, "m", "manual")
    at = app(db_path, resumes_dir)
    assert f"#{job_id} Developer m @ Company m | Pune" in texts(at)
    assert "Resume: software_dev" in texts(at)
    assert "https://in.indeed.com/viewjob?jk=m" in [b.proto.url for b in at.get("link_button")]

    click(at, f"applied-{job_id}")
    assert status_of(db_path, job_id) == "applied"
    assert flash(at) == [f"Job #{job_id} marked as applied (by hand)."]
    click(at, f"undo-applied-{job_id}")
    assert status_of(db_path, job_id) == "manual"
    with JobStore(db_path) as store:
        assert [e["action"] for e in store.history()] == ["undo_applied", "mark_applied"]


# ------------------------------------------------------------------ AC-10


def test_skipped_tab_lists_reason_and_error_and_has_no_buttons(db_path, resumes_dir):
    add_job(db_path, "s", "skipped")
    add_job(db_path, "f", "filtered_out")
    add_job(db_path, "x", "failed")
    at = app(db_path, resumes_dir)
    tab = at.tabs[3]
    frame = tab.dataframe[0].value
    assert set(frame["status"]) == {"skipped", "filtered_out", "failed"}
    reasons = dict(zip(frame["status"], frame["reason / error"], strict=True))
    assert reasons == {
        "skipped": "skip reason s",
        "filtered_out": "skip reason f",
        "failed": "bad json for x",
    }
    assert len(tab.button) == 0 and len(tab.checkbox) == 0 and len(tab.selectbox) == 0


# ------------------------------------------------------------------ AC-15


def test_description_and_reason_rendered_as_plain_text(db_path, resumes_dir):
    nasty = "![x](http://evil/x.png) [click](http://evil) <script>alert(1)</script>"
    job_id = add_job(
        db_path,
        "a",
        title="Dev [click](http://evil)",
        description=f"About us {nasty}",
        reason=f"Because {nasty}",
        url="http://evil.example/job",
    )
    at = app(db_path, resumes_dir)
    shown = texts(at)
    assert f"About us {nasty}" in shown
    assert f"Reason: Because {nasty}" in shown
    # nothing untrusted reaches an element that renders Markdown
    rendered = (*at.markdown, *at.caption, *at.success, *at.error, *at.warning, *at.info)
    for element in rendered:
        assert "](http://evil" not in element.value and "<script>" not in element.value
    assert all(e.label == "Description" for e in at.expander)
    label = at.checkbox(key=f"sel-{job_id}").label
    assert "](" not in label and plain(label) == f"#{job_id} Dev [click](http://evil) @ Company a"
    assert len(at.get("link_button")) == 0  # not an https Indeed URL: no link
    assert any("http://evil.example/job" in t and "not clickable" in t for t in shown)


# ------------------------------------------------------------------ AC-16 and error paths


def test_no_db_shows_empty_state_and_creates_no_file(db_path, resumes_dir):
    at = app(db_path, resumes_dir)
    assert "No jobs yet." in texts(at)
    assert [plain(i.value) for i in at.info] == [
        "No jobs yet: run `jobbot scan`, then `jobbot decide`."
    ]
    assert not db_path.exists() and not db_path.parent.exists()


def test_missing_resumes_yaml_disables_change_and_approve_works(db_path, tmp_path):
    job_id = add_job(db_path, "a")
    at = app(db_path, tmp_path / "no_resumes")
    assert any("Change resume is off" in plain(w.value) for w in at.warning)
    assert at.selectbox(key=f"resume-{job_id}").disabled
    assert at.button(key=f"resume-save-{job_id}").disabled
    click(at, f"approve-{job_id}")
    assert status_of(db_path, job_id) == "approved"


def test_bot_resume_missing_shows_warning(db_path, resumes_dir):
    job_id = add_job(db_path, "a", resume="old_resume")
    at = app(db_path, resumes_dir)
    assert "Resume 'old_resume' is not in the library; pick another." in [
        plain(w.value) for w in at.warning
    ]
    assert at.selectbox(key=f"resume-{job_id}").value is None  # must pick one
    click(at, f"approve-{job_id}")
    assert status_of(db_path, job_id) == "pending_review"
    assert "'old_resume' is not in the library; pick another" in flash(at)[0]


def test_stale_status_action_shows_refusal(db_path, resumes_dir):
    job_id = add_job(db_path, "a")
    at = app(db_path, resumes_dir)
    with JobStore(db_path) as store:  # undone / reviewed in another tab meanwhile
        store.reject(job_id)
    click(at, f"approve-{job_id}")
    assert status_of(db_path, job_id) == "rejected"
    [message] = flash(at)
    assert message.startswith(f"job #{job_id} is now `rejected`; can't approve it.")
    assert "Nothing changed" in message


def test_db_busy_shows_message(db_path, resumes_dir, monkeypatch):
    job_id = add_job(db_path, "a")
    at = app(db_path, resumes_dir)

    def locked(self, *args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(JobStore, "approve", locked)
    click(at, f"approve-{job_id}")
    assert flash(at) == ["Database busy (a scan or decide may be running); try again."]
    assert status_of(db_path, job_id) == "pending_review"


def test_other_operational_errors_are_not_hidden(db_path, resumes_dir, monkeypatch):
    job_id = add_job(db_path, "a")
    at = app(db_path, resumes_dir)

    def broken(self, *args, **kwargs):
        raise sqlite3.OperationalError("no such table: jobs")

    monkeypatch.setattr(JobStore, "approve", broken)
    at.button(key=f"approve-{job_id}").click().run()
    assert at.exception  # shown as an error, not as "database busy"


def test_list_limit_shows_first_rows_only(db_path, resumes_dir):
    for i in range(3):
        add_job(db_path, f"j{i}", score=90 - i)
    at = app(db_path, resumes_dir, list_limit=2)
    assert len([c for c in at.checkbox if c.key and c.key.startswith("sel-")]) == 2
    assert "Showing the first 2 of 3." in texts(at)
    assert at.tabs[0].label == "Review (3)"


def test_page_render_db_busy_shows_message(db_path, resumes_dir, monkeypatch):
    """Review F-4: a lock while the page reads shows "database busy", not a traceback."""
    add_job(db_path, "a")

    def locked(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(JobStore, "counts", locked)
    at = app(db_path, resumes_dir)  # asserts no exception
    assert [plain(e.value) for e in at.error] == [
        "Database busy (a scan or decide may be running); try again."
    ]


def test_bulk_approve_with_note(db_path, resumes_dir):
    """Review F-6: the bulk note is stored on bulk approve too."""
    a = add_job(db_path, "a")
    at = app(db_path, resumes_dir)
    at.checkbox(key=f"sel-{a}").check()
    at.text_input(key="bulk-note").input("batch ok")
    click(at, "bulk-approve")
    with JobStore(db_path) as store:
        row = store.get(a)
    assert row["status"] == "approved" and row["review_note"] == "batch ok"


def page_with_profile(db_path: str, resumes_dir: str, profile_path: str) -> None:
    from pathlib import Path

    from jobbot.dashboard.app import render

    render(Path(db_path), Path(resumes_dir), list_limit=200, profile_path=Path(profile_path))


def test_manual_tab_shows_resume_path_and_answers_to_copy(db_path, resumes_dir, tmp_path):
    add_job(db_path, "m1", "manual")
    profile = tmp_path / "profile.yaml"
    profile.write_text(
        "name: Test Person\ntotal_experience_years: 0.8\nemail: test@example.com\n"
        "notice_period_days: 30\ncustom_answers:\n  - match: relative\n    answer: 'No'\n",
        encoding="utf-8",
    )
    at = AppTest.from_function(
        page_with_profile,
        kwargs={"db_path": str(db_path), "resumes_dir": str(resumes_dir),
                "profile_path": str(profile)},
        default_timeout=TIMEOUT_S,
    )  # fmt: skip
    at.run()
    assert not at.exception, at.exception
    codes = [c.value for c in at.code]
    assert "test@example.com" in codes and "30 days" in codes and "No" in codes
    assert any(c.endswith(".pdf") for c in codes)  # the resume file to upload
    assert any(e.label.startswith("Answers to copy") for e in at.expander)


def test_ready_answers_only_profile_facts():
    from jobbot.config import Profile
    from jobbot.dashboard.view import ready_answers

    p = Profile.model_validate({"name": "Test Person", "total_experience_years": 1})
    got = dict(ready_answers(p))
    assert got["Full name"] == "Test Person" and got["First name"] == "Test"
    assert "Email" not in got and "Willing to relocate" not in got  # not set: not shown
