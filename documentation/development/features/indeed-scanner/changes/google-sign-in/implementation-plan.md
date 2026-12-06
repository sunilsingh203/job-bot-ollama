# Implementation plan: indeed-scanner / google-sign-in

> Lane B: `features/indeed-scanner/changes/google-sign-in/implementation-plan.md`

| | |
|---|---|
| Spec / request | [change-definition.md](change-definition.md) (+ [README.md](README.md), capability [specification.md](../../specification.md)) |
| Author | AI agent |
| Date | 2026-11-29 |
| Base commit | `fdfc320` |

## 1. What I understood
`jobbot login` today opens the sign-in page inside the Playwright-driven Chrome, and Google
refuses "Continue with Google" there ("This browser or app may not be secure"). The change moves
the manual sign-in into an **ordinary Chrome process that jobbot only starts** (argument list, no
shell, no automation link of any kind) on the same `browser_profile/`, waits for the user to close
that window, and then re-checks `loggedIn` in Playwright as today. The Playwright launch used by
`scan` and the checks stays byte-for-byte the same, and nothing hides automation (no stealth
flags or libraries). If the user is still signed out, `jobbot login` fails with a hint to use
email + one-time code. One new optional config key, `browser.chrome_path`. No DB, prompt or
schema change. Every README "Must have" is covered (steps 3-6, 9); nothing from "Not now"
is planned.

## 2. Affected layers
| Layer | Impact | Notes |
|---|---|---|
| DB (migrations) | none | No schema, status or `data/` file change |
| Core logic | yes | `browser.py`: new plain-Chrome helpers (find, build command, start, wait). `open_browser` untouched. Nothing in `platforms/`, `matcher/`, `llm/`, `pipeline.py` |
| Interface (CLI) | yes | `jobbot login` flow and messages; `--timeout-min` validated (> 0). No new flags. `scan`, dashboard unchanged |
| Config | yes | `BrowserSettings.chrome_path: Path \| None = None`; relative path resolved in `load_settings`; commented line in `config/settings.example.yaml` |
| Prompts | none | No version bump, no `jobbot eval` needed |
| Safety rules | yes (docs) | Rule 3: how the manual sign-in window is opened. Stricter, not weaker (section 11). `CLAUDE.md` rule text unchanged; only the "Indeed scanning" login bullet (ask first, A-7) |
| Tests | yes | New `tests/test_cli_login.py`, `tests/test_plain_chrome.py`, `tests/test_config.py` |
| Docs | yes | Spec, changelog, `architecture/security.md`, `data.md`, `overview.md`, ADR-0008 + index, `.claude/rules/indeed.md`, `README.md`, new `documentation/customer/indeed-observations.md`, `CLAUDE.md` (with OK) |

## 3. Database changes
None. No migration file. Latest migration stays `0002_review.sql`.

## 4. Module interfaces and CLI commands

### 4.1 `src/jobbot/config.py`
```python
class BrowserSettings(BaseModel):
    ...
    # Optional path to chrome.exe for the plain sign-in window (`jobbot login`).
    # Unset: auto-detect the standard Windows install paths. Must be the same browser as `channel`.
    chrome_path: Path | None = None
```
`load_settings`: if `chrome_path` is set and relative, make it `PROJECT_ROOT / chrome_path`
(same rule as `profile_dir`). No existence check at load time (AC-C11, change-definition 2.7).

### 4.2 `src/jobbot/browser.py` (new section "plain Chrome for manual sign-in")
No Playwright import is used by this section. Named constants (M-004):

```python
CHROME_HANDOFF_S = 5.0        # exit sooner than this = handed off to a running Chrome (BR-C8)
CHROME_POLL_S = 1.0           # how often we check whether the plain Chrome has exited
CHROME_INSTALL_ENV_VARS = ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")  # BR-C3 order
CHROME_EXE_SUBPATH = Path("Google") / "Chrome" / "Application" / "chrome.exe"
PLAIN_CHROME_FLAGS = ("--no-first-run", "--no-default-browser-check")  # D-4: nothing else

class ChromeNotFound(BrowserError): ...

class ChromeExit(StrEnum):
    CLOSED = "closed"      # exited after >= CHROME_HANDOFF_S: the user closed the window
    HANDOFF = "handoff"    # exited within CHROME_HANDOFF_S
    TIMEOUT = "timeout"    # still running at the deadline (left running)

def find_chrome(settings: BrowserSettings, env: Mapping[str, str] = os.environ) -> Path
    # chrome_path set: return it if is_file(), else raise ChromeNotFound(
    #   "browser.chrome_path not found: <path>. Fix or remove it in config/settings.yaml.")
    # unset: first existing <env[var]>/CHROME_EXE_SUBPATH over CHROME_INSTALL_ENV_VARS
    #   (unset/empty variables are skipped); none -> ChromeNotFound(
    #   "Google Chrome not found. Set browser.chrome_path in config/settings.yaml.")

def plain_chrome_command(chrome: Path, profile_dir: Path, url: str) -> list[str]
    # [str(chrome), f"--user-data-dir={profile_dir}", *PLAIN_CHROME_FLAGS, url]   (pure)

def start_plain_chrome(command: list[str], popen=subprocess.Popen) -> subprocess.Popen
    # popen(command, stdin/stdout/stderr=DEVNULL, creationflags=<see below>); never shell=True.
    # On Windows creationflags = CREATE_NEW_PROCESS_GROUP so a Ctrl+C in jobbot's console is
    # not delivered to Chrome (BR-C9); getattr(subprocess, ..., 0) elsewhere.
    # OSError -> BrowserError(f"Could not start Chrome ({command[0]}): {_first_line(e)}")

def wait_for_chrome_exit(
    proc, timeout_s: float, *, handoff_s: float = CHROME_HANDOFF_S,
    clock=time.monotonic, sleep=time.sleep,
) -> ChromeExit
    # Polls proc.poll() every CHROME_POLL_S until it returns non-None or the deadline passes.
    # Exit before handoff_s -> HANDOFF; later exit -> CLOSED; deadline -> TIMEOUT.
    # Never calls proc.terminate()/kill()/wait(). KeyboardInterrupt propagates to the caller.
```
`open_browser`, `wait_for_human`, `human_pause` and the snapshot helpers are not changed.
The words "stealth", "AutomationControlled", "remote-debugging" and "ignore_default_args" must
not appear anywhere in `src/` (also not in comments), so the AC-C10 guard test stays simple.

### 4.3 `src/jobbot/cli.py`
- Extract the nested `logged_in` closure into a module-level helper so tests can replace it:
  `_indeed_logged_in(page, probe: str, base: str, wait_s: float) -> bool | None` (same body:
  goto probe, `wait_for_human` on `is_challenge`, 2.5 s settle, parse `loggedIn`).
- New `login` flow (same signature, `--timeout-min` float, default 10):
  1. `timeout_min <= 0` -> `_fail("--timeout-min must be above 0.")` (AC-C9).
  2. `load_settings()` and `load_searches()` **inside** the `try` (fixes spec Open question 8,
     see Q-1), so config errors print the friendly message.
  3. `with open_browser(...)`: if `_indeed_logged_in(...)` -> print
     `Already signed in to Indeed. Nothing to do.` and return (exit 0). The `with` block ends
     here, so the Playwright Chrome is closed before step 4 (AC-C3 order).
  4. `chrome = find_chrome(settings.browser)`;
     `proc = start_plain_chrome(plain_chrome_command(chrome, profile_dir, f"{base}/account/login"))`.
  5. Print the BR-C5 instructions:
     ```
     Sign in to Indeed in the Chrome window that just opened.
     Google or email + one-time code both work.
     If Indeed shows a "Verify you are human" check, solve it in that window.
     Close the Chrome window when you're done. jobbot waits for it to close.
     jobbot never sees your password.
     If jobbot keeps waiting after you closed it, Chrome may still run in the background
     (system tray): quit it there.
     Waiting up to N minutes...
     ```
  6. `outcome = wait_for_chrome_exit(proc, timeout_min * 60)`:
     - `TIMEOUT` -> `_fail("Timed out after N min. Close the Chrome window, then run jobbot login again.")`
     - `HANDOFF` -> `_fail("Chrome exited at once: is a jobbot Chrome window (login or scan) still open? Close it and run jobbot login again.")`
     - `KeyboardInterrupt` -> `_fail("Stopped. The Chrome window is left open; close it before running jobbot scan.")`
     - `CLOSED` -> step 7.
  7. `with open_browser(...)`: `_indeed_logged_in(...)` true -> `Signed in. The session is saved in browser_profile/.`
     (exit 0); false or `None` -> `_fail("Indeed still reports you as signed out. Run jobbot login again. If Google sign-in keeps failing, sign in to Indeed with your email and a one-time code instead.")`.
  - `except (BrowserError, ConfigError) as e: _fail(str(e))` as today; `ChromeNotFound`,
    start failures and the `open_browser` "Is another jobbot window still open?" error all land
    here (exit 1, no traceback).
- Exit codes: 0 for "already signed in" and "signed in"; 1 for everything else. All texts printed
  with `markup=False` where they contain user/config values (paths), via `_plain` / `_fail`.
  `_fail` uses Rich markup; the `--timeout-min` and path messages are passed through
  `rich.markup.escape` (already imported) so a `[` in a path can't break the output.

### 4.4 CLI summary
| Command | Flags | Output / exit |
|---|---|---|
| `jobbot login` | `--timeout-min N` (float > 0, default 10; now = minutes to wait for the plain Chrome window to close) | Messages above; exit 0 when signed in, 1 otherwise |

## 5. Dashboard screens
None.

## 6. Test plan
All tests run without a browser, Chrome, Ollama or network. Fakes: a fake `open_browser`
context manager that appends `"open"`/`"close"` to an event list, a monkeypatched
`cli._indeed_logged_in` returning scripted values, a fake process (`poll()` scripted, records any
`terminate`/`kill` call) and a fake clock.

| AC | Test (file::name) or check | Needs LLM? |
|---|---|---|
| AC-C1 | `tests/test_cli_login.py::test_already_signed_in_starts_no_chrome` | no |
| AC-C2 | `tests/test_plain_chrome.py::test_find_chrome_uses_configured_path`, `::test_find_chrome_configured_path_missing_names_key`, `::test_find_chrome_search_order` (all three present → `PROGRAMFILES` wins; remove one at a time), `::test_find_chrome_skips_unset_env_vars`, `::test_find_chrome_none_found`; `tests/test_cli_login.py::test_chrome_not_found_exits_1` | no |
| AC-C3 | `tests/test_plain_chrome.py::test_plain_chrome_command_exact` (list equality), `::test_start_plain_chrome_no_shell` (recorded popen kwargs: no `shell`, DEVNULL streams, new process group on Windows); `tests/test_cli_login.py::test_check_window_closed_before_chrome_starts` (events == `["open","close","start","open","close"]`, URL = `<base>/account/login`, profile = configured dir) | no |
| AC-C4 | `tests/test_cli_login.py::test_instructions_printed` (Google, email + one-time code, "Verify you are human", close the window, never sees your password, "Waiting up to 7 minutes" with `--timeout-min 7`) | no |
| AC-C5 | `tests/test_cli_login.py::test_signed_in_after_chrome_closed`; `tests/test_plain_chrome.py::test_wait_closed_after_handoff_window` | no |
| AC-C6 | `tests/test_cli_login.py::test_still_signed_out_gives_fallback_hint[False]`, `[None]` (exit 1, mentions email and one-time code) | no |
| AC-C7 | `tests/test_plain_chrome.py::test_wait_timeout_never_kills` (fake clock, never-exiting process, no terminate/kill/wait calls); `tests/test_cli_login.py::test_timeout_message_no_second_check` | no |
| AC-C8 | `tests/test_plain_chrome.py::test_wait_handoff_when_exit_is_quick` (exit at 4.9 s → HANDOFF, at 5.0 s → CLOSED); `tests/test_cli_login.py::test_handoff_message_no_second_check` | no |
| AC-C9 | `tests/test_plain_chrome.py::test_start_oserror_becomes_browser_error`; `tests/test_cli_login.py::test_start_failure_message_no_traceback`, `::test_ctrl_c_while_waiting_leaves_chrome` (wait raises `KeyboardInterrupt`; message, exit 1, no kill), `::test_timeout_min_must_be_positive[0]`, `[-1]` (exit 1, nothing opened) | no |
| AC-C10 | `tests/test_plain_chrome.py::test_open_browser_launch_args_unchanged` (fake `sync_playwright`; asserts `launch_persistent_context(str(profile_dir), channel=..., headless=False, viewport={1366x900})` and no other kwargs); `::test_no_stealth_in_src` (reads every `src/**/*.py`, regex `AutomationControlled\|ignore_default_args\|remote-debugging\|stealth`, expects no hits). Review also runs `git grep -nE "AutomationControlled\|ignore_default_args\|remote-debugging\|stealth" -- src` and `git diff fdfc320 -- src/jobbot/browser.py` (no hunk inside `open_browser`) and pastes both | no |
| AC-C11 | `tests/test_config.py::test_chrome_path_default_unset`, `::test_chrome_path_relative_resolved_to_project_root`, `::test_chrome_path_absolute_kept`, `::test_chrome_path_not_checked_at_load` (missing file loads fine); review reads `config/settings.example.yaml` | no |
| AC-C12 | Manual: `git check-ignore -v browser_profile/x` and `git status --short`; output pasted in `review.md` | no |
| AC-C13 | Manual, the developer: real end-to-end (change-definition AC-C13); result recorded without personal data in `review.md` | no |
| AC-C14 | Review checks each doc file listed in step 9 | no |
| AC-C15 | `.venv\Scripts\pytest` and `.venv\Scripts\ruff check src tests` (+ `ruff format --check src tests`); results pasted | no |

Existing tests (`test_cli_scan.py`, `test_cli_llm_errors.py`, `test_indeed_scanner.py`,
`test_dashboard_launch.py`) must still pass unchanged.

## 7. Implementation steps
0. **Gate: manual session carry-over check (A-1), done by the developer before any code.**
   With every jobbot Chrome window closed, in PowerShell from the project root:
   ```powershell
   & "$env:PROGRAMFILES\Google\Chrome\Application\chrome.exe" --user-data-dir="$PWD\browser_profile" --no-first-run --no-default-browser-check https://in.indeed.com/account/login
   ```
   Sign in with Google, close the window, then run `jobbot login` (current code). Expected:
   `Already signed in to Indeed.` Optionally `jobbot scan -s java-india --pages 1` →
   `signed in: yes`. **If this fails, stop:** D-1 falls back to option A (docs + message only)
   and the change definition is revised before implementing. Record the result (yes/no, date,
   no personal data) in `documentation/customer/indeed-observations.md`.
1. Confirm the branch is `change/indeed-scanner-google-sign-in` (cut from `develop` before the
   README, M-005) and the tree holds only this work.
2. Config: add `chrome_path` to `BrowserSettings`, resolve it in `load_settings`, add the
   commented line to `config/settings.example.yaml`. Write `tests/test_config.py`.
3. `browser.py`: add the constants, `ChromeNotFound`, `ChromeExit`, `find_chrome`,
   `plain_chrome_command`, `start_plain_chrome`, `wait_for_chrome_exit`. Write
   `tests/test_plain_chrome.py` (incl. the `open_browser` args guard and the no-stealth guard).
4. `cli.py`: extract `_indeed_logged_in`; rewrite `login` per 4.3 (settings/searches inside
   `try`, timeout validation, close-then-start order, messages). Write `tests/test_cli_login.py`.
5. Run `pytest`, `ruff check src tests`, `ruff format --check src tests`; fix until clean.
6. Run the AC-C10 greps and `git diff fdfc320 -- src/jobbot/browser.py`; run the AC-C12 commands.
7. Spec (`features/indeed-scanner/specification.md`): amend BR-2 (→ BR-C1 text), add BR-C2..BR-C9,
   replace AC-18 with AC-C1..AC-C13 (renumbered into the spec's AC sequence, with a note mapping
   the old numbers), scope line for `jobbot login`, section 9 error rows, Open question 7 note
   (unknown state now gets the fallback hint), remove Open question 8 if Q-1 is accepted. Add a
   `changelog.md` entry dated on implementation.
8. ADR-0008 "Manual sign-in in a plain, non-automated Chrome" (Status: Proposed) + row in
   `decisions/README.md`.
9. Other docs: `architecture/security.md` T-5 (login window is a plain Chrome that jobbot only
   starts; no automation link) and T-6 (no stealth flags or libraries; the guard test);
   `architecture/data.md` (`browser.chrome_path` in the config row); `architecture/overview.md`
   (`browser.py` row: plain-Chrome helpers); `.claude/rules/indeed.md` login bullet;
   `README.md` login section (steps, Google vs email + code, close the window, background-Chrome
   tip, "when `scan` says `signed in: no`, run `jobbot login` again", session length unknown);
   new `documentation/customer/indeed-observations.md` (Google error observed 2026-11-29, step 0
   result, session length: unknown until observed). `CLAUDE.md` "Indeed scanning" login bullet
   and Commands comment: **ask the developer first** (A-7).
10. Check the work against every relevant "How to avoid" in `.claude/mistakes/common-mistakes.md`
    (M-004 named constants + tests; M-005 branch; M-007 n/a: no `UPDATE jobs`), update streaks,
    and report the log changes.
11. Hand over for AC-C13 (developer's manual end-to-end run), then `/review-feature`.

## 8. Risks
- **R-1 Session carry-over (A-1, main risk).** A session saved by plain Chrome might not be read
  by the Playwright launch (cookie encryption, profile differences). Mitigated by step 0 before
  any code; fallback is option A.
- **R-2 Ctrl+C reaching Chrome.** On Windows a console Ctrl+C goes to every process on the
  console. Chrome is a GUI binary and normally isn't attached, but `CREATE_NEW_PROCESS_GROUP`
  makes BR-C9 ("Chrome is not killed") hold regardless. Checked by the popen-kwargs test; the
  developer can confirm in AC-C13 by pressing Ctrl+C once.
- **R-3 Lingering Playwright Chrome.** If Playwright's Chrome hasn't fully exited when the plain
  Chrome starts, the plain Chrome hands the URL to it and exits. BR-C8 catches that (exit 1,
  clear message); re-running works. `open_browser` closes the context before returning, which
  normally waits for the browser to exit.
- **R-4 Background Chrome / Chrome update relaunch** (A-2): the process may not exit, or may exit
  and restart. Results: BR-C6 timeout or the `open_browser` "another window still open?" error.
  Both exit 1 with a clear message; the instructions mention the background setting.
- **R-5 Google may still refuse** in a plain Chrome for other reasons (account policy). The
  fallback hint and docs point to email + one-time code.
- **R-6 Spec AC renumbering** could confuse old references; the changelog notes the mapping.

## 9. Open questions and assumptions
- **Q-1 (non-blocking, developer's call per A-6):** include the fix for spec Open question 8
  (`load_searches` before the `try` in `login`)? **This plan assumes yes** (one-line move inside
  the function already being rewritten, tested by a `ConfigError` case in
  `test_cli_login.py::test_bad_searches_yaml_friendly_error`). Say "no" in the approval to drop it.
- **Q-2 (non-blocking):** the background-Chrome tip is added to the printed instructions (A-2
  says "instructions and docs"). Exact wording in 4.3 step 5.
- Assumptions carried from the change definition: A-1 (verified by step 0), A-3
  (`CHROME_HANDOFF_S = 5`), A-4 (Windows auto-detect only; `chrome_path` not cross-checked with
  `channel`), A-5 (session length unknown), A-7 (`CLAUDE.md` edits need OK).
- The Indeed login path `/account/login` stays inline in `cli.py`, as today (no scope creep).

## 10. ADRs needed
- ADR-0008: Manual sign-in in a plain, non-automated Chrome (Proposed). Records: why
  (Google blocks automated browsers), what jobbot may do to that window (start it, wait for
  exit, nothing else), the ban on stealth techniques, and the email + code fallback.

## 11. Safety rules (`.claude/rules/safety.md`)
| Rule | How it is kept |
|---|---|
| 1 Never auto-submit | Not touched (no form filling). |
| 2 Everything local | jobbot sends nothing; Chrome talks to Indeed/Google as today. No new libraries. |
| 3 Protect the account | Login still entirely by hand; the sign-in window has no automation link at all (no Playwright, no debugging port, no extension, no input). `scan` and checks keep the headed persistent Playwright Chrome unchanged (guard test on launch args). No stealth anywhere (guard test). Challenges solved by the user in the window. Pacing and caps unchanged. |
| 4 Personal data gitignored | Session stays in `browser_profile/` (gitignored, AC-C12). `jobbot login` saves no snapshots. Docs and observations hold no personal data. |
| 5 Never invent facts | Not touched. |
| 6 Untrusted input | Command line built only from config values (`chrome_path`, `profile_dir`, `scan.base_url`) as a list with no shell; nothing scraped goes into it. |
| 7 Approval files | This plan creates no `plan-approval.md`. |
