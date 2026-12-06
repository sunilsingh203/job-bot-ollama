# Implementation plan: apply-assist

> Lane A: `features/apply-assist/implementation-plan.md`

| | |
|---|---|
| Spec / request | [specification.md](specification.md) (intent: [README.md](README.md)) |
| Author | AI agent |
| Date | 2026-12-06 |
| Base commit | `fdfc320` (branch `feature/apply-assist`; the README and spec are not committed yet) |

## 1. What I understood
Step 4 of the pipeline without any browser automation. The dashboard gets an **Apply** tab that
lists the `approved` jobs, oldest approval first. Each card has: the job's facts; an **Open on
Indeed** link (only for a safe `https://*.indeed.com` URL) that opens in the developer's own
browser; the effective resume with its file name and an **Open resume folder** button (Explorer
with the file selected); ready answers to common screening questions built **only** from
`profile.yaml`, each in a code block with Streamlit's copy button ("not in profile" when a value
is missing); and **Mark applied** with an optional note. Mark applied moves `approved → applied`
through `JobStore` with a `mark_applied` history row. **Undo applied** sends the job back to where
it came from (`approved` or `manual`). The tab shows "Applied today: N / L" with a warning at the
limit (warning only, Q-1). New optional `profile.yaml` fields (Q-2) and one config key
(`apply.daily_limit`, default 25). No LLM (Q-3), no network, no Indeed traffic, no migration.
The planned `filling` / `ready_to_submit` statuses and the Playwright form filler are dropped,
recorded in ADR-0009.

## 2. Affected layers
| Layer | Impact | Notes |
|---|---|---|
| DB (migrations) | **none** | `job_events` already has `action`, `from_status`, `to_status`, `note`, `created_at`. No `0003` file |
| Core logic | yes | `db.py`: `mark_applied` also from `approved`; `undo_applied` returns to the `from_status` of the event it undoes; new reads `approved_queue`, `applied_today`; `hand_applied` gets an `origin` filter; lifecycle docstring. New `src/jobbot/answers.py` (pure: profile → ready answers). No change to `matcher/`, `llm/`, `pipeline.py` or `platforms/` |
| Interface | yes | Dashboard: new Apply tab (`app.py`), new `dashboard/files.py` (resume path check + open folder). **No CLI change** |
| Config | yes | `ApplySettings.daily_limit` in `config.py` + `config/settings.example.yaml`. `Profile` gains optional fields; `load_profile` turns a pydantic error into `ConfigError`. `profile.example.yaml` gets placeholder keys |
| Prompts | **none** | No prompt, schema or matching change: no version bump, no `jobbot eval` step |
| Safety rules (`CLAUDE.md`) | wording only, **with the developer's OK** | Rule 1 and 3 get stronger (no bot on Indeed at all). Text that mentions the filler / "daily cap on fills" / `ready_to_submit` is updated (section 7, step 9) |
| Dependencies | none | `subprocess`, `sys`, `pathlib` from the standard library. Copy uses `st.code`'s built-in copy button (Streamlit 1.67 installed), no custom JavaScript (A-3 confirmed) |
| Tests | yes | New: `tests/test_answers.py`, `tests/test_dashboard_files.py`, `tests/test_apply_store.py`, `tests/test_dashboard_apply.py`, `tests/test_config_apply.py`. Existing review tests unchanged (section 6, AC-15) |
| Docs | yes | ADR-0009 + index, `CLAUDE.md` (with OK), `architecture/data.md`, `overview.md`, `security.md`, review-dashboard spec note + changelog, apply-assist `changelog.md`, `README.md`, workflow capability table, `.claude/rules/indeed.md` and `safety.md` wording (with OK) |

## 3. Database changes
**None.** No migration file; `SCHEMA_VERSION` stays 2. `0001` / `0002` are not touched.

What the existing columns are used for:
- `job_events` row per Mark applied / Undo applied (as today). `from_status` = `approved` or
  `manual` tells the two origins apart (BR-10, BR-12).
- `jobs.review_note` gets the Mark applied note (as for `manual` today, AC-8).
- `jobs.reviewed_at` and `jobs.review_resume_id` are **not** changed by Mark applied / Undo
  applied, so an undone job returns to the same place in the Apply list with the same resume.

Every `UPDATE jobs` in `db.py` and its guard (M-007): `upsert_listing` (listing metadata only,
never `status`), `set_description` (`AND description IS NULL`), `save_decision` and `mark_failed`
(`AND status = 'new'`), `reset_failed` (`WHERE status = 'failed'`), `_review` (`AND status = ?`,
under `BEGIN IMMEDIATE`, transition table). None can move an `approved` or `applied` job except
`_review`. The new transitions go through `_review`; no new `UPDATE` is added.

## 4. Module interfaces and CLI commands

### `src/jobbot/db.py`
```python
# action -> (allowed from-statuses, to-status). None = the plan picks it (undo_applied).
REVIEW_TRANSITIONS: dict[str, tuple[frozenset[str], str | None]] = {
    ...unchanged approve / reject / change_resume / undo...
    "mark_applied": (frozenset({"manual", "approved"}), "applied"),  # T-5, T-8
    "undo_applied": (frozenset({"applied"}), None),                  # T-5b, T-8b (BR-12)
}
```
- `_Plan` returns `(updates, event_resume, to_status | None)`. `_review` uses the table's
  to-status; when it is `None`, the plan must return one, and it must be in
  `REVIEW_TRANSITIONS["mark_applied"][0]` (`manual` / `approved`), else `ReviewError`. Everything
  else in `_review` is unchanged (one `BEGIN IMMEDIATE` transaction, `WHERE id = ? AND status = ?`,
  event row, rollback on error).
- `mark_applied(job_id, *, note=None) -> Row`: unchanged signature; now allowed from `approved`
  too. Sets `review_note` = cleaned note (as today); event `mark_applied`, `from_status` =
  current status, `resume_id` = effective resume. Refused from every other status (AC-10).
- `undo_applied(job_id) -> Row`: the latest event must be `mark_applied` (as today, else
  `ReviewError("... not marked applied by hand ...")`). The job returns to **that event's
  `from_status`**. Back to `manual`: `review_note = None` (as today). Back to `approved`:
  `review_note` = the note of the job's latest `approve` event (the value it had before Mark
  applied; see section 9, A-7).
- `hand_applied(limit=..., *, origin: str | None = None) -> list[Row]`: as today, plus, when
  `origin` is given, only jobs whose latest `mark_applied` came from that status. The Manual tab
  passes `origin="manual"`, the Apply tab `origin="approved"`. Default `None` keeps today's result.
- New reads:
  ```python
  def approved_queue(self, limit: int = DEFAULT_LIST_LIMIT) -> list[sqlite3.Row]
      # status = 'approved' ORDER BY reviewed_at ASC, id ASC LIMIT ?   (BR-2)
  def applied_today(self, today: date | None = None) -> int
      # BR-10: jobs whose latest event is a mark_applied FROM 'approved' with created_at in
      # [today 00:00, tomorrow 00:00) local time, and status = 'applied'. Each job counts once.
      # `today` defaults to date.today(); tests pass it.
  ```
  `applied_today` SQL (parameters only):
  ```sql
  SELECT COUNT(*) FROM job_events e JOIN jobs j ON j.id = e.job_id
  WHERE e.action = 'mark_applied' AND e.from_status = 'approved'
    AND e.created_at >= ? AND e.created_at < ? AND j.status = 'applied'
    AND e.id = (SELECT MAX(id) FROM job_events WHERE job_id = e.job_id)
  ```
  The range compare works because `created_at` is local `isoformat(timespec="seconds")` (A-5) and
  uses `idx_job_events_created`.
- Module docstring lifecycle: `approved -> applied -> approved` (Mark applied / undo), the
  filler line removed, `filling` / `ready_to_submit` described as dropped.

### `src/jobbot/answers.py` (new, pure: imports only `jobbot.config`)
```python
NOT_IN_PROFILE = "not in profile"

@dataclass(frozen=True)
class Answer:
    question: str        # the label shown, e.g. "Total experience (years)"
    answer: str | None   # the text to copy; None = not in profile
    key: str             # the profile key it comes from, e.g. "skill_years.java"

def ready_answers(profile: Profile) -> list[Answer]
```
Fixed list, in this order (BR-7). The question wording is final here:

| Question label | From | Format |
|---|---|---|
| Total experience (years) | `total_experience_years` | number, `0.8`, `1` (no `.0`) |
| Experience with `<skill>` (years) | `skill_years`, one line per skill, profile order | number |
| Current location | `current_location` | text |
| Preferred locations | `preferred_locations` | `", "`-joined |
| Willing to relocate? | `open_to_relocate` | Yes / No |
| Open to remote work? | `open_to_remote` | Yes / No |
| Notice period (days) | `notice_period_days` | integer (`0` stays `0`) |
| Current CTC (LPA) | `current_ctc_lpa` | number |
| Expected CTC (LPA) | `expected_ctc_lpa` | number |
| Highest degree | `highest_degree` | text |
| Graduation year | `graduation_year` | integer |
| Authorised to work in India? | `authorized_to_work_in_india` | Yes / No |
| *each* `custom_answers[i].question` | `custom_answers[i].answer` | text as written |

**Never invent (BR-6).** A value is "in the profile" only when the key is present in
`profile.yaml` **and** not empty. `open_to_remote` / `open_to_relocate` have defaults (`True`) in
`Profile` today, so presence is checked with `profile.model_fields_set`: a missing key shows
"not in profile", not "Yes". `None`, `""` and `[]` also show "not in profile".

### `src/jobbot/config.py`
```python
class ApplySettings(BaseModel):
    daily_limit: int = Field(default=25, ge=1)   # BR-10: warning only
Settings.apply: ApplySettings = Field(default_factory=ApplySettings)

GRADUATION_YEAR_MIN = 1950
GRADUATION_YEAR_MAX = 2100

class CustomAnswer(BaseModel):
    question: str   # stripped, min length 1
    answer: str     # stripped, min length 1

class Profile(BaseModel):          # extra="allow" kept
    ...existing fields unchanged...
    skill_years: dict[str, float] = {}           # values >= 0 (validator), keys non-empty
    highest_degree: str | None = None
    graduation_year: int | None = Field(None, ge=GRADUATION_YEAR_MIN, le=GRADUATION_YEAR_MAX)
    authorized_to_work_in_india: bool | None = None
    custom_answers: list[CustomAnswer] = []
```
- `load_profile` catches `pydantic.ValidationError` and raises `ConfigError(f"Invalid {path}:\n{e}")`
  (same as `load_library`). The CLI already catches `ConfigError` where it loads the profile, so
  an invalid profile now prints a clear message instead of a traceback. Nothing else changes for
  `match` / `decide`.
- `apply.daily_limit` rejects `0`, `-1`, `"many"` and `2.5` (pydantic int, `ge=1`).

### `src/jobbot/dashboard/files.py` (new; no Streamlit import)
```python
@dataclass(frozen=True)
class ResumeFile:
    resume_id: str | None
    file_name: str | None      # entry.file as written in resumes.yaml
    path: Path | None          # resolved, inside the resumes folder, exists; else None
    problem: str | None        # message shown instead of the button

def resume_file(library: ResumeLibrary | None, resume_id: str | None,
                library_error: str | None = None) -> ResumeFile
    # None library -> "Resume library not loaded: <error>"; unknown id / no resume ->
    # "Resume file not found: <id>"; path outside resumes dir -> "Resume path is outside the
    # resumes folder: <file>"; missing file -> "Resume file not found: <file>".
    # Check: path = library.path_of(entry).resolve(); path.is_relative_to(base_dir.resolve())
    #        and path.is_file().

Launcher = Callable[[list[str]], object]

def open_in_file_manager(path: Path, *, launcher: Launcher = subprocess.Popen,
                         platform: str = sys.platform) -> bool
    # Windows: launcher(["explorer.exe", "/select,", str(path)]) -> True (argument list, no
    # shell; explorer's exit code is not checked, it returns 1 even on success).
    # Other platforms, or OSError from the launcher: False (the page then shows the path).
```
`resume_file` is called again inside the button callback, so a file deleted after the page was
drawn is caught at click time. The page always shows the resolved path as text in a code block
too, so the developer can copy it if Explorer doesn't open (also covers odd file names).

### `src/jobbot/dashboard/view.py`
- `STATUS_ORDER`: drop `filling` and `ready_to_submit` (an unknown status is still listed after
  the known ones, so nothing breaks).
- `JobCard` / `job_card` reused as is for Apply cards.

### CLI
No new command or flag. `jobbot dashboard` passes the new settings through (`app.main`).

## 5. Dashboard screens
Tabs: **Review (n) · Apply (n) · Manual (n) · History · Skipped / filtered / failed (n)** (A-1).

`render(db_path, resumes_dir, *, list_limit, profile_path: Path | None = None,
daily_limit: int = 25)`. `main()` passes `config.PROFILE_PATH` and `settings.apply.daily_limit`.
The defaults keep the existing `AppTest` harness working unchanged; with `profile_path=None` the
Apply tab shows "profile.yaml not configured" instead of answers. Tests pass a `tmp_path` profile.
The profile is loaded once per rerun (`load_profile`, `ConfigError` caught → message).

**Apply tab** (`_apply_tab`):
| Element | Calls | Transition |
|---|---|---|
| "Applied today: N / L" (`st.text`); `st.warning` when N ≥ L | `store.applied_today()` | – |
| Empty state "No approved jobs. Approve some in the Review tab." | – | – |
| Profile error box (if `load_profile` failed), answers hidden | – | – |
| Per approved job (`store.approved_queue(limit)`, `job_card`): title/company (`md_escape` in the container label or `st.text`), location + flags, resume id + file name, warnings, `_job_link` (reuses `safe_indeed_url`), description expander (`st.text`) | – | – |
| **Open resume folder** (`folder-<id>`), or the `problem` text; resolved path in `st.code` | `files.resume_file`, `files.open_in_file_manager` | – |
| Ready answers expander (expanded): each answer `st.text(question)` + `st.code(answer, language=None)` (copy button); missing → `st.text("not in profile")` | `answers.ready_answers` | – |
| Note `apply-note-<id>` (`max_chars=REVIEW_NOTE_MAX_CHARS`), **Mark applied** `apply-applied-<id>` | `store.mark_applied(id, note=...)` via `_run` | T-8 `approved → applied` |
| Section "Applied from this list": recent hand-applied jobs with `origin="approved"`, **Undo applied** `apply-undo-<id>` | `store.hand_applied(limit, origin="approved")`, `store.undo_applied` | T-8b `applied → approved` |

Flash messages: "Job #N marked as applied." / "Job #N is back in the Apply list." (undo from the
Manual tab keeps "... back in the manual list."; the message is picked from the returned row's
status). A refused action shows the `ReviewError` text, as today. DB busy → `DB_BUSY`, as today.

**Manual tab:** `hand_applied(limit, origin="manual")` so Indeed jobs don't show there. Nothing else changes.

All untrusted text uses `st.text` / `st.code` / `md_escape` as in review-dashboard BR-14. The
existing source scan (`unsafe_allow_html`, `st.html`, `st.write(`, `st.markdown(`) still applies.
`st.code` renders its content literally (no Markdown), so profile values and paths are safe in it.

## 6. Test plan
All tests run with no Ollama, no browser, no network, `tmp_path` DBs/profiles only.

| AC | Test (file::name) or check | Needs LLM? |
|---|---|---|
| AC-1 | `tests/test_dashboard_apply.py::test_apply_tab_lists_approved_oldest_first_with_fields` (jobs in pending_review/approved×3/rejected/manual/applied; order by approval time; tab label `Apply (3)`); `tests/test_apply_store.py::test_approved_queue_order` | no |
| AC-2 | `test_dashboard_apply.py::test_apply_card_shows_effective_resume` (one approved with override, one without) | no |
| AC-3 | `test_dashboard_apply.py::test_apply_link_only_for_https_indeed_and_text_is_literal` (in.indeed.com → link button; `http://` and non-Indeed → text; Markdown/HTML title + description shown literally) | no |
| AC-4 | `tests/test_answers.py::test_fixed_list_values`, `::test_skill_years_one_line_each`, `::test_custom_answers_listed`, `::test_empty_or_missing_shows_not_in_profile` (incl. missing `open_to_remote` key → not "Yes"), `::test_number_format` | no |
| AC-5 | `test_dashboard_apply.py::test_answers_are_code_blocks` (each answer value in `at.code`); **manual:** the copy icon copies the value | no |
| AC-6 | `tests/test_answers.py::test_old_profile_without_new_fields_loads`, `::test_invalid_new_fields_rejected` (negative skill years, empty custom question, graduation year 1800 → `ConfigError`), `::test_profile_example_loads_and_has_new_keys` | no |
| AC-7 | `tests/test_dashboard_files.py::test_open_calls_explorer_with_arg_list` (fake launcher records `["explorer.exe", "/select,", <abs path>]`), `::test_outside_folder_refused` (`../x.pdf`, absolute path), `::test_missing_file_refused`, `::test_no_library`, `::test_non_windows_returns_false`, `::test_launcher_oserror_returns_false`; `test_dashboard_apply.py::test_folder_button_uses_launcher` (monkeypatched launcher) | no |
| AC-8 | `tests/test_apply_store.py::test_mark_applied_from_approved` (status, `updated_at`, note, event `mark_applied approved→applied` + effective resume, `reviewed_at`/`review_resume_id` kept); `test_dashboard_apply.py::test_mark_applied_button_with_note` | no |
| AC-9 | `test_apply_store.py::test_undo_applied_returns_to_approved` (approval note restored), `::test_undo_applied_manual_still_returns_to_manual`, `::test_undo_applied_refused_when_latest_event_not_mark_applied`; existing `test_review_store.py::test_mark_applied_and_undo_applied` unchanged | no |
| AC-10 | `test_apply_store.py::test_mark_applied_refused` parametrised over `pending_review`, `rejected`, `skipped`, `new`, `applied`: `ReviewError`, row + events unchanged. The existing matrix `test_review_store.py::test_refused_transitions_change_nothing` derives cases from `REVIEW_TRANSITIONS` and keeps passing | no |
| AC-11 | `test_apply_store.py::test_applied_today_counts` (2 today from approved, 1 yesterday (event time set in the test), 1 undone today, 1 manual today → 2), `::test_applied_today_counts_remarked_job_once` and `test_dashboard_apply.py::test_daily_limit_warning_and_mark_still_works` (`daily_limit=2`) | no |
| AC-12 | `tests/test_config_apply.py::test_daily_limit_default_and_from_yaml`, `::test_daily_limit_rejects_bad_values` (`0`, `-1`, `"many"`, `2.5`) | no |
| AC-13 | `test_dashboard_apply.py::test_missing_profile_still_lists_and_marks`, `::test_missing_resumes_yaml_still_lists_and_marks` | no |
| AC-14 | existing `tests/test_dashboard_launch.py::test_app_imports_no_llm_browser_or_platform` (unchanged; `answers.py` and `files.py` import neither) | no |
| AC-15 | full existing suite unchanged: `test_review_store.py`, `test_dashboard_app.py`, `test_dashboard_view.py`, `test_dashboard_launch.py` | no |
| AC-16 | review grep: `filling`, `ready_to_submit`, `form filler`, `applier.py`, `answers.py`, `daily cap` across `CLAUDE.md`, `documentation/`, `.claude/rules/`, `src/` | no |
| AC-17 | `.venv\Scripts\pytest`, `.venv\Scripts\ruff check src tests`, `.venv\Scripts\ruff format --check src tests` (output pasted in the review) | no |
| AC-18 | **manual**, by the developer (README "Done when") | no |

Note for AC-11: a job marked applied, undone and marked again on the same day counts **once**
(its own test).

## 7. Implementation steps
1. `git status` (clean apart from the feature docs), confirm branch `feature/apply-assist`. Run
   the suite once to record the baseline.
2. `config.py`: `ApplySettings`, `Profile` fields + validators, `CustomAnswer`, `load_profile`
   error wrapping. `config/settings.example.yaml` `apply:` section; `profile.example.yaml`
   placeholder keys. Tests `test_config_apply.py`, profile parts of `test_answers.py`.
3. `answers.py` + `tests/test_answers.py`.
4. `db.py`: transition table, `_review` to-status from plan, `mark_applied` / `undo_applied`,
   `hand_applied(origin=)`, `approved_queue`, `applied_today`, docstring. `tests/test_apply_store.py`.
   Run the existing store tests.
5. `dashboard/files.py` + `tests/test_dashboard_files.py`.
6. `dashboard/app.py`: Apply tab, Manual tab `origin`, tab order, `render` / `main` params, flash
   wording; `view.py` `STATUS_ORDER`. `tests/test_dashboard_apply.py`.
7. `pytest`, `ruff check`, `ruff format --check`; fix.
8. Docs: ADR-0009 + index; `architecture/data.md` (transitions T-8/T-8b, `undo_applied` rule,
   `apply.daily_limit`, profile fields, dropped statuses), `overview.md` (FILL row → APPLY ASSIST,
   module table: `answers.py`, `dashboard/files.py`, no `applier.py`; capability table),
   `security.md` (maker-checker steps 3–4, new controls: resume path check, no shell), review-dashboard
   spec note on T-4/BR-7 + its changelog, apply-assist `changelog.md`, `README.md` (Apply tab,
   profile fields, config key, status), workflow doc capability table.
9. **Ask the developer** before editing `CLAUDE.md` and `.claude/rules/{indeed,safety}.md`, then
   apply the agreed wording: status line, capability line, pipeline steps 5–6, lifecycle, layout
   (`answers.py`, `dashboard/files.py`, drop `applier.py`), build order step 4, Commands
   ("Planned: `jobbot fill`" removed), rule 3 "daily cap on fills" → "daily limit warning on
   applications", `indeed.md` "Never click Submit / filler stops on ready_to_submit" → "jobbot
   never fills or submits on Indeed".
10. Check against the common-mistakes log (M-004, M-005, M-006, M-007) and report.

## 8. Risks
- **Explorer argument parsing.** `explorer.exe /select, <path>` is not a normal argv parser; a
  path with commas may open the wrong folder. Mitigation: the path is always shown as copyable
  text, and the open is only a convenience. Never a shell.
- **`model_fields_set` subtlety.** If someone constructs `Profile` in code with defaults, those
  fields show "not in profile". That is the intended behaviour (only what the developer wrote
  counts) and is tested.
- **Text conflicts with open branches:** `change/indeed-scanner-google-sign-in` (ADR-0008 and
  its index row, `CLAUDE.md`). ADR-0009 avoids a number clash; the index and `CLAUDE.md` may need
  a manual merge.
- **Undo after Mark applied, then T-4 undo:** an `approved` job reached by Undo applied can be
  sent back to `pending_review` (T-4, unchanged). Its old `applied` history stays. Fine; noted.
- **`load_profile` now raises `ConfigError`** instead of `ValidationError`. Callers in `cli.py`
  already catch `ConfigError`; I'll grep every caller.
- **Streamlit's `st.code` copy button** is a hover icon. If the developer finds it awkward, a
  later change could add explicit buttons (would need JS; not now).

## 9. Open questions and assumptions
No blocking questions. Assumptions made by this plan (beyond spec A-1 to A-6):
- **A-7:** Undo applied back to `approved` restores the approval note (from the latest `approve`
  event); Mark applied itself overwrites `review_note` with its own note (AC-8). The full history
  keeps both.
- **A-8:** Missing `open_to_remote` / `open_to_relocate` keys show "not in profile", not the
  model default `True` (BR-6). Filtering (`matcher/filters.py`) keeps using the defaults as today.
- **A-9:** The Manual tab's "Applied by hand" list shows only company-site jobs (`origin="manual"`);
  the Apply tab has its own "Applied from this list" section with Undo.
- **A-10:** Opening the folder is Windows-only (the developer's OS). Elsewhere the button shows
  the path to copy (spec error table).
- **A-11:** `skill_years` keys are shown as written (no case folding); order as in `profile.yaml`.
- **A-12:** `graduation_year` plausible range 1950–2100 (named constants, M-004).
- **A-13:** `CLAUDE.md` and `.claude/rules/` edits wait for the developer's OK at step 9 (AC-16
  says "with the developer's OK").

## 10. ADRs needed
- **ADR-0009: Apply assist instead of a bot form filler.** Context: Cloudflare blocked the
  Playwright scanner on 2026-12-06; a bot filling forms is riskier for the account. Decision: the
  developer applies in their own browser; jobbot prepares link, resume and profile answers and
  records `applied` by hand; `filling` / `ready_to_submit` and `platforms/indeed/applier.py` are
  dropped. Consequences: no automated Indeed traffic for applying; the daily limit becomes a
  warning; ADR-0004 (human approval, never auto-submit) is kept and strengthened, not superseded.

## How each safety rule is kept (`.claude/rules/safety.md`)
| Rule | How |
|---|---|
| 1. Never auto-submit | Nothing is filled or submitted by jobbot. `applied` only from a developer click (Mark applied). No auto path, no flag needed |
| 2. Everything local | No new network calls, no LLM, no new dependency. The dashboard stays on `127.0.0.1` with telemetry off (unchanged `launch.py`). Opening Explorer is a local OS action |
| 3. Protect the Indeed account | No browser automation on Indeed at all; the link opens in the developer's own browser. Daily limit shown with a warning (`apply.daily_limit`, default 25, from config) |
| 4. Personal data gitignored | Reads `profile.yaml`, `resumes/`, `data/`; writes only `data/jobs.db`. `profile.example.yaml` gets placeholders only. Tests use `tmp_path` and made-up profiles |
| 5. Never invent facts | Answers only from `profile.yaml`; missing or default-only → "not in profile" (A-8). No LLM answers in this feature |
| 6. Untrusted input | Job text via `st.text` / `md_escape`; link only through `safe_indeed_url`; resume path from `resumes.yaml`, resolved and checked inside `resumes/` and existing; Explorer started with an argument list, never a shell, never built from job text; SQL parameters only |
| 7. Approval files | This plan creates no `plan-approval.md` |
