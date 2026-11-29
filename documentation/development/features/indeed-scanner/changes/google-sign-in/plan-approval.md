# Plan approval: indeed-scanner / google-sign-in

> **Recorded by the AI from the developer's chat approval** (ADR-0005). The AI did not approve
> this plan; the developer did, in chat.

| Field | Value |
|---|---|
| Approver | the developer (repo owner) |
| Date | 2026-11-29 |
| Approved commit hash | `bf17535` |
| Specification / change definition | [change-definition.md](change-definition.md) (BR-C1..BR-C9, AC-C1..AC-C15; D-1..D-4 decided in chat 2026-11-29), with [README.md](README.md) |
| Implementation plan | [implementation-plan.md](implementation-plan.md) (steps 0-11) |

## Developer's words (chat, 2026-11-29)
> "pls approve this"

This was the direct reply to the AI's report on the google-sign-in implementation plan. That
report named the plan file
(`documentation/development/features/indeed-scanner/changes/google-sign-in/implementation-plan.md`)
and offered: *"or approve this plan by name in chat"*.

## Scope approved
The README, change definition and implementation plan at commit `bf17535`, as written:
- `jobbot login` keeps the Playwright sign-in check before and after. When signed out, it closes
  the Playwright window and starts the installed Chrome as a plain process (argument list, no
  shell), with exactly `--user-data-dir=<browser.profile_dir>`, `--no-first-run`,
  `--no-default-browser-check` and `{scan.base_url}/account/login`. It waits for the user to close
  that window and never kills it.
- The messages and exit codes are those in BR-C3..BR-C9: Chrome not found, start failure,
  hand-off within `CHROME_HANDOFF_S` (5 s), timeout, Ctrl+C, and the fallback hint to use email +
  one-time code.
- `--timeout-min` must be above 0.
- New optional config key `browser.chrome_path`, resolved against the project root. If unset,
  jobbot auto-detects Chrome under `%PROGRAMFILES%`, `%PROGRAMFILES(X86)%` and `%LOCALAPPDATA%`.
- New helpers in `browser.py`: `find_chrome`, `plain_chrome_command`, `start_plain_chrome`
  (new process group on Windows) and `wait_for_chrome_exit`. `open_browser` is unchanged.
- No stealth flags, patches or libraries anywhere. Guard tests check the `open_browser` launch
  arguments and that `src/` contains no stealth terms.
- No DB, migration, prompt or decision-schema change.
- ADR-0008 "Manual sign-in in a plain, non-automated Chrome" is written as Proposed. Docs are
  updated as listed in plan step 9.

## Conditions / notes
- **Step 0 gate:** before any code, the developer checks by hand that a session saved by plain
  Chrome is read by the Playwright launch (plan step 0). If it fails, implementation stops, D-1
  falls back to option A (docs and message only), and the change definition is revised. That
  revision needs a new approval.
- The plan's open questions are accepted with their stated defaults:
  - **Q-1:** the fix for spec Open question 8 is included (`load_settings`/`load_searches` move
    inside the `try` in `login`).
  - **Q-2:** the background-Chrome tip is added to the printed instructions.
- Editing `CLAUDE.md` (the "Indeed scanning" login bullet and the Commands comment) still needs
  the developer's OK at implementation time (A-7).
- AC-C13 (the real end-to-end sign-in) is run by the developer, and the result is recorded in
  `review.md` with no personal data.
- If the change definition or plan changes after `bf17535`, `/implement-feature` lists the diff
  and asks again.

## Signature
Approved by: the developer (in chat; recorded by the AI)   Date: 2026-11-29
