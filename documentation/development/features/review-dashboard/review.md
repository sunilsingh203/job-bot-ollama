# Review: review-dashboard

> Lane A: `features/review-dashboard/review.md`

| | |
|---|---|
| Reviewer | AI agent |
| Date | 2026-11-29 |
| Reviewed commit / diff | Working tree on `feature/review-dashboard` (uncommitted), against the approved commit `a97ac01` (`a97ac01..HEAD` only adds `plan-approval.md`) |
| Spec / request | [specification.md](specification.md), [README.md](README.md), [implementation-plan.md](implementation-plan.md), [plan-approval.md](plan-approval.md) |

## 1. Summary
**Ready with fixes.** The store, migration, transitions, guards and dashboard match the spec and
plan. The suite is green. There are 3 medium findings and no critical or high ones:
- an edge-case bypass in `safe_indeed_url`
- a doc gap for AC-18 (`CLAUDE.md` wasn't updated and the root `README.md` doesn't exist)
- `mark_failed` has no status guard (BR-12)

Every README "Must have" is delivered. The "Done when" walkthrough and the AC-14 DevTools check
were not done in this review (manual).

Assumptions:
- I reviewed the uncommitted working tree.
- The Streamlit version is as recorded in the changelog (1.67.0). I didn't re-check it.
- The manual checks belong to the developer.

## 2. Acceptance criteria
All the tests named below passed in the run in section 5 (293 passed).

| AC | Result | Evidence |
|---|---|---|
| AC-1 | pass | `test_dashboard_app.py::test_queue_lists_pending_in_score_order_with_fields`, `test_review_store.py::test_list_statuses_order`, `test_dashboard_view.py::test_job_card_fields_and_role_track`; `db.py` `list_statuses` orders by `score DESC, decided_at DESC, id DESC` |
| AC-2 | pass | `test_review_store.py::test_approve_sets_status_time_and_event`, `test_dashboard_app.py::test_approve_button` |
| AC-3 | pass | `test_reject_with_note`, `test_note_trimmed_empty_none_too_long_refused`, `test_dashboard_app.py::test_reject_button_with_note` |
| AC-4 | pass | `test_approve_with_override_keeps_bot_choice`, `test_override_not_in_library_refused`, `test_override_without_library_refused`, `test_change_resume_without_approving`, `test_approve_refused_when_bot_resume_not_in_library`, `test_resume_choices_all_with_track_warning` |
| AC-5 | pass | `test_approve_many_partial`, `test_reject_many_partial`, `test_dashboard_app.py::test_bulk_approve_reports_refused` |
| AC-6 | pass | `test_undo_returns_to_queue_clears_fields_keeps_history[approve/reject]` |
| AC-7 | pass | `test_refused_transitions_change_nothing` (parametrised from `REVIEW_TRANSITIONS`), `test_refused_cases_cover_filler_statuses`, `test_unknown_job_refused` |
| AC-8 | pass | `test_mark_applied_and_undo_applied`, `test_undo_applied_refused_unless_latest_event_is_mark_applied`, `test_dashboard_app.py::test_manual_tab_mark_applied_and_undo` |
| AC-9 | pass | `test_history_newest_first`, `test_dashboard_app.py::test_history_tab_lists_events_newest_first_and_undo` |
| AC-10 | pass | `test_skipped_tab_lists_reason_and_error_and_has_no_buttons` |
| AC-11 | pass | `test_header_counts_match_store` |
| AC-12 | pass | `test_rescan_and_decide_leave_review_untouched`, `test_db_pipeline.py::test_save_decision_refuses_non_new_job`, `::test_set_description_refuses_when_present`, `::test_decide_pending_skips_job_whose_status_changed`. `mark_failed` is not guarded (F-3) |
| AC-13 | pass | `test_migrations.py::test_fresh_db_has_review_columns_and_events_table`, `::test_existing_v1_db_opens_with_real_migrations`, `::test_review_migration_is_non_destructive`, `::test_reopen_is_idempotent`; `0001_init.sql` is unchanged (not in the diff) |
| AC-14 | partial | `test_dashboard_launch.py::test_command_binds_localhost_and_disables_stats`, `::test_env_disables_stats`, `::test_cli_dashboard_runs_streamlit_with_port`, `::test_cli_dashboard_port_in_use`. The manual DevTools network check is not recorded (F-5) |
| AC-15 | partial | `test_safe_indeed_url`, `test_md_escape_neutralises_links_images_html`, `test_description_and_reason_rendered_as_plain_text`, `test_dashboard_source_has_no_raw_html` pass, but `safe_indeed_url` accepts `https://evil.com\.indeed.com/x` (F-1) |
| AC-16 | pass | `test_no_db_shows_empty_state_and_creates_no_file`, `test_missing_resumes_yaml_disables_change_and_approve_works`, `test_approve_without_library_uses_bot_resume` |
| AC-17 | pass | `test_dashboard_launch.py::test_app_imports_no_llm_browser_or_platform` (fresh process, `sys.modules` check); the `app.py` imports were read and confirmed |
| AC-18 | partial | `data.md`, `overview.md`, `security.md`, the job-store spec + changelog, the workflow table and ADR-0007 + index are updated (grep). `CLAUDE.md` still says step 3 is planned and lists `jobbot dashboard` under "Planned" (lines 5, 38, 119, 229). The root `README.md` doesn't exist (F-2) |
| AC-19 | pass | section 5 |

Summary: **16 pass, 3 partial, 0 fail.**

## 3. Findings
| # | Severity | File:line | Finding | Suggested fix |
|---|---|---|---|---|
| F-1 | medium | `src/jobbot/dashboard/view.py:50-65` | `safe_indeed_url("https://evil.com\.indeed.com/x")` returns the URL: `urlsplit` puts the backslash in the hostname, which ends with `.indeed.com`. Browsers treat `\` as `/` in https URLs, so the button would open `evil.com` (BR-14). The real risk is low today, because `url` is built as `{base_url}/viewjob?jk=...` in `parse.py:107,134`. But the helper doesn't keep its own contract. | Accept only when `parts.netloc` (lowercased) matches `^[a-z0-9.-]+(:\d+)?$` and the URL has no `\` or whitespace. Add the backslash and `%2f` cases to `test_safe_indeed_url`. |
| F-2 | medium | `CLAUDE.md:5,38,119,229`; root `README.md` | AC-18 isn't met: `CLAUDE.md` Status, Capabilities, Layout note and Commands weren't updated (the plan needs the developer's OK first). The root `README.md` named in AC-18, the plan and the `CLAUDE.md` layout doesn't exist in the repo. | Ask the developer for OK, then update `CLAUDE.md`. Either create a short root `README.md` with the commands, or have the developer drop it from AC-18 and record that in the spec. |
| F-3 | medium | `src/jobbot/db.py:327-332` | `mark_failed` updates `WHERE id = ?` with no status check. If 2 decide runs overlap (e.g. `scan --decide` plus `decide`), a slow run can mark a job `failed` after the other run decided it and the developer approved it. That overwrites a review status, against BR-12. `to_decide` loads all rows at the start and each LLM call takes minutes, so the window is long. | Use `WHERE id = ? AND status = 'new'`. Have `decide_pending` treat 0 rows as `not_saved`. Add a test. |
| F-4 | low | `src/jobbot/dashboard/app.py:385-412` | The page render (`JobStore(db_path)` open, migration, reads) isn't covered by the "database busy" handling. A lock that outlasts the 5 s timeout during render shows a Streamlit traceback instead of `DB_BUSY`. | Wrap the render body in `try/except sqlite3.OperationalError` ("locked" → `st.error(DB_BUSY)`). Add a test. |
| F-5 | low | spec AC-14, plan step 10 | The manual checks aren't recorded: the DevTools network check (all requests to `127.0.0.1`) and the "Done when" walkthrough. | The developer runs `jobbot dashboard` and records the result here. |
| F-6 | low | `src/jobbot/dashboard/app.py:260-262`; `db.py` `approve_many` | Bulk approve takes no note, although Q-2 says an optional note on approve and reject. The bulk note field is labelled "for bulk reject" only. The plan's signature also has no note, so the code follows the plan. | Add `note` to `approve_many` and use the bulk note for both, or record in the spec that bulk approve has no note. |
| F-7 | low | `src/jobbot/cli.py` `dashboard` (`port = port or ...`) | `--port` isn't range-checked (`DashboardSettings` is 1024–65535, the flag isn't), and `--port 0` silently means the default. | `typer.Option(min=1024, max=65535)`, `if port is None`. Add a test. |
| F-8 | low | `specification.md` BR-4, A-5 | The spec was edited after the approved commit `a97ac01`. BR-4 was reworded (the plan had already flagged it) and A-5 was added at implementation (`hand_applied`, note on `mark_applied`, bulk uses the saved resume). The plan-approval condition says such changes are listed and asked about again. | Show the developer the spec diff and have them confirm A-5. |
| F-9 | low | `src/jobbot/db.py` `approve` / `reject` / `change_resume` plans | `reviewed_at` comes from a second `_now()`, separate from the event's `created_at`, so the two times can differ slightly. | Pass `now` into the plan, or set `reviewed_at` in `_review`. |

Counts: critical 0, high 0, medium 3, low 6.

## 4. Checklist
- [x] Safety rules hold: no fill or submit, approval only by a button click, `127.0.0.1` + stats off, no browser, LLM or Indeed (AC-17 test)
- [~] Untrusted input: plain-text rendering, `md_escape` on labels and alerts, `?` parameters (the dynamic column names in `_review` / `list_statuses` come from code only), resume ids checked. URL check gap F-1
- [x] Schema changes are migration files (`0002_review.sql`, non-destructive; `0001` untouched; `test_db_module_has_no_inline_ddl`)
- [x] Prompts not changed (no version bump, no eval needed)
- [x] Indeed selectors not touched
- [x] No personal data or secrets in the diff (test fixtures are synthetic)
- [x] Tests added and run (section 5)
- [n/a] `jobbot eval`: no matching or prompt change
- [~] Docs updated: architecture, specs, changelogs and ADR are done; `CLAUDE.md` / `README.md` are not (F-2)
- [x] No unrelated changes. The common-mistakes log edits (M-003 deleted at 3/3, M-002 and M-004 streaks) follow its rules

## 5. Commands run
```
.venv\Scripts\python -m pytest -q            -> 293 passed in 22.45s
.venv\Scripts\ruff check src tests           -> All checks passed!
.venv\Scripts\ruff format --check src tests  -> 46 files already formatted
python -c "safe_indeed_url('https://evil.com\\.indeed.com/x')"  -> returned the URL (F-1)
```

## 6. Remediation
Filled in by `/remediate-review`.

2026-11-29, `/remediate-review`. Commands after the fixes:
```
.venv\Scripts\python -m pytest -q -W error::SyntaxWarning  -> 310 passed in 17.75s
.venv\Scripts\ruff check src tests                         -> All checks passed!
.venv\Scripts\ruff format --check src tests                -> 46 files already formatted
```

| # | Resolution | Notes |
|---|---|---|
| F-1 | resolved | `view.py` `safe_indeed_url`: refuses a URL with `\` or whitespace, then requires the whole netloc to match `[a-z0-9.-]+(:port)?` (this also refuses `%` and `user@`) before the host-suffix check. New cases in `test_dashboard_view.py::test_safe_indeed_url`: backslash host, backslash + `@`, `%2f`, `%2F@`, space; port, upper-case host and padding are still accepted. `security.md` T-15 updated |
| F-2 | resolved | The developer updated `CLAUDE.md` (status, capabilities, lifecycle, layout, `jobbot dashboard` in Commands). A root `README.md` was added at the developer's choice in chat on 2026-11-29: what the tool is, the safety rules, install, commands. No personal data |
| F-3 | resolved | `db.py` `mark_failed` now uses `WHERE id = ? AND status = 'new'` and raises `ReviewError` otherwise. `pipeline.py` `decide_pending` counts that job as `not_saved` and continues. Tests: `test_db_pipeline.py::test_mark_failed_refuses_non_new_job`, `::test_decide_pending_bad_answer_for_job_saved_elsewhere_is_not_saved`. Updated: `data.md`, job-store spec (enforcement and open question 5) + changelog, review-dashboard spec BR-12, `overview.md`, `security.md` T-16 |
| F-4 | resolved | `app.py` `render`: the page body moved to `_page(...)` inside `try/except sqlite3.OperationalError`. "locked" shows `DB_BUSY`; other errors are re-raised. Test: `test_dashboard_app.py::test_page_render_db_busy_shows_message` |
| F-5 | deferred | Manual checks for the developer: run `jobbot dashboard`, do the "Done when" walkthrough and the DevTools network check (every request to `127.0.0.1`), then record the result here. Can't be automated (needs a real browser) |
| F-6 | resolved | `JobStore.approve_many(..., note=None)`. The page passes the bulk note to bulk approve and bulk reject; the field is now "Note for the selected jobs (optional)". Tests: `test_review_store.py::test_approve_many_with_note`, `test_dashboard_app.py::test_bulk_approve_with_note`. Spec A-5 updated |
| F-7 | resolved | `cli.py` `dashboard`: `typer.Option(min=DASHBOARD_PORT_MIN, max=DASHBOARD_PORT_MAX)` (constants in `config.py`, shared with `DashboardSettings`), and `if port is None` replaces `port or ...`. Test: `test_dashboard_launch.py::test_cli_dashboard_port_out_of_range[0,80,1023,65536]` (usage error, Streamlit not started) |
| F-8 | resolved | The developer accepted A-5 as written (chat, 2026-11-29: "Accept A-5"), recorded in spec A-5. `plan-approval.md` not touched |
| F-9 | resolved | `db.py`: plans set `reviewed_at` to the `_EVENT_TIME` placeholder, and `_review` replaces it with the event's `now`. Guarded by the existing `test_review_store.py::test_approve_sets_status_time_and_event` (`created_at == reviewed_at`) |
