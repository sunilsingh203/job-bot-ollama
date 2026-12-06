# Changelog: indeed-scanner

## 2026-12-06: Clearer and safer Cloudflare waits (`documentation/development/changes/2026-12-06-cloudflare-wait`)
- `browser.wait_for_human` prints `waiting up to M:SS - close the Chrome window to stop` and then `still waiting: M:SS left` every 30 s, so a wait no longer looks frozen (also in `jobbot login`).
- **Behaviour change (developer, 2026-12-06; partly reverses OQ-4):** an unsolved Cloudflare check now stops the scan (`Cloudflare check not solved in time; stopping the scan to protect the Indeed account`, with the `human_timeout` snapshot). Sign-in timeouts still skip, with the 2-in-a-row guard. BR-3, BR-14, AC-32, AC-37 amended.
- Chrome starts with its security sandbox on (`chromium_sandbox=True`), which removes the `--no-sandbox` warning bar. Not an attempt to get past Cloudflare.
- Tests: `tests/test_browser.py` (countdown, launch options); scanner timeout tests now use a fake sign-in page (`signin_urls` / `signin_jobs` in `tests/fakes.py`) for the skip path, plus `test_unsolved_challenge_stops_scan`.

## 2026-12-02: Read descriptions from Indeed's new job pane (`documentation/development/changes/2026-12-02-indeed-description-pane`)
- Indeed's pane no longer has `#jobDescriptionText`; every description failed (`0 descriptions read`). `parse.SEL_DESCRIPTION` now also matches `.simple-job-description-html`; the old id still works.
- V-6: the pane is accepted for a job when the URL has `vjk={jk}` **or** that job's card carries the new open-card marker `parse.SEL_OPEN_CARD` (`.vjs-highlight a[data-jk]`). Clicking, pacing, waits and snapshots are unchanged.
- Spec: AC-7, AC-12 (now with fake-page tests), V-6, "Observed 2026-12-02". Tests: synthetic fixture `tests/fixtures/indeed/job_pane_new.html`, 2 parse tests, 3 scanner tests.

## 2026-11-29: Review remediation (`changes/google-sign-in/review.md`)
- **F-1:** the `jobbot login` instructions and the README tell you to decline Chrome's "turn on sync" / "sign in to Chrome" offer (BR-18).
- **F-2:** the step 0 record now says what the developer confirmed ("Continue with Google", no error) in `customer/indeed-observations.md` and ADR-0008.
- **F-3:** schema errors in `settings.yaml` and `searches.yaml` (and a `searches`/`defaults` of the wrong shape) are `ConfigError`s with the pydantic details, so `login` and `scan` print `Error: Invalid <path>: ...` instead of a traceback (V-1). `_fail` now escapes its message, so details like `[type=missing]` are not swallowed as Rich markup (affects every command's error line).
- **F-4:** `--timeout-min nan` / `inf` are rejected (V-8).
- **F-5:** the `Chrome exited at once` message adds what to do if a window did open (Chrome restarted itself); README: run from a non-admin terminal (BR-21).
- **F-6:** `CLAUDE.md` login bullet and Commands line updated (developer's OK in chat).
- **F-7, F-8** deferred as Open questions 17 and 18.

## 2026-11-29: Google sign-in (`changes/google-sign-in`)
- `jobbot login` no longer signs in inside the Playwright window, where Google refused "Continue with Google" ("This browser or app may not be secure"). When the Playwright check finds you signed out, jobbot closes that window and starts the installed Chrome as a **plain process** (argument list, no shell, exactly `--user-data-dir`, `--no-first-run`, `--no-default-browser-check` and the Indeed login URL). It waits for you to close that window, then checks `loggedIn` again. jobbot has no automation link to the plain window and never kills it (ADR-0008, Proposed).
- New messages and exit codes: Chrome not found, start failure, exit within 5 s (profile already open), timeout, Ctrl+C, and the email + one-time code hint when still signed out. `--timeout-min` must be above 0.
- New optional config key `browser.chrome_path`. If unset, Chrome is auto-detected under `%PROGRAMFILES%`, `%PROGRAMFILES(X86)%` and `%LOCALAPPDATA%`.
- New helpers in `browser.py`: `find_chrome`, `plain_chrome_command`, `start_plain_chrome`, `wait_for_chrome_exit`. `open_browser` is unchanged. Guard tests check its launch arguments and that `src/` uses nothing that hides automation.
- Open question 8 fixed: config errors in `jobbot login` print the friendly message, not a traceback.
- Spec: BR-2 amended; BR-15..BR-22, V-8 and the `jobbot login` error rows added; V-7 extended; **AC-18 replaced by AC-39..AC-51** (AC-39 = change AC-C1 ... AC-51 = AC-C13); AC-17 gains a test; Open question 7 noted.
- Tests: `tests/test_cli_login.py`, `tests/test_plain_chrome.py`, `tests/test_config.py`. No DB, migration or prompt change.

## 2026-11-28: Review remediation (`changes/failure-screenshots/review.md`)
- **F-1:** a sixth failure point, `json_empty`. When a search's first page (or the description-retry reload) shows cards but the job JSON lists no jobs, the scanner warns, saves a snapshot and skips that search's paging. It never reads those cards (developer decision 2026-11-28: they may be "jobs you may like", not results). AC-38.
- **F-2:** BR-3 documents that, while a check stays up, a job-level skip ends the scan after about 2 × `human_wait_timeout_s` (no behaviour change).
- **F-3** (partial summary on stop) deferred as open question 16. **F-4** (real-Chrome check of a page-load error) left to the developer.

## 2026-11-28: Failure screenshots (`changes/failure-screenshots`)
- At five failure points the scanner saves a local snapshot (PNG + page HTML) to `data/screenshots/` and prints the path: `goto_error`, `no_cards` (first page of a search or the description-retry reload only), `dom_fallback` (once per run, plus a summary line), `no_description_<jobkey>` (once per job), `human_timeout`. Newest `browser.screenshots_keep` (default 50) sets kept. Writing a snapshot never navigates and never crashes the scan (`browser.save_snapshot`).
- A results-page `goto` error now stops the scan cleanly (`Scan stopped: page load failed: ... Screenshot: ... (progress is saved)`, exit 0, `--decide` still runs) instead of a traceback (`PageLoadError`).
- **Behaviour change (developer decision OQ-4, 2026-11-27):** a check/sign-in timeout now **skips** the page (that search's paging ends, A-8) or the job and carries on, instead of stopping the scan. Guard (OQ-5): 2 timeouts in a row stop the scan. A closed window still stops it. The summary gains `Skipped after an unsolved check/sign-in: N`.
- New config key `browser.screenshots_keep`. No DB change.
- Spec: BR-3 amended; BR-13, BR-14 and AC-22..AC-37 added; AC-9, AC-10, AC-20, AC-21 updated; Open question 1 resolved.
- Tests: `tests/fakes.py` (fake page), `tests/test_snapshots.py`, `tests/test_indeed_scanner.py` (the first scanner-loop tests), `tests/test_cli_scan.py`.

## 2026-11-26: Documented as-built
- Added `specification.md` and `implementation-plan.md`, reconstructed from the code at commit `c3677ba` (retroactive; awaiting approver review).
- Recorded the gaps against CLAUDE.md (no failure screenshots, the cap counts descriptions rather than new jobs, the page-size assumption, company size not scraped) under Open questions. No code changed.

## Initial implementation (commit c3677ba)
- Headed persistent Chrome profile (`browser.py`) with `wait_for_human` for Cloudflare checks and sign-in pages.
- Indeed parsing (`platforms/indeed/parse.py`): embedded mosaic-JSON results, DOM fallback, description pane, challenge and sign-in detection.
- Scanner (`platforms/indeed/scanner.py`): search URL building, paging, description reading by clicking cards, random pacing, per-run cap, storing jobs in the job store.
- CLI: `jobbot login`, `jobbot scan [-s NAME] [--pages N] [--decide]`.
- Tests: `tests/test_indeed_parse.py` with the trimmed real results page fixture.
