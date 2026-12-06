# Google sign-in is blocked in the bot's Chrome

> **Drafted by Claude from the developer's chat message (2026-11-29). The developer checks and
> edits it before `/define-feature indeed-scanner google-sign-in`.** Plain English: what I want,
> not how to build it.

| | |
|---|---|
| Written by | the developer (drafted by Claude from chat) |
| Date | 2026-11-29 |
| Kind | big change to `indeed-scanner` (Lane B): it touches `jobbot login` and the Indeed-account safety rules |

## What I want
I run `jobbot login`, pick **"Continue with Google"** on Indeed, and Google stops me with:

> Couldn't sign you in. This browser or app may not be secure. Try using a different browser.

I want a way to sign in to Indeed once, by hand, so `jobbot scan` then runs signed in, even
when I use my Google account to sign in to Indeed.

## Why
- Signed out, Indeed sends `/viewjob` pages to sign-in, and the scan can't read full job
  descriptions reliably (`CLAUDE.md`, "Observed 2026-11-21").
- Google sign-in is how I normally sign in to Indeed.
- The cause seems to be that `jobbot login` opens Chrome through Playwright (automation).
  Google refuses sign-in in browsers it sees as automated.

## Must have
- I can complete the Indeed sign-in by hand, and the session is saved in `browser_profile/`, so
  `jobbot scan` is signed in afterwards (results JSON `loggedIn = true`).
- The login is still done **by me**: no scripted login, no stored passwords, no typing of
  credentials by the bot (safety rule 3).
- **No tricks to hide automation from Google or Indeed** (no stealth flags or patches to make
  Playwright look like a normal browser). That counts as bypassing bot detection, which the
  project rules forbid.
- Clear instructions printed by `jobbot login` (and in the README/docs) on what to do.
- If sign-in still fails, `jobbot login` says so clearly and suggests the other sign-in method.

## Nice to have
- `jobbot login` checks afterwards whether Indeed sees me as signed in, and prints yes/no
  (it does this today; keep it).
- A short note in the docs on how long an Indeed session lasts, and what to do when it expires.

## Not now
- Automating any part of the Google or Indeed login.
- Supporting other sign-in providers beyond what Indeed offers.
- Changes to `scan` pacing, caps or the challenge handling.

## Done when
1. I run `jobbot login`, follow its instructions, sign in with Google, and get no
   "This browser or app may not be secure" error (or, if Google sign-in can't work, I sign in
   with the method `jobbot login` tells me to use).
2. `jobbot login` then prints "Signed in" / "Already signed in".
3. `jobbot scan -s java-india --pages 1` reports `signed in: yes`.
4. `pytest` and `ruff` still pass; nothing in the repo holds cookies or credentials.

## Questions / notes
Ideas to choose from in the spec (Claude's notes, for discussion):
- **A. Sign in to Indeed with email + one-time code instead of Google.** No code change, only
  docs and the `jobbot login` message. Works only if my Indeed account allows email sign-in.
- **B. Sign-in in a normal (non-automated) Chrome window on the same `browser_profile/`.**
  `jobbot login` would start the installed Chrome directly (not through Playwright) with
  `--user-data-dir=browser_profile`, wait for me to sign in and close it. `scan` then reuses the
  saved session through Playwright as today. Google sees an ordinary Chrome, because it is one.
  To check: Chrome must be fully closed before `scan` starts (profile lock), and whether Indeed
  keeps the session when the same profile is later opened by Playwright.
- **C. Hide that the browser is automated** (stealth flags/patches): **ruled out**, it breaks
  the safety rules.
- Open question: does Indeed also show its own Cloudflare check during sign-in in a normal
  Chrome? (If so, I solve it by hand, as today.)
- Never paste personal data (email, cookies, screenshots of the signed-in page) into this folder.
