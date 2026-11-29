import pytest

from jobbot.db import JobStore, ReviewError, row_to_job, status_for
from jobbot.llm.client import LLMError, LLMUnavailable
from jobbot.models import Decision, Job
from jobbot.pipeline import NOT_SAVED, decide_pending


def listing(jk: str, easy: bool = True, title: str = "Java Developer") -> Job:
    return Job(
        title=title,
        company="Acme",
        location="Pune",
        description="",
        platform="indeed",
        job_key=jk,
        easy_apply=easy,
        url=f"https://in.indeed.com/viewjob?jk={jk}",
    )


@pytest.fixture
def store(tmp_path):
    with JobStore(tmp_path / "jobs.db") as s:
        yield s


def test_upsert_is_idempotent(store):
    assert store.upsert_listing(listing("a"), snippet="s", search_name="x") is True
    assert store.upsert_listing(listing("a"), snippet="s", search_name="y") is False
    assert store.counts() == {"new": 1}
    assert store.needs_description("indeed", "a")


def test_upsert_keeps_decision_and_status(store):
    store.upsert_listing(listing("a"), snippet=None, search_name="x")
    row = store.get_by_key("indeed", "a")
    store.set_description(row["id"], "JD text")
    store.save_decision(row["id"], Decision(decision="skip", stage="llm", reason="no"))
    store.upsert_listing(listing("a"), snippet=None, search_name="x")  # seen again later
    row = store.get_by_key("indeed", "a")
    assert row["status"] == "skipped" and row["description"] == "JD text"


def test_duplicate_descriptions(store):
    for jk in ("a", "b"):
        store.upsert_listing(listing(jk), snippet=None, search_name="x")
    a, b = store.get_by_key("indeed", "a"), store.get_by_key("indeed", "b")
    assert store.set_description(a["id"], "Same JD") == "new"
    assert store.set_description(b["id"], "Same JD") == "duplicate"
    assert [r["job_key"] for r in store.to_decide()] == ["a"]


@pytest.mark.parametrize(
    ("decision", "easy", "expected"),
    [
        (Decision(decision="skip", stage="filter", reason="r"), True, "filtered_out"),
        (Decision(decision="skip", stage="llm", reason="r"), True, "skipped"),
        (Decision(decision="apply", stage="llm", reason="r"), True, "pending_review"),
        (Decision(decision="apply", stage="llm", reason="r"), False, "manual"),
        (Decision(decision="apply", stage="llm", reason="r"), None, "manual"),
    ],
)
def test_status_for(decision, easy, expected):
    assert status_for(decision, easy) == expected


def test_row_to_job_roundtrip(store):
    store.upsert_listing(listing("a", easy=False), snippet=None, search_name="x")
    row = store.get_by_key("indeed", "a")
    store.set_description(row["id"], "Full JD")
    job = row_to_job(store.get(row["id"]))
    assert job.description == "Full JD" and job.easy_apply is False and job.job_key == "a"


class FakeMatcher:
    """Stands in for Matcher: returns scripted results per job key."""

    def __init__(self, script):
        self.script = script
        self.calls = []

    def decide(self, job):
        self.calls.append(job.job_key)
        result = self.script[job.job_key]
        if isinstance(result, Exception):
            raise result
        return result


def _seed(store, keys, easy=True):
    for jk in keys:
        store.upsert_listing(listing(jk, easy=easy), snippet=None, search_name="x")
        store.set_description(store.get_by_key("indeed", jk)["id"], f"JD for {jk}")


def test_decide_pending_sets_statuses(store):
    _seed(store, ["a", "b", "c"])
    matcher = FakeMatcher(
        {
            "a": Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80),
            "b": Decision(decision="skip", stage="filter", reason="too senior"),
            "c": LLMError("bad json"),
        }
    )
    stats = decide_pending(store, matcher)
    assert stats.decided == 2 and stats.failed == 1 and stats.aborted is None
    assert store.counts() == {"pending_review": 1, "filtered_out": 1, "failed": 1}
    a = store.get_by_key("indeed", "a")
    assert a["resume_id"] == "r1" and a["score"] == 80

    # failed jobs can be retried
    assert store.reset_failed() == 1
    assert [r["job_key"] for r in store.to_decide()] == ["c"]


def test_decide_pending_aborts_when_llm_unavailable(store):
    _seed(store, ["a", "b"])
    matcher = FakeMatcher({"a": LLMUnavailable("out of memory"), "b": None})
    stats = decide_pending(store, matcher)
    assert stats.aborted == "out of memory"
    assert not stats.timed_out
    assert matcher.calls == ["a"]  # did not keep hammering the LLM
    assert store.counts() == {"new": 2}  # untouched, will be retried next run


def test_decide_pending_stops_on_timeout(store, timeout_error):
    _seed(store, ["a", "b", "c"])
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)
    matcher = FakeMatcher({"a": apply, "b": timeout_error, "c": apply})
    reported = []
    stats = decide_pending(
        store, matcher, on_decision=lambda i, n, job, d, s: reported.append(job.job_key)
    )
    assert matcher.calls == ["a", "b"]  # stopped at the first timeout, no retry
    assert stats.decided == 1 and stats.failed == 0
    assert stats.aborted == str(timeout_error)
    assert stats.timed_out
    assert reported == ["a"]  # no "failed" report for the timed-out job

    # The stop touches no job: a keeps its decision, b and c stay new for the next run.
    assert store.counts() == {"pending_review": 1, "new": 2}
    for jk in ("b", "c"):
        row = store.get_by_key("indeed", jk)
        assert row["error"] is None and row["decision"] is None and row["decided_at"] is None
    assert [r["job_key"] for r in store.to_decide()] == ["b", "c"]


def test_decide_pending_marks_failed_on_client_invalid_json(store, invalid_json_error):
    _seed(store, ["a", "b", "c"])
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)
    matcher = FakeMatcher({"a": apply, "b": invalid_json_error, "c": apply})
    stats = decide_pending(store, matcher)
    assert matcher.calls == ["a", "b", "c"]  # the run continued after the per-job error
    assert stats.decided == 2 and stats.failed == 1 and stats.aborted is None
    assert store.counts() == {"pending_review": 2, "failed": 1}
    b = store.get_by_key("indeed", "b")
    assert b["status"] == "failed" and b["error"] == str(invalid_json_error)[:1000]


def test_jobs_without_description_are_not_decided(store):
    store.upsert_listing(listing("a"), snippet=None, search_name="x")
    assert store.to_decide() == []


# ------------------------------------------------------------------ BR-12 guards (review-dashboard)


def test_save_decision_refuses_non_new_job(store):
    _seed(store, ["a"])
    job_id = store.get_by_key("indeed", "a")["id"]
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)
    assert store.save_decision(job_id, apply) == "pending_review"
    before = tuple(store.get(job_id))
    skip = Decision(decision="skip", stage="llm", reason="changed my mind")
    with pytest.raises(ReviewError, match="is now `pending_review`; not saved") as info:
        store.save_decision(job_id, skip)
    assert info.value.status == "pending_review"
    assert tuple(store.get(job_id)) == before
    with pytest.raises(KeyError):
        store.save_decision(999, skip)


def test_set_description_refuses_when_present(store):
    _seed(store, ["a"])
    job_id = store.get_by_key("indeed", "a")["id"]
    before = tuple(store.get(job_id))
    with pytest.raises(ReviewError, match="already has a description"):
        store.set_description(job_id, "Another JD")
    assert tuple(store.get(job_id)) == before


def test_decide_pending_skips_job_whose_status_changed(store, tmp_path):
    _seed(store, ["a", "b", "c"])
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)
    skip = Decision(decision="skip", stage="llm", reason="other run")

    class OtherRunMeanwhile(FakeMatcher):
        def decide(self, job):
            if job.job_key == "b":  # another process decides b while the LLM is thinking
                with JobStore(store.path) as other:
                    other.save_decision(other.get_by_key("indeed", "b")["id"], skip)
            return super().decide(job)

    matcher = OtherRunMeanwhile({"a": apply, "b": apply, "c": apply})
    reported = []
    stats = decide_pending(
        store, matcher, on_decision=lambda i, n, job, d, s: reported.append((job.job_key, s))
    )
    assert matcher.calls == ["a", "b", "c"]  # skipped b, did not stop
    assert stats.decided == 2 and stats.failed == 0 and stats.aborted is None
    assert stats.by_status == {"pending_review": 2, NOT_SAVED: 1}
    assert reported == [("a", "pending_review"), ("b", NOT_SAVED), ("c", "pending_review")]
    b = store.get_by_key("indeed", "b")
    assert b["status"] == "skipped" and b["reason"] == "other run"  # kept as the other run set it


def test_mark_failed_refuses_non_new_job(store):
    """Review F-3: a slow decide run must not turn a decided/reviewed job into 'failed'."""
    _seed(store, ["a"])
    job_id = store.get_by_key("indeed", "a")["id"]
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)
    store.save_decision(job_id, apply)
    before = tuple(store.get(job_id))
    with pytest.raises(ReviewError, match="is now `pending_review`; not marked failed") as info:
        store.mark_failed(job_id, "bad json")
    assert info.value.status == "pending_review"
    assert tuple(store.get(job_id)) == before
    with pytest.raises(ReviewError, match="is now `None`"):
        store.mark_failed(999, "bad json")


def test_decide_pending_bad_answer_for_job_saved_elsewhere_is_not_saved(store):
    _seed(store, ["a", "b"])
    apply = Decision(decision="apply", stage="llm", reason="good", resume_id="r1", score=80)

    class OtherRunMeanwhile(FakeMatcher):
        def decide(self, job):
            if job.job_key == "a":  # another run decides a, then this run's LLM answer is bad
                with JobStore(store.path) as other:
                    other.save_decision(other.get_by_key("indeed", "a")["id"], apply)
            return super().decide(job)

    matcher = OtherRunMeanwhile({"a": LLMError("bad json"), "b": apply})
    reported = []
    stats = decide_pending(
        store, matcher, on_decision=lambda i, n, job, d, s: reported.append((job.job_key, s))
    )
    assert matcher.calls == ["a", "b"]  # skipped a, did not stop
    assert stats.failed == 0 and stats.decided == 1 and stats.aborted is None
    assert stats.by_status == {NOT_SAVED: 1, "pending_review": 1}
    assert reported == [("a", NOT_SAVED), ("b", "pending_review")]
    assert store.get_by_key("indeed", "a")["status"] == "pending_review"  # kept, not 'failed'
