# Implementation plan: cloudflare-wait

> Lane C. Written by Claude, 2026-12-06. Branch `fix/indeed-job-description` (shared with
> `2026-12-02-indeed-description-pane`; separate commit).

## Changes
1. `browser.wait_for_human`: after the message, print `waiting up to M:SS - close the Chrome
   window to stop`, then `still waiting: M:SS left` every `WAIT_REMINDER_S` (30 s). Polling,
   timeout and return values unchanged. Also used by `jobbot login`, which benefits the same way.
2. `scanner._handle_blockers`: a timeout of the **challenge** wait is re-raised as
   `ChallengeNotSolved` (a `HumanActionTimeout`). `_skip_after_human_timeout` saves the
   `human_timeout` snapshot as before, then stops the scan for it with `Cloudflare check not
   solved in time; stopping the scan to protect the Indeed account`. Sign-in timeouts keep the
   skip + BR-14 guard. Window closed: unchanged (stop, no snapshot).
3. `browser.open_browser`: `launch_persistent_context(..., chromium_sandbox=True)`.
4. Tests: `tests/fakes.py` gains `signin_urls` / `signin_jobs` (a sign-in page instead of a
   check), so the skip path stays tested. New/changed scanner tests: a check timeout on a page
   or a job stops the scan; sign-in timeouts skip, 2 in a row stop, the count resets.
   New `tests/test_browser.py`: countdown lines with a fake clock; `open_browser` passes
   `chromium_sandbox=True` and `headless=False` (fake Playwright).
5. Docs: indeed-scanner spec (BR-3, BR-14, AC-32, AC-37, error tables, OQ-1 note), `changelog.md`,
   `architecture/security.md` T-4, `.claude/rules/indeed.md`. `CLAUDE.md` ("2 unsolved checks in
   a row stop the scan"): proposed edit only, needs the developer's OK.

Not changed: DB, statuses, config keys, prompts, pacing, login flow.

## Verify
`pytest`, `ruff check src tests`, `ruff format --check src tests`; the developer checks Done
when 2-4 on the next real scan.
