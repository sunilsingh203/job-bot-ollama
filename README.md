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
jobbot login                           # one-time manual Indeed sign-in in the bot's Chrome profile
jobbot scan [-s NAME] [--pages N] [--decide]   # run searches -> data/jobs.db (opens visible Chrome)
jobbot decide [--limit N] [--retry-failed]     # LLM on all `new` jobs in the DB
jobbot jobs [--status pending_review]  # status counts + table
jobbot show ID                         # one job: decision + full description
jobbot dashboard [--port N]            # local review page on http://127.0.0.1:8501 (no LLM, no browser)
jobbot --model llama3.2 eval           # same, with another Ollama model
pytest                                 # unit tests (no LLM, no browser, no network)
ruff check src tests; ruff format src tests
```

## Documentation
- Project rules and decisions: [`CLAUDE.md`](CLAUDE.md)
- Development workflow, specs, architecture and ADRs: [`documentation/development/`](documentation/development/)
