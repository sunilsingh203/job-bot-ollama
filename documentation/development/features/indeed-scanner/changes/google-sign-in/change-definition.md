# Change definition: indeed-scanner / google-sign-in

> Lane B. Path: `documentation/development/features/indeed-scanner/changes/google-sign-in/change-definition.md`.
> Source: `README.md` in this folder, plus the developer's answers in chat on 2026-11-29 (section 7, "Decisions").

| | |
|---|---|
| Capability | `indeed-scanner` ([specification.md](../../specification.md)) |
| Status | Draft (2026-11-29). No blocking open questions. Awaiting the developer's review, then `/plan-feature` |
| Date | 2026-11-29 |
| Touches | `jobbot login` (CLI), Indeed-account safety rule 3 (how the manual sign-in window is opened), config (new optional key `browser.chrome_path`). **No change** to `jobbot scan`, `open_browser`, the DB, prompts or the decision schema. |

File:line references are to the working tree at commit `fdfc320`.

---

## 1. Current behaviour

`jobbot login` (`src/jobbot/cli.py:275-320`, spec BR-2, AC-18):

1. Opens the bot's Chrome through Playwright (`browser.open_browser`: `launch_persistent_context(browser_profile/, channel="chrome", headless=False)`, `src/jobbot/browser.py:81-104`).
2. Loads the first configured search, waits for any Cloudflare check (`wait_for_human`), and reads `loggedIn` from the results JSON. If it is true: prints `Already signed in to Indeed. Nothing to do.`
3. Otherwise it goes to `{base}/account/login` **in the same Playwright window**, prints "Sign in to Indeed in the Chrome window that just opened. Use your usual method (email code / Google)...", and polls while the URL is a sign-in URL or off the Indeed base (up to `--timeout-min`, default 10).
4. Re-checks `loggedIn`: prints `Signed in. The session is saved in browser_profile/.` or fails with `Indeed still reports you as signed out. Run jobbot login again.` (exit 1).

**The problem (observed 2026-11-29 by the developer):** at step 3, choosing "Continue with Google" on Indeed fails at Google with *"Couldn't sign you in. This browser or app may not be secure. Try using a different browser."* Google refuses sign-in in browsers that are under automation control, and the Playwright window is one. So a user who signs in to Indeed with Google can't sign in at all, and `jobbot scan` runs signed out (`/viewjob` pages redirect to sign-in, CLAUDE.md "Observed 2026-11-21").

## 2. Proposed behaviour

### 2.1 Summary
The manual sign-in moves to an **ordinary Chrome window that jobbot starts directly, without Playwright**, on the same `browser_profile/`. Google sees a normal Chrome because it is one: nothing automates it. The before/after "am I signed in?" checks stay in the Playwright window as today. `jobbot scan` is unchanged and reuses the saved session.

New `jobbot login` flow:

1. **Check (Playwright, unchanged):** as current steps 1-2. If signed in: `Already signed in to Indeed. Nothing to do.` and stop. The Playwright window is then closed (it must be, because Chrome locks a profile to one process).
2. **Find Chrome:** `browser.chrome_path` if set, else the standard Google Chrome install paths on Windows (BR-C3).
3. **Open plain Chrome:** start `chrome.exe` as a normal process with exactly these arguments (BR-C4):
   `--user-data-dir=<browser.profile_dir>`, `--no-first-run`, `--no-default-browser-check`, `{base}/account/login`.
4. **Instruct and wait:** print instructions (BR-C5) and wait for that Chrome process to exit, up to `--timeout-min`. The user signs in by hand (Google or email + code), solves any check, then **closes the Chrome window**.
5. **Check again (Playwright):** as current step 4. Signed in: `Signed in. The session is saved in browser_profile/.` Still signed out: fail (exit 1) with a message that suggests the other sign-in method, email + one-time code (BR-C7).

### 2.2 Actors
| Actor | Role in this change |
|---|---|
| Developer / operator | Runs `jobbot login`, signs in by hand in the plain Chrome window, solves any check there, closes the window. |
| jobbot | Starts the plain Chrome process and waits for it to exit. Never touches that window (it has no handle to the page). Runs the Playwright sign-in checks before and after. |
| Google Chrome (installed) | Plain browser for the sign-in; Playwright-driven browser for the checks and for `scan` (unchanged). |
| Indeed, Google | External. Indeed may show its own Cloudflare check during sign-in; the user solves it by hand. |

### 2.3 Business rules
| ID | Rule |
|---|---|
| BR-C1 | (Amends BR-2.) The bot never types credentials, scripts a login or stores passwords. The sign-in happens in a plain Chrome window that jobbot only **starts**. jobbot has no automation connection to it: no Playwright, no DevTools/remote-debugging port, no extension, no input events. |
| BR-C2 | **No hiding of automation.** No stealth flags, patches or libraries anywhere (for example `--disable-blink-features=AutomationControlled`, `ignore_default_args`, `playwright-stealth`, user-agent overrides). `open_browser` and the Playwright launch used by `scan` and the login checks stay exactly as they are (AC-17). |
| BR-C3 | **Finding Chrome.** If `browser.chrome_path` is set, it is used and must be an existing file; otherwise jobbot fails with a message naming the key. If it is not set, jobbot uses the first existing `Google\Chrome\Application\chrome.exe` under `%PROGRAMFILES%`, `%PROGRAMFILES(X86)%` and `%LOCALAPPDATA%`, in that order. If none exists, it fails: `Google Chrome not found. Set browser.chrome_path in config/settings.yaml.` (exit 1). |
| BR-C4 | **Launch arguments.** The plain Chrome is started as an argument list, without a shell, with exactly: `--user-data-dir=<browser.profile_dir>`, `--no-first-run`, `--no-default-browser-check` and `{scan.base_url}/account/login`. Both flags only skip Chrome's welcome screens (developer decision 2026-11-29). No other flags. All values come from config, never from scraped data. |
| BR-C5 | **Instructions.** Before waiting, `jobbot login` prints: sign in to Indeed in the Chrome window that just opened (Google or email + code both work); solve any "Verify you are human" check there; **close the Chrome window when you're done**; jobbot never sees your password; waiting up to N minutes. |
| BR-C6 | **Waiting.** jobbot waits for the plain Chrome process to exit, up to `--timeout-min` (default 10). It **never kills or closes** that Chrome. On a timeout it prints `Timed out after N min. Close the Chrome window, then run jobbot login again.` (exit 1) and runs no check (the profile is still locked). |
| BR-C7 | **After-check and fallback.** After Chrome exits, the Playwright check from step 1 runs again. Signed in: `Signed in. The session is saved in browser_profile/.` (exit 0). Not signed in (false or unknown): exit 1 with `Indeed still reports you as signed out. Run jobbot login again. If Google sign-in keeps failing, sign in to Indeed with your email and a one-time code instead.` |
| BR-C8 | **Profile already open.** If the Chrome process exits within `CHROME_HANDOFF_S` (a named constant, 5 s) of starting, jobbot treats it as "another Chrome already uses this profile" (Chrome hands the URL to the running instance and exits). It prints `Chrome exited at once: is a jobbot Chrome window (login or scan) still open? Close it and run jobbot login again.` (exit 1) and runs no check. |
| BR-C9 | **Ctrl+C** while waiting stops jobbot with `Stopped. The Chrome window is left open; close it before running jobbot scan.` (exit 1). Chrome is not killed. |

Unchanged: BR-1 (Playwright always headed with the dedicated profile; the plain window is visible by nature), BR-3 (challenge waits in the Playwright checks), all scan rules.

### 2.4 Data and config
- **New optional config key** `browser.chrome_path` (path, default unset). Relative paths resolve against the project root, like `browser.profile_dir`. Add it, commented out, to `config/settings.example.yaml` and to `architecture/data.md`.
- **No DB, migration, status, `data/` file or prompt change.**
- The session lives only in `browser_profile/` (already gitignored). jobbot never reads cookies or the profile files.

### 2.5 States (of a `jobbot login` run)
`checking` → `already signed in` (end, exit 0)
`checking` → `waiting for Chrome to close` → `checking again` → `signed in` (exit 0) | `still signed out` (exit 1, fallback hint)
`waiting for Chrome to close` → `timed out` | `Chrome exited at once` | `interrupted` (all exit 1, no check)
Before waiting: `Chrome not found` | `Chrome failed to start` (exit 1).

### 2.6 Permissions and safety
| Done by jobbot alone | Needs the human |
|---|---|
| Start a plain Chrome process with the BR-C4 arguments; wait for it to exit; run the read-only Playwright sign-in checks (page load + reading `loggedIn`, as today) | Every step of the Indeed / Google sign-in; solving any Cloudflare or Google check; closing the window |

Safety rule check (`.claude/rules/safety.md`):
- **Rule 3 (account):** still met and, if anything, stricter: during sign-in nothing is automated at all. This is **not** a way of hiding automation: `scan` still runs in the same visibly automated Playwright Chrome as today. The sign-in window simply isn't automated. Using a real browser for sign-in is what Google's message asks for. No CAPTCHA/Cloudflare bypass: the user solves checks by hand.
- **Rule 2 (local):** jobbot sends nothing anywhere. Chrome talks to Indeed and Google, as it does today.
- **Rule 4 (personal data):** cookies stay in `browser_profile/` (gitignored). No screenshots or HTML are saved by `jobbot login` (unchanged; snapshots in login stay out of scope).
- **Rule 6 (untrusted input):** the command line is built only from config values, as a list, with no shell.
- Recommend recording this as **ADR-0008 "Manual sign-in in a plain, non-automated Chrome"** (significant change to how the login window is opened). Update `architecture/security.md` T-5 and T-6.

### 2.7 Validation
- `browser.chrome_path`: optional; when set it must point to an existing file at the moment `jobbot login` uses it (checked then, not at config load, so other commands work without Chrome).
- `--timeout-min` must be above 0 (today it isn't validated; add it).

### 2.8 Error cases
| Case | Behaviour |
|---|---|
| Chrome not found / `chrome_path` missing | BR-C3 message, exit 1 |
| `chrome.exe` fails to start (`OSError`) | `Could not start Chrome (<path>): <first line of error>`, exit 1 |
| Exits within 5 s | BR-C8, exit 1 |
| Not closed in time | BR-C6, exit 1, Chrome left open |
| Ctrl+C while waiting | BR-C9, exit 1, Chrome left open |
| After-check can't open the profile (Chrome still running in the background, or Chrome restarted itself for an update) | Existing `BrowserError` "Could not start Chrome ... Is another jobbot window still open?" from `open_browser`, exit 1 |
| Signed out after sign-in | BR-C7 fallback hint, exit 1 |
| Cloudflare check during sign-in (plain window) | The user solves it there; jobbot doesn't see it |
| Cloudflare check during a Playwright check | `wait_for_human` as today |

## 3. Why
Google sign-in is how the developer normally signs in to Indeed, and Google blocks it in automated browsers. Without a session, `scan` can't read full descriptions reliably. Running the sign-in in a genuinely non-automated Chrome fixes this without stealth tricks, which the project rules forbid. Email + one-time code stays as the documented fallback (README option A).

## 4. Impact
| Area | Impact |
|---|---|
| Business rules (spec sections changed) | Spec BR-2 amended (BR-C1); BR-C2..BR-C9 added; AC-18 replaced (AC-C1..AC-C9); section 3 scope line for `jobbot login`; section 9 error rows; Open question 7 (unknown state treated as signed out) is kept as is and now gets the fallback hint |
| Data (schema, statuses, `data/` files) | None. New optional config key `browser.chrome_path` |
| CLI / dashboard | `jobbot login` flow and messages. No new flags. `scan` and the dashboard unchanged |
| Prompts / decision schema | None |
| Safety rules | Rule 3: how the manual sign-in window is opened. Strengthened, not weakened (2.6). Docs: `architecture/security.md` T-5/T-6, ADR-0008, `.claude/rules/indeed.md` login line |
| Other capabilities | None. `form-filler` (planned) will reuse the saved session |
| Docs | `README.md` login section; `CLAUDE.md` "Indeed scanning" login bullet and Commands line (ask before editing); `documentation/customer/indeed-observations.md` (new: the Google error, observed 2026-11-29; how long a session lasts once known; "when `scan` says `signed in: no`, run `jobbot login` again"); spec + `changelog.md`; `architecture/overview.md` if `browser.py` gains a function |

## 5. Acceptance criteria

- **AC-C1: Already signed in.** When the first Playwright check finds `loggedIn = true`, `jobbot login` prints `Already signed in to Indeed. Nothing to do.`, exits 0 and starts no plain Chrome. *Verify:* unit test with a fake check and a fake process starter (asserts it was not called).
- **AC-C2: Finding Chrome.** `browser.chrome_path` set and existing → used; set and missing → fails naming the key; unset → first existing of `%PROGRAMFILES%`, `%PROGRAMFILES(X86)%`, `%LOCALAPPDATA%` (`Google\Chrome\Application\chrome.exe`), in that order; none → `Google Chrome not found. Set browser.chrome_path ...`, exit 1. *Verify:* unit tests with `tmp_path` and monkeypatched environment variables.
- **AC-C3: Exact launch command, no automation.** The process is started (without a shell) with exactly `[<chrome>, "--user-data-dir=<profile_dir>", "--no-first-run", "--no-default-browser-check", "<base>/account/login"]`, and only after the Playwright window from the first check is closed. *Verify:* unit test on the recorded call (argument list equality, `shell` not set, order: check context closed before start).
- **AC-C4: Instructions.** The printed text says to sign in in the Chrome window (Google or email + code), solve any check there, close the window when done, that jobbot never sees the password, and the wait time. *Verify:* unit test on output.
- **AC-C5: Signed in after closing.** When the fake Chrome exits after the user (≥ 5 s) and the second check finds `loggedIn = true`, it prints `Signed in. The session is saved in browser_profile/.` and exits 0. *Verify:* unit test.
- **AC-C6: Fallback hint.** When the second check finds `loggedIn` false or unknown, it exits 1 with the BR-C7 message, which mentions email and a one-time code. *Verify:* unit test (both values).
- **AC-C7: Timeout leaves Chrome open.** When Chrome hasn't exited by `--timeout-min`, it prints the BR-C6 message, exits 1, runs no second check and never calls terminate/kill on the process. *Verify:* unit test with a fake process that never exits and a short timeout.
- **AC-C8: Chrome exits at once.** Exit within `CHROME_HANDOFF_S` (5 s) → BR-C8 message, exit 1, no second check. *Verify:* unit test with an injected clock.
- **AC-C9: Start failure and Ctrl+C.** An `OSError` on start → `Could not start Chrome (...)`, exit 1, no traceback. `KeyboardInterrupt` while waiting → BR-C9 message, exit 1, no kill. `--timeout-min 0` or negative → rejected. *Verify:* unit tests.
- **AC-C10: Scan and Playwright launch unchanged; no stealth.** `open_browser` arguments are unchanged (AC-17). No source file adds stealth flags, `ignore_default_args`, a remote-debugging port or a stealth library. *Verify:* existing tests pass; review greps `src/` for `AutomationControlled|ignore_default_args|remote-debugging|stealth` (expect no hits) and reports the command and result.
- **AC-C11: Config key.** `browser.chrome_path` is optional (default unset), resolves relative paths against the project root, and appears commented out in `config/settings.example.yaml`. *Verify:* unit test on `load_settings`; read the example file.
- **AC-C12: Nothing personal in the repo.** `git check-ignore -v browser_profile/x` prints the `.gitignore` line for `browser_profile/`; `git status` shows no profile, cookie or screenshot files. *Verify:* run both and paste the output in the review.
- **AC-C13: Real end-to-end (manual, the developer).** With the real Chrome and a profile that is signed out: `jobbot login` → plain Chrome opens on Indeed sign-in → "Continue with Google" works with no "This browser or app may not be secure" error → close the window → `Signed in`. Then `jobbot login` again → `Already signed in`. Then `jobbot scan -s java-india --pages 1` → summary ends `signed in: yes`. If Google sign-in still fails, the email + code path gives the same results. *Verify:* the developer runs it and the result is recorded (no personal data) in `review.md`.
- **AC-C14: Docs.** README login section, `customer/indeed-observations.md`, spec (BR-2, new BRs, AC-18 replaced), `changelog.md`, `architecture/security.md`, `architecture/data.md`, ADR-0008 + `decisions/README.md` are updated. *Verify:* review checks each file.
- **AC-C15: Checks pass.** `pytest` and `ruff check src tests` pass. *Verify:* run both and paste the results.

## 6. Migration and compatibility
- No DB, `decisions.jsonl` or resume-profile impact.
- Existing `browser_profile/` keeps working: a profile already signed in through the old flow is reported `Already signed in`.
- The old Playwright sign-in window is removed (developer decision: no flag to keep it). `--timeout-min` keeps its meaning (now: time to close the plain Chrome window).
- Without `browser.chrome_path`, existing `config/settings.yaml` files work unchanged.

## 7. Open questions and assumptions

### Decisions (2026-11-29, developer in chat)
- **D-1 Approach:** README option B with option A as the fallback hint (plain Chrome for sign-in; if still signed out, suggest email + one-time code). Option C (stealth) is ruled out. No flag to keep the old Playwright sign-in.
- **D-2 Finish signal:** the user closes the Chrome window; jobbot waits for the process to exit, never kills it; timeout → message, exit 1.
- **D-3 Chrome path:** auto-detect the standard Windows paths, plus the optional key `browser.chrome_path`.
- **D-4 Flags:** only `--no-first-run` and `--no-default-browser-check` besides `--user-data-dir` and the URL.

### Assumptions and risks (none block planning)
- **A-1 (main risk) Session carry-over:** a session saved by plain Chrome is readable when the same Chrome binary later opens the profile through Playwright (same Windows user, so Chrome's cookie encryption should match). Not verified yet. The plan should start with a quick manual check by the developer (plain Chrome sign-in, then `jobbot scan --pages 1`). If it fails, D-1 falls back to option A (docs + message only) and this definition is revised.
- **A-2 Background Chrome:** if Chrome's "Continue running background apps when Google Chrome is closed" is on for this profile, the process may not exit when the window closes, and the wait times out (BR-C6). The instructions and docs mention it; no code workaround (no extra flags, D-4).
- **A-3** `CHROME_HANDOFF_S = 5` is long enough to spot a hand-off to a running instance and shorter than any real sign-in. A user who closes the window within 5 s gets the BR-C8 message and can just run `jobbot login` again.
- **A-4** Auto-detection covers Windows only (the developer's OS). On other systems `browser.chrome_path` must be set. `browser.chrome_path` must point to the same browser as `browser.channel` (default `chrome`); jobbot doesn't check this.
- **A-5** How long an Indeed session lasts is unknown. The docs will say so, and say "when `scan` reports `signed in: no`, run `jobbot login` again", until the developer observes it.
- **A-6** Unchanged and still out of scope: snapshots in `jobbot login`; spec Open questions 7 (unknown state = signed out) and 8 (`load_searches` outside `try`; the plan may fix 8 since it touches the same function: developer's call).
- **A-7** Editing `CLAUDE.md` (the "Indeed scanning" login bullet and the Commands line) needs the developer's OK at implementation time.
