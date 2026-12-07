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

## M-006: URL/host checks done by string suffix on a parsed hostname
- **Mistake:** `safe_indeed_url` accepted `https://evil.com\.indeed.com/x`: `urlsplit` keeps the `\` in the hostname, the `.indeed.com` suffix matched, but browsers read `\` as `/` and open `evil.com`.
- **Why it matters:** the only clickable link on the review page could send the developer to a site that isn't Indeed (BR-14).
- **How to avoid:** allow-list the whole netloc with a strict pattern (`^[a-z0-9.-]+(:\d+)?$`), reject `\`, whitespace and `%` in the host, then check the suffix. Test backslash, `%2f`, userinfo and look-alike hosts.
- **Evidence:** `src/jobbot/dashboard/view.py:50-65`; review-dashboard review F-1 (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 0/3

## M-007: A rule guarded on some paths but not all
- **Mistake:**
  - BR-12 ("scan/decide never overwrite a review status") got guards on `save_decision` and `set_description`, but `mark_failed` still updated `WHERE id = ?` with no status check.
  - "The bot never agrees to terms" was enforced for checkboxes only; a consent dropdown or attestation text field went to the answer bank, so one saved "I agree" would be reused on every form.
- **Why it matters:** a job the developer approved can turn `failed`; the bot can accept terms for the user.
- **How to avoid:** when adding a rule about who may change a column, grep every `UPDATE jobs` in `db.py` and test each. When adding a rule about what the bot may answer, apply it to every field type (text, textarea, select, radio, checkbox, combobox) and test each.
- **Evidence:** `src/jobbot/db.py` `mark_failed`, review-dashboard review F-3 (2026-11-29); `src/jobbot/autopilot/filler.py` `LEGAL_RE`, live read-only form run (2026-12-08).
- **Seen:** 2× (last 2026-12-08) · **Clean streak:** 0/3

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
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 2/3 (2026-11-29: google-sign-in review round 2, probed `load_searches` on tmp files only, no browser; 2026-12-08: tested `auto apply` only through the mock harness on 127.0.0.1 and a read-only script on public forms, never a jobbot browser command)

## M-010: Number validation lets nan/inf through
- **Mistake:** `jobbot login` checked `timeout_min <= 0` only; `nan` passes (all comparisons are false) and turns the wait into an endless loop.
- **Why it matters:** a timeout that never fires leaves jobbot (and the profile lock) hanging.
- **How to avoid:** for float options and config values, validate with `math.isfinite(x) and x > 0` (or pydantic `Field(gt=0, allow_inf_nan=False)`), and test `nan` and `inf`.
- **Evidence:** `src/jobbot/cli.py:326`; google-sign-in review F-4 (2026-11-29).
- **Seen:** 1× (last 2026-11-29) · **Clean streak:** 0/3

## M-011: Backslash escapes lost when a file is written through a shell heredoc
- **Mistake:** wrote or edited files with `python - <<'EOF'` or `cat > file <<'EOF'` in Git Bash; `\n`, `\b`, `\t` inside the text arrived as a real newline, backspace or tab, so the code had broken strings or regexes.
- **Why it matters:** broken source, tests or docs; each time cost a ruff/pytest round and a manual repair, and a wrong regex can pass lint.
- **How to avoid:** never write anything that contains a backslash through a shell heredoc, including `cat > file <<'EOF'`. Create scripts with the Write tool and run them as files (`.venv/Scripts/python <file>`), or use Edit. Grep for `\x08` after any scripted edit.
- **Evidence:** google-sign-in (2026-11-29, 3×); autopilot (2026-12-06, `\b` in `filler.py`, `\t`/`\f` in the user manual); 2026-12-08: an f-string in `dashboard/app.py` and `\b` in a knock-out edit script (caught by ruff and by the script's own assertion).
- **Seen:** 5× (last 2026-12-08) · **Clean streak:** 0/3

## M-012: "Claude" or a Co-Authored-By trailer in a commit message
- **Mistake:** commit messages carried what the developer doesn't want in history: a `Co-Authored-By: Claude ...` trailer from the harness reminder (apply-assist docs commit, 2026-12-06), and the file name `CLAUDE.md` in the message text (PR #9 docs commit `1198240`, pushed 2026-12-07; the docs commit of 2026-12-08, caught before the push).
- **Why it matters:** commit history the developer doesn't want; once pushed and merged, fixing it needs a force-push.
- **How to avoid:** write every commit message and PR body with no trailer and no "Claude" anywhere: call `CLAUDE.md` and `.claude/` "project instructions" or "agent rules". The developer's preference overrides the harness attribution reminder. Before every push, run `git log -1 --format=%B | grep -ciE "claude|co-authored"` and expect 0.
- **Evidence:** apply-assist docs commit (amended before push to `4e1fde2`); `1198240` (pushed, merged); 2026-12-08 docs commit (amended before push).
- **Seen:** 3× (last 2026-12-08) · **Clean streak:** 0/3

## M-013: Success detected from page text without a before-baseline
- **Mistake:** the form filler took "thank you for applying" anywhere on the page, or any URL change, as proof of submission; job ads and redirects could produce a false "applied".
- **Why it matters:** the user believes they applied when nothing was sent, which is the worst failure of this tool.
- **How to avoid:** record the page state before acting (`snapshot_form`) and confirm only on a change caused by the action (new thanks URL, or new confirmation text with the Submit button gone); test the ad-text and redirect cases.
- **Evidence:** `src/jobbot/autopilot/filler.py` `submitted()`; autopilot code review H1 and mock E2E run (2026-12-06).
- **Seen:** 1× (last 2026-12-06) · **Clean streak:** 0/3

## M-014: Keyword regex matches inside another word
- **Mistake:** keyword rules without word boundaries: the referral rule `referr` matched "Preferred First Name", so the name was left empty; the location filter once matched "india" in "Indianapolis".
- **Why it matters:** a field the profile answers stays empty (fewer finished forms), or a wrong job passes the filter.
- **How to avoid:** wrap keyword alternatives in `\b...\b` (or anchor them), and for every new keyword add a test with a look-alike word that contains it.
- **Evidence:** `src/jobbot/autopilot/filler.py` `FIELD_RULES`, live read-only form run (2026-12-08); `src/jobbot/autopilot/fetch.py` `Relevance`, commit `3061f14` (2026-12-06).
- **Seen:** 2× (last 2026-12-08) · **Clean streak:** 0/3
