# Autopilot (experiment)

> Written by the AI on 2026-12-06 from the developer's chat instruction: "make a new application
> that does as much automation as possible ... I run the app, go to office, it keeps applying".
> The developer declared this an experiment with full approval (no spec/plan/approval gates);
> see `CLAUDE.md` "Experiment: autopilot" for the rules that still hold.

## What it does

```
auto fetch ──▶ decide (local LLM) ──▶ auto-approve (score ≥ N) ──▶ auto apply ──▶ applied
 public feeds     same matcher            or dashboard review        fill company form,
 no login                                                            submit if complete
```

- **Sources (no account, no browser):**
  - Company boards: Greenhouse, Lever, Ashby and SmartRecruiters (official public APIs). The companies are listed in `config/companies.yaml`, which `jobbot auto discover` builds from `config/company_candidates.txt`.
  - Remote boards: Himalayas (filtered to jobs open to India), Remotive, RemoteOK, Jobicy and We Work Remotely RSS.
  - A title/location pre-filter keeps junior software / Java / DevOps roles in India, or remote jobs open to India.
- **Decide:** the existing `decide` step (local Ollama). Company-form jobs go to `pending_review`; remote-board jobs go to `manual`, where you apply on their site.
- **Apply:** opens each approved Greenhouse/Lever/Ashby form in a visible Chrome window (separate profile `browser_profile_ats/`), uploads the chosen resume and fills fields from `profile.yaml`.
  - **Attended** (`auto apply`): you check the form and click Submit. The tool sees the thank-you page and marks the job `applied`.
  - **Unattended** (`auto loop --submit`): it clicks Submit only when every required field was answered from your profile. It skips a form that shows a CAPTCHA or needs answers it doesn't have, and leaves that job approved for you.
- **Excel log:** `data/applications.xlsx` (gitignored) is rebuilt after every `auto apply` and every loop cycle, or with `jobbot auto export`. It has three sheets:
  - **Applied:** date, company, title, location, source, resume, score, who submitted, link.
  - **Needs you:** jobs the filler couldn't finish, and what was missing.
  - **Summary:** counts per status and applications per day.

  Scraped text is always written as plain text, never as a formula. If the file is open in Excel, a dated copy is written next to it.
- **Records:** every fill/apply is logged in `job_events` (`bot_filled`, `bot_applied`). The daily cap counts `bot_filled`.

## Why not LinkedIn / Wellfound / Naukri / Indeed bots

Research on 2026-12-06 (sources in the chat; summarised):

| Site | What it says / does |
|---|---|
| **LinkedIn** | The User Agreement bans bots and automation extensions, and LinkedIn restricts accounts that use them. The AIHawk author was restricted and then removed LinkedIn support after legal threats. |
| **Wellfound** | Its terms ban automated access. It uses DataDome bot protection. |
| **Naukri, Cutshort, Hirist** | Their terms ban crawling and automated use. Naukri sells its own auto-apply tool instead. |
| **Indeed** | The Indeed India terms (updated 2026-09-29) ban bots, scrapers and "Agentic AI" access, and any automation of Indeed Apply. This also covers the existing `jobbot scan`: the developer should decide whether to keep it. |

Tools that last (Simplify, Teal, Huntr) fill **company ATS forms**. Bulk bots on LinkedIn get accounts banned.

## Next

- More application systems: the research covering Workday, Workable, Recruitee, Keka and Darwinbox is in progress.
- Read LinkedIn/Indeed/Naukri/Wellfound job-alert emails through the Gmail API (read-only, one label).
- Hacker News "Who is hiring" through the Algolia API.

## Test results and known limits (2026-12-06)

Three test agents checked the experiment, and every finding was fixed:

- **Mock end-to-end run.** Greenhouse/Lever/Ashby copies served on 127.0.0.1, with real submits. Placeholder dropdowns, Lever "✱" questions and required consent boxes now block auto-submit. A "thank you" line in a job ad is never taken as confirmation.
- **Code review.** It found false-"applied" paths, errors that ended the loop, and guessed answers. All are fixed, and each has a regression test in `tests/test_autopilot.py`.
- **Live dry run on real feeds and forms, never submitting.**
  - Greenhouse jobs now open Greenhouse's own form page (`embed/job_app`).
  - The filters were tightened: junk interns, region-locked "worldwide" jobs, and the same job listed by two feeds.
  - Lever radio options and the city field now fill correctly, and Ashby's required questions are detected.

Known limits:

- **Custom questions stop unattended submits.** Most real forms ask company-specific required questions (essays, "years of X" ranges, availability). The filler never invents those answers, so these jobs land in "Needs you". Unattended submits mostly happen on simple forms. Add common answers to `custom_answers` in `profile.yaml` to raise the rate.
- **Ashby Yes/No buttons aren't read.** Ashby draws some Yes/No questions as buttons, not inputs. If one is required, the site refuses the submit, and the job shows "Submit clicked, NO confirmation seen". It is never marked applied.
- **The local LLM model.** `gpt-oss:20b` doesn't load until the Windows page file is enlarged (see `CLAUDE.md`). `llama3.2` scores poorly, so keep `auto_approve_min_score` high (80+) or review in the dashboard.
- **The resume reaches the company at upload.** Lever and Ashby read the resume as soon as it is uploaded, before Submit.
