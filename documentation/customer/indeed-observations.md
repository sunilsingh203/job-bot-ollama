# Indeed observations

Dated, factual notes on how Indeed (and its sign-in) behaves towards jobbot. No personal data:
no emails, names, cookies or screenshots of signed-in pages.

## Sign-in

- **2026-11-21:** `/viewjob?jk=...` redirects logged-out users to sign-in. After a few automated
  page loads, Cloudflare showed "Additional Verification Required / Verify you are human".
  (Also in `CLAUDE.md`, "Indeed scanning".)
- **2026-11-29: Google blocks sign-in in the Playwright window.** In the old `jobbot login`,
  "Continue with Google" on Indeed failed at Google with *"Couldn't sign you in. This browser or
  app may not be secure. Try using a different browser."* Google refuses sign-in in browsers
  under automation control. Fixed by `indeed-scanner/changes/google-sign-in` (ADR-0008): the
  sign-in now runs in a plain, non-automated Chrome.
- **2026-11-29: a session saved by plain Chrome carries over (plan step 0: yes).** The developer
  started the installed Chrome by hand with `--user-data-dir=<browser_profile>`, signed in to
  Indeed with "Continue with Google" (no "This browser or app may not be secure" error;
  method confirmed by the developer in chat, 2026-11-29) and closed Chrome. The old
  `jobbot login` (a Playwright launch on the same profile) then printed `Already signed in to Indeed. Nothing to do.`
  - Lesson: in PowerShell, `& chrome.exe ...` returns to the prompt at once. Running
    `jobbot login` while that Chrome was still open failed with "Opening in existing browser
    session" (profile lock). Close every window of that Chrome, and quit it in the system tray if
    it is still running in the background, before running jobbot.
- **Chrome may offer "Turn on sync"** after a Google sign-in in the plain window. Decline it:
  the bot profile must not be synced with a Google account (review F-1, 2026-11-29; not yet seen,
  note here if it appears).
- **Session length: unknown.** Not yet observed. When `jobbot scan` reports `signed in: no`, run
  `jobbot login` again. Record here how long a session lasted once it has been seen.
