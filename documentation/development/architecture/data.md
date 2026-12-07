# Data

All data lives on the developer's machine. Personal and runtime data is gitignored
(see [What is gitignored](#what-is-gitignored-and-why)).

## SQLite: `data/jobs.db`

Opened by `JobStore` (`src/jobbot/db.py`). The schema is defined only by the migration files in
`src/jobbot/migrations/NNNN_name.sql`. `JobStore` applies every file whose number is higher than
`PRAGMA user_version`, in order, and then sets `user_version` to that number
([ADR-0003](../decisions/ADR-0003-sql-migration-files.md)). Schema version 1 (`0001_init.sql`) is the `jobs` table below.
Schema version 2 (`0002_review.sql`, review-dashboard) adds three nullable review columns to
`jobs` and the `job_events` table. It is non-destructive: no existing column changes meaning
and no data is rewritten.

Connections use a busy timeout of `db.BUSY_TIMEOUT_S` (5 s), so the dashboard and a running
`scan` / `decide` can write to the same file. Each review action is one short
`BEGIN IMMEDIATE` transaction.

### Table `jobs`

One row per platform job, plus its latest decision.

| Column | Type | Meaning |
|---|---|---|
| `id` | INTEGER PK | Local id, used by `jobbot show ID` |
| `platform` | TEXT NOT NULL | e.g. `indeed` |
| `job_key` | TEXT NOT NULL | The platform's job id (Indeed `jk`) |
| `url` | TEXT | Job URL |
| `title`, `company`, `location` | TEXT NOT NULL DEFAULT '' | From the search results |
| `description` | TEXT | Full job description (read from the right-hand pane). NULL until fetched |
| `description_sha256` | TEXT | Hash of `description`, used to detect duplicate postings |
| `snippet` | TEXT | Short snippet from the results page |
| `salary` | TEXT | Salary text as shown |
| `posted_at` | TEXT | ISO date |
| `easy_apply` | INTEGER (0/1/NULL) | Indeed "Easily apply" (`indeedApplyEnabled`) |
| `remote` | INTEGER (0/1/NULL) | Remote listing |
| `company_size` | TEXT | e.g. "10,000+ employees", when known |
| `search_name` | TEXT | The `config/searches.yaml` search that first found it |
| `status` | TEXT NOT NULL DEFAULT 'new' | See the lifecycle below |
| `decision` | TEXT | `apply` / `skip` |
| `resume_id` | TEXT | Chosen resume id from `resumes.yaml` |
| `score` | INTEGER | LLM score 0–100 |
| `reason` | TEXT | Short reason |
| `decision_json` | TEXT | Full `Decision` model as JSON (includes `stage`, `role_track`, `company_type`, `notes`, `model`, `prompt_version`, `latency_s`) |
| `error` | TEXT | Last error (failed decision, duplicate of job #N) |
| `first_seen_at`, `updated_at`, `decided_at` | TEXT | ISO timestamps (local time, seconds) |
| `review_resume_id` | TEXT (v2) | The developer's resume override from the dashboard. NULL = use the bot's `resume_id`. The **effective resume** (`db.effective_resume`) is this, else `resume_id` |
| `review_note` | TEXT (v2) | Optional note (max 500 chars) given with the latest approve / reject / mark-applied. Cleared by undo |
| `reviewed_at` | TEXT (v2) | Local ISO time of the latest approve / reject / change-resume. NULL after an undo |

Constraints and indexes: `UNIQUE (platform, job_key)`, `idx_jobs_status (status)`,
`idx_jobs_desc (description_sha256)`.

The review columns are written only by the `JobStore` review methods. The bot's decision columns
(`decision`, `resume_id`, `score`, `reason`, `decision_json`, `decided_at`) are never changed by a
review. Columns for the form filler (fill results, LLM-generated answers) will be added by a
migration when `form-filler` is built.

### Table `job_events` (v2)

Append-only history of review actions. One row per action, written in the same transaction as
the status change. Rows are never updated or deleted.

| Column | Type | Meaning |
|---|---|---|
| `id` | INTEGER PK | Order of the events |
| `job_id` | INTEGER NOT NULL | `jobs.id` (the foreign key is documentation only: `PRAGMA foreign_keys` is off and jobs are never deleted) |
| `action` | TEXT NOT NULL | `approve`, `reject`, `change_resume`, `undo`, `mark_applied`, `undo_applied`; autopilot experiment: `bot_filled`, `bot_applied`, `undo_bot_applied`, `bot_skipped`, `undo_bot_skipped` |
| `from_status`, `to_status` | TEXT NOT NULL | The job's status before and after |
| `resume_id` | TEXT | The effective resume after the action |
| `note` | TEXT | The note given with the action, if any |
| `created_at` | TEXT NOT NULL | Local ISO time (seconds) |

Indexes: `idx_job_events_job (job_id, id)` (latest event per job, used by `undo_applied`) and
`idx_job_events_created (created_at)` (the History tab).

### Status lifecycle

```
                    ┌──▶ filtered_out    (rule filter rejected it)
                    ├──▶ skipped         (LLM said skip, or post-checks downgraded it)
 new ──(decide)─────┼──▶ pending_review  (apply + Easily apply)
  │                 ├──▶ manual          (apply, but external "Apply on company site")
  │                 └──▶ failed ──(decide --retry-failed)──▶ new
  └──(same description as another job)──▶ duplicate

 pending_review ──(dashboard)──▶ approved | rejected ──(undo)──▶ pending_review
 pending_review ──(change resume)──▶ pending_review
 manual ──(mark as applied, by hand)──▶ applied ──(undo, only if the latest event is mark_applied)──▶ manual
 approved ──▶ filling ──▶ ready_to_submit ──▶ applied        (form filler, planned)

 Autopilot experiment (company forms, `jobbot auto ...`):
 pending_review ──(auto loop, score >= --min-score: approve, note "auto-approved: ...")──▶ approved
 approved ──(form filled, not submitted: bot_filled)──▶ approved
 approved ──(confirmation page seen: bot_applied)──▶ applied ──(auto undo: undo_bot_applied)──▶ approved
 pending_review | approved ──(posting closed, or not eligible: bot_skipped)──▶ skipped
 skipped ──(auto undo, only if the latest event is bot_skipped: undo_bot_skipped)──▶ pending_review
```

| Status | Set by | Meaning |
|---|---|---|
| `new` | `upsert_listing`, `set_description`, `reset_failed` | Waiting for a decision (decided only once `description` is set) |
| `duplicate` | `set_description` | Same description hash as an existing job |
| `filtered_out` | `save_decision` (`stage == "filter"`) | Rejected by `matcher/filters.py` |
| `skipped` | `save_decision`; autopilot `record_skipped` | LLM skip, or apply downgraded (low score, no role track, no resume). Autopilot: the posting closed (`liveness.CLOSED_REASON`) or a form question your own answer rules out ("not eligible: ..."); the reason is in `review_note` and `error` |
| `pending_review` | `save_decision` | Apply, Easily apply: waits for the user |
| `manual` | `save_decision` | Apply, external apply: the user applies on the company site |
| `failed` | `mark_failed` | Bad LLM output (invalid JSON) after one retry. `LLMUnavailable`, including a timeout (`LLMTimeout`), does not mark jobs; the run stops |
| `approved` / `rejected` | `JobStore.approve` / `reject` (+ `approve_many` / `reject_many`), from a developer action in the dashboard, or (autopilot) `auto_approve` when the developer runs `jobbot auto loop` with a score threshold | The user's review. `undo_review` sends them back to `pending_review` until the filler starts (`filling`) |
| `filling` / `ready_to_submit` | form filler (planned) | Bot fills, stops before Submit |
| `applied` | `JobStore.mark_applied` (dashboard, `manual` jobs applied by hand); autopilot `record_applied` (only on a confirmation caused by the submit) | Applied. A hand-marked `applied` can go back to `manual` with `undo_applied`; an autopilot one back to `approved` with `jobbot auto undo` |

Review transitions are enforced in `JobStore` by `db.REVIEW_TRANSITIONS`; a refused one raises
`ReviewError` and changes nothing. `save_decision` and `mark_failed` only update a `new` job and
`set_description` only a job without a description (otherwise `ReviewError`), so a re-scan or
`decide` (even 2 overlapping runs) never overwrites a review. `decide_pending` counts such a job as `not_saved` and goes on.

## Files in `data/`

| File | Written by | Contents |
|---|---|---|
| `jobs.db` | `JobStore` (CLI and the review dashboard) | The tables above |
| `resume_profiles.json` | `resumes/profiler.py` | Cache of LLM resume summaries, keyed by resume id. Each entry: `sha256` of the file, `file`, `prompt_version`, `model`, `profile` (`headline`, `total_experience_years`, `seniority`, `core_skills`, `other_skills`, `domains`, `highlights`, `summary`). An entry is rebuilt when the file hash, prompt version or model changes. Stale ids are dropped |
| `decisions.jsonl` | `matcher/decide.py` (`Matcher._log`) | Append-only, one JSON object per decision: `ts`, `job` (`title`, `company`, `location`, `url`, `platform`, `description_sha256`) and `decision` (the full `Decision` model, incl. `model`, `prompt_version`, `latency_s`). Used for accuracy review and prompt comparisons |
| `screenshots/` | `browser.save_snapshot`, called by the scanner (`platforms/indeed/scanner.py`) at its failure points; the planned form filler can reuse it | Failure snapshot sets `<YYYYMMDD-HHMMSS-mmm>_<reason>[_<jobkey>].png` + `.html` (local time; full-page PNG; page HTML as UTF-8). Reasons: `goto_error`, `no_cards`, `dom_fallback`, `json_empty`, `no_description` (with the sanitised job key, `[A-Za-z0-9]{1,32}`), `human_timeout`. After each save only the newest `browser.screenshots_keep` (default 50) sets are kept; files not matching that name pattern are never touched. **May contain the signed-in name/email and session tokens:** never share, commit or turn into a fixture without scrubbing |

### Autopilot experiment files in `data/`

| File | Written by | Contents |
|---|---|---|
| `applications.xlsx` | `autopilot/excel.py`, after every `auto apply`, loop cycle and `auto export` | Sheets Applied, Needs you, Summary, rebuilt from `jobs.db`. Cells are written as text, never as formulas. If the file is open in Excel, a dated copy is written next to it |
| `answers.yaml` | the dashboard Questions tab, `jobbot auto questions` | Your own answers to form questions: a list of `{question, options?, answer, saved}`. The filler uses it before the `profile.yaml` rules. Consent and attestation questions are never asked there and never answered from it |
| `questions.json` | `autopilot/answers.QuestionLog` (`auto apply`, loop) | Required questions the filler couldn't answer: `questions` (key -> text, kind, options) and `jobs` (job id -> last try, question keys). A job whose questions were all answered after its last try is filled again before new jobs |
| `liveness.json` | `autopilot/liveness.py` (`auto sweep`, loop) | Job id -> when its posting was last seen open; asked again after `RECHECK_HOURS` (24) |
| `dataset_skipped.json` | `autopilot/datasets.py` (`openapply` source) | Dataset job keys looked at and not kept (closed, region-locked, no description) -> date; forgotten after `SKIP_DAYS` (45) |
| `ats_boards.json` | `autopilot/resolve.py` (`auto alerts`) | Company name -> Greenhouse/Lever/Ashby board found (or none), cached for 7 days |
| `gmail_client_secret.json`, `gmail_token.json` | you; `jobbot auto alerts --connect` | Google OAuth desktop client and the read-only Gmail token. **Credentials:** never share or commit |

## Configuration and personal input files

| File | Committed? | Contents |
|---|---|---|
| `config/settings.example.yaml` | yes | Documented defaults for `llm`, `matching`, `browser`, `scan`, `dashboard` (incl. `browser.screenshots_keep`: newest failure snapshot sets kept, int >= 1, default 50; `browser.chrome_path`: optional path to `chrome.exe` for the plain sign-in window of `jobbot login`, relative to the project root, default unset = auto-detect the standard Windows install folders, checked only when `jobbot login` uses it; `dashboard.port`: 1024–65535, default 8501; `dashboard.list_limit`: max rows per dashboard tab, int >= 1, default 200) |
| `config/settings.yaml` | **no** | The user's overrides (every key optional); validated by `config.Settings` |
| `config/searches.yaml` | yes | Indeed searches (`name`, `query`, `location`, `max_pages`, `fromage`, `sort`, `extra_params`) |
| `config/mnc_companies.txt` | yes | User-maintained MNC list (first source for company type) |
| `config/companies.yaml` | yes | Autopilot: company boards to read, `{greenhouse: [slug, ...], lever: [...], ashby: [...], ...}`; built by `jobbot auto discover` |
| `config/company_candidates.txt` | yes | Autopilot: company names `jobbot auto discover` tries |
| `autopilot:` keys in `config/settings.example.yaml` | yes | Sources (incl. `openapply`, `dataset_platforms`, `dataset_max_age_days`), title/location filters, `daily_apply_limit` (25), `auto_submit` (false), `auto_approve_min_score`, Gmail query |
| `profile.example.yaml` | yes | Template |
| `profile.yaml` | **no** | The candidate's facts (`total_experience_years`, location, remote/relocate, notice period, CTC, extra keys for form answers) |
| `resumes/resumes.example.yaml` | yes | Template |
| `resumes/resumes.yaml` + resume files | **no** | `role_tracks` and resume entries (`id`, `file`, `roles`, `company_type`, `notes`) |
| `tests/fixtures/` | yes | Sample JDs with `expected:` blocks; a trimmed real Indeed results page. Must contain no personal data |

## What is gitignored and why

| Path | Why |
|---|---|
| `resumes/*` (except `resumes.example.yaml`) | Personal documents |
| `profile.yaml` | Personal facts used on forms |
| `config/settings.yaml` | Personal tuning and blacklists |
| `data/` | Job history, decisions, resume summaries, screenshots |
| `browser_profile/` | Indeed session cookies: treat as a credential |
| `browser_profile_ats/` | Autopilot's separate Chrome profile for company forms (no logins, but site cookies) |
| `.venv/`, caches | Build artefacts |

## Backups and destructive changes

`data/jobs.db` is the only copy of the job history. Before a destructive migration (drop, status
rewrite, bulk delete), get the developer's approval and suggest copying `data/jobs.db` first.
