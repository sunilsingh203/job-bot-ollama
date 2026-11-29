# Changelog: review-dashboard

## 2026-11-29: Review remediation
- F-1: `safe_indeed_url` refuses a netloc that isn't a plain host (backslash, `%`, `@`, whitespace), e.g. `https://evil.com\.indeed.com`.
- F-3: `mark_failed` guarded (BR-12); `decide_pending` reports `not_saved`.
- F-4: a locked database while the page reads shows "Database busy" instead of a traceback.
- F-6: the bulk note applies to bulk approve too.
- F-7: `jobbot dashboard --port` must be 1024-65535 (same bounds as `dashboard.port`).
- F-9: `reviewed_at` equals the event's `created_at`.
- Root `README.md` added (F-2). The developer confirmed spec A-5 (F-8).

## 2026-11-28: Initial implementation
- `jobbot dashboard [--port N]`: local Streamlit review page on `127.0.0.1`, usage statistics off
  (flag + env var), headless, minimal toolbar. Exits with a message if the port is in use.
- Tabs: Review (approve / reject / change resume, single and bulk, optional note), Manual (mark
  applied by hand, undo), History (undo reviews, event table), Skipped / filtered / failed
  (read-only). Status counts in the header.
- Untrusted text shown as plain text; `md_escape` for labels and alerts; links only for
  `https://*.indeed.com`.
- Store: migration `0002_review.sql`, `REVIEW_TRANSITIONS`, `ReviewError`, review methods,
  `job_events`, BR-12 guards on `save_decision` / `set_description`, `not_saved` in `decide_pending`.
- Config: optional `dashboard.port` (8501) and `dashboard.list_limit` (200).
- New dependency: `streamlit>=1.40,<2` (installed: 1.67.0). ADR-0007 (Proposed).
- Tests: `test_review_store.py`, `test_dashboard_view.py`, `test_dashboard_app.py`,
  `test_dashboard_launch.py`; `test_migrations.py` and `test_db_pipeline.py` extended.
