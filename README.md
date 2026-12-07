# jobbot: local-LLM job auto-apply (approve before submit)

A personal tool. It finds jobs on Indeed India, uses a **local LLM** (Ollama) to read each job
description, and then either picks the best-matching resume from your resume library or skips the
job. You review its picks in a local dashboard. **You approve every application, and you click
Submit yourself.**

Status:
- Built: step 1 (matcher), step 2 (Indeed scanner and SQLite job store) and step 3 (review dashboard).
- Planned: step 4 (form filler).

## Safety rules
- **Never auto-submit.** The bot stops before Indeed's final Submit button.
- **Everything stays local.** Resumes, profile, job data and LLM calls stay on this machine.
  There are no cloud APIs and no telemetry. The dashboard listens on `127.0.0.1` only.
- **Your Indeed account is protected.** The bot uses a visible Chrome window with its own profile,
  and you sign in by hand. Pacing is human-like, with caps per run. When a CAPTCHA appears, the
  bot waits for you to solve it.
- **Personal data is gitignored:** `resumes/`, `profile.yaml`, `config/settings.yaml`, `data/`
  and `browser_profile/`.

## Pipeline
```
SCAN ──▶ FILTER ──▶ DECIDE (LLM) ──▶ REVIEW (you, dashboard) ──▶ FILL (bot, planned) ──▶ SUBMIT (you)
```

## Install (Windows, Python 3.13, uv)
```powershell
uv venv .venv --python 3.13; uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
```
You also need:
- Ollama running at `http://localhost:11434`, with the model from `llm.model` (default `gpt-oss:20b`)
- Google Chrome installed

To configure the tool, copy `config/settings.example.yaml` to `config/settings.yaml` and
`profile.example.yaml` to `profile.yaml`. Then put your resumes and a `resumes.yaml` in `resumes/`.

## Commands
```powershell
jobbot resumes index [--force]         # parse + LLM-profile resumes (cached in data/)
jobbot resumes show                    # print cached profiles, no LLM
jobbot match path\to\jd.yaml           # decide one JD (.yaml with Job fields, or .txt + --title/--company/...)
jobbot eval [-v]                       # run all tests/fixtures/jds/*.yaml, compare with `expected`
jobbot login [--timeout-min N]         # one-time manual Indeed sign-in (plain Chrome on the bot's profile)
jobbot scan [-s NAME] [--pages N] [--decide]   # run searches -> data/jobs.db (opens visible Chrome)
jobbot decide [--limit N] [--retry-failed]     # LLM on all `new` jobs in the DB
jobbot jobs [--status pending_review]  # status counts + table
jobbot show ID                         # one job: decision + full description
jobbot dashboard [--port N]            # local review page on http://127.0.0.1:8501 (no LLM, no browser)
jobbot --model llama3.2 eval           # same, with another Ollama model
pytest                                 # unit tests (no LLM, no browser, no network)
ruff check src tests; ruff format src tests
```

Autopilot (experiment; guides in `documentation/development/features/autopilot/`):
```powershell
jobbot auto discover [-c slug]         # find companies' Greenhouse/Lever/Ashby boards -> config/companies.yaml
jobbot auto fetch [-s source] [--decide]   # public job feeds + open-apply-jobs dataset -> data/jobs.db
jobbot auto apply [--limit N] [--submit]   # fill approved company forms; you (or --submit) click Submit
jobbot auto loop --min-score 75 [--submit] [--every 120]   # unattended: fetch, decide, sweep, approve, fill, repeat
jobbot auto questions [--answer]       # form questions profile.yaml can't answer; answer each once
jobbot auto sweep [--limit 500]        # closed company-board postings -> skipped
jobbot auto export                     # data/applications.xlsx (also written after every apply/loop cycle)
jobbot auto alerts [--connect] [--eml-dir DIR] [--decide]   # LinkedIn/Indeed/Naukri/Wellfound alert emails
jobbot auto undo ID                    # undo an autopilot "applied" (-> approved) or skip (-> review queue)
```

## Signing in to Indeed (`jobbot login`)
Run it once before your first scan, and again whenever `jobbot scan` reports `signed in: no`.
How long an Indeed session lasts isn't known yet.

1. Close every jobbot Chrome window (`jobbot login` or `jobbot scan`).
2. Run `jobbot login`. It first checks in the bot's Chrome window whether Indeed already sees you
   as signed in. If so, it prints `Already signed in to Indeed.` and stops.
3. Otherwise it opens an **ordinary Chrome window** (not automated: jobbot only starts it) on the
   Indeed sign-in page. Sign in by hand: **Continue with Google** works here, and so does email +
   one-time code. If Indeed shows a "Verify you are human" check, solve it in that window.
   If Chrome offers to **turn on sync** or sign you in to Chrome, choose **No thanks**: sign in
   to Indeed only, so the bot's profile is never synced with your Google account.
4. **Close that Chrome window** when you're done. jobbot waits for it to close (up to
   `--timeout-min`, default 10 minutes), then checks again and prints `Signed in.`
5. If it still says you're signed out, run `jobbot login` again and sign in with your **email and
   a one-time code** instead of Google.

Tips:
- If jobbot keeps waiting after you closed the window, Chrome is probably still running in the
  background (system tray). Quit it there, or turn off "Continue running background apps when
  Google Chrome is closed" in that window's settings.
- `Chrome exited at once` usually means another Chrome window already uses the bot's profile.
  Close it and run `jobbot login` again. If a Chrome window did open anyway (Chrome restarted
  itself, for example after an update), sign in there, close it, then run `jobbot login` again.
- Run jobbot from a normal (non-admin) terminal. Chrome started as admin restarts itself, and
  jobbot then reports `Chrome exited at once`.
- jobbot finds Chrome in the standard Windows install folders. If yours is elsewhere, set
  `browser.chrome_path` in `config/settings.yaml`.
- jobbot never sees your password. The session stays in `browser_profile/`, which is gitignored.

## Documentation
- Project rules and decisions: [`CLAUDE.md`](CLAUDE.md)
- Development workflow, specs, architecture and ADRs: [`documentation/development/`](documentation/development/)
