"""JobStore review transitions (review-dashboard spec sections 4, 6, 8). tmp_path DBs only."""

from __future__ import annotations

import sqlite3

import pytest

import jobbot.db as db
from jobbot.db import (
    REVIEW_NOTE_MAX_CHARS,
    REVIEW_TRANSITIONS,
    JobStore,
    ReviewError,
    effective_resume,
)
from jobbot.models import Decision, Job
from jobbot.pipeline import decide_pending

LIBRARY = {"software_dev", "devops_cloud"}

# Every status a job can have (db.py lifecycle), for the refused-transition matrix.
ALL_STATUSES = (
    "new",
    "filtered_out",
    "skipped",
    "pending_review",
    "manual",
    "duplicate",
    "failed",
    "approved",
    "rejected",
    "filling",
    "ready_to_submit",
    "applied",
)


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def listing(jk: str, easy: bool = True) -> Job:
    return Job(
        title=f"Java Developer {jk}",
        company="Acme",
        location="Pune",
        description="",
        platform="indeed",
        job_key=jk,
        easy_apply=easy,
        url=f"https://in.indeed.com/viewjob?jk={jk}",
    )


def make_job(
    store: JobStore,
    jk: str,
    status: str = "pending_review",
    *,
    resume: str | None = "software_dev",
    score: int = 80,
) -> int:
    """A decided job. Statuses the store can't reach yet (filling, ...) are set directly."""
    store.upsert_listing(listing(jk, easy=status != "manual"), snippet=None, search_name="s")
    job_id = store.get_by_key("indeed", jk)["id"]
    store.set_description(job_id, f"JD for {jk}")
    if status == "new":
        return job_id
    decision = Decision(decision="apply", stage="llm", reason="fits", resume_id=resume, score=score)
    store.save_decision(job_id, decision)
    if status not in ("pending_review", "manual"):
        store.conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
        store.conn.commit()
    return job_id


def events(store: JobStore, job_id: int | None = None) -> list[sqlite3.Row]:
    if job_id is None:
        return list(store.conn.execute("SELECT * FROM job_events ORDER BY id"))
    return list(
        store.conn.execute("SELECT * FROM job_events WHERE job_id = ? ORDER BY id", (job_id,))
    )


def snapshot(store: JobStore, job_id: int) -> tuple:
    return tuple(store.get(job_id)), [tuple(e) for e in events(store)]


# ------------------------------------------------------------------ reads


def test_list_statuses_order(store):
    low = make_job(store, "low", score=61)
    high = make_job(store, "high", score=95)
    mid_old = make_job(store, "mid_old", score=80)
    mid_new = make_job(store, "mid_new", score=80)
    store.conn.execute(
        "UPDATE jobs SET decided_at = '2026-01-01T00:00:00' WHERE id = ?", (mid_old,)
    )
    store.conn.commit()
    make_job(store, "manual", "manual")
    make_job(store, "skipped", "skipped")
    rows = store.list_statuses(["pending_review"])
    assert [r["id"] for r in rows] == [high, mid_new, mid_old, low]
    assert store.list_statuses(["pending_review"], limit=2)[1]["id"] == mid_new
    assert store.list_statuses([]) == []
    both = {r["status"] for r in store.list_statuses(["manual", "skipped"])}
    assert both == {"manual", "skipped"}


def test_history_newest_first(store):
    a = make_job(store, "a")
    b = make_job(store, "b")
    store.approve(a, known_resume_ids=LIBRARY)
    store.reject(b, note="too far")
    store.undo_review(a)
    rows = store.history()
    assert [(r["job_id"], r["action"]) for r in rows] == [
        (a, "undo"),
        (b, "reject"),
        (a, "approve"),
    ]
    assert rows[1]["title"] == "Java Developer b" and rows[1]["company"] == "Acme"
    assert rows[1]["note"] == "too far"
    assert len(store.history(limit=1)) == 1


def test_reviewed_lists_approved_and_rejected_newest_first(store):
    a, b, c = (make_job(store, k) for k in "abc")
    store.approve(a, known_resume_ids=LIBRARY)
    store.reject(b)
    store.conn.execute("UPDATE jobs SET reviewed_at = '2026-01-01T00:00:00' WHERE id = ?", (a,))
    store.conn.commit()
    assert [r["id"] for r in store.reviewed()] == [b, a]
    assert c not in [r["id"] for r in store.reviewed()]


# ------------------------------------------------------------------ approve / reject


def test_approve_sets_status_time_and_event(store):
    job_id = make_job(store, "a")
    row = store.approve(job_id, known_resume_ids=LIBRARY)
    assert row["status"] == "approved"
    assert row["reviewed_at"] is not None
    assert row["review_resume_id"] is None  # the bot's resume, no override
    assert effective_resume(row) == "software_dev"
    [event] = events(store, job_id)
    assert (event["action"], event["from_status"], event["to_status"]) == (
        "approve",
        "pending_review",
        "approved",
    )
    assert event["resume_id"] == "software_dev"
    assert event["created_at"] == row["reviewed_at"]


def test_reject_with_note(store):
    job_id = make_job(store, "a")
    row = store.reject(job_id, note="  needs Go  ")
    assert row["status"] == "rejected"
    assert row["review_note"] == "needs Go"
    assert row["reviewed_at"] is not None
    [event] = events(store, job_id)
    assert (event["action"], event["to_status"], event["note"]) == (
        "reject",
        "rejected",
        "needs Go",
    )
    assert event["resume_id"] == "software_dev"


def test_note_trimmed_empty_none_too_long_refused(store):
    a, b, c = (make_job(store, k) for k in "abc")
    assert store.approve(a, note="   ", known_resume_ids=LIBRARY)["review_note"] is None
    exact = "x" * REVIEW_NOTE_MAX_CHARS
    assert store.reject(b, note=f" {exact} ")["review_note"] == exact
    before = snapshot(store, c)
    with pytest.raises(ReviewError, match="limit is 500"):
        store.reject(c, note="x" * (REVIEW_NOTE_MAX_CHARS + 1))
    assert snapshot(store, c) == before


def test_approve_with_override_keeps_bot_choice(store):
    job_id = make_job(store, "a")
    bot_before = store.get(job_id)
    row = store.approve(job_id, resume_id="devops_cloud", known_resume_ids=LIBRARY)
    assert row["review_resume_id"] == "devops_cloud"
    assert effective_resume(row) == "devops_cloud"
    for column in ("resume_id", "decision", "score", "reason", "decision_json", "decided_at"):
        assert row[column] == bot_before[column]
    assert events(store, job_id)[0]["resume_id"] == "devops_cloud"


def test_approve_choosing_the_bot_resume_clears_override(store):
    job_id = make_job(store, "a")
    store.change_resume(job_id, "devops_cloud", known_resume_ids=LIBRARY)
    row = store.approve(job_id, resume_id="software_dev", known_resume_ids=LIBRARY)
    assert row["review_resume_id"] is None
    assert effective_resume(row) == "software_dev"


def test_override_not_in_library_refused(store):
    job_id = make_job(store, "a")
    before = snapshot(store, job_id)
    with pytest.raises(ReviewError, match="'nope' is not in the library"):
        store.approve(job_id, resume_id="nope", known_resume_ids=LIBRARY)
    with pytest.raises(ReviewError, match="'nope' is not in the library"):
        store.change_resume(job_id, "nope", known_resume_ids=LIBRARY)
    assert snapshot(store, job_id) == before


def test_override_without_library_refused(store):
    job_id = make_job(store, "a")
    before = snapshot(store, job_id)
    with pytest.raises(ReviewError, match="couldn't be loaded"):
        store.approve(job_id, resume_id="devops_cloud", known_resume_ids=None)
    with pytest.raises(ReviewError, match="couldn't be loaded"):
        store.change_resume(job_id, "devops_cloud", known_resume_ids=None)
    assert snapshot(store, job_id) == before


def test_approve_without_library_uses_bot_resume(store):
    job_id = make_job(store, "a")
    row = store.approve(job_id, known_resume_ids=None)
    assert row["status"] == "approved"
    assert events(store, job_id)[0]["resume_id"] == "software_dev"


def test_change_resume_without_approving(store):
    job_id = make_job(store, "a")
    row = store.change_resume(job_id, "devops_cloud", known_resume_ids=LIBRARY)
    assert row["status"] == "pending_review"
    assert row["review_resume_id"] == "devops_cloud" and row["resume_id"] == "software_dev"
    [event] = events(store, job_id)
    assert (event["action"], event["from_status"], event["to_status"], event["resume_id"]) == (
        "change_resume",
        "pending_review",
        "pending_review",
        "devops_cloud",
    )
    # approving afterwards keeps the override as the effective resume
    approved = store.approve(job_id, known_resume_ids=LIBRARY)
    assert effective_resume(approved) == "devops_cloud"
    assert events(store, job_id)[-1]["resume_id"] == "devops_cloud"


def test_approve_refused_when_bot_resume_not_in_library(store):
    gone = make_job(store, "gone", resume="old_resume")
    none = make_job(store, "none", resume=None)
    before = snapshot(store, gone)
    with pytest.raises(ReviewError, match="'old_resume' is not in the library; pick another"):
        store.approve(gone, known_resume_ids=LIBRARY)
    with pytest.raises(ReviewError, match="has no resume"):
        store.approve(none, known_resume_ids=LIBRARY)
    assert snapshot(store, gone) == before
    # picking a valid resume makes it approvable
    assert store.approve(gone, resume_id="software_dev", known_resume_ids=LIBRARY)["status"] == (
        "approved"
    )


# ------------------------------------------------------------------ bulk


def test_approve_many_partial(store):
    a, b, c = (make_job(store, k) for k in "abc")
    store.reject(b)
    result = store.approve_many([a, b, c], known_resume_ids=LIBRARY)
    assert result.done == [a, c]
    assert result.refused == {b: f"job #{b} is now `rejected`; can't approve it"}
    assert {store.get(i)["status"] for i in (a, c)} == {"approved"}
    assert store.get(b)["status"] == "rejected"
    assert [(e["job_id"], e["action"]) for e in events(store)] == [
        (b, "reject"),
        (a, "approve"),
        (c, "approve"),
    ]


def test_approve_many_with_note(store):
    """Review F-6: bulk approve takes the optional note too (Q-2)."""
    a, b = make_job(store, "a"), make_job(store, "b")
    result = store.approve_many([a, b], note="  batch ok  ", known_resume_ids=LIBRARY)
    assert result.done == [a, b]
    assert all(store.get(i)["review_note"] == "batch ok" for i in (a, b))
    assert [e["note"] for e in events(store)] == ["batch ok", "batch ok"]


def test_reject_many_partial(store):
    a, b = make_job(store, "a"), make_job(store, "b")
    missing = 999
    result = store.reject_many([a, missing, b], note="bulk")
    assert result.done == [a, b]
    assert result.refused == {missing: f"job #{missing} not found"}
    assert all(store.get(i)["review_note"] == "bulk" for i in (a, b))
    assert len(events(store)) == 2


# ------------------------------------------------------------------ undo


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_undo_returns_to_queue_clears_fields_keeps_history(store, action):
    job_id = make_job(store, "a")
    if action == "approve":
        store.approve(job_id, resume_id="devops_cloud", note="ok", known_resume_ids=LIBRARY)
    else:
        store.change_resume(job_id, "devops_cloud", known_resume_ids=LIBRARY)
        store.reject(job_id, note="no")
    row = store.undo_review(job_id)
    assert row["status"] == "pending_review"
    assert row["review_resume_id"] is None
    assert row["review_note"] is None
    assert row["reviewed_at"] is None
    assert row["resume_id"] == "software_dev"
    history = events(store, job_id)
    assert history[-1]["action"] == "undo"
    assert history[-1]["from_status"] == ("approved" if action == "approve" else "rejected")
    assert history[-1]["to_status"] == "pending_review"
    assert history[-1]["resume_id"] == "software_dev"
    assert len(history) == (2 if action == "approve" else 3)  # earlier entries kept


# ------------------------------------------------------------------ manual


def test_mark_applied_and_undo_applied(store):
    job_id = make_job(store, "m", "manual")
    row = store.mark_applied(job_id, note="applied on careers page")
    assert row["status"] == "applied"
    assert [r["id"] for r in store.hand_applied()] == [job_id]
    row = store.undo_applied(job_id)
    assert row["status"] == "manual"
    assert store.hand_applied() == []
    history = events(store, job_id)
    assert [(e["action"], e["from_status"], e["to_status"]) for e in history] == [
        ("mark_applied", "manual", "applied"),
        ("undo_applied", "applied", "manual"),
    ]
    assert history[0]["note"] == "applied on careers page"
    assert history[0]["resume_id"] == "software_dev"


def test_undo_applied_refused_unless_latest_event_is_mark_applied(store):
    # `applied` set by something else (the future form filler): no mark_applied event.
    filler = make_job(store, "f", "applied")
    before = snapshot(store, filler)
    with pytest.raises(ReviewError, match="not marked applied by hand"):
        store.undo_applied(filler)
    assert snapshot(store, filler) == before
    assert store.hand_applied() == []

    # marked by hand, but a later event (simulated filler step) is now the latest one
    hand = make_job(store, "h", "manual")
    store.mark_applied(hand)
    store.conn.execute(
        "INSERT INTO job_events (job_id, action, from_status, to_status, created_at) "
        "VALUES (?, 'filler_step', 'applied', 'applied', 't')",
        (hand,),
    )
    store.conn.commit()
    with pytest.raises(ReviewError, match="not marked applied by hand"):
        store.undo_applied(hand)
    assert store.get(hand)["status"] == "applied"


# ------------------------------------------------------------------ refused transitions (AC-7)


def _refused_cases() -> list[tuple[str, str]]:
    cases = []
    for action, (allowed, _) in REVIEW_TRANSITIONS.items():
        for status in ALL_STATUSES:
            if status not in allowed:
                cases.append((action, status))
    return cases


def _call(store: JobStore, action: str, job_id: int) -> None:
    calls = {
        "approve": lambda: store.approve(job_id, known_resume_ids=LIBRARY),
        "reject": lambda: store.reject(job_id),
        "change_resume": lambda: store.change_resume(
            job_id, "devops_cloud", known_resume_ids=LIBRARY
        ),
        "undo": lambda: store.undo_review(job_id),
        "mark_applied": lambda: store.mark_applied(job_id),
        "undo_applied": lambda: store.undo_applied(job_id),
        "bot_filled": lambda: store.record_filled(job_id, "filled 5"),
        "bot_applied": lambda: store.record_applied(job_id),
        "undo_bot_applied": lambda: store.undo_bot_applied(job_id),
        "bot_skipped": lambda: store.record_skipped(job_id, "closed: gone"),
        "undo_bot_skipped": lambda: store.undo_bot_skipped(job_id),
    }
    calls[action]()


def test_refused_cases_cover_filler_statuses():
    cases = _refused_cases()
    assert ("undo", "filling") in cases and ("undo", "ready_to_submit") in cases
    assert ("approve", "skipped") in cases and ("mark_applied", "pending_review") in cases
    assert ("undo", "new") in cases
    assert set(REVIEW_TRANSITIONS) == {a for a, _ in cases}


@pytest.mark.parametrize(("action", "status"), _refused_cases())
def test_refused_transitions_change_nothing(store, action, status):
    job_id = make_job(store, "a", status)
    before = snapshot(store, job_id)
    with pytest.raises(ReviewError) as info:
        _call(store, action, job_id)
    assert info.value.job_id == job_id
    assert info.value.status == status
    assert f"is now `{status}`" in str(info.value)
    assert snapshot(store, job_id) == before


@pytest.mark.parametrize("action", sorted(REVIEW_TRANSITIONS))
def test_unknown_job_refused(store, action):
    with pytest.raises(ReviewError, match="job #42 not found") as info:
        _call(store, action, 42)
    assert info.value.status is None
    assert events(store) == []


# ------------------------------------------------------------------ CLI next to the dashboard


def test_rescan_and_decide_leave_review_untouched(store):
    job_id = make_job(store, "a")
    store.approve(job_id, resume_id="devops_cloud", note="go", known_resume_ids=LIBRARY)
    before = tuple(store.get(job_id))

    assert store.upsert_listing(listing("a"), snippet=None, search_name="s") is False
    assert not store.needs_description("indeed", "a")

    class Untouched:
        def decide(self, job):  # pragma: no cover - must never be called
            raise AssertionError("an approved job was sent to the LLM")

    stats = decide_pending(store, Untouched())
    assert stats.decided == 0
    after = store.get(job_id)
    columns = after.keys()
    for column in columns:
        if column != "updated_at":  # the re-scan refreshes listing metadata only
            assert after[column] == before[columns.index(column)], column
    assert after["status"] == "approved"


# ------------------------------------------------------------------ locking (BR-12)


def test_busy_timeout_is_named_constant(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "BUSY_TIMEOUT_S", 0.25)
    with JobStore(tmp_path / "jobs.db") as store:
        assert store.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 250


def test_busy_db_raises_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "BUSY_TIMEOUT_S", 0.1)
    path = tmp_path / "jobs.db"
    with JobStore(path) as store:
        job_id = make_job(store, "a")
        before = snapshot(store, job_id)
        other = sqlite3.connect(path)
        other.execute("BEGIN IMMEDIATE")  # a scan / decide holding the write lock
        try:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                store.approve(job_id, known_resume_ids=LIBRARY)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                store.approve_many([job_id], known_resume_ids=LIBRARY)
        finally:
            other.rollback()
            other.close()
        assert not store.conn.in_transaction
        assert snapshot(store, job_id) == before
        assert store.approve(job_id, known_resume_ids=LIBRARY)["status"] == "approved"
