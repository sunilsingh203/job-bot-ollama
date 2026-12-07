# Security and safety

jobbot is a local, single-user tool. There is no server, no account system and no session of our
own, so web-application controls (RBAC, CSRF, cookies) don't apply. The real risks are:
personal data leaving the machine, harming the user's Indeed account, sending an application the
user didn't approve, putting false facts on a form, and trusting input we don't control.

The non-negotiable rules in `CLAUDE.md` are the source of truth. This page explains them as a
threat model. Short agent rules: `.claude/rules/safety.md`.

## Assets

| Asset | Where | Why it matters |
|---|---|---|
| Resumes | `resumes/` | Personal data (name, contact details, history) |
| Candidate facts | `profile.yaml` | Personal data: location, CTC, notice period, form answers |
| Indeed session | `browser_profile/` | Effectively a credential: cookies for the user's Indeed account |
| Job data and decisions | `data/jobs.db` (incl. the `job_events` review history), `data/decisions.jsonl` | Job search history |
| Resume summaries | `data/resume_profiles.json` | Derived from resumes |
| Failure snapshots | `data/screenshots/` (PNG + page HTML) | Can hold the signed-in name/email and session tokens (HTML), and personal data on forms. Local, gitignored, newest `browser.screenshots_keep` (50) kept |
| Local settings | `config/settings.yaml` | Personal tuning; may name blacklisted companies |

## Threats and controls

| # | Threat | Control |
|---|---|---|
| T-1 | Personal data or job data sent to a cloud service | Only the local Ollama server (`llm.base_url`, localhost) is used. No cloud LLM APIs, analytics or telemetry. New dependencies are checked for phone-home behaviour. ([ADR-0001](../decisions/ADR-0001-local-only-llm.md)) |
| T-2 | Personal data committed to Git | `.gitignore` covers `resumes/*` (except the example), `profile.yaml`, `config/settings.yaml`, `data/`, `browser_profile/`. Only `*.example.yaml` templates are committed. Review every diff for personal data |
| T-3 | An application is submitted without the user | The bot never clicks Submit. It stops on Indeed's final review page. Any future auto-submit path needs the developer's explicit request and a config flag defaulting to `false` ([ADR-0004](../decisions/ADR-0004-human-approval-never-auto-submit.md)) |
| T-4 | Indeed flags or bans the account | Visible (headed) real Chrome with a dedicated persistent profile; random human-like delays; caps per run (`scan.max_new_jobs_per_run`) and per day for fills (planned, default ~25). **Relaxed by developer decision (2026-11-27, `failure-screenshots` OQ-4):** an unsolved check/sign-in now skips the page or job and the scan carries on, so Indeed can get more requests while a check may still be showing. Mitigation: the guard stops the scan after 2 timeouts in a row (`HUMAN_TIMEOUTS_IN_A_ROW_LIMIT`); a closed window still stops it. **Tightened 2026-12-06** (`changes/2026-12-06-cloudflare-wait`): an unsolved Cloudflare check stops the scan at once; only sign-in timeouts skip. Chrome runs with its own sandbox on (`chromium_sandbox=True`; Playwright's default adds `--no-sandbox`) |
| T-5 | Login automation or credential storage | Never script the Indeed login, never store passwords. The user signs in by hand in a **plain Chrome** that `jobbot login` only starts (argument list, no shell, only `--user-data-dir`, `--no-first-run`, `--no-default-browser-check` and the login URL) and waits for. jobbot has no automation link to it (no Playwright, no debugging port, no extension, no input) and never closes or kills it (ADR-0008). The before/after `loggedIn` checks only load a results page in the Playwright window |
| T-6 | Bypassing bot checks | Never try to bypass CAPTCHAs or Cloudflare. Detect them (`is_challenge`, `is_signin` in `parse.py`), pause and wait for the user (`browser.wait_for_human`). After a timeout the item is skipped (T-4), but the bot still never interacts with the check, and every later check waits for the user again. The failure snapshot only reads the page (`screenshot`, `content`). **Nothing hides automation:** no flags, patches or libraries that make the Playwright Chrome look non-automated; `open_browser` launch arguments are fixed. Guarded by `tests/test_plain_chrome.py::test_open_browser_launch_args_unchanged` and `::test_no_stealth_in_src` (ADR-0008) |
| T-7 | False facts on an application form | Answers come from `profile.yaml`. An LLM-written answer to an unknown question is marked **LLM-generated** so the user checks it before Submit |
| T-8 | Prompt injection from job descriptions | A JD is untrusted text placed in the prompt as data. The LLM can only return JSON that matches the schema; `role_track` and `resume_id` are enums built from `resumes.yaml`. Code post-checks the result (score threshold, `select_resume`). The LLM never triggers actions directly: an "apply" only queues the job for human review. The dashboard shows the LLM's `reason` as plain text only (see T-15) |
| T-9 | Malformed or hostile scraped HTML/JSON | Parsing is pure and defensive (`parse.py`), with a DOM fallback. At the scanner's failure points a PNG + HTML snapshot is saved to `data/screenshots/` (`browser.save_snapshot`) and the path is printed, rather than guessing. A page-load error stops the scan. Scraped values are stored as text. The scraped job key is sanitised to `[A-Za-z0-9]{0,32}` before it goes into a snapshot file name, and the resolved path is checked to stay inside the folder |
| T-10 | SQL injection via scraped strings | All queries use `sqlite3` parameters. Never format scraped or user values into SQL |
| T-11 | Bad LLM output treated as truth | `OllamaClient.chat_json` validates with pydantic, retries once, then raises; the job is marked `failed`. Never guess |
| T-12 | Ollama or the dashboard reachable from the network | Ollama is used at `localhost:11434`. Don't expose it on `0.0.0.0`. `jobbot dashboard` starts Streamlit with `--server.address 127.0.0.1` (plus the `STREAMLIT_SERVER_ADDRESS` env var) and `--browser.gatherUsageStats false` (plus `STREAMLIT_BROWSER_GATHER_USAGE_STATS=false`; Streamlit's default is on), headless, minimal toolbar. Tested in `tests/test_dashboard_launch.py`. Checked live on 2026-11-28 (Streamlit 1.67.0): it listens on 127.0.0.1 only, and every request from the page went to 127.0.0.1. Repeat the DevTools network check after a Streamlit upgrade |
| T-13 | Path tricks from config | Resume ids are validated (lowercase letters, digits, `_`, `-`). Resume files are joined to `resumes/` (`ResumeLibrary.path_of`) but not yet checked to stay inside it; low risk because only the user writes `resumes.yaml`. Never build file paths from scraped or LLM text |
| T-15 | Untrusted text rendered as Markdown/HTML in the dashboard (remote images leak that the page was opened; fake links) | Job titles, companies, descriptions and LLM reasons are shown with `st.text` / `st.dataframe` (plain text). Where Streamlit renders Markdown (widget labels, alert boxes) the text goes through `view.md_escape`. No `unsafe_allow_html`, `st.html`, `st.markdown` or `st.write` in `dashboard/` (a test greps for them). The only link is the job's own URL, and only if it is `https://indeed.com` or a subdomain with a plain host (no backslash, `%`, `@` or whitespace; `view.safe_indeed_url`); otherwise it is shown as plain text |
| T-16 | A job approved or applied without the user, or a review silently overwritten | `approved` is set only by `JobStore.approve` / `approve_many`, called from a dashboard button. Every review transition is checked in `JobStore` (`REVIEW_TRANSITIONS`), not only in the UI. `save_decision` / `mark_failed` / `set_description` can't overwrite a reviewed job (a re-scan or `decide` running next to the dashboard). Every review action is recorded in `job_events` |
| T-14 | Personal data in logs | `decisions.jsonl` stores job fields and the decision, not resume text or `profile.yaml`. Don't log profile values, cookies or page HTML outside `data/`. The scan output prints only snapshot file paths and the first line of an error, never page content. Never paste snapshots into issues, docs, chat or fixtures without scrubbing |

## Autopilot experiment (`jobbot auto ...`)

The developer declared the autopilot an experiment on 2026-12-06 (`CLAUDE.md`, "Experiment:
autopilot"). It applies on company forms (Greenhouse, Lever, Ashby), never on Indeed, so T-3 and
T-4 still hold for Indeed. How its controls differ:

- **Submit (T-3):** only with `autopilot.auto_submit: true` (default `false`) or `--submit`, and
  only when every required field was answered from `profile.yaml` or `data/answers.yaml` (answers
  you typed yourself). A placeholder choice, an unticked required box or an empty required
  question blocks the submit; the job stays `approved` for you.
- **Consent (T-7):** the bot never ticks, picks or types an answer to a consent, privacy or
  attestation question, whatever the field type, and never stores one in the answer bank
  (2026-12-08, after a live form asked consent as a dropdown).
- **No invented answers (T-7):** no LLM writes form answers. Unknown questions are left empty and
  listed once in the Questions tab / `jobbot auto questions`.
- **"Applied" only on proof:** a confirmation caused by the submit (a new thank-you URL, or new
  confirmation text with the Submit button gone). Anything else stays `approved`.
- **Bot checks (T-6):** a CAPTCHA means skip the job and leave it for you. No stealth browser,
  proxies or fingerprint changes. Separate Chrome profile `browser_profile_ats/`, no logins.
- **Volume:** `autopilot.daily_apply_limit` (default 25), counted on `bot_filled` events. Feeds,
  the open-apply-jobs dataset and the closed-posting check use public read-only APIs with a delay
  between requests; the check asks at most `SWEEP_PER_CYCLE` (100) postings per loop cycle.
- **Gmail:** read-only scope; jobbot reads only the configured label (enforced in code) and never
  follows tracking links. The token sits in `data/` (gitignored).
- **Excel log:** scraped text is written as text, never as a formula.

## Blueprint security items that don't apply

| Blueprint item | Why it's N/A |
|---|---|
| Backend-enforced authorization, user/role/permission model | One local user, no server, no roles |
| Data scope by branch/tenant/owner | One user's own data on their own machine |
| Actor identity from the session | No sessions; the one local user is the actor |
| Server-side sessions, HttpOnly/Secure/SameSite cookies, CSRF, CORS | We run no web server with sessions. The Streamlit dashboard is local-only (127.0.0.1) and has no login. Any local process can reach it, the same as it can read `data/jobs.db`. The Indeed session is Chrome's, kept in `browser_profile/` and never read by our code |
| Safe API error model | No API. CLI errors should be clear and must not print personal data |

## Approval flow (maker-checker, adapted)

The bot is the "maker", the user is the "checker":

1. `decide` proposes: `pending_review` (Easily apply) or `manual` (external apply).
2. The user approves, rejects or changes the resume in the dashboard (`jobbot dashboard`, built). `manual` jobs are applied by hand and marked `applied` there.
3. The bot fills only `approved` jobs and stops at `ready_to_submit`.
4. The user clicks Submit. The bot only detects the confirmation and records `applied`.

Status changes are made through `JobStore` (`db.py`). The review transitions are checked there
(`REVIEW_TRANSITIONS`, `ReviewError`), not only hidden in the UI. The fill step must do the same
when it is built, and set `filling`, which ends undo for that job.

## When in doubt

If a change touches any of the controls above, stop and ask the developer. Don't weaken a control
to make something work.
