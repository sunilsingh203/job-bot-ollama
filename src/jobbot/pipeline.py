"""Glue between the job store and the matcher."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from jobbot.db import JobStore, ReviewError, row_to_job
from jobbot.llm.client import LLMError, LLMTimeout, LLMUnavailable
from jobbot.matcher.decide import Matcher
from jobbot.models import Decision, Job

# on_decision status for a job whose status changed under the run; its decision wasn't saved.
NOT_SAVED = "not_saved"

OnDecision = Callable[[int, int, Job, Decision | None, str | None], None]


@dataclass
class DecideStats:
    decided: int = 0
    failed: int = 0
    by_status: Counter[str] = field(default_factory=Counter)
    aborted: str | None = None  # set when the LLM became unavailable or timed out
    timed_out: bool = False  # the stop was an LLMTimeout (for the CLI's stop label)


def decide_pending(
    store: JobStore,
    matcher: Matcher,
    *,
    limit: int | None = None,
    on_decision: OnDecision | None = None,
) -> DecideStats:
    """Run the matcher on every job with status 'new' that has a description.

    A bad answer for one job (invalid JSON after the retry) marks only that job 'failed'. If
    Ollama is unavailable or a call times out (`LLMTimeout`, an `LLMUnavailable`), the run stops,
    leaving the current and remaining jobs 'new' for next time. A job whose status changed
    while the LLM was thinking (`save_decision` or `mark_failed` raises `ReviewError`) is
    skipped as `not_saved`, and the run continues.
    """
    stats = DecideStats()
    rows = store.to_decide(limit)
    for i, row in enumerate(rows, 1):
        job = row_to_job(row)
        try:
            decision = matcher.decide(job)
        except LLMUnavailable as e:
            stats.aborted = str(e)
            stats.timed_out = isinstance(e, LLMTimeout)
            break
        except LLMError as e:
            try:
                store.mark_failed(row["id"], str(e))
            except ReviewError:
                # Another run saved this job meanwhile; keep what it set (BR-12).
                stats.by_status[NOT_SAVED] += 1
                if on_decision:
                    on_decision(i, len(rows), job, None, NOT_SAVED)
                continue
            stats.failed += 1
            stats.by_status["failed"] += 1
            if on_decision:
                on_decision(i, len(rows), job, None, str(e))
            continue
        try:
            status = store.save_decision(row["id"], decision)
        except ReviewError:
            # The job's status changed while the LLM was thinking (e.g. reviewed in the
            # dashboard). Skip just this job and keep its current status (BR-12).
            stats.by_status[NOT_SAVED] += 1
            if on_decision:
                on_decision(i, len(rows), job, decision, NOT_SAVED)
            continue
        stats.decided += 1
        stats.by_status[status] += 1
        if on_decision:
            on_decision(i, len(rows), job, decision, status)
    return stats
