# Implementation plan: review-dashboard

> Lane A: `features/review-dashboard/implementation-plan.md`

| | |
|---|---|
| Spec / request | [specification.md](specification.md) (intent: [README.md](README.md)) |
| Author | AI agent |
| Date | 2026-11-28 |
| Base commit | `c2cf0de` (branch `feature/review-dashboard`; the spec and README are not committed yet) |

## 1. What I understood
`jobbot dashboard` starts a local Streamlit page, bound to `127.0.0.1` with telemetry off. On it
the developer works through the `pending_review` queue: approve, reject, change resume (single
or bulk), undo a review, mark `manual` jobs as applied by hand (and undo that), and read the
history, the skipped/filtered/failed list and the status counts. It never contacts Indeed, never
calls Ollama, and never starts `scan` / `decide`. Every transition is checked inside `JobStore`,
not only in the UI. Each review action writes an append-only history row in the same transaction
as the status change. Migration `0002` adds the review columns and the history table without
touching existing data. The bot's decision columns are never overwritten. Scan and decide must
not overwrite a review status, and the store gets guards for that.

Decisions taken in chat on 2026-11-28 (now recorded in the spec, section 11):
- **Q-1:** undo is allowed while the job is `approved` / `rejected`. It ends at `filling`, which doesn't exist yet.
- **Q-2:** an optional note on approve and reject. It is never required.
- **Q-3:** "mark as applied" sets the same `applied` status the filler will use. It can be undone back to `manual`, but only when the job's latest history entry is `mark_applied`.
- **Q-4:** the skipped/filtered/failed list is read-only.
- **Q-5:** "change resume" offers every resume in the library, with a warning when one doesn't serve the job's role track.
- **Q-6** (not blocking): the plan follows the recommendation, a checkbox per job plus "select all shown".

## 2. Affected layers
| Layer | Impact | Notes |
|---|---|---|
| DB (migrations) | **yes** | `0002_review.sql`: 3 nullable columns on `jobs`, a new `job_events` table and 2 indexes. Non-destructive (section 3) |
| Core logic | yes | `db.py`: review methods, `ReviewError`, transition table, guards on `save_decision` / `set_description`, explicit busy timeout. `pipeline.py`: `decide_pending` skips a job whose status changed under it (M-003). No change to `matcher/`, `llm/`, `resumes/` or `platforms/` |
| Interface | yes | New package `src/jobbot/dashboard/` (`view.py` pure helpers, `app.py` Streamlit page, `launch.py` command builder). New CLI command `jobbot dashboard [--port N]`. `_run_decide` prints the new `not_saved` outcome |
| Config | yes | New optional `dashboard:` section (`port`, `list_limit`) in `config.py` and `config/settings.example.yaml`. No new required keys |
| Prompts | **none** | No prompt, schema or matching change, so no version bump and no `jobbot eval` step |
| Safety rules (`CLAUDE.md`) | no rule change | Rules 1–6 are kept as they are (section 11). Implements the planned "maker-checker" step in `security.md` |
| Dependencies | yes | `streamlit` added to `pyproject.toml` `dependencies` (decided in `CLAUDE.md`, spec section 5) |
| Tests | yes | New: `test_review_store.py`, `test_dashboard_view.py`, `test_dashboard_app.py`, `test_dashboard_launch.py`. Changed: `test_migrations.py` (2 tests assume the schema is only v1), `test_db_pipeline.py` (guards + conflict skip) |
| Docs | yes | `architecture/data.md`, `overview.md`, `security.md`, job-store spec + changelog, new review-dashboard `changelog.md`, `README.md`, `CLAUDE.md` Commands/status/Layout (with the developer's OK), workflow capability table, ADR-0007 + index |

## 3. Database changes
| Migration file | Change | Reversible? |
|---|---|---|
| `src/jobbot/migrations/0002_review.sql` | `ALTER TABLE jobs ADD COLUMN review_resume_id TEXT;` (the developer's resume override; NULL = use the bot's `resume_id`) | yes (new nullable column; old code ignores it) |
| same | `ALTER TABLE jobs ADD COLUMN review_note TEXT;` (note given with the latest approve/reject) | yes |
| same | `ALTER TABLE jobs ADD COLUMN reviewed_at TEXT;` (local ISO time of the latest approve/reject/change-resume; NULL after undo) | yes |
| same | `CREATE TABLE job_events (id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id), action TEXT NOT NULL, from_status TEXT NOT NULL, to_status TEXT NOT NULL, resume_id TEXT, note TEXT, created_at TEXT NOT NULL);` Append-only history. `action` ∈ `approve`, `reject`, `change_resume`, `undo`, `mark_applied`, `undo_applied`. `resume_id` = the effective resume after the action. The FK is documentation only: `PRAGMA foreign_keys` stays off, as today, and jobs are never deleted | yes (new table) |
| same | `CREATE INDEX idx_job_events_job ON job_events (job_id, id);` (latest event per job, used by `undo_applied`) and `CREATE INDEX idx_job_events_created ON job_events (created_at);` (History tab) | yes |

- **No existing column changes meaning and no data is rewritten.** There's no `UPDATE`,
  `DELETE` or `DROP`, so no destructive approval is needed. A backup of `data/jobs.db` before the
  first run is still a good idea, since this is the first migration on a real DB.
- `0001_init.sql` is not edited. The runner applies `0002` inside its `BEGIN IMMEDIATE` transaction,
  where SQLite allows `ALTER TABLE ADD COLUMN`. The file contains no BEGIN/COMMIT/VACUUM/`PRAGMA foreign_keys`.
- `SCHEMA_VERSION` becomes 2 (computed from the files).
- Not added: `applied_at`. The `mark_applied` event holds the time. The form filler adds its own columns later.

## 4. Module interfaces and CLI commands

### `src/jobbot/db.py`
```python
BUSY_TIMEOUT_S: float = 5.0          # sqlite3.connect(path, timeout=BUSY_TIMEOUT_S), BR-12
REVIEW_NOTE_MAX_CHARS: int = 500     # spec section 8

class ReviewError(ValueError):
    """A review action was refused (unknown job, wrong status, bad resume/note). Nothing changed."""
    job_id: int; status: str | None   # current status, None if the job doesn't exist
    # messages: "job #12 not found" / "job #12 is now `approved`; can't approve it"

# action -> (allowed from-statuses, to-status). The single source for section 6 of the spec.
REVIEW_TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "approve":       (frozenset({"pending_review"}), "approved"),        # T-1
    "reject":        (frozenset({"pending_review"}), "rejected"),        # T-2
    "change_resume": (frozenset({"pending_review"}), "pending_review"),  # T-3
    "undo":          (frozenset({"approved", "rejected"}), "pending_review"),  # T-4
    "mark_applied":  (frozenset({"manual"}), "applied"),                 # T-5
    "undo_applied":  (frozenset({"applied"}), "manual"),                 # T-5b (+ latest event check)
}

@dataclass
class BulkResult:
    done: list[int]
    refused: dict[int, str]           # job id -> ReviewError message

def effective_resume(row: sqlite3.Row) -> str | None   # review_resume_id or resume_id

class JobStore:
    # new writes. Each one is a single short BEGIN IMMEDIATE transaction: read status, check,
    # UPDATE ... WHERE id = ? AND status = ?, INSERT job_events, COMMIT. Rolls back on any
    # error. Returns the updated row.
    def approve(self, job_id: int, *, resume_id: str | None = None, note: str | None = None,
                known_resume_ids: Collection[str] | None) -> sqlite3.Row
    def reject(self, job_id: int, *, note: str | None = None) -> sqlite3.Row
    def change_resume(self, job_id: int, resume_id: str, *,
                      known_resume_ids: Collection[str]) -> sqlite3.Row
    def undo_review(self, job_id: int) -> sqlite3.Row        # clears review_* + reviewed_at
    def mark_applied(self, job_id: int, *, note: str | None = None) -> sqlite3.Row
    def undo_applied(self, job_id: int) -> sqlite3.Row       # ReviewError unless latest event is mark_applied
    def approve_many(self, job_ids: Sequence[int], *,
                     known_resume_ids: Collection[str] | None) -> BulkResult
    def reject_many(self, job_ids: Sequence[int], *, note: str | None = None) -> BulkResult
    # new reads
    def list_statuses(self, statuses: Sequence[str], limit: int = 200) -> list[sqlite3.Row]
        # ORDER BY score DESC, decided_at DESC, id DESC (BR-4 "newest decision"; see section 9)
    def history(self, limit: int = 200) -> list[sqlite3.Row]
        # job_events JOIN jobs (title, company), ORDER BY created_at DESC, id DESC
    def reviewed(self, limit: int = 200) -> list[sqlite3.Row]
        # approved/rejected jobs with reviewed_at, newest first (for the Undo list)
```
Rules inside the methods:
- **Resume.** An override `resume_id` must be in `known_resume_ids`. If `known_resume_ids is None`
  (library missing or broken), an override raises `ReviewError`. Approving with no override uses
  `effective_resume(row)`. If that is `None`, or the library is loaded and doesn't contain it, it
  raises `ReviewError("resume 'x' is not in the library; pick another")` (spec error table).
  With no library, the bot's resume is accepted (AC-16).
- **Note.** It is stripped, and empty becomes `None`. Longer than `REVIEW_NOTE_MAX_CHARS` raises
  `ReviewError` (refused, not cut). It is stored with a `?` parameter.
- **What the bot set is never changed.** `resume_id`, `decision`, `score`, `reason` and `decision_json` are never written by these methods (AC-4).
- **Bulk.** Each id runs as its own transaction, and a `ReviewError` goes into `refused` while the
  others continue (spec section 6). `sqlite3.OperationalError` (busy) is **not** caught here: the
  whole action stops and the dashboard shows "database busy" (spec error table).

Guards for BR-12:
- **`save_decision`:** `UPDATE ... WHERE id = ? AND status = 'new'`. If no row is updated it raises
  `ReviewError` and the job is unchanged. Today only `new` jobs are passed to it (`to_decide`), so this is defence in depth.
- **`set_description`:** `... WHERE id = ? AND description IS NULL`. Otherwise it raises
  `ReviewError`. The scanner already checks `needs_description` first, so behaviour is unchanged.
- **`upsert_listing`:** already keeps the status and decision; it doesn't change.

### `src/jobbot/pipeline.py`
`decide_pending`: if `save_decision` raises `ReviewError` (the job's status changed while the LLM
was thinking), **skip that job and continue**. It counts `stats.by_status["not_saved"]`, calls
`on_decision(i, n, job, decision, "not_saved")`, and leaves the job's current status alone.
Stop-or-skip choice (M-003): **skip**, because one job's state says nothing about the LLM or the
other jobs. Both cases are tested. `_run_decide` in `cli.py` already prints any status string. I
add `"not_saved": "yellow"` to `STATUS_COLORS`.

### `src/jobbot/config.py`
```python
class DashboardSettings(BaseModel):
    port: int = Field(default=8501, ge=1024, le=65535)
    list_limit: int = Field(default=200, ge=1)   # max rows per tab (no paging, Q-6)
Settings.dashboard: DashboardSettings = Field(default_factory=DashboardSettings)
```

### `src/jobbot/dashboard/view.py` (pure, no Streamlit import)
```python
INDEED_HOST_SUFFIX = "indeed.com"
def safe_indeed_url(url: str | None) -> str | None
    # urlsplit: scheme == "https", no userinfo, hostname == "indeed.com" or endswith ".indeed.com"
def md_escape(text: str) -> str
    # backslash-escapes Markdown/HTML-significant characters (\ ` * _ { } [ ] ( ) # + - . ! | < > ~ $ :)
    # for the places Streamlit renders Markdown (widget/expander labels); ":" also stops
    # Streamlit's ":emoji:" and ":color[...]" directives
@dataclass(frozen=True)
class JobCard: id, title, company, location, easy_apply, remote, score, reason, resume_id,
               role_track, description, link (safe url or None), raw_url, warnings: list[str]
def job_card(row: sqlite3.Row, library: ResumeLibrary | None) -> JobCard
    # role_track from row_decision(row); warning if the effective resume isn't in the library
@dataclass(frozen=True)
class ResumeChoice: id: str; label: str; serves_track: bool
def resume_choices(library: ResumeLibrary, role_track: str | None) -> list[ResumeChoice]
    # every resume (Q-5); label adds "(doesn't serve <track>)" when roles lack the track
```

### `src/jobbot/dashboard/app.py` (the Streamlit script)
```python
def render(db_path: Path, resumes_dir: Path, *, list_limit: int) -> None   # the whole page
def main() -> None                                                          # load_settings() -> render(...)
if __name__ == "__main__": main()     # Streamlit runs the file as __main__
```
- It imports only `streamlit`, `jobbot.config`, `jobbot.db`, `jobbot.resumes.library` and
  `jobbot.dashboard.view`. It never imports `jobbot.cli`, `llm`, `matcher`, `browser`, `platforms` or `playwright` (AC-17).
- **Rendering rules (BR-14):** scraped and LLM text is shown only with `st.text()` (plain) or
  inside `st.dataframe` (plain cells, no link columns). Widget and expander labels that contain a
  title or company go through `md_escape`. `unsafe_allow_html`, `st.html`, `st.markdown(<untrusted>)`
  and `st.write(<untrusted str>)` are never used. The only link is `st.link_button("Open on Indeed",
  card.link)`, and only when `safe_indeed_url` accepts the URL. Otherwise the raw URL is shown with `st.text`.
- **One `JobStore` per rerun** (`with JobStore(db_path) as store:`). No `st.cache_*` for data (A-2).
  If `db_path` doesn't exist, it shows "No jobs yet: run `jobbot scan`" with all counts at 0,
  and **does not create the file** (AC-16).
- **Library.** `load_library` is wrapped in `try`. On a `ConfigError` the library is `None`, the error is shown with `st.warning`, and "change resume" is disabled (AC-16).
- **Actions.** Button callbacks (`on_click`) call the store method, put a success message or the
  `ReviewError` message in `st.session_state["flash"]`, and the page shows it after the rerun.
  `sqlite3.OperationalError` containing "locked" becomes "Database busy (a scan or decide may be
  running); try again." Nothing is half-written, because every write is one transaction.

### `src/jobbot/dashboard/launch.py` (pure)
```python
APP_PATH: Path = Path(__file__).with_name("app.py")
def streamlit_command(port: int, app_path: Path = APP_PATH) -> list[str]
    # [sys.executable, "-m", "streamlit", "run", str(app_path),
    #  "--server.address", "127.0.0.1", "--server.port", str(port),
    #  "--server.headless", "true",              # no browser auto-open, no first-run email prompt
    #  "--browser.gatherUsageStats", "false",    # Streamlit's default is true (BR-13)
    #  "--client.toolbarMode", "minimal"]        # hides Deploy and other streamlit.io links
def streamlit_env(base: Mapping[str, str]) -> dict[str, str]
    # copy + STREAMLIT_BROWSER_GATHER_USAGE_STATS="false", STREAMLIT_SERVER_ADDRESS="127.0.0.1"
def port_in_use(port: int) -> bool   # try bind 127.0.0.1:port (local only)
```

### CLI: `jobbot dashboard`
```
jobbot dashboard [--port N]
```
- `--port` defaults to `dashboard.port` (8501).
- If the port is in use: `Error: port N is already in use. Is the dashboard already running? Try --port M.` and exit 1.
- Otherwise it prints `Review dashboard: http://127.0.0.1:N (Ctrl+C to stop)` and runs
  `subprocess.run(streamlit_command(port), env=streamlit_env(os.environ))`. The child's exit code is passed on, and Ctrl+C exits 0.
- It doesn't load the LLM and doesn't open Chrome.

## 5. Dashboard screens
**Header** (every rerun): the title, a "Refresh" button, and a one-line status count from
`store.counts()` (AC-11). Then any flash message, and the library warning if the library is missing.

| Tab | Reads | Per-item actions (widget key) → store call → transition |
|---|---|---|
| **Review (N)** | `list_statuses(["pending_review"], list_limit)` → `job_card` | Checkbox `sel-{id}` (label: escaped title @ company). Text: company, location, `Easily apply` / `remote` flags, score, reason, resume + role track, warnings. "Open on Indeed" link. Expander "Description" (collapsed), `st.text`. Selectbox `resume-{id}` (`resume_choices`, default = effective resume; disabled without a library). Text input `note-{id}` (`max_chars=500`). Buttons: `approve-{id}` → `approve(id, resume_id=<chosen if ≠ effective>, note, known_resume_ids)` (T-1). `reject-{id}` → `reject(id, note)` (T-2). `resume-save-{id}` → `change_resume(...)` (T-3) |
| (bulk bar, top of Review) | the selected `sel-*` | `select-all` checkbox (selects the shown cards), `bulk-note`, `bulk-approve` → `approve_many` (T-1 each), `bulk-reject` → `reject_many` (T-2 each). Shows "approved 2, refused 1: job #7 is now `rejected`" (AC-5) |
| **Manual (N)** | `list_statuses(["manual"])`, plus `applied` jobs whose latest event is `mark_applied` | Per job: title/company/location (text), effective resume, the link (or plain URL). `applied-{id}` → `mark_applied` (T-5). In the "Applied by hand" section, `undo-applied-{id}` → `undo_applied` (T-5b) |
| **History** | `reviewed(list_limit)` and `history(list_limit)` | "Reviewed" list: `undo-{id}` → `undo_review` (T-4). Events table (`st.dataframe`): time, job #, title, company, action, from → to, resume, note (AC-9) |
| **Skipped / filtered / failed** | `list_statuses(["skipped","filtered_out","failed","duplicate"])` | `st.dataframe`: id, status, score, title, company, reason or `error`. **No buttons** (AC-10, Q-4) |

## 6. Test plan
All tests use a `tmp_path` DB and a `tmp_path` `resumes.yaml` with dummy files. Nothing needs Ollama,
a browser or the network. App tests use `streamlit.testing.v1.AppTest.from_function(...)`, with
the DB and resumes paths passed as kwargs; it runs in-process with no server. None of these tests
need `-m llm`.

| AC | Test (file::name) or check | Needs LLM? |
|---|---|---|
| AC-1 | `test_dashboard_app.py::test_queue_lists_pending_in_score_order_with_fields`; `test_dashboard_view.py::test_job_card_fields_and_role_track`; `test_review_store.py::test_list_statuses_order` | no |
| AC-2 | `test_review_store.py::test_approve_sets_status_time_and_event`; `test_dashboard_app.py::test_approve_button` | no |
| AC-3 | `test_review_store.py::test_reject_with_note`, `::test_note_trimmed_empty_none_too_long_refused`; `test_dashboard_app.py::test_reject_button_with_note` | no |
| AC-4 | `test_review_store.py::test_approve_with_override_keeps_bot_choice`, `::test_override_not_in_library_refused`, `::test_override_without_library_refused`, `::test_change_resume_without_approving`, `::test_approve_refused_when_bot_resume_not_in_library`; `test_dashboard_view.py::test_resume_choices_all_with_track_warning` | no |
| AC-5 | `test_review_store.py::test_approve_many_partial`, `::test_reject_many_partial`; `test_dashboard_app.py::test_bulk_approve_reports_refused` | no |
| AC-6 | `test_review_store.py::test_undo_returns_to_queue_clears_fields_keeps_history[approved/rejected]` | no |
| AC-7 | `test_review_store.py::test_refused_transitions_change_nothing` (parametrised over every action × every status not allowed for it, from `REVIEW_TRANSITIONS`, plus `filling`/`ready_to_submit`; checks that the row and `job_events` are unchanged), `::test_unknown_job_refused` | no |
| AC-8 | `test_review_store.py::test_mark_applied_and_undo_applied`, `::test_undo_applied_refused_unless_latest_event_is_mark_applied`; `test_dashboard_app.py::test_manual_tab_mark_applied_and_undo` | no |
| AC-9 | `test_review_store.py::test_history_newest_first`; `test_dashboard_app.py::test_history_tab_lists_events_newest_first` | no |
| AC-10 | `test_dashboard_app.py::test_skipped_tab_lists_reason_and_error_and_has_no_buttons` | no |
| AC-11 | `test_dashboard_app.py::test_header_counts_match_store` | no |
| AC-12 | `test_review_store.py::test_rescan_and_decide_leave_review_untouched` (`upsert_listing` + `decide_pending` with a fake matcher); `test_db_pipeline.py::test_save_decision_refuses_non_new_job`, `::test_set_description_refuses_when_present`, `::test_decide_pending_skips_job_whose_status_changed` (skip case) next to the existing stop cases | no |
| AC-13 | `test_migrations.py::test_init_migration_matches_legacy_schema` (changed: applies only `0001` and compares), `::test_existing_v1_db_opens_with_real_migrations` (changed: v1 objects kept, new ones added, rows have NULL review fields, `user_version == 2`), new `::test_fresh_db_has_review_columns_and_events_table`, `::test_review_migration_is_non_destructive` (no `DROP`/`UPDATE`/`DELETE` in `0002`). The existing `::test_reopen_is_idempotent` covers "no re-run" | no |
| AC-14 | `test_dashboard_launch.py::test_command_binds_localhost_and_disables_stats`, `::test_env_disables_stats`, `::test_cli_dashboard_runs_streamlit_with_port` (patched `subprocess.run`), `::test_cli_dashboard_port_in_use`. **Manual:** run `jobbot dashboard`, open DevTools → Network, reload and use every tab; every request goes to `127.0.0.1` | no |
| AC-15 | `test_dashboard_view.py::test_safe_indeed_url` (cases: https in.indeed.com OK; `http://`, `javascript:`, `https://indeed.com.evil.com`, `https://evilindeed.com`, `https://in.indeed.com@evil.com`, `None` → `None`), `::test_md_escape_neutralises_links_images_html`; `test_dashboard_app.py::test_description_and_reason_rendered_as_plain_text` (Markdown image/link and `<script>` come back as literal `text` elements, and no markdown element contains them); `test_dashboard_launch.py::test_dashboard_source_has_no_raw_html` (grep: no `unsafe_allow_html`, no `st.html`) | no |
| AC-16 | `test_dashboard_app.py::test_no_db_shows_empty_state_and_creates_no_file`, `::test_missing_resumes_yaml_disables_change_and_approve_works`; `test_review_store.py::test_approve_without_library_uses_bot_resume` | no |
| AC-17 | `test_dashboard_launch.py::test_app_imports_no_llm_browser_or_platform`: `sys.executable -c "import jobbot.dashboard.app, sys; ..."` in a fresh process, which checks that none of `jobbot.llm`, `jobbot.matcher`, `jobbot.browser`, `jobbot.platforms`, `jobbot.cli`, `playwright` is in `sys.modules`. Plus review | no |
| AC-18 | Review grep (M-001): `review_resume_id`, `job_events`, `approved`, `jobbot dashboard` in `data.md`, `overview.md`, the job-store spec, `README.md`, `CLAUDE.md` | no |
| AC-19 | `.venv\Scripts\python -m pytest`, `.venv\Scripts\ruff check src tests`, `.venv\Scripts\ruff format --check src tests`, run in the review and the output pasted | no |

Extra error-path tests (M-002, every branch gets a test):
- `test_review_store.py::test_busy_db_raises_and_writes_nothing`: a second connection holds `BEGIN IMMEDIATE`, and the timeout is patched to 0.1 s.
- `test_dashboard_app.py::test_db_busy_shows_message`: the store method is patched to raise `OperationalError("database is locked")`.
- `test_dashboard_app.py::test_stale_status_action_shows_refusal`: the job is changed between render and click.
- `test_dashboard_app.py::test_bot_resume_missing_shows_warning`.
- `test_review_store.py::test_busy_timeout_is_named_constant`.
- `test_config` coverage of `DashboardSettings` bounds (in `test_dashboard_launch.py`).

## 7. Implementation steps
1. **Dependency and spike.** Add `streamlit>=1.40,<2` to `pyproject.toml` and install it with
   `uv pip install --python .venv\Scripts\python.exe -e ".[dev]"`. Record the installed version in the
   review. Check three things in a scratch script, not committed:
   - `AppTest.from_function(..., kwargs=...)` works
   - `st.text` wraps long text
   - which elements AppTest exposes (`at.text`, `at.dataframe`, `at.button(key=)`)

   If kwargs aren't supported, pass the paths through `st.session_state` or env vars
   instead, and note the change in the review.
2. **Migration.** Write `0002_review.sql`. Update and add the migration tests (AC-13). Run `pytest tests/test_migrations.py`.
3. **Store.** Add `BUSY_TIMEOUT_S`, `ReviewError`, `REVIEW_TRANSITIONS`, the write helper,
   the review methods, the reads and `effective_resume`. Add the guards on `save_decision` /
   `set_description`. Write `test_review_store.py` and the `test_db_pipeline.py` additions (AC-2–9, 12, 16 store parts).
4. **Pipeline.** Add the `not_saved` skip in `decide_pending` and `STATUS_COLORS["not_saved"]`, with tests (skip case next to the existing stop cases).
5. **Config.** Add `DashboardSettings` and the `dashboard:` block in `config/settings.example.yaml`.
6. **View helpers.** Write `dashboard/__init__.py` and `view.py`, plus `test_dashboard_view.py` (AC-1, 4, 15).
7. **Page.** Write `dashboard/app.py` and `test_dashboard_app.py` (AC-1–3, 5, 8–11, 15, 16, error paths).
8. **Launcher and CLI.** Write `dashboard/launch.py` and the `jobbot dashboard` command, plus `test_dashboard_launch.py` (AC-14, 15 grep, 17).
9. **Docs (AC-18).**
   - `architecture/data.md`: v2 schema, the `job_events` table, new columns, the lifecycle diagram
     with `manual → applied → manual`, and "set by" for `approved` / `rejected` / `applied`.
   - `architecture/overview.md`: the dashboard modules and the capability status.
   - `architecture/security.md`: T-12 and T-8/T-9 controls for rendering, and approval flow step 2 marked built.
   - The job-store `specification.md` (new transitions, the guards) and its `changelog.md`.
   - A new `features/review-dashboard/changelog.md`.
   - `README.md` commands.
   - `CLAUDE.md`: Commands, status line, Layout (I'll ask the developer before editing).
   - The workflow section 13 table.
   - `ADR-0007` and the `decisions/README.md` index.
10. **Checks.** Run `pytest`, `ruff check src tests` and `ruff format --check src tests`.
    Manual "Done when" walkthrough on a copy of the developer's DB, or on a `tmp` DB seeded from a
    fixture: approve one, reject one, change resume on a third, undo one, mark a manual job applied.
    Do the DevTools network check (AC-14). Then the common-mistakes log check.

## 8. Risks
- **Streamlit is a heavy dependency** (pandas, pyarrow, tornado, ...). It makes the install bigger. It's accepted (`CLAUDE.md`), but worth knowing.
- **Streamlit telemetry and remote assets.** `gatherUsageStats` defaults to on. It's switched off
  both by flag and by env var, and tested. Fonts are bundled; maps, which use Mapbox, are never used.
  The DevTools check confirms there's no outside traffic. A future Streamlit version could add new
  phone-home behaviour, so the `<2` upper bound plus the manual check after upgrades is the guard.
- **Markdown in labels.** Streamlit renders a subset of Markdown, including links and images, in
  widget and expander labels. Any untrusted text in a label must go through `md_escape`. The AC-15 app
  test covers the card's checkbox label and the description.
- **Locking.** In SQLite's default rollback-journal mode, a long reader can block a writer. All
  reads are short, the CLI commits per job, and the busy timeout is 5 s. WAL mode is **not** turned
  on: that would be a lasting DB setting outside the migration files. If "database busy" shows up
  often during scans, propose WAL as a separate change.
- **Changing two existing migration tests.** They assumed the schema stops at v1. This is a test
  change only, not a migration edit. `0001` stays byte-identical.
- **New `ReviewError` from `save_decision` / `set_description`.** Today these calls can't be reached
  with a reviewed job. The pipeline skips on it and the scanner never hits it, because it checks `needs_description` first.

## 9. Open questions and assumptions
- **Spec conflict (BR-4 / A-1):** the spec says "newest decision (same as `list_jobs` today)", but
  `list_jobs` orders by `updated_at`, which a re-scan also changes. Plan: the new `list_statuses`
  orders by `score DESC, decided_at DESC, id DESC` ("newest decision"), and `jobbot jobs` keeps
  `list_jobs` unchanged. The developer can choose `updated_at` instead.
- **Manual jobs: no resume change.** The spec offers "change resume" only in the review queue. A
  manual job shows the bot's resume. Assumption: that's enough for now.
- **Undo of reviewed jobs** lives in the History tab ("Reviewed" list), not in the Review tab.
  Assumption: that's where a misclick is looked for.
- **Q-6** follows the recommendation: there's no paging, at most `dashboard.list_limit` (200) rows per
  tab, and "select all shown". The tab title shows the full count when it's higher than the limit.
- **A-2 to A-4** are kept as written in the spec.
- **`ReviewError` name:** it's also used by the BR-12 guards, so one error type covers "refused state change".

## 10. ADRs needed
- **ADR-0007: Local Streamlit review dashboard and review history.** This covers:
  - Streamlit is run as a subprocess by `jobbot dashboard`, bound to `127.0.0.1`, with telemetry
    off by flag and env var, and untrusted text rendered as plain text.
  - Review transitions are enforced in `JobStore` through `REVIEW_TRANSITIONS`.
  - The history is an append-only `job_events` table, which the form filler will reuse.

  It's written in step 9, with status Proposed until the developer accepts it.

## 11. Safety rules (`.claude/rules/safety.md`)
| Rule | How it's kept |
|---|---|
| 1. Never auto-submit | The dashboard fills and submits nothing. `approved` is only set by a button the developer clicks (single or bulk). There's no automatic path, and `save_decision` can never produce `approved` (BR-1) |
| 2. Everything local | Bound to `127.0.0.1`, `gatherUsageStats=false` (flag + env, tested), toolbar minimal, no remote assets, no LLM or Indeed calls, plus the import-graph test (AC-14, AC-17) and the DevTools check |
| 3. Protect the Indeed account | No browser and no Indeed traffic from the dashboard. Links open in the developer's own browser. No change to the scanner's pacing or caps |
| 4. Personal data gitignored | Only `data/jobs.db` is written. No new files in the repo except code, tests and docs. Fixtures are synthetic (no real jobs or resumes). No `.streamlit/` folder is added to the repo (all settings are launch flags). Anything Streamlit keeps in the user's home folder stays outside the repo |
| 5. Never invent form facts | Not touched (no forms) |
| 6. Untrusted input | Plain-text rendering and `md_escape` for labels. The link is only shown for `https://*.indeed.com`. SQL uses `?` parameters only. Resume ids are checked against the library. Notes are length-limited |
| 7. Approval files | No `plan-approval.md` is created by this plan |
