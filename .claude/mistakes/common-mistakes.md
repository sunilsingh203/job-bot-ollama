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
- **Seen:** 2× (last 2026-11-29: review-dashboard remediation copied the port bounds 1024/65535 into `cli.py`; caught by Claude, moved to `config.DASHBOARD_PORT_MIN/MAX`) · **Clean streak:** 1/3 (2026-12-06: cloudflare-wait used named constants `WAIT_POLL_S`, `WAIT_REMINDER_S`, tested)

## M-005: Wrote files before creating the work's branch
- **Mistake:** started a docs change by writing `templates/feature-readme.md` on `develop`, then created `docs/developer-readme`. ADR-0006 says to branch before the first file.
- **Why it matters:** work done on `develop` or `main` by accident can end up committed there without a PR, or mixed with other work.
- **How to avoid:** the first tool call of any new Lane A/B/C (or docs) piece of work is the branch step: `git status`, fetch, update `develop`, `git switch -c <branch>`. Only then write files.
- **Evidence:** 2026-11-28, the developer-README workflow change (caught by Claude; the file was untracked and moved to the branch).
- **Seen:** 1× (last 2026-11-28) · **Clean streak:** 1/3 (2026-11-28: review-dashboard, branch created before the README/spec)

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
