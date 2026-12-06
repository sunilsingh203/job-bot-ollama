# ADR-0008: Manual sign-in in a plain, non-automated Chrome

- **Status:** Proposed (written at implementation, 2026-11-29; the developer accepts or changes it)
- **Date:** 2026-11-29
- **Change:** [`indeed-scanner/changes/google-sign-in`](../features/indeed-scanner/changes/google-sign-in/change-definition.md)

## Context
`jobbot login` opened the Indeed sign-in page inside the Playwright-driven Chrome. When the
developer chose "Continue with Google", Google refused with *"Couldn't sign you in. This browser
or app may not be secure."* Google blocks sign-in in browsers under automation control. Without a
session, `jobbot scan` runs signed out, and Indeed redirects `/viewjob` pages to sign-in.

The project rules forbid scripting the login, storing passwords and bypassing bot checks
(`.claude/rules/safety.md` rule 3).

## Options
1. **Email + one-time code only.** Change only the docs and the message. This works only if the
   account allows email sign-in, and it gives up Google sign-in.
2. **Sign in in a plain Chrome that jobbot only starts**, on the same `browser_profile/`. Then
   the Playwright launch reuses the saved session for the checks and for `scan`.
3. **Hide that the Playwright Chrome is automated** (flags, patches or libraries). Ruled out:
   this counts as bypassing bot detection.

## Decision
Option 2, with option 1 as the fallback hint.
- `jobbot login` checks `loggedIn` in the Playwright window as before. When signed out, it closes
  that window. It then starts the installed Chrome as a plain process: an argument list with no
  shell, and exactly `--user-data-dir=<browser.profile_dir>`, `--no-first-run`,
  `--no-default-browser-check` and `{scan.base_url}/account/login`.
- jobbot has **no automation link** to that window: no Playwright, no debugging port, no
  extension and no input events. All it does is wait for the process to exit (up to
  `--timeout-min`). It never closes or kills that Chrome. An exit within 5 s means another
  Chrome already has the profile.
- After the window closes, Playwright checks `loggedIn` again. If the user is still signed out,
  the message suggests email + one-time code.
- Nothing anywhere hides automation. `open_browser` is unchanged, so `scan` still runs in a
  visibly automated Chrome. Two guard tests enforce this: one checks the `open_browser` launch
  arguments, the other checks that no source file contains the listed flags or library names.
- New optional config key `browser.chrome_path`. If it is unset, Chrome is found in the standard
  Windows install folders.

## Consequences
- Google sign-in works in the plain window: in step 0 on 2026-11-29 the developer used
  "Continue with Google" there with no "not secure" error (confirmed in chat), and the session
  was then read by the Playwright launch. The run through the new `jobbot login` is AC-C13.
- Chrome may offer to turn on sync after the Google sign-in. The instructions say to decline,
  so the bot profile is never synced with a Google account (no flag for this, D-4).
- The user must close the plain Chrome window, including Chrome's background mode, before
  `jobbot login` can check again or `jobbot scan` can start. Chrome locks a profile to one
  process. The printed instructions and the README say so.
- How long an Indeed session lasts is unknown. When `scan` reports `signed in: no`, run
  `jobbot login` again.
- Auto-detection covers Windows only. On other systems, set `browser.chrome_path`. jobbot
  doesn't check that `chrome_path` is the same browser as `browser.channel`.
- The future form filler reuses the same saved session.
