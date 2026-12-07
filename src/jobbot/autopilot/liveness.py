"""Is a posting still open? Asked of the company's own job-board API (no browser).

Greenhouse, Lever and Ashby answer a request for one posting with the posting, or 404 once it
is closed. Closed jobs are moved to `skipped` (reason "closed: ...") so they leave the review
and apply queues; `jobbot auto undo ID` brings one back. Other job systems have no such API:
their jobs are never touched here.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from jobbot.autopilot.sources import Feeds, SourceError
from jobbot.db import JobStore, ReviewError

CHECK_PLATFORMS = ("greenhouse", "lever", "ashby")
CHECKED_FILE = "liveness.json"  # data/: job id -> when it was last seen open
SWEEP_STATUSES = ("pending_review", "approved")
SWEEP_PER_CYCLE = 100  # postings checked per `auto loop` cycle (one request each)
RECHECK_HOURS = 24  # a posting seen open is not asked about again for this long
CLOSED_REASON = "closed: the posting is no longer on the company's job board"

Notify = Callable[[str], None]


def still_open(feeds: Feeds, platform: str, job_key: str) -> bool | None:
    """True / False from the company's job API; None when it can't tell (another job system,
    a key it can't split, a network or server error)."""
    if platform not in CHECK_PLATFORMS or ":" not in (job_key or ""):
        return None
    slug, job_id = job_key.split(":", 1)
    if not slug or not job_id:
        return None
    try:
        return feeds.one_job(platform, slug, job_id) is not None
    except SourceError:
        return None


def mark_closed(store: JobStore, job_id: int, notify: Notify) -> bool:
    """Move a closed posting to `skipped`. False if its status changed meanwhile."""
    try:
        store.record_skipped(job_id, CLOSED_REASON)
    except ReviewError as e:
        notify(f"    not changed ({e})")
        return False
    return True


@dataclass
class SweepStats:
    checked: int = 0
    closed: int = 0
    unknown: int = 0


class CheckedLog:
    """`data/liveness.json`: when each job was last seen open, so a sweep does not ask about
    the same posting every cycle."""

    def __init__(self, path: Path | None, now: datetime | None = None) -> None:
        self.path = path
        self.now = now or datetime.now()
        self.seen: dict[str, str] = {}
        if path is not None and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            if isinstance(raw, dict):
                self.seen = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}

    def due(self, job_id: int) -> bool:
        last = self.seen.get(str(job_id))
        return last is None or last < (self.now - timedelta(hours=RECHECK_HOURS)).isoformat()

    def mark(self, job_id: int) -> None:
        self.seen[str(job_id)] = self.now.isoformat(timespec="seconds")

    def save(self, keep: set[int]) -> None:
        if self.path is None:
            return
        data = {k: v for k, v in self.seen.items() if k.isdigit() and int(k) in keep}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)


def sweep_closed(
    store: JobStore,
    feeds: Feeds,
    *,
    limit: int = SWEEP_PER_CYCLE,
    data_dir: Path | None = None,
    notify: Notify = print,
) -> SweepStats:
    """Check waiting company-board jobs (review queue and approved list), oldest first, and
    move the closed ones to `skipped`. At most `limit` requests per run."""
    stats = SweepStats()
    log = CheckedLog(data_dir / CHECKED_FILE if data_dir else None)
    rows = [
        r
        for r in store.list_statuses(list(SWEEP_STATUSES), 100_000)
        if r["platform"] in CHECK_PLATFORMS
    ]
    rows.sort(key=lambda r: r["id"])
    for row in rows:
        if stats.checked >= limit:
            break
        if not log.due(row["id"]):
            continue
        stats.checked += 1
        is_open = still_open(feeds, row["platform"], row["job_key"])
        if is_open is None:
            stats.unknown += 1
        elif is_open:
            log.mark(row["id"])
        else:
            notify(f"  closed: #{row['id']} {row['title']} @ {row['company']}")
            if mark_closed(store, row["id"], notify):
                stats.closed += 1
    log.save({r["id"] for r in rows})
    return stats
