# Review: indeed-scanner / google-sign-in

> Lane B: `features/indeed-scanner/changes/google-sign-in/review.md`

| | |
|---|---|
| Reviewer | AI agent (the same agent that implemented the change, so a second look by the developer is worthwhile) |
| Date | 2026-11-29 |
| Reviewed commit / diff | Uncommitted working tree on `change/indeed-scanner-google-sign-in`, on top of `fde9884`. Source diff checked against `fdfc320` (the plan's base); the approved docs are at `bf17535` |
| Spec / request | [change-definition.md](change-definition.md), [README.md](README.md), [implementation-plan.md](implementation-plan.md), [plan-approval.md](plan-approval.md) (approved `bf17535`; conditions: step 0 gate, Q-1/Q-2 defaults, ask before editing `CLAUDE.md`, AC-C13 run by the developer) |
| Round 2 | Re-review after remediation, 2026-11-29: see [section 7](#7-re-review-round-2-2026-11-29). Sections 1-6 are round 1, kept as written |

## 1. Summary
**Ready with fixes.** The flow matches the change definition. Every automated AC has a test that
passes, and the checks that nothing hides automation are clean. Nothing is critical or high. The
medium findings are:
- a missing instruction about Chrome's "turn on sync" prompt (F-1)
- two docs that record something the developer didn't report (F-2)

AC-C13, the real end-to-end run, is still to be done by the developer.

Plan approval conditions:
- Step 0 gate: passed on 2026-11-29. The developer's `jobbot login` printed `Already signed in to
  Indeed. Nothing to do.` after a plain-Chrome sign-in.
- Q-1 and Q-2: implemented.
- `CLAUDE.md`: not edited. The developer's OK is still pending (F-6).

## 2. Acceptance criteria
| AC | Result | Evidence |
|---|---|---|
| AC-C1 Already signed in | pass | `tests/test_cli_login.py::test_already_signed_in_starts_no_chrome` (events `open, check, close`, no start) |
| AC-C2 Finding Chrome | pass | `tests/test_plain_chrome.py::test_find_chrome_uses_configured_path`, `::test_find_chrome_configured_path_missing_names_key`, `::test_find_chrome_search_order`, `::test_find_chrome_search_order_constant`, `::test_find_chrome_skips_unset_env_vars`, `::test_find_chrome_none_found`; `test_cli_login.py::test_chrome_not_found_exits_1`; `src/jobbot/browser.py` `find_chrome` |
| AC-C3 Exact command, no automation | pass | `test_plain_chrome.py::test_plain_chrome_command_exact` (list equality), `::test_start_plain_chrome_no_shell` (no `shell` kwarg, DEVNULL streams, `CREATE_NEW_PROCESS_GROUP`); `test_cli_login.py::test_check_window_closed_before_chrome_starts` (order `open, check, close, start, wait, open, check, close`) |
| AC-C4 Instructions | pass | `test_cli_login.py::test_instructions_printed`; `src/jobbot/cli.py:294`. See F-1 for a missing line |
| AC-C5 Signed in after closing | pass | `test_cli_login.py::test_signed_in_after_chrome_closed`; `test_plain_chrome.py::test_wait_closed_after_handoff_window`, `::test_wait_exit_at_exactly_handoff_is_closed` |
| AC-C6 Fallback hint | pass | `test_cli_login.py::test_still_signed_out_gives_fallback_hint[False]`, `[None]` |
| AC-C7 Timeout leaves Chrome open | pass | `test_plain_chrome.py::test_wait_timeout_never_kills` (no terminate/kill/wait calls); `test_cli_login.py::test_timeout_message_no_second_check` |
| AC-C8 Chrome exits at once | pass | `test_plain_chrome.py::test_wait_handoff_when_exit_is_quick` (4.9 s → HANDOFF), `::test_wait_exit_at_exactly_handoff_is_closed` (5.0 s → CLOSED), `::test_wait_immediate_exit_is_handoff`; `test_cli_login.py::test_handoff_message_no_second_check`. See F-5 |
| AC-C9 Start failure, Ctrl+C, timeout validation | pass | `test_plain_chrome.py::test_start_oserror_becomes_browser_error`, `::test_wait_lets_keyboard_interrupt_through`; `test_cli_login.py::test_start_failure_message_no_traceback`, `::test_ctrl_c_while_waiting_leaves_chrome`, `::test_timeout_min_must_be_positive[0]`, `[-1]`. See F-4 (`nan`) |
| AC-C10 Launch unchanged, no stealth | pass | `test_plain_chrome.py::test_open_browser_launch_args_unchanged`, `::test_no_stealth_in_src`; `git grep -nE "AutomationControlled\|ignore_default_args\|remote-debugging\|stealth" -- src` → no output, exit 1; `git diff fdfc320 -- src/jobbot/browser.py` hunks `@@ -6,17 +6,24 @@` (docstring/imports) and `@@ -262,3 +269,90 @@` (new section at the end), none inside `open_browser` |
| AC-C11 Config key | pass | `tests/test_config.py` (6 tests: default unset, relative → project root, absolute kept, not checked at load, example line commented out); `config/settings.example.yaml` `# chrome_path: ...` |
| AC-C12 Nothing personal in the repo | pass | `git check-ignore -v browser_profile/x` → `.gitignore:15:browser_profile/	browser_profile/x`; `git status --short` lists only source, test and doc files (a grep for `profile\|cookie\|screenshot\|.png` matched nothing) |
| AC-C13 Real end-to-end | not verified | Not run yet; it is for the developer. Related evidence: the step 0 gate (plain-Chrome session read by the Playwright launch, 2026-11-29). The new `jobbot login` has not yet run through its signed-out path against real Chrome |
| AC-C14 Docs | partial | Updated: README "Signing in to Indeed", `customer/indeed-observations.md` (new), spec (BR-2, BR-15..BR-22, V-7/V-8, error rows, AC-18 → AC-39..AC-51, OQ 7/8), `changelog.md`, `architecture/security.md` T-5/T-6, `architecture/data.md`, `architecture/overview.md`, ADR-0008 + index, `.claude/rules/indeed.md`. Partial because of F-2 (unverified fact recorded) and F-3 (OQ 8 overclaimed) |
| AC-C15 Checks pass | pass | See section 5 |

**Summary:** 13 pass, 1 partial (AC-C14), 1 not verified (AC-C13), 0 fail.

README "Must have": all delivered:
- manual sign-in saved in `browser_profile/`
- no scripted login or stored passwords
- no stealth
- clear printed instructions and docs
- a clear failure message that suggests the other method

"Nice to have": the yes/no check is kept, and the session-length note is in the README and the
observations doc. "Done when" items 1-3 depend on AC-C13. Item 4 passes.

## 3. Findings
| # | Severity | File:line | Finding | Suggested fix |
|---|---|---|---|---|
| F-1 | medium | `src/jobbot/cli.py:294` (`LOGIN_INSTRUCTIONS`), `README.md` "Signing in to Indeed" | **Chrome sync prompt not covered.** Signing in to Google in a plain Chrome can make Chrome offer "Turn on sync?" / "Sign in to Chrome". If accepted, `browser_profile/` becomes a synced Chrome profile: the bot profile's browsing data goes to Google, and the user's own bookmarks, history and saved passwords come into the profile that the automated Playwright window uses. Playwright launches with `--disable-sync`, but the plain window doesn't, and D-4 forbids extra flags. This is a privacy risk under safety rules 2 and 4. Neither the instructions nor the README mention it. | Add one line to `LOGIN_INSTRUCTIONS`, the README and BR-18: "If Chrome offers to turn on sync or sign you in to Chrome, choose No thanks (only sign in to Indeed)." Extend `test_instructions_printed`. Ask the developer to note in AC-C13 whether the prompt appears |
| F-2 | medium | `documentation/customer/indeed-observations.md:16-19`, `documentation/development/decisions/ADR-0008-plain-chrome-manual-sign-in.md:43` | **An unconfirmed fact is recorded as observed.** The observations doc says the developer "signed in to Indeed with Google" in step 0. ADR-0008 says "Google sign-in works, because the sign-in window is an ordinary Chrome". The developer reported only the `jobbot login` output (`Already signed in`), not which sign-in method was used or whether Google showed the error. That Google works in the plain window is the main claim of this change, and it isn't verified yet (AC-C13). | Reword both to what was reported ("signed in by hand; method not recorded"). Mark the Google claim "expected, to be confirmed by AC-C13", or ask the developer and record the answer |
| F-3 | low | `src/jobbot/config.py:116`; spec Open question 8; `changelog.md` | **Open question 8 is only partly fixed.** A missing file, an empty file or bad YAML gives the friendly `ConfigError`. A schema-invalid search (for example one without `query`) raises pydantic `ValidationError`, which `login` doesn't catch, so it still prints a traceback. Checked 2026-11-29: `load_searches` on `searches: [{name: x}]` raised `pydantic_core.ValidationError`, not `ConfigError`. The spec says "Resolved", and the changelog says "config errors ... print the friendly message". `scan` has the same gap (pre-existing). | Either wrap the pydantic errors in `load_searches` (and `Settings.model_validate` in `load_settings`) in `ConfigError` with the file name, and add tests for `login` and `scan`, or narrow the spec/changelog wording to "missing or unreadable file" |
| F-4 | low | `src/jobbot/cli.py:326`, `src/jobbot/browser.py:356` | **`--timeout-min nan` (and `inf`) pass validation.** `nan <= 0` is false, so the check passes. With `nan` the deadline comparison `clock() >= nan` is never true, so a signed-out run would wait forever. Seen 2026-11-29: `login --timeout-min nan` was accepted and went on to the real check (see note below). | `if not (math.isfinite(timeout_min) and timeout_min > 0)`, plus `[nan]` and `[inf]` cases in `test_timeout_min_must_be_positive` (with the harness fakes) |
| F-5 | low | `src/jobbot/cli.py:358`, BR-C8 / BR-21 | **The hand-off message can be wrong** when Chrome relaunches itself. If Chrome is started from an elevated (admin) terminal, it relaunches itself de-elevated (Playwright passes `--do-not-de-elevate` for this reason); a pending update can also cause a relaunch. In either case the started process exits within 5 s while a real sign-in window opens. jobbot then says another jobbot window is open, and the user is left with an open window and a misleading message. Plausible, not reproduced. | Extend the BR-21 message: "If a Chrome window did open, sign in there, close it, then run jobbot login again (it will report Already signed in)". Add "run jobbot from a normal (non-admin) terminal" to the README. This changes spec text, so it is the developer's call |
| F-6 | low | `CLAUDE.md:106`, `CLAUDE.md:224` | **`CLAUDE.md` is stale.** The "Indeed scanning" login bullet and the Commands line still describe the old flow. Waiting on the developer's OK (A-7, approval condition). Text was proposed in chat on 2026-11-29. | Apply the proposed text once the developer OKs it |
| F-7 | low (pre-existing, now more likely) | `src/jobbot/browser.py:100-103`, `src/jobbot/cli.py:367` | **The profile-lock error prints Playwright's whole call log**, including every launch flag. This is the expected result when the plain Chrome lingers in the background (R-4) and the after-check can't open the profile. The developer saw a screen-long dump on 2026-11-29. | In `open_browser`'s `BrowserError`, include only `_first_line(e)`, as `PageLoadError` already does. Add a test |
| F-8 | low (pre-existing) | `src/jobbot/cli.py:336`, `:361` | **Ctrl+C during the two Playwright checks** (for example while waiting on a Cloudflare check) still gives a traceback. BR-C9 covers only the plain-Chrome wait, so no AC fails. | Optional: catch `KeyboardInterrupt` around the whole flow, print `Stopped.` and exit 1. Add a test |

**By severity:** 0 critical, 0 high, 2 medium (F-1, F-2), 6 low (F-3..F-8, of which F-7 and F-8
are pre-existing).

**Note: a real browser was opened during this review.** While probing F-4, the reviewer ran
`jobbot login --timeout-min nan` through the real CLI without fakes. It opened the Playwright
Chrome on `browser_profile/`, loaded one Indeed results page and printed `Already signed in to
Indeed. Nothing to do.` There was one page load and no sign-in page. The plain Chrome was not
started, nothing was saved and no data left the machine beyond that normal page view. Logged as
M-009 in the mistakes log.

## 4. Checklist
- [x] Safety rules hold:
  - no auto-submit (not touched)
  - local-only (jobbot sends nothing; F-1 is a sync risk caused by the user's own choice in Chrome, to be documented)
  - headed browser (`open_browser` unchanged, guard test)
  - no scripted login or CAPTCHA bypass (the plain window has no automation link; checks only wait)
  - no invented form facts (not touched)
- [x] Untrusted input: the command line is built only from config values (`chrome_path`, `profile_dir`, `scan.base_url`) as a list, without a shell. No scraped data goes into it. No LLM, SQL or HTML parsing changes
- [x] Schema changes are migration files: none needed (no DB change; latest is still `0002_review.sql`)
- [x] Prompts: not changed (no version bump needed, `jobbot eval` not needed)
- [x] Indeed selectors only in `parse.py`: no new selectors (`is_challenge` and `parse_search_page` are reused)
- [x] No personal data or secrets in the diff (AC-C12; the docs hold no emails, names or cookies)
- [x] Tests added and **run** (section 5)
- [x] `jobbot eval`: not applicable (no matching or prompt change)
- [~] Docs updated: yes, apart from F-2, F-3 and F-6
- [x] No unrelated changes: the diff touches only login, config, browser helpers, their tests and the listed docs

Mistakes-log check:
- M-004 (named constants with tests): followed.
- M-005 (branch first): the branch existed from `/define-feature`.
- M-006 (URL checks): not applicable.
- M-007 (`UPDATE jobs` guards): not applicable, no DB writes.

## 5. Commands run
```
.venv\Scripts\python -m pytest                       -> 348 passed in 14.75s
.venv\Scripts\python -m pytest tests\test_cli_login.py tests\test_plain_chrome.py tests\test_config.py
                                                     -> 38 passed in 0.92s
.venv\Scripts\ruff check src tests                   -> All checks passed!
.venv\Scripts\ruff format --check src tests          -> 49 files already formatted
git grep -nE "AutomationControlled|ignore_default_args|remote-debugging|stealth" -- src
                                                     -> (no output), exit 1
git diff fdfc320 -- src/jobbot/browser.py | grep ^@@ -> @@ -6,17 +6,24 @@ ... / @@ -262,3 +269,90 @@ def save_snapshot(
git check-ignore -v browser_profile/x                -> .gitignore:15:browser_profile/	browser_profile/x
python: load_searches on `searches: [{name: x}]`     -> pydantic_core ValidationError (not ConfigError)  [F-3]
jobbot login --timeout-min nan (real CLI, no fakes)  -> accepted; "Already signed in to Indeed. Nothing to do."  [F-4]
```
Not run: AC-C13 (manual, the developer).

## 6. Remediation
Filled in by `/remediate-review`.

| # | Resolution | Notes |
|---|---|---|
| F-1 | resolved | The developer approved the spec text in chat on 2026-11-29 ("Apply both"). Changed: `src/jobbot/cli.py` `LOGIN_INSTRUCTIONS` (sync line), README step 3, spec BR-18 and AC-42, `customer/indeed-observations.md`, ADR-0008 Consequences. Test: `tests/test_cli_login.py::test_instructions_printed` (asserts the sync line) |
| F-2 | resolved | The developer confirmed in chat on 2026-11-29: "Google, no error". The observations doc and ADR-0008 now quote that confirmation. Spec AC-51 notes that the new `jobbot login` run is still to do |
| F-3 | resolved | The developer chose "Wrap as ConfigError". `src/jobbot/config.py`: `load_settings` and `load_searches` raise `ConfigError("Invalid <path>:\n<pydantic details>")`, and `load_searches` also rejects a `searches`/`defaults` of the wrong shape. `cli._fail` now escapes its message: without that, Rich swallowed `[type=missing, ...]` (checked 2026-11-29). This affects every command's error line; no caller passed markup. Spec V-1 and OQ 8 updated. Tests: `tests/test_config.py::test_invalid_search_entry_is_config_error`, `::test_malformed_searches_structure_is_config_error` (3 cases), `::test_valid_searches_still_load`, `::test_invalid_settings_value_is_config_error`; `tests/test_cli_login.py::test_invalid_search_entry_friendly_error`; `tests/test_cli_scan.py::test_scan_invalid_search_entry_friendly_error` |
| F-4 | resolved | `src/jobbot/cli.py` `login`: `math.isfinite(timeout_min) and timeout_min > 0`. Spec V-8 and AC-47. Test: `tests/test_cli_login.py::test_timeout_min_must_be_positive` gains `[nan]`, `[inf]`, `[-inf]` (with fakes, no browser) |
| F-5 | resolved | The developer approved in chat on 2026-11-29. `src/jobbot/cli.py` `LOGIN_HANDOFF` adds "If a Chrome window did open, sign in there, close it, then run jobbot login again." README gains the hand-off tip and "run from a normal (non-admin) terminal". Spec BR-21. Test: `tests/test_cli_login.py::test_handoff_message_no_second_check`. The relaunch cause is still unreproduced (plausible) |
| F-6 | resolved | The developer's OK in chat on 2026-11-29 ("Yes, edit it"). `CLAUDE.md`: the "Indeed scanning" login bullet and the Commands line only; the rules sections are untouched |
| F-7 | deferred | Pre-existing. The clean fix changes `open_browser`, which the approved plan kept unchanged (AC-C10 review check). Tracked as spec Open question 17, for a later Lane C change |
| F-8 | deferred | Pre-existing; no AC covers it, and the right message isn't specified. Tracked as spec Open question 18 |

Commands run after remediation (2026-11-29):
```
.venv\Scripts\python -m pytest                 -> 359 passed
.venv\Scripts\ruff check src tests             -> All checks passed!
.venv\Scripts\ruff format --check src tests    -> 49 files already formatted
git grep -nE "AutomationControlled|ignore_default_args|remote-debugging|stealth" -- src  -> no output, exit 1
```

---

## 7. Re-review (round 2, 2026-11-29)

| | |
|---|---|
| Reviewer | AI agent (a fresh session; the same model that implemented and remediated the change) |
| Reviewed diff | Uncommitted working tree on `change/indeed-scanner-google-sign-in`, on top of `fde9884`. Source and config checked with `git diff fdfc320 -- src/ tests/test_cli_scan.py config/`; new files `tests/test_cli_login.py`, `tests/test_plain_chrome.py`, `tests/test_config.py` and the docs read in full |
| Scope | Everything in round 1, plus the round 1 remediation (F-1..F-6) and the side effects of the `_fail` and `ConfigError` changes on other commands |

### 7.1 Summary
**Ready with fixes. Merge only after AC-C13.** The round 1 remediation holds: F-1, F-2, F-4,
F-5 and F-6 are fixed as recorded, and F-7/F-8 are tracked as spec Open questions 17 and 18. F-3
is fixed for the cases it tested, but a `searches.yaml` whose top level isn't a mapping still
gives a traceback, while the spec calls Open question 8 "Resolved" (R2-1). The README states an
unverified Chrome behaviour as fact (R2-2). There is one stale-reference nit (R2-3). Nothing is
critical, high or medium.

The only open acceptance item is **AC-C13**, the developer's real run of the new `jobbot login`.
Nothing in the repo records it yet. The step 0 gate exercised plain Chrome by hand, not the new
code path.

### 7.2 Acceptance criteria (re-checked)
| AC | Result | Evidence |
|---|---|---|
| AC-C1 | pass | `test_cli_login.py::test_already_signed_in_starts_no_chrome` (events `open, check, close`, `commands == []`) |
| AC-C2 | pass | `test_plain_chrome.py` `find_chrome` tests (6) + `test_cli_login.py::test_chrome_not_found_exits_1`; `browser.py` `find_chrome` matches BR-16 (configured path wins, unset or empty env vars skipped, exact not-found text) |
| AC-C3 | pass | `test_plain_chrome.py::test_plain_chrome_command_exact`, `::test_start_plain_chrome_no_shell`; `test_cli_login.py::test_check_window_closed_before_chrome_starts` (`open, check, close, start, wait, open, check, close`) |
| AC-C4 | pass | `test_cli_login.py::test_instructions_printed` now also asserts the sync line (F-1) and the 7-minute wait |
| AC-C5 | pass | `test_cli_login.py::test_signed_in_after_chrome_closed`; `test_plain_chrome.py::test_wait_closed_after_handoff_window`, `::test_wait_exit_at_exactly_handoff_is_closed` |
| AC-C6 | pass | `test_cli_login.py::test_still_signed_out_gives_fallback_hint[False]`, `[None]` |
| AC-C7 | pass | `test_plain_chrome.py::test_wait_timeout_never_kills`; `test_cli_login.py::test_timeout_message_no_second_check` (`proc.calls == []`) |
| AC-C8 | pass | `test_plain_chrome.py::test_wait_handoff_when_exit_is_quick` (4.9 s), `::test_wait_exit_at_exactly_handoff_is_closed` (5.0 s), `::test_wait_immediate_exit_is_handoff`; `test_cli_login.py::test_handoff_message_no_second_check` (F-5 text) |
| AC-C9 | pass | `test_cli_login.py::test_timeout_min_must_be_positive[0, -1, nan, inf, -inf]` (exit 1, `events == []`), `::test_start_failure_message_no_traceback`, `::test_ctrl_c_while_waiting_leaves_chrome`; `test_plain_chrome.py::test_start_oserror_becomes_browser_error`, `::test_wait_lets_keyboard_interrupt_through`; `cli.py:331` uses `math.isfinite(timeout_min) and timeout_min > 0` |
| AC-C10 | pass | `test_plain_chrome.py::test_open_browser_launch_args_unchanged`, `::test_no_stealth_in_src`; `git grep` → no output, exit 1; `git diff fdfc320 -- src/jobbot/browser.py` hunks `@@ -6,17 +6,24 @@` and `@@ -262,3 +269,90 @@`, none inside `open_browser` (section 7.5) |
| AC-C11 | pass | `tests/test_config.py` chrome_path tests (6 incl. the example-file check); `config/settings.example.yaml` lines 26-28 commented out |
| AC-C12 | pass | `git check-ignore -v browser_profile/x` → `.gitignore:15:browser_profile/`; `git status --short` lists only source, test and doc files |
| AC-C13 | partial | 2026-11-30, the developer in chat: "google sign in worked, it says signed in". Run on a fresh, signed-out test profile (`browser.profile_dir: data/test_profile` in the gitignored `config/settings.yaml`): `jobbot login` → plain Chrome → Google sign-in → close → `Signed in`. 2026-12-02, output pasted by the developer: a later `jobbot login` on the same profile went through the plain-Chrome path again (`Waiting up to 10 minutes...` then `Signed in. The session is saved in browser_profile/.`), not `Already signed in`; a Cloudflare check had appeared in the Playwright window that session, and why the first check found the session signed out is not known. Then `jobbot scan -s java-india --pages 1` → `15 listings, 15 new jobs ... signed in: yes`. Still to do (developer): `jobbot login` once more → `Already signed in`. Not yet reported: whether the sync prompt appeared, and whether Ctrl+C reached Chrome (R-2). The same scan read 0 descriptions: Indeed's description markup changed, tracked as a separate fix, not part of this change |
| AC-C14 | partial | All listed docs are updated and consistent with the code (spec BR-2/BR-15..BR-22/V-1/V-7/V-8/AC-39..AC-51/OQ 7, 8, 17, 18; changelog; README; observations doc; ADR-0008 + index; security T-5/T-6; data.md; overview.md; `.claude/rules/indeed.md`; `CLAUDE.md` login bullet + Commands line only). Partial because of R2-1 (OQ 8 overclaimed) and R2-2 |
| AC-C15 | pass | Section 7.5: 359 passed; ruff check and format clean |

**Summary:** 13 pass, 2 partial (AC-C13, AC-C14), 0 fail.

README "Must have": all delivered (unchanged from round 1). "Done when" 1-2 met for the first
login (AC-C13, 2026-11-30) and 3 met (`signed in: yes`, 2026-12-02); "Already signed in" still
waits on AC-C13;
item 4 passes.

Side effects of the remediation, checked:
- **`_fail` now escapes its message** (`cli.py:68-70`). All 19 calls were read: none passes
  intended Rich markup. The backticks in `cli.py:110` are plain text. No regression.
- **`load_settings` now raises `ConfigError` instead of pydantic `ValidationError`.** `match` and
  `eval` catch `(ConfigError, LLMError, ValueError)`, so they still print a friendly error.
  `resumes index`/`show`, `scan`, `login`, `dashboard` and the Streamlit app catch `ConfigError`
  and now get a friendly error where they used to show a traceback. `decide`, `jobs` and `show`
  call `load_settings()` outside any `try` (`cli.py:442`, `:486`, `:519`). They still show a
  traceback for an invalid `settings.yaml`, now a `ConfigError` one. That is pre-existing and
  not in this change's scope, so it is not a finding.

### 7.3 Findings
| # | Severity | File:line | Finding | Suggested fix |
|---|---|---|---|---|
| R2-1 | low | `src/jobbot/config.py:114-115`; spec Open question 8 and V-1; `changelog.md` F-3 line | **A `searches.yaml` whose top level isn't a mapping still gives a traceback.** `read_yaml` returns whatever YAML parses to, and `load_searches` calls `data.get("defaults")` on it. Checked 2026-11-29 with a scratch script on `tmp` files: `- name: x\n  query: y` (a list, an easy slip: forgetting `searches:`) → `AttributeError: 'list' object has no attribute 'get'`; `java` → `AttributeError: 'str' object ...`. `login` and `scan` catch only `ConfigError`, so both print a traceback. The spec marks OQ 8 ("a missing or invalid `searches.yaml` gives a traceback") as **Resolved**, and the changelog says shape errors are `ConfigError`s. | In `load_searches`, after `read_yaml`: `if not isinstance(data, dict): raise ConfigError(f"Invalid {path}: expected a mapping with a searches: list.")`. Add `"- {name: a, query: b}\n"` and `"java\n"` to `tests/test_config.py::test_malformed_searches_structure_is_config_error`. Optional, out of scope: the same guard in `read_yaml` for all callers (`resumes/library.py:47` and `load_profile` have the same gap, which is pre-existing) |
| R2-2 | low | `README.md:79-80` | **An unverified behaviour is stated as fact.** "Chrome started as admin restarts itself, and jobbot then reports `Chrome exited at once`." Round 1 F-5 called this "plausible, not reproduced", and BR-21 rightly treats it as a case the message covers, not as observed behaviour. | Soften it: "Chrome started from an admin terminal may restart itself; jobbot then reports `Chrome exited at once`." Or ask the developer to try it during AC-C13 and record the result in `customer/indeed-observations.md` |
| R2-3 | low (nit) | spec V-1 (`config.py:92-104`), V-2 (`config.py:82-89`) | **Stale line references.** `load_searches` now starts at `config.py:110`. V-7 was already switched to a symbol name (`config.load_settings`). | Use symbol names: `config.load_searches` for V-1 and `config.Search` for V-2 |

**By severity:** 0 critical, 0 high, 0 medium, 3 low (one a nit).

No real browser, Chrome or Indeed page was opened in this round. The only probe was a scratch
script that called `load_searches` on temporary files (M-009).

### 7.4 Checklist
- [x] Safety rules hold:
  - no auto-submit (not touched)
  - local-only (jobbot sends nothing; the sync risk is documented, F-1)
  - headed browser (`open_browser` unchanged, guard test)
  - no scripted login or CAPTCHA bypass (the plain Chrome only gets `Popen` + `poll`; no `terminate`/`kill`/`wait`, tested)
  - no invented form facts (not touched)
- [x] Untrusted input: the command is built only from config values, as a list, with no shell. No LLM, SQL or HTML-parsing change
- [x] Schema changes are migration files: none (latest is still `0002_review.sql`)
- [x] Prompts: not changed (`jobbot eval` not needed)
- [x] Indeed selectors only in `parse.py`: no new ones
- [x] No personal data or secrets in the diff (the observations doc and ADR hold no names, emails or cookies)
- [x] Tests added and **run** (section 7.5)
- [x] `jobbot eval`: not applicable
- [~] Docs updated: yes, apart from R2-1, R2-2 and R2-3
- [x] No unrelated changes: the `_fail` escape and the `ConfigError` wrapping touch every command, but both were recorded in the changelog under F-3

Mistakes-log check against this implementation:
- M-004: the timing values are named constants and tested.
- M-008: round 2 found the same kind of overclaim again (R2-1, R2-2). Bumped.
- M-009: followed in this round (no browser command run).
- M-010: followed (`isfinite` plus `nan`/`inf` tests).
- M-011: followed in this round (the probe was a script file, not a heredoc).
- M-005, M-006, M-007: not applicable.

### 7.5 Commands run (round 2, Git Bash, `PYTHONIOENCODING=utf-8`)
```
.venv/Scripts/python -m pytest -q                   -> 359 passed in 23.42s
.venv/Scripts/ruff check src tests                  -> All checks passed!
.venv/Scripts/ruff format --check src tests         -> 49 files already formatted
git grep -nE "AutomationControlled|ignore_default_args|remote-debugging|stealth" -- src
                                                    -> (no output), exit 1
git diff fdfc320 -- src/jobbot/browser.py | grep ^@@
                                                    -> @@ -6,17 +6,24 @@ ... / @@ -262,3 +269,90 @@ def save_snapshot(
git check-ignore -v browser_profile/x               -> .gitignore:15:browser_profile/	browser_profile/x
python <scratch>/probe_searches.py (tmp files only) -> '- name: x\n  query: y\n' -> builtins.AttributeError : 'list' object has no attribute 'get'
                                                       'java\n' -> builtins.AttributeError : 'str' object has no attribute 'get'   [R2-1]
```
Not run: AC-C13 (manual, the developer); `jobbot eval` (not applicable).

### 7.6 Remediation (round 2)
Filled in by `/remediate-review`.

| # | Resolution | Notes |
|---|---|---|
| R2-1 | | |
| R2-2 | | |
| R2-3 | | |
