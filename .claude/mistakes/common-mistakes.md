# Common mistakes (Claude)

Mistakes Claude has made while developing this project, and how to avoid them. This file is
loaded into every session through `CLAUDE.md`. **Before finishing any task, check your work
against the "How to avoid" line of every entry that applies.**

## Rules for this file

- **Add an entry** when:
  - the developer corrects Claude
  - a review finds a defect that Claude introduced
  - Claude catches its own mistake (for example a wrong claim, a skipped check, or a doc/code mismatch)

  Only record mistakes that could happen again. One-off typos don't count.
- **Same mistake again:** don't add a duplicate. Add 1 to `Seen`, update the date and reset `Clean streak` to 0.
- **Clean streak:** at the end of a task where an entry's situation actually came up and Claude
  avoided the mistake, add 1 to its streak. Tasks where the situation never came up don't count.
- **Delete an entry** when either:
  - its clean streak reaches **3/3**, or
  - an automated guard now catches it (a test, a ruff rule, a hook). Name the guard in the task report.

  Git history keeps deleted entries. Say in the task report which entries were deleted and why.
- **Who can change this file:** the developer can add, edit or delete any entry at any time.
  Claude adds entries and updates counts. It deletes an entry only under the rule above.
- **Keep it short:** at most ~15 entries, each 4–6 lines. Merge similar entries.
  Number entries `M-NNN` and never reuse a number.

Entry format:

```
## M-NNN: <short title>
- **Mistake:** what went wrong (concrete).
- **Why it matters:** the effect on the user, the data or the Indeed account.
- **How to avoid:** a concrete rule or check to apply next time.
- **Evidence:** file:line, review or date where it was seen.
- **Seen:** N× (last YYYY-MM-DD) · **Clean streak:** n/3
```

---

## M-004: Hard-coded numbers and counters that disagree with config or docs
- **Mistake:**
  - the scanner steps result pages by 10, while `searches.yaml` says about 15 jobs per page
  - `max_new_jobs_per_run` is checked against descriptions read, not against new jobs
- **Why it matters:** the pacing and caps that protect the Indeed account don't do what the config says.
- **How to avoid:** read limits from config or a named constant. Make the variable you check
  count exactly what the setting's name says. Add a test that checks the limit.
- **Evidence:** `src/jobbot/platforms/indeed/scanner.py`; indeed-scanner Open questions.
- **Seen:** 2× (last 2026-11-29: review-dashboard remediation copied the port bounds 1024/65535 into `cli.py`; caught by Claude, moved to `config.DASHBOARD_PORT_MIN/MAX`) · **Clean streak:** 2/3 (2026-11-29: google-sign-in, `CHROME_HANDOFF_S`/`CHROME_POLL_S`/env-var order as named constants, each tested; 2026-12-06: cloudflare-wait used named constants `WAIT_POLL_S`, `WAIT_REMINDER_S`, tested)


## M-006: URL/host checks done by string suffix on a parsed hostname
- **Mistake:** `safe_indeed_url` accepted `https://evil.com\.indeed.com/x`: `urlsplit` keeps the `\` in the hostname, the `.indeed.com` suffix matched, but browsers read `\` as `/` and open `evil.com`.
- **Why it matters:** the only clickable link on the review page could send the developer to a site that isn't Indeed (BR-14).
- **How to avoid:** allow-list the whole netloc with a strict pattern (`^[a-z0-9.-]+(:\d+)?$`), reject `\`, whitespace and `%` in the host, then check the suffix. Test backslash, `%2f`, userinfo and look-alike hosts.
- **Evidence:** `src/jobbot/dashboard/view.py:50-65`; review-dashboard review F-1 (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 0/3

## M-007: A data rule guarded on some write paths but not all
- **Mistake:** BR-12 ("scan/decide never overwrite a review status") got guards on `save_decision` and `set_description`, but `mark_failed` (also called by `decide_pending`) still updates `WHERE id = ?` with no status check.
- **Why it matters:** overlapping decide runs can turn a job the developer approved into `failed`, losing the review.
- **How to avoid:** when adding a rule about who may change a column, grep every `UPDATE jobs` in `db.py`, list each one in the plan with its guard (or why none is needed), and test each.
- **Evidence:** `src/jobbot/db.py:327-332`; review-dashboard review F-3 (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 0/3

## M-008: Docs claim more than was verified
- **Mistake:** recorded in docs that the developer "signed in with Google" in step 0, and that "Google sign-in works", when the developer had only pasted the `jobbot login` output. Also marked spec Open question 8 "Resolved" although schema-invalid `searches.yaml` still gives a traceback.
- **Why it matters:** the repo is the lasting record; a false "observed" or "resolved" hides the main open risk of a change (here AC-C13) and stops anyone re-checking it.
- **How to avoid:** before writing "observed", "works" or "resolved", point to the exact user message, command output or test that shows it. If there is none, write "expected, to be confirmed by <AC>" or ask. Before calling an input bug "resolved", test every shape of bad input (wrong top-level type, wrong nested type, missing field), not only the one in the report.
- **Evidence:** `documentation/customer/indeed-observations.md`, ADR-0008 Consequences, spec OQ 8; google-sign-in review F-2, F-3 (2026-11-29). Again in the remediation: OQ 8 "Resolved" while a top-level list `searches.yaml` still tracebacks, and README states the unreproduced admin-relaunch case as fact (google-sign-in review R2-1, R2-2).
- **Seen:** 2× (last 2026-11-29) · **Clean streak:** 0/3

## M-009: Ran a real browser command while probing
- **Mistake:** during the google-sign-in review, ran `jobbot login --timeout-min nan` through the real CLI to test input validation. It opened the Playwright Chrome on `browser_profile/` and loaded an Indeed page.
- **Why it matters:** every unplanned Indeed page load from the bot's profile adds to the account's automation footprint; the developer didn't ask for it.
- **How to avoid:** probe `login`, `scan` and any browser-opening command only through `CliRunner` with `open_browser` (and the plain-Chrome helpers) monkeypatched, or `--help`. Never invoke them for real without the developer's go-ahead.
- **Evidence:** google-sign-in `review.md` section 3 note (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 1/3 (2026-11-29: google-sign-in review round 2, probed `load_searches` on tmp files only, no browser)

## M-010: Number validation lets nan/inf through
- **Mistake:** `jobbot login` checked `timeout_min <= 0` only; `nan` passes (all comparisons are false) and turns the wait into an endless loop.
- **Why it matters:** a timeout that never fires leaves jobbot (and the profile lock) hanging.
- **How to avoid:** for float options and config values, validate with `math.isfinite(x) and x > 0` (or pydantic `Field(gt=0, allow_inf_nan=False)`), and test `nan` and `inf`.
- **Evidence:** `src/jobbot/cli.py:326`; google-sign-in review F-4 (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 0/3

## M-011: Inline Python via a stdin heredoc mangles `\n` escapes
- **Mistake:** edited files with `python - <<'EOF' ... EOF` in Git Bash; every `\n` / `\n` inside the script's strings arrived as a real newline, so the written code had broken string literals (3 times on 2026-11-29: `cli.py`, `config.py`, tests).
- **Why it matters:** broken source or tests; each time cost a ruff/pytest round and a manual repair.
- **How to avoid:** for scripted edits, write the script to the scratchpad with the Write tool and run it as a file (`.venv/Scripts/python <file>`), or use Edit. Never pipe Python containing backslash escapes through a heredoc.
- **Evidence:** google-sign-in implementation and remediation (2026-11-29); caught by ruff parse errors and grep.
- **Seen:** 4× (last 2026-12-06: autopilot, `\b` in a regex became a backspace byte in `filler.py`, and `\t`/`\f` broke a path in the user manual; caught by review and grep) · **Clean streak:** 0/3

## M-012: Added a Co-Authored-By trailer to a commit
- **Mistake:** the apply-assist docs commit got a `Co-Authored-By: Claude ...` trailer from the harness's attribution reminder, although the developer wants no trailer and no "Claude" in commit messages.
- **Why it matters:** commit history the developer doesn't want; amending is only safe before a push.
- **How to avoid:** before every `git commit`, write the message with no trailer and no "Claude"; the developer's preference overrides the harness attribution reminder. Check with `git log -1 --format=%B` before any push.
- **Evidence:** 2026-12-06, apply-assist docs commit (caught by Claude, amended before push to `4e1fde2`).
- **Seen:** 1× (last 2026-12-06) · **Clean streak:** 1/3 (2026-12-06: autopilot commit, no trailer)

## M-013: Success detected from page text without a before-baseline
- **Mistake:** the form filler took "thank you for applying" anywhere on the page, or any URL change, as proof of submission; job ads and redirects could produce a false "applied".
- **Why it matters:** the user believes they applied when nothing was sent, which is the worst failure of this tool.
- **How to avoid:** record the page state before acting (`snapshot_form`) and confirm only on a change caused by the action (new thanks URL, or new confirmation text with the Submit button gone); test the ad-text and redirect cases.
- **Evidence:** `src/jobbot/autopilot/filler.py` `submitted()`; autopilot code review H1 and mock E2E run (2026-12-06).
- **Seen:** 1× (last 2026-12-06) · **Clean streak:** 0/3
