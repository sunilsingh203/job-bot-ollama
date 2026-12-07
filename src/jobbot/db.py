"""SQLite job store (data/jobs.db). One row per platform job, plus its latest decision.

Status lifecycle:
  new -> filtered_out | skipped | pending_review | manual | duplicate | failed   (scan + decide)
  pending_review -> approved | rejected        (the developer, in the review dashboard)
  approved | rejected -> pending_review        (undo, until the form filler starts)
  manual -> applied -> manual                  (marked applied by hand; undo for misclicks)
  approved -> filling -> ready_to_submit -> applied   (form filler, later step)
`manual` = the LLM says apply, but the job is not "Easily apply" (user applies on the company site).
Review transitions are enforced here (`REVIEW_TRANSITIONS`), not only in the UI. Each one writes
a `job_events` row in the same transaction.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from jobbot.models import Decision, Job

_MIGRATIONS_PACKAGE = "jobbot.migrations"
_MIGRATION_FILE = re.compile(r"^(\d{4})_\w+\.sql$")


class MigrationError(RuntimeError):
    """The schema migrations are broken, failed, or the DB is newer than this jobbot."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def load_migrations(source: Traversable | None = None) -> list[Migration]:
    """Read ``NNNN_<name>.sql`` files (default: the ``jobbot.migrations`` package), sorted.

    Fails loudly unless the numbers are exactly 1..N (no gaps, no duplicates, not empty).
    """
    root = source if source is not None else resources.files(_MIGRATIONS_PACKAGE)
    found: list[Migration] = []
    for entry in root.iterdir():
        match = _MIGRATION_FILE.match(entry.name)
        if match and entry.is_file():
            found.append(
                Migration(int(match.group(1)), entry.name, entry.read_text(encoding="utf-8"))
            )
    found.sort(key=lambda m: (m.version, m.name))
    _check_sequence(found)
    return found


def _check_sequence(migrations: Sequence[Migration]) -> None:
    if not migrations:
        raise MigrationError("No schema migrations found")
    names = [m.name for m in migrations]
    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"Duplicate migration numbers: {names}")
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"Migration numbers must be contiguous from 0001: {names}")


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def migrate(conn: sqlite3.Connection, migrations: Sequence[Migration] | None = None) -> int:
    """Apply pending migrations in order. Returns the resulting schema version.

    Each migration and its ``PRAGMA user_version`` bump run in one ``BEGIN IMMEDIATE``
    transaction. The connection is switched to ``autocommit=True`` meanwhile, because in the
    default (legacy) mode ``executescript`` COMMITs any open transaction before it runs.
    """
    migrations = load_migrations() if migrations is None else list(migrations)
    _check_sequence(migrations)
    latest = migrations[-1].version
    current = _user_version(conn)
    if current > latest:
        raise MigrationError(
            f"Database schema version {current} is newer than this jobbot supports ({latest}). "
            "It was created by a newer jobbot; upgrade jobbot instead of opening it."
        )
    if current == latest:
        return current

    conn.commit()
    saved_mode = conn.autocommit
    conn.autocommit = True
    try:
        for migration in migrations:
            if migration.version <= current:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Re-check under the write lock: another process may have migrated meanwhile.
                current = _user_version(conn)
                if migration.version <= current:
                    conn.execute("ROLLBACK")
                    continue
                conn.executescript(migration.sql)
                conn.execute(f"PRAGMA user_version = {migration.version:d}")
                conn.execute("COMMIT")
                current = migration.version
            except BaseException as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if isinstance(exc, Exception):
                    raise MigrationError(f"Migration {migration.name} failed: {exc}") from exc
                raise
    finally:
        conn.autocommit = saved_mode
    return current


SCHEMA_VERSION: int = load_migrations()[-1].version

# Seconds a write waits on a database locked by another process (a running scan / decide, or the
# dashboard) before sqlite3 raises "database is locked" (BR-12).
BUSY_TIMEOUT_S: float = 5.0
# Longest review note accepted (longer is refused, not cut).
REVIEW_NOTE_MAX_CHARS: int = 500
# Rows a dashboard list shows at most by default.
DEFAULT_LIST_LIMIT: int = 200


class ReviewError(ValueError):
    """A state change was refused (unknown job, wrong status, bad resume or note). Nothing changed.

    ``status`` is the job's current status, or None if the job doesn't exist.
    """

    def __init__(self, job_id: int, status: str | None, message: str) -> None:
        super().__init__(message)
        self.job_id = job_id
        self.status = status


# action -> (allowed from-statuses, to-status). The single source for the review transitions
# (review-dashboard spec, section 6).
REVIEW_TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "approve": (frozenset({"pending_review"}), "approved"),  # T-1
    "reject": (frozenset({"pending_review"}), "rejected"),  # T-2
    "change_resume": (frozenset({"pending_review"}), "pending_review"),  # T-3
    "undo": (frozenset({"approved", "rejected"}), "pending_review"),  # T-4
    "mark_applied": (frozenset({"manual"}), "applied"),  # T-5
    "undo_applied": (frozenset({"applied"}), "manual"),  # T-5b (+ latest event check)
    # Autopilot experiment (2026-12-06): the company-form filler.
    "bot_filled": (frozenset({"approved"}), "approved"),  # form filled; waiting for Submit
    "bot_applied": (frozenset({"approved"}), "applied"),  # confirmation page seen
    "undo_bot_applied": (frozenset({"applied"}), "approved"),  # + latest event check
    # autopilot: posting closed, or a form question your own answer rules out
    "bot_skipped": (frozenset({"pending_review", "approved"}), "skipped"),
    "undo_bot_skipped": (frozenset({"skipped"}), "pending_review"),  # + latest event check
}

_ACTION_WORDS = {
    "approve": "approve it",
    "reject": "reject it",
    "change_resume": "change its resume",
    "undo": "undo its review",
    "mark_applied": "mark it applied",
    "undo_applied": "undo its applied mark",
    "bot_filled": "record a filled form",
    "bot_applied": "mark it applied",
    "undo_bot_applied": "undo the autopilot's applied mark",
    "bot_skipped": "skip it",
    "undo_bot_skipped": "undo the autopilot's skip",
}


@dataclass
class BulkResult:
    done: list[int] = field(default_factory=list)
    refused: dict[int, str] = field(default_factory=dict)  # job id -> ReviewError message


def effective_resume(row: sqlite3.Row) -> str | None:
    """The resume the job will be applied with: the developer's override, else the bot's."""
    return row["review_resume_id"] or row["resume_id"]


# A review step's plan: given the locked job row, the column updates and the event's resume.
_Plan = Callable[[sqlite3.Row], tuple[dict[str, Any], str | None]]
# Placeholder a plan puts in a column; `_review` replaces it with the event's own time, so
# `reviewed_at` and `job_events.created_at` are the same instant.
_EVENT_TIME = object()

# Statuses a job can be in before/without an LLM decision.
UNDECIDED = ("new",)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def status_for(decision: Decision, easy_apply: bool | None) -> str:
    if decision.stage == "filter":
        return "filtered_out"
    if decision.decision == "skip":
        return "skipped"
    return "pending_review" if easy_apply else "manual"


class JobStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_S)
        self.conn.row_factory = sqlite3.Row
        try:
            migrate(self.conn)
        except BaseException:
            self.conn.close()
            raise

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> JobStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------ writes

    def upsert_listing(self, job: Job, *, snippet: str | None, search_name: str) -> bool:
        """Insert a job seen in search results. Returns True if it is new.

        For an existing job only listing metadata is refreshed; status and decision are kept.
        """
        if not (job.platform and job.job_key):
            raise ValueError("platform and job_key are required")
        now = _now()
        if self.get_by_key(job.platform, job.job_key) is not None:
            self.conn.execute(
                """UPDATE jobs SET easy_apply = COALESCE(?, easy_apply),
                       salary = COALESCE(?, salary), updated_at = ?
                   WHERE platform = ? AND job_key = ?""",
                (_b(job.easy_apply), job.salary, now, job.platform, job.job_key),
            )
            self.conn.commit()
            return False
        self.conn.execute(
            """INSERT INTO jobs (platform, job_key, url, title, company, location, snippet,
                   salary, posted_at, easy_apply, remote, company_size, search_name,
                   first_seen_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job.platform,
                job.job_key,
                job.url,
                job.title,
                job.company,
                job.location,
                snippet,
                job.salary,
                job.posted_at,
                _b(job.easy_apply),
                _b(job.remote),
                job.company_size,
                search_name,
                now,
                now,
            ),
        )
        self.conn.commit()
        return True

    def set_description(self, job_id: int, description: str) -> str:
        """Store the full JD. Returns the new status ('new' or 'duplicate').

        Only for a job without a description: otherwise it raises `ReviewError` and changes
        nothing, so a re-scan can never reset a reviewed job to 'new' (BR-12).
        """
        job = Job(description=description)
        digest = job.description_sha256
        dup = self.conn.execute(
            "SELECT id FROM jobs WHERE description_sha256 = ? AND id != ? LIMIT 1",
            (digest, job_id),
        ).fetchone()
        status = "duplicate" if dup else "new"
        error = f"Same description as job #{dup['id']}" if dup else None
        cur = self.conn.execute(
            """UPDATE jobs SET description = ?, description_sha256 = ?, status = ?, error = ?,
                   updated_at = ? WHERE id = ? AND description IS NULL""",
            (description, digest, status, error, _now(), job_id),
        )
        self.conn.commit()
        if cur.rowcount != 1:
            row = self.get(job_id)
            current = None if row is None else row["status"]
            raise ReviewError(
                job_id, current, f"job #{job_id} already has a description; not replaced"
            )
        return status

    def save_decision(self, job_id: int, decision: Decision) -> str:
        """Store the bot's decision on a 'new' job. Returns the new status.

        If the job is no longer 'new' (e.g. it was reviewed meanwhile), it raises `ReviewError`
        and changes nothing (BR-12).
        """
        row = self.get(job_id)
        if row is None:
            raise KeyError(job_id)
        easy = None if row["easy_apply"] is None else bool(row["easy_apply"])
        status = status_for(decision, easy)
        cur = self.conn.execute(
            """UPDATE jobs SET status = ?, decision = ?, resume_id = ?, score = ?, reason = ?,
                   decision_json = ?, error = NULL, decided_at = ?, updated_at = ?
               WHERE id = ? AND status = 'new'""",
            (
                status,
                decision.decision,
                decision.resume_id,
                decision.score,
                decision.reason,
                decision.model_dump_json(),
                _now(),
                _now(),
                job_id,
            ),
        )
        self.conn.commit()
        if cur.rowcount != 1:
            now_row = self.get(job_id)
            current = None if now_row is None else now_row["status"]
            raise ReviewError(job_id, current, f"job #{job_id} is now `{current}`; not saved")
        return status

    def mark_failed(self, job_id: int, error: str) -> None:
        """Mark a 'new' job 'failed' (bad LLM answer).

        If the job is no longer 'new' (e.g. another decide run saved it and it was reviewed),
        it raises `ReviewError` and changes nothing (BR-12).
        """
        cur = self.conn.execute(
            "UPDATE jobs SET status = 'failed', error = ?, updated_at = ? "
            "WHERE id = ? AND status = 'new'",
            (error[:1000], _now(), job_id),
        )
        self.conn.commit()
        if cur.rowcount != 1:
            row = self.get(job_id)
            current = None if row is None else row["status"]
            raise ReviewError(
                job_id, current, f"job #{job_id} is now `{current}`; not marked failed"
            )

    def close_unreviewed(self, job_id: int, status: str, why: str) -> bool:
        """Give a just-stored 'new' job a final 'duplicate' or 'filtered_out' status (alert
        jobs matched to a company posting, or not relevant). Only a 'new' job without a
        description can change, so a decided or reviewed job is never touched (BR-12).
        Returns True if the row changed."""
        if status not in ("duplicate", "filtered_out"):
            raise ValueError(f"close_unreviewed: status must be duplicate/filtered_out: {status}")
        cur = self.conn.execute(
            "UPDATE jobs SET status = ?, error = ?, updated_at = ? "
            "WHERE id = ? AND status = 'new' AND description IS NULL",
            (status, why[:1000], _now(), job_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def reset_failed(self) -> int:
        """Put failed jobs back to 'new' so `jobbot decide` retries them."""
        cur = self.conn.execute(
            "UPDATE jobs SET status = 'new', error = NULL, updated_at = ? WHERE status = 'failed'",
            (_now(),),
        )
        self.conn.commit()
        return cur.rowcount

    # ------------------------------------------------------------ review (dashboard)

    def _review(self, job_id: int, action: str, plan: _Plan) -> sqlite3.Row:
        """Run one review action as a single short ``BEGIN IMMEDIATE`` transaction.

        Reads the job under the write lock, checks the status against `REVIEW_TRANSITIONS`,
        lets ``plan`` validate and pick the column updates, updates the row and appends a
        `job_events` row. Any error rolls everything back. Returns the updated row.
        """
        allowed, to_status = REVIEW_TRANSITIONS[action]
        self.conn.commit()  # no implicit transaction may be open before BEGIN
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.get(job_id)
            if row is None:
                raise ReviewError(job_id, None, f"job #{job_id} not found")
            status = row["status"]
            if status not in allowed:
                raise ReviewError(
                    job_id,
                    status,
                    f"job #{job_id} is now `{status}`; can't {_ACTION_WORDS[action]}",
                )
            updates, event_resume = plan(row)
            now = _now()
            updates = {k: now if v is _EVENT_TIME else v for k, v in updates.items()}
            columns = {"status": to_status, **updates, "updated_at": now}
            assignments = ", ".join(f"{name} = ?" for name in columns)  # names from code only
            cur = self.conn.execute(
                f"UPDATE jobs SET {assignments} WHERE id = ? AND status = ?",
                (*columns.values(), job_id, status),
            )
            if cur.rowcount != 1:  # can't happen under the write lock; refuse rather than guess
                raise ReviewError(job_id, status, f"job #{job_id} changed meanwhile; try again")
            self.conn.execute(
                """INSERT INTO job_events (job_id, action, from_status, to_status, resume_id,
                       note, created_at) VALUES (?,?,?,?,?,?,?)""",
                (job_id, action, status, to_status, event_resume, updates.get("review_note"), now),
            )
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        result = self.get(job_id)
        assert result is not None
        return result

    def approve(
        self,
        job_id: int,
        *,
        resume_id: str | None = None,
        note: str | None = None,
        known_resume_ids: Collection[str] | None,
    ) -> sqlite3.Row:
        """pending_review -> approved (T-1), optionally with another resume.

        ``known_resume_ids`` = the ids in resumes.yaml, or None if the library couldn't be
        loaded. Then an override is refused, but the bot's own resume is accepted.
        """

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            clean = _clean_note(job_id, row["status"], note)
            updates: dict[str, Any] = {"review_note": clean, "reviewed_at": _EVENT_TIME}
            if resume_id is not None:
                _check_resume(job_id, row["status"], resume_id, known_resume_ids)
                updates["review_resume_id"] = _override(row, resume_id)
                return updates, resume_id
            effective = effective_resume(row)
            if effective is None:
                raise ReviewError(job_id, row["status"], f"job #{job_id} has no resume; pick one")
            if known_resume_ids is not None and effective not in known_resume_ids:
                raise ReviewError(
                    job_id,
                    row["status"],
                    f"resume '{effective}' is not in the library; pick another",
                )
            return updates, effective

        return self._review(job_id, "approve", plan)

    def reject(self, job_id: int, *, note: str | None = None) -> sqlite3.Row:
        """pending_review -> rejected (T-2), with an optional note."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            clean = _clean_note(job_id, row["status"], note)
            return {"review_note": clean, "reviewed_at": _EVENT_TIME}, effective_resume(row)

        return self._review(job_id, "reject", plan)

    def change_resume(
        self, job_id: int, resume_id: str, *, known_resume_ids: Collection[str] | None
    ) -> sqlite3.Row:
        """Pick another resume for a pending_review job without approving it (T-3)."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            _check_resume(job_id, row["status"], resume_id, known_resume_ids)
            updates = {"review_resume_id": _override(row, resume_id), "reviewed_at": _EVENT_TIME}
            return updates, resume_id

        return self._review(job_id, "change_resume", plan)

    def undo_review(self, job_id: int) -> sqlite3.Row:
        """approved | rejected -> pending_review (T-4). Clears the review fields."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            cleared = {"review_resume_id": None, "review_note": None, "reviewed_at": None}
            return cleared, row["resume_id"]

        return self._review(job_id, "undo", plan)

    def mark_applied(self, job_id: int, *, note: str | None = None) -> sqlite3.Row:
        """manual -> applied (T-5): the developer applied on the company site by hand."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            clean = _clean_note(job_id, row["status"], note)
            return {"review_note": clean}, effective_resume(row)

        return self._review(job_id, "mark_applied", plan)

    def undo_applied(self, job_id: int) -> sqlite3.Row:
        """applied -> manual (T-5b), only if the job's latest event is a hand `mark_applied`."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            if self._latest_action(job_id) != "mark_applied":
                raise ReviewError(
                    job_id,
                    row["status"],
                    f"job #{job_id} was not marked applied by hand; can't undo its applied mark",
                )
            return {"review_note": None}, effective_resume(row)

        return self._review(job_id, "undo_applied", plan)

    def record_filled(self, job_id: int, note: str) -> sqlite3.Row:
        """approved -> approved: the autopilot filled the form (note = what it filled/left)."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            return {"review_note": note[:REVIEW_NOTE_MAX_CHARS]}, effective_resume(row)

        return self._review(job_id, "bot_filled", plan)

    def record_applied(self, job_id: int, note: str | None = None) -> sqlite3.Row:
        """approved -> applied: the confirmation page was seen after Submit."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            clean = None if note is None else note[:REVIEW_NOTE_MAX_CHARS]
            return {"review_note": clean}, effective_resume(row)

        return self._review(job_id, "bot_applied", plan)

    def undo_bot_applied(self, job_id: int) -> sqlite3.Row:
        """applied -> approved, only if the latest event is the autopilot's `bot_applied`
        (for a wrong "applied": the job goes back to the approved list)."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            if self._latest_action(job_id) != "bot_applied":
                raise ReviewError(
                    job_id, row["status"], f"job #{job_id} was not marked applied by the autopilot"
                )
            return {"review_note": None}, effective_resume(row)

        return self._review(job_id, "undo_bot_applied", plan)

    def record_skipped(self, job_id: int, why: str) -> sqlite3.Row:
        """pending_review | approved -> skipped: the autopilot found the posting closed, or a
        form question your own answer rules out. `why` is shown as the job's reason."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            return {
                "review_note": why[:REVIEW_NOTE_MAX_CHARS],
                "error": why[:1000],
            }, effective_resume(row)

        return self._review(job_id, "bot_skipped", plan)

    def undo_bot_skipped(self, job_id: int) -> sqlite3.Row:
        """skipped -> pending_review, only if the latest event is the autopilot's `bot_skipped`
        (a wrong skip: the job goes back to the review queue)."""

        def plan(row: sqlite3.Row) -> tuple[dict[str, Any], str | None]:
            if self._latest_action(job_id) != "bot_skipped":
                raise ReviewError(
                    job_id, row["status"], f"job #{job_id} was not skipped by the autopilot"
                )
            cleared = {
                "review_resume_id": None,
                "review_note": None,
                "reviewed_at": None,
                "error": None,
            }
            return cleared, row["resume_id"]

        return self._review(job_id, "undo_bot_skipped", plan)

    def actions_today(self, actions: Collection[str]) -> int:
        """How many different jobs had events with these actions today (local date)."""
        today = datetime.now().date().isoformat()
        marks = ",".join("?" * len(actions))
        row = self.conn.execute(
            f"SELECT COUNT(DISTINCT job_id) FROM job_events WHERE action IN ({marks}) "
            "AND created_at >= ?",
            (*actions, today),
        ).fetchone()
        return int(row[0])

    def approved_for(
        self, platforms: Collection[str], limit: int, *, untried_only: bool = False
    ) -> list[sqlite3.Row]:
        """Approved jobs on these platforms, oldest approval first. ``untried_only`` leaves
        out jobs the filler already tried (they wait for the user)."""
        marks = ",".join("?" * len(platforms))
        untried = (
            " AND NOT EXISTS (SELECT 1 FROM job_events e WHERE e.job_id = jobs.id "
            "AND e.action = 'bot_filled')"
            if untried_only
            else ""
        )
        return list(
            self.conn.execute(
                f"SELECT * FROM jobs WHERE status = 'approved' AND platform IN ({marks})"
                f"{untried} ORDER BY reviewed_at, id LIMIT ?",
                (*platforms, limit),
            )
        )

    def approve_many(
        self,
        job_ids: Sequence[int],
        *,
        note: str | None = None,
        known_resume_ids: Collection[str] | None,
    ) -> BulkResult:
        """Approve each job with its effective resume and the optional note. A refused job
        doesn't stop the others.

        A locked database (`sqlite3.OperationalError`) is not caught: the action stops there.
        """
        result = BulkResult()
        for job_id in job_ids:
            try:
                self.approve(job_id, note=note, known_resume_ids=known_resume_ids)
            except ReviewError as e:
                result.refused[job_id] = str(e)
            else:
                result.done.append(job_id)
        return result

    def reject_many(self, job_ids: Sequence[int], *, note: str | None = None) -> BulkResult:
        """Reject each job. A refused job doesn't stop the others."""
        result = BulkResult()
        for job_id in job_ids:
            try:
                self.reject(job_id, note=note)
            except ReviewError as e:
                result.refused[job_id] = str(e)
            else:
                result.done.append(job_id)
        return result

    def _latest_action(self, job_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT action FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,)
        ).fetchone()
        return None if row is None else row["action"]

    # ------------------------------------------------------------ reads

    def get(self, job_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def get_by_key(self, platform: str, job_key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM jobs WHERE platform = ? AND job_key = ?", (platform, job_key)
        ).fetchone()

    def same_job_elsewhere(self, title: str, company: str) -> bool:
        """True if a job with this title at this company is already stored (from any feed).
        Case- and space-insensitive; empty titles never match."""
        t, c = " ".join(title.lower().split()), " ".join(company.lower().split())
        if not t or not c:
            return False
        row = self.conn.execute(
            "SELECT 1 FROM jobs WHERE lower(trim(title)) = ? AND lower(trim(company)) = ? LIMIT 1",
            (t, c),
        ).fetchone()
        return row is not None

    def needs_description(self, platform: str, job_key: str) -> bool:
        row = self.get_by_key(platform, job_key)
        return row is not None and row["description"] is None

    def to_decide(self, limit: int | None = None) -> list[sqlite3.Row]:
        sql = (
            "SELECT * FROM jobs WHERE status = 'new' AND description IS NOT NULL "
            "ORDER BY first_seen_at, id"
        )
        if limit:
            sql += f" LIMIT {int(limit)}"
        return list(self.conn.execute(sql))

    def list_jobs(self, status: str | None = None, limit: int = 50) -> list[sqlite3.Row]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY score DESC, updated_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            rows = self.conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?", (limit,)
            )
        return list(rows)

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")
        return {r[0]: r[1] for r in rows}

    def list_statuses(
        self, statuses: Sequence[str], limit: int = DEFAULT_LIST_LIMIT
    ) -> list[sqlite3.Row]:
        """Jobs in any of ``statuses``: highest score first, then the newest decision (BR-4)."""
        if not statuses:
            return []
        marks = ",".join("?" for _ in statuses)
        rows = self.conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({marks}) "
            "ORDER BY score DESC, decided_at DESC, id DESC LIMIT ?",
            (*statuses, limit),
        )
        return list(rows)

    def reviewed(self, limit: int = DEFAULT_LIST_LIMIT) -> list[sqlite3.Row]:
        """Approved and rejected jobs, the most recently reviewed first (the Undo list)."""
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE status IN ('approved', 'rejected') "
            "ORDER BY reviewed_at DESC, id DESC LIMIT ?",
            (limit,),
        )
        return list(rows)

    def hand_applied(self, limit: int = DEFAULT_LIST_LIMIT) -> list[sqlite3.Row]:
        """`applied` jobs whose latest event is a hand `mark_applied` (undoable, T-5b)."""
        rows = self.conn.execute(
            """SELECT j.* FROM jobs j
               WHERE j.status = 'applied' AND (
                   SELECT e.action FROM job_events e WHERE e.job_id = j.id
                   ORDER BY e.id DESC LIMIT 1) = 'mark_applied'
               ORDER BY j.updated_at DESC, j.id DESC LIMIT ?""",
            (limit,),
        )
        return list(rows)

    def history(self, limit: int = DEFAULT_LIST_LIMIT) -> list[sqlite3.Row]:
        """Review events, newest first, with the job's title and company."""
        rows = self.conn.execute(
            """SELECT e.*, j.title, j.company FROM job_events e JOIN jobs j ON j.id = e.job_id
               ORDER BY e.created_at DESC, e.id DESC LIMIT ?""",
            (limit,),
        )
        return list(rows)


def row_to_job(row: sqlite3.Row) -> Job:
    return Job(
        title=row["title"],
        company=row["company"],
        location=row["location"],
        description=row["description"] or "",
        company_size=row["company_size"],
        url=row["url"],
        platform=row["platform"],
        job_key=row["job_key"],
        easy_apply=None if row["easy_apply"] is None else bool(row["easy_apply"]),
        remote=None if row["remote"] is None else bool(row["remote"]),
        salary=row["salary"],
        posted_at=row["posted_at"],
    )


def row_decision(row: sqlite3.Row) -> dict[str, Any] | None:
    return json.loads(row["decision_json"]) if row["decision_json"] else None


def _b(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _clean_note(job_id: int, status: str, note: str | None) -> str | None:
    """Strip a review note; empty means None. Longer than the limit is refused, not cut."""
    if note is None:
        return None
    clean = note.strip()
    if len(clean) > REVIEW_NOTE_MAX_CHARS:
        raise ReviewError(
            job_id, status, f"note is {len(clean)} characters; the limit is {REVIEW_NOTE_MAX_CHARS}"
        )
    return clean or None


def _check_resume(
    job_id: int, status: str, resume_id: str, known_resume_ids: Collection[str] | None
) -> None:
    if known_resume_ids is None:
        raise ReviewError(
            job_id, status, "the resume library couldn't be loaded; can't change the resume"
        )
    if resume_id not in known_resume_ids:
        raise ReviewError(job_id, status, f"resume '{resume_id}' is not in the library")


def _override(row: sqlite3.Row, resume_id: str) -> str | None:
    """The value for review_resume_id: None when the choice is the bot's own resume."""
    return None if resume_id == row["resume_id"] else resume_id
