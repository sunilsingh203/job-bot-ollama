# Specification: review-dashboard

> Lane A. Path: `documentation/development/features/review-dashboard/specification.md`.
> Source of intent: the developer's [README.md](README.md) (drafted from chat, OK'd by the developer on 2026-11-28).

| | |
|---|---|
| Status | **Implemented** 2026-11-28 (plan approved at `a97ac01`). Reviewed and remediated 2026-11-29 ([review.md](review.md)); manual checks (F-5) pending |
| Owner | the developer |
| Last updated | 2026-11-28 (Q-1 to Q-5 decided in chat) |
| Branch | `feature/review-dashboard` (from `develop` at `c2cf0de`, ADR-0006) |
| Related | `CLAUDE.md` non-negotiable rules 1, 2, 4 and Pipeline step 4; ADR-0003 (migrations), ADR-0004 (human approval); capabilities `job-store`, `resume-matcher`; planned `form-filler` |

## 1. Purpose
A **local, review-only web page** (Streamlit) where the developer goes through the jobs the bot
wants to apply to. For each one, they approve it, reject it, or approve it with a different
resume. It is the human approval step of the pipeline (`SCAN → FILTER → DECIDE → **REVIEW** →
FILL → SUBMIT`). Approved jobs are the only input the planned form filler may work on. The page
also shows the other lists the developer cares about (manual-apply jobs, history,
skipped/filtered/failed, counts), so they don't need `jobbot jobs` / `jobbot show` to see what
the bot did.

## 2. Actors
| Actor | Role |
|---|---|
| **The developer** (only user) | Opens the page, reviews jobs, approves/rejects, changes resumes, undoes, marks manual jobs as applied. |
| **Dashboard** (`jobbot dashboard`, Streamlit, local) | Reads and writes `data/jobs.db` through `JobStore`. Reads `resumes/resumes.yaml` for the resume choices. |
| **CLI** (`jobbot scan` / `jobbot decide`) | Produces the jobs the dashboard shows. May run while the dashboard is open (see BR-12). |
| Indeed | Not contacted by the dashboard. The only connection is the job's link, which the developer opens in their own browser. |
| Ollama / LLM | **Not used** by the dashboard. |

## 3. Scope
### In scope
- `jobbot dashboard`: starts the Streamlit app on the local machine only.
- **Review queue**: jobs in `pending_review`, each showing the README's card fields (BR-3), with
  approve / reject / change resume, and bulk approve / reject.
- **Undo** of an approve or reject (BR-7).
- **Manual apply list**: jobs in `manual`, each with its link and chosen resume, and "mark as applied" (BR-8).
- **History**: approved / rejected / applied-by-hand jobs, with when it happened (BR-9).
- **Skipped / filtered / failed list**: read-only, with the reason or error (BR-10).
- **Summary counts** per status (BR-11).
- `JobStore` methods for the new review transitions, enforced in the store and not only in the UI
  (BR-5), with a migration for the new data (section 5).
- Streamlit added as a project dependency (already the decided tool in `CLAUDE.md`. Not a new choice.)

### Out of scope ("Not now" in the README)
- Starting a scan or a decide run from the dashboard. **Review only.**
- Filling application forms (step 4, `form-filler`).
- Login, accounts, remote access. It's a local, single-user tool.
- Changing the LLM decision itself (score, reason, role track). The dashboard records the
  developer's review **next to** the bot's decision, never over it.
- Overriding a skip from the skipped list (Q-4, unless the developer decides otherwise).

## 4. Business rules
- **BR-1: Human approval gate.** A job becomes `approved` **only** through a developer action in
  the dashboard (single or bulk). No code path approves a job automatically (rule 1, ADR-0004).
  The future form filler may only pick up `approved` jobs.
- **BR-2: Review only.** The dashboard never opens the browser, never contacts Indeed, never calls
  Ollama, and never starts `scan` / `decide`.
- **BR-3: Card fields.** Each job in the review queue shows:
  - title, company and location, plus the Easily-apply and remote flags
  - the score (0–100) and the LLM's reason
  - the chosen resume and the role track
  - the full job description (collapsed by default) and a link to the job on Indeed (`url`)
- **BR-4: Order.** The review queue is sorted by score (highest first), then by the newest
  decision (`decided_at`), then by id. *(Assumption A-1. Clarified at planning: `list_jobs` sorts
  by `updated_at`, which a re-scan also changes, so the dashboard uses `list_statuses`, ordered
  by `decided_at`. `jobbot jobs` is unchanged.)*
- **BR-5: Allowed transitions only.** Every review action is a `JobStore` method that checks the
  job's **current** status and refuses anything else (section 6). It raises a clear error, the
  dashboard shows it, and nothing changes. The UI hiding buttons isn't enough.
- **BR-6: Change resume.** Before (or while) approving, the developer can pick another resume from
  `resumes/resumes.yaml`. The bot's original choice stays in `resume_id` / `decision_json`. The
  developer's choice is stored separately, and the **effective resume** is the developer's choice
  if set, else the bot's. Only ids that exist in the library are accepted. **Every** resume in
  the library is offered, with a warning on those that don't serve the job's role track.
  *(Q-5, decided 2026-11-28.)*
- **BR-7: Undo.** An `approved` or `rejected` job can be sent back to `pending_review`. This clears
  the review fields (the developer's resume override, review note and review time) but keeps the
  history entry. Undo is allowed **until the form filler has started on the job** (`filling` or
  later). Since the filler isn't built yet, today that means always. *(Q-1, decided 2026-11-28.)*
- **BR-8: Manual apply.** A `manual` job ("Apply on company site") shows its link and effective
  resume. "Mark as applied" moves it to `applied` and records when. The bot never does this on its
  own. It is the **same `applied` status** the filler will set later; the history entry
  (`mark_applied`) shows it was done by hand. A hand-marked `applied` can be undone back to
  `manual` (for misclicks), but only when the job's latest history entry is that `mark_applied`.
  *(Q-3, decided 2026-11-28.)*
- **BR-9: History.** Every review action (approve, reject, change resume, undo, mark applied,
  bulk actions per job) is recorded with the job, the status before and after, the resume, an
  optional note, and the time. The History tab lists these, newest first.
- **BR-10: Skipped / filtered / failed list.** Shows jobs in `skipped`, `filtered_out` and `failed`
  (and `duplicate`) with the reason or error, so the developer can spot wrong skips. It is
  **read-only** in this feature (Q-4).
- **BR-11: Counts.** The page header shows the count of jobs in each status (`JobStore.counts()`).
- **BR-12: Safe next to the CLI.** The dashboard may be open while `jobbot scan` / `jobbot decide`
  run. A review write must not fail or corrupt data because of that: a short wait on a locked
  database (busy timeout), and no long-held transactions. Scanning and deciding must never
  overwrite a review status: `upsert_listing` keeps the status, `set_description` only acts on
  jobs without a description, and `save_decision` / `mark_failed` only on `new` jobs.
- **BR-13: Local only, no telemetry** (rule 2). The app listens on `127.0.0.1` only, and
  Streamlit's usage statistics are switched off (`browser.gatherUsageStats = false`, which
  Streamlit turns **on** by default). No external fonts, scripts or images are loaded.
- **BR-14: Untrusted text is shown as plain text.** Job titles, companies, descriptions and LLM
  reasons are scraped or model-written, so they're displayed **escaped / as plain text**, never as
  Markdown or HTML. Markdown images or links in a job description would otherwise load remote
  content (a leak) or render misleading links. The only link is the job's own `url`, and only if
  it is an `https://*.indeed.com` URL.

## 5. Data entities
See [`architecture/data.md`](../../architecture/data.md) for the existing `jobs` table.

**Read:** `jobs` (all columns; `decision_json` for the role track), `resumes/resumes.yaml` (via
`load_library`), `config/settings.yaml` (paths).

**New data (a migration, `src/jobbot/migrations/0002_<name>.sql`; never edit `0001`):**
- On `jobs`: the developer's resume override (e.g. `review_resume_id`), an optional review note,
  and the review time (`reviewed_at`). These are all nullable, and existing rows are unchanged.
- A review history table (e.g. `job_events`: job id, from status, to status, resume, note, time),
  written in the same transaction as the status change.
- The exact names and columns are decided in the plan. No existing column changes meaning, and no
  data is rewritten (non-destructive).

**Config:** no new required keys. Optional dashboard keys (e.g. port) are decided in the plan.

**Dependency:** `streamlit` added to `pyproject.toml` (decided in `CLAUDE.md`). The version is pinned in the plan.

## 6. States and transitions
New statuses: **`approved`**, **`rejected`**, **`applied`**. All three were already planned in `db.py` and `CLAUDE.md`.

| # | From | To | Trigger (who) | Allowed |
|---|---|---|---|---|
| T-1 | `pending_review` | `approved` | Approve (developer), optionally with a resume change | yes |
| T-2 | `pending_review` | `rejected` | Reject (developer), optional note (Q-2) | yes |
| T-3 | `pending_review` | `pending_review` | Change resume without approving (developer) | yes (records the override + a history entry) |
| T-4 | `approved` / `rejected` | `pending_review` | Undo (developer) | yes, until the job reaches `filling` (Q-1) |
| T-5 | `manual` | `applied` | Mark as applied (developer) | yes |
| T-5b | `applied` | `manual` | Undo a hand-marked applied (developer) | yes, only if the job's latest history entry is `mark_applied` (Q-3) |
| T-6 | any other | `approved` / `rejected` / `applied` | any | **refused** (BR-5) |
| T-7 | `approved` | `filling` | form filler (planned, not this feature) | n/a here |

Bulk approve / reject = T-1 / T-2 applied to each selected job. Each job is checked on its own:
one job in the wrong status is refused and reported, while the others still go through.

## 7. Permissions and safety
| Rule (`.claude/rules/safety.md`) | How it is kept |
|---|---|
| 1. Never auto-submit | The dashboard doesn't fill or submit anything. Approval only marks a job for the future filler (BR-1, BR-2). |
| 2. Everything local | `127.0.0.1` only, telemetry off, no remote assets, no LLM calls (BR-2, BR-13, BR-14). |
| 3. Protect the Indeed account | No Indeed traffic from the dashboard (BR-2). The developer opens job links in their own browser. |
| 4. Personal data gitignored | Reads `data/`, `resumes/` and `config/` locally. Writes only `data/jobs.db`. Nothing new to commit. Tests use `tmp_path`. |
| 5. Never invent form facts | Not touched (no form filling). |
| 6. Untrusted input | Scraped and LLM text shown as plain text; the link is only shown for `https://*.indeed.com` (BR-14). SQL parameters only. Resume ids checked against the library (BR-6). |
| 7. Approval files | n/a (this is about job approvals, not plan approvals). |

Only the developer acts. The dashboard has no background jobs.

## 8. Validation rules
- A review action validates the job id (it exists) and the current status (section 6, BR-5).
- A resume override must be an id from the loaded `resumes.yaml` (BR-6).
- A note is plain text, trimmed, with a maximum length (set in the plan) and stored as a parameter.
- The page reads only `JobStore` / `load_library`. It never builds SQL from user text.

## 9. Error cases
| Case | Expected behaviour |
|---|---|
| `data/jobs.db` missing or empty | The page opens and shows "no jobs yet: run `jobbot scan`", with counts at 0. No crash. |
| `resumes/resumes.yaml` missing or invalid | The queue still shows. Change resume is disabled, with the config error shown. Approve with the bot's resume still works. |
| A job's status changed since the page loaded (e.g. undone in another tab) | The action is refused with "job #N is now `<status>`", and the page refreshes. Nothing changes. |
| Database locked by a running scan or decide | Wait up to the busy timeout. If it's still locked, show "database busy, try again". Nothing is half-written. |
| A bulk action where some jobs are no longer `pending_review` | Those are refused and listed; the others are applied. |
| The bot's chosen resume is no longer in the library | The card shows a warning. Approve requires choosing a valid resume. |
| Port already in use | `jobbot dashboard` exits with a clear message (or uses a configured port). |
| A job `url` that isn't `https://*.indeed.com` | No link is shown; the URL is shown as plain text (BR-14). |

## 10. Acceptance criteria
"Store test" = a `pytest` test on a `JobStore` in `tmp_path`. "App test" = Streamlit's
`streamlit.testing.v1.AppTest` (no browser, no network), or tests of the page's pure helper
functions. The plan picks which, per AC.

- **AC-1: Queue contents.** With jobs in several statuses, the review queue lists exactly the
  `pending_review` jobs in BR-4 order, each with the BR-3 fields. *Verified by: app test.*
- **AC-2: Approve.** Approving a `pending_review` job sets `approved`, `reviewed_at`, and a history
  entry (`pending_review → approved`, effective resume). *Verified by: store test + app test.*
- **AC-3: Reject.** Rejecting sets `rejected`, plus the same review fields and a history entry,
  with the note if given. *Verified by: store test + app test.*
- **AC-4: Change resume.** Approving with another resume stores the override, keeps the bot's
  `resume_id` and `decision_json` unchanged, and the effective resume is the override. An id that
  isn't in the library is refused. *Verified by: store test.*
- **AC-5: Bulk.** Bulk-approving 3 jobs, where 1 was already rejected, approves 2 and reports 1
  refused, with one history entry per changed job. *Verified by: store test + app test.*
- **AC-6: Undo.** Undo on an `approved` or `rejected` job returns it to `pending_review`, clears
  the review fields, and adds a history entry. The previous entries stay. *Verified by: store test.*
- **AC-7: Transitions enforced in the store.** Every refused transition in section 6 (e.g. approve
  a `skipped` job, mark `applied` on a `pending_review` job, undo a `new` job) raises an error and
  changes nothing, when called directly on `JobStore` without the UI. *Verified by: parametrised store test.*
- **AC-8: Manual list.** The manual tab lists the `manual` jobs with their link and effective
  resume. "Mark as applied" moves one to `applied`, with a history entry. Undo of that hand-marked
  `applied` returns it to `manual` with a history entry; undo of an `applied` job whose latest
  history entry isn't `mark_applied` is refused (T-5b). *Verified by: store test + app test.*
- **AC-9: History.** The history tab lists the review actions newest first, with job, change, resume and time. *Verified by: app test.*
- **AC-10: Skipped / filtered / failed.** The tab lists `skipped`, `filtered_out`, `failed` and
  `duplicate` jobs with their reason or error, and has no action buttons. *Verified by: app test.*
- **AC-11: Counts.** The header counts match `JobStore.counts()`. *Verified by: app test.*
- **AC-12: The CLI doesn't overwrite reviews.** After a job is `approved`, a re-scan
  (`upsert_listing` of the same job key) and a `decide` run leave its status and review fields
  untouched. *Verified by: store test.*
- **AC-13: Migration.** A fresh DB gets the new columns and table. An existing v1 DB with rows is
  upgraded to v2 with no data change, existing rows have NULL review fields, and a reopen doesn't
  re-run the migration. *Verified by: test in `tests/test_migrations.py` style.*
- **AC-14: Local only, no telemetry.** `jobbot dashboard` starts Streamlit bound to `127.0.0.1`
  with `browser.gatherUsageStats=false` (checked from the launch arguments or config). No test
  opens a network connection. *Verified by: unit test of the launch command + manual check.*
- **AC-15: Plain-text rendering.** A job description containing Markdown
  (`![x](http://evil/x.png)`, `[click](http://evil)`) and HTML is shown as literal text. The only
  link is the job's `https://*.indeed.com` url. *Verified by: app test / helper test.*
- **AC-16: Empty and broken inputs.** With no `jobs.db`, the page shows the "no jobs yet" message.
  With `resumes.yaml` missing, change resume is disabled and approve still works.
  *Verified by: app test.*
- **AC-17: No LLM, no browser.** The dashboard code imports neither the Ollama client nor the
  browser/scanner modules. *Verified by: an import-graph test (e.g. inspect `sys.modules` after
  importing the app) + review.*
- **AC-18: Docs match the code.** `architecture/data.md` (statuses, new table and columns, who sets
  them), `architecture/overview.md` (the dashboard module), the job-store spec (new transitions),
  `CLAUDE.md` Commands (`jobbot dashboard`, with the developer's OK) and `README.md` are updated.
  *Verified by: review grep (M-001).*
- **AC-19: Suite passes.** `pytest`, `ruff check` and `ruff format --check` pass with no Ollama,
  no browser and no network. *Verified by: running them in the review.*

## 11. Open questions and assumptions
| # | Question / assumption | Status |
|---|---|---|
| Q-1 | When does undo stop? **Recommendation:** while the job is `approved` or `rejected`; refused once it is `filling` or later (filler not built, so always allowed now). | **decided 2026-11-28** (developer, chat): recommendation accepted |
| Q-2 | Should reject ask for a reason? **Recommendation:** an *optional* short note on reject (and approve), stored in the history, for LLM tuning later. Not required. | **decided 2026-11-28** (developer, chat): optional note on approve and reject, never required |
| Q-3 | Is manual "mark as applied" the same `applied` the filler will set? **Recommendation:** yes, the same status, with the history entry saying "by hand". Allow undo `applied → manual` for misclicks. | **decided 2026-11-28** (developer, chat): recommendation accepted (BR-8, T-5b) |
| Q-4 | Can the developer approve a job from the skipped/filtered list (override the bot)? **Recommendation:** not in this feature. Keep that list read-only, and add "send to review" later as a Lane B change if wanted. Overriding the experience/senior filters needs care. | **decided 2026-11-28** (developer, chat): read-only in this feature |
| Q-5 | Which resumes does "change resume" offer? **Recommendation:** every resume in the library, with a warning when it doesn't serve the job's role track. | **decided 2026-11-28** (developer, chat): recommendation accepted (BR-6) |
| Q-6 | Bulk actions: per-tab "select all"? **Recommendation:** checkboxes per job plus "select all on this page"; no select-all across pages. | open, not blocking: the plan follows the recommendation |
| A-1 | Queue order = score desc, then newest decision (BR-4). | assumption |
| A-2 | The page refreshes from the DB after every action and on a manual "refresh". No live push. | assumption |
| A-3 | Streamlit runs as a separate process started by `jobbot dashboard` (`streamlit run <app>` with fixed server flags). | assumption |
| A-4 | Times are shown in local time, matching the existing `_now()` timestamps. | assumption |
| A-5 | Clarified at implementation (2026-11-28): `mark_applied` also stores its optional note in `review_note`, and `undo_applied` clears it. The Manual tab's "Applied by hand" list comes from a new read, `JobStore.hand_applied` (applied jobs whose latest event is `mark_applied`). Bulk approve uses each job's saved (effective) resume; a resume picked in a card's selector but not saved is ignored by bulk approve, and the page says so. The bulk note applies to bulk approve and bulk reject (review F-6, 2026-11-29). **Confirmed by the developer in chat 2026-11-29** (review F-8). | implemented |

## 12. Dependencies
- **job-store** (built): `JobStore`, the migrations runner (ADR-0003), `counts()`, `list_jobs()`.
  This feature adds review methods and migration `0002`.
- **resume-matcher** (built): `load_library` / `resumes.yaml` for resume ids; the `decision_json` fields.
- **indeed-scanner** (built): produces the jobs; must keep honouring BR-12 (no overwrite of review statuses).
- **form-filler** (planned): will consume `approved` jobs and the effective resume, and will set `filling` (which ends undo).
- **External:** Streamlit (new dependency, decided in `CLAUDE.md`). No Indeed, no Ollama.
- Open change `indeed-scanner/changes/scan-cap-and-paging`: independent, no overlap in code.
