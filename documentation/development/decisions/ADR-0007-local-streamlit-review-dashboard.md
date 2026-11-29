# ADR-0007: Local Streamlit review dashboard, with review transitions and history in `JobStore`

- **Status:** Proposed (written at implementation, 2026-11-28; the developer accepts or changes it)
- **Date:** 2026-11-28

## Context
Step 3 of the pipeline is the human approval gate (ADR-0004): the developer approves, rejects or
changes the resume of every job the bot wants to apply to, before the form filler may touch it.
`CLAUDE.md` already names Streamlit for the dashboard. Three questions were open:
- how to run it without breaking "everything stays local" (Streamlit sends usage statistics by
  default and renders Markdown, including remote images)
- where the allowed status changes are enforced
- how review actions are recorded

## Options
1. **Run Streamlit as a subprocess of `jobbot dashboard`, with fixed flags**, or let the
   developer run `streamlit run` with a committed `.streamlit/config.toml`.
2. **Enforce transitions in `JobStore`** (one table of allowed changes), or only in the UI by
   hiding buttons.
3. **Record history in an append-only `job_events` table**, or keep only the latest review on
   the `jobs` row.

## Decision
- `jobbot dashboard` runs `python -m streamlit run src/jobbot/dashboard/app.py` with
  `--server.address 127.0.0.1`, `--browser.gatherUsageStats false`, `--server.headless true`
  and `--client.toolbarMode minimal`. It also sets `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false`
  and `STREAMLIT_SERVER_ADDRESS=127.0.0.1`. No `.streamlit/` folder is committed: all settings
  are launch flags, and they are tested.
- Untrusted text (scraped job data, LLM reasons) is shown as plain text (`st.text`,
  `st.dataframe`). Where Streamlit renders Markdown it is escaped (`view.md_escape`). Raw HTML is
  never used. The only link is a job's own `https://*.indeed.com` URL.
- Review transitions live in `db.REVIEW_TRANSITIONS` and are checked inside `JobStore` under a
  `BEGIN IMMEDIATE` write lock. A refused change raises `ReviewError` and changes nothing.
  `save_decision` and `set_description` got guards so the CLI can't overwrite a review.
- Every review action appends a `job_events` row (action, from/to status, effective resume,
  note, time) in the same transaction. The developer's resume choice is stored next to the bot's
  (`review_resume_id`), never over it. The form filler will reuse `job_events`.
- The dashboard imports no LLM, browser or platform code (tested).

## Consequences
- Streamlit and its dependencies (pandas, pyarrow, tornado, ...) make the install bigger.
  Pinned to `>=1.40,<2`. After a Streamlit upgrade, repeat the DevTools network check (every
  request must go to 127.0.0.1), because a new version could add phone-home behaviour.
- The dashboard has no login. Any local process can reach `127.0.0.1:<port>`, as it can already
  read `data/jobs.db`.
- SQLite stays in rollback-journal mode. A write may wait up to `BUSY_TIMEOUT_S` (5 s) while a
  scan or decide writes, and then shows "database busy". If that is common, WAL mode can be
  proposed as a separate change.
- `job_events` gives an audit trail for undo (`undo_applied` is only allowed right after a
  hand-made `mark_applied`) and later for LLM-accuracy review.
