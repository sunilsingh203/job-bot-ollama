-- 0002_review: the review dashboard (features/review-dashboard, ADR-0007).
-- Non-destructive: three nullable columns on jobs and a new append-only history table.
-- The bot's decision columns (resume_id, decision, score, reason, decision_json) are untouched.

-- The developer's resume override. NULL = use the bot's resume_id.
ALTER TABLE jobs ADD COLUMN review_resume_id TEXT;
-- The note given with the latest approve / reject.
ALTER TABLE jobs ADD COLUMN review_note TEXT;
-- Local ISO time of the latest approve / reject / change-resume. NULL after an undo.
ALTER TABLE jobs ADD COLUMN reviewed_at TEXT;

-- One row per review action. action is one of: approve, reject, change_resume, undo,
-- mark_applied, undo_applied. resume_id is the effective resume after the action.
-- The foreign key is documentation only (PRAGMA foreign_keys stays off; jobs are never deleted).
CREATE TABLE job_events (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER NOT NULL REFERENCES jobs(id),
    action      TEXT NOT NULL,
    from_status TEXT NOT NULL,
    to_status   TEXT NOT NULL,
    resume_id   TEXT,
    note        TEXT,
    created_at  TEXT NOT NULL
);
CREATE INDEX idx_job_events_job ON job_events (job_id, id);
CREATE INDEX idx_job_events_created ON job_events (created_at);
