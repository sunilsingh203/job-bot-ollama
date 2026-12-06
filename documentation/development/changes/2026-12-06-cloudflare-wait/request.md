# Request: cloudflare-wait

> Lane C. **Drafted by Claude from the developer's chat messages (2026-12-06); the developer
> checks it.** Path: `documentation/development/changes/2026-12-06-cloudflare-wait/request.md`.

| | |
|---|---|
| Requested by | the developer |
| Date | 2026-12-06 |
| Related capability | `indeed-scanner` |

## What
1. While jobbot waits for the user to solve a check or sign in, show how long is left and that
   closing the Chrome window stops the scan.
2. Stop the scan after the **first** Cloudflare check that isn't solved in time, instead of
   skipping the page or job and loading more Indeed pages.
3. Start Chrome with its security sandbox on (no `--no-sandbox` flag).

## Why
On 2026-12-06 `jobbot scan` showed Cloudflare's "Additional Verification Required" page. The
developer clicked "Verify you are human" several times and the check came back each time; the
same site loaded normally in their everyday Chrome. The scanner was waiting (up to
`browser.human_wait_timeout_s` = 300 s) but printed nothing while it waited, so it looked frozen.
Chrome also showed "You are using an unsupported command-line flag: --no-sandbox. Stability and
security will suffer": Playwright turns Chrome's sandbox off by default.

None of this tries to get past Cloudflare (safety rule 3). Fix 3 is a security fix for the
developer's PC; it is not expected to lift a block.

## Done when
1. `pytest` and `ruff` pass, with tests for the countdown, the stop on an unsolved check and the
   sandbox setting.
2. On a check, the terminal shows the time left at least every 30 s.
3. An unsolved Cloudflare check stops the scan (`Scan stopped: ...`), with a snapshot.
4. The jobbot Chrome window no longer shows the `--no-sandbox` bar (the developer checks).

## Notes
- This reverses part of developer decision OQ-4 (2026-11-27, `failure-screenshots`): an unsolved
  **Cloudflare check** now stops the scan. An unsolved **sign-in** page still skips the item, with
  the 2-in-a-row guard (BR-14).
- Same session: `config/settings.yaml` (the temporary test-profile file) was deleted, so jobbot
  uses `browser_profile/` again. `data/test_profile/` is left in place.

## Go-ahead
Developer in chat, 2026-12-06: "yes do the fixes and switch to real profile" (answering the
proposal of fixes 1-3). Done on the open branch `fix/indeed-job-description` (its tree was not
clean); it can be split into its own commit.
