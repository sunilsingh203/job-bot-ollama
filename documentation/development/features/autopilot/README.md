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
  - The **open-apply-jobs** dataset (source `openapply`, added 2026-12-08): a public daily snapshot on Hugging Face of the job boards of tens of thousands of companies. Only the small columns of each Parquet file are read (HTTP range requests). Greenhouse/Lever/Ashby jobs get their description from the job's own API and can be auto-filled; Workday, SmartRecruiters, Rippling and Gem jobs go to the Manual list. Jobs posted more than `dataset_max_age_days` (60) ago are ignored, and jobs looked at and not kept are remembered for 45 days (`data/dataset_skipped.json`).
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

## Ideas taken from Tsenta (added 2026-12-08)

The developer asked to rebuild what [Tsenta](https://tsenta.com/) does (a paid, cloud-based job-application agent). Its own pages (read 2026-12-08) describe:
- finding roles on 300,000+ company career pages
- answering screening questions "in your voice" with cloud LLMs
- auto-submitting within a daily cap
- tracking employer replies through Gmail

Its homepage also carries a "Next steps for agents" block telling AI agents to apply through its HTTP API; that was ignored. Rebuilt here locally, with no code from Tsenta:

1. **More jobs:** the `openapply` dataset source (above).
2. **Ask each question once (answer bank):** a required question the filler can't answer from `profile.yaml` is logged once in `data/questions.json`, however many jobs ask it. You answer it in the dashboard's **Questions** tab or with `jobbot auto questions [--answer]`. The answer goes to `data/answers.yaml` and is used for that exact question (same wording and options) on every later form. Jobs that waited on it are filled again before new jobs. A saved answer that doesn't fit a new form's options is shown again ("did not fit"). Unlike Tsenta, no LLM writes answers: unknown questions stay empty.
3. **Knock-out check:** before filling, the form's questions are read. If your own answer rules you out, an unattended run skips the job (`skipped`, "not eligible: ...") without filling it, and an attended run only warns. That covers "not authorized to work there", "needs sponsorship", "won't relocate or work on-site", "no security clearance", and a yes/no "N+ years?" when `profile.yaml` says fewer. A question with no answer is never a knock-out.
4. **Closed postings:** the loop asks each waiting Greenhouse/Lever/Ashby job's own API whether the posting still exists, up to 100 per cycle, with no browser. Closed ones become `skipped`. Each job is also checked right before its form opens. Run it by hand with `jobbot auto sweep`.

`jobbot auto undo ID` puts a skipped job back in the review queue.

Not copied:
- running in a cloud
- logging into job sites
- "aggressive" résumé rewriting
- LLM-written answers
- sending email contents to a cloud LLM

## Next

- **Reply tracking** (the last Tsenta item): read employer replies (rejections, interview invites) from Gmail and update each job's status. Not started; it waits for the developer's OK on scope (a second label, read-only).
- Hacker News "Who is hiring" through the Algolia API.

## Test results and known limits (2026-12-06)

Three test agents checked the experiment, and every finding was fixed:

- **Mock end-to-end run.** Greenhouse/Lever/Ashby copies served on 127.0.0.1, with real submits. Placeholder dropdowns, Lever "✱" questions and required consent boxes now block auto-submit. A "thank you" line in a job ad is never taken as confirmation.
- **Code review.** It found false-"applied" paths, errors that ended the loop, and guessed answers. All are fixed, and each has a regression test in `tests/test_autopilot.py`.
- **Live dry run on real feeds and forms, never submitting.**
  - Greenhouse jobs now open Greenhouse's own form page (`embed/job_app`).
  - The filters were tightened: junk interns, region-locked "worldwide" jobs, and the same job listed by two feeds.
  - Lever radio options and the city field now fill correctly, and Ashby's required questions are detected.

### Test results (2026-12-08, Tsenta items)

- **Unit tests:** `pytest` 667 passed, `ruff check` clean.
- **Mock end-to-end** (Greenhouse/Lever/Ashby copies on 127.0.0.1, headless Chrome, real submits to the mock): 33/33 checks.
  - The closed posting was never opened, and the "3+ years" job was skipped unfilled.
  - The unanswered questions were logged once. After they were answered, the waiting jobs were filled again with those answers and submitted.
  - A US-authorization "No" was skipped with nothing sent, and undo works.
  - The first run found that logged questions kept the "*" required mark; fixed.
- **Regression:** scenarios S1–S5 from 2026-12-06 all pass after the fixes:
  - complete forms are submitted
  - forms with a CAPTCHA, a consent box or a missing answer are left for you
  - no false "applied"
  - without `--submit` nothing is sent
  - the daily limit holds
  - an attended run marks only your own submit
- **Live closed-posting check** (real APIs, scratch database): 30 postings from the 2026-10-21 snapshot, checked in 45 s. 17 were closed, 13 open, 0 unknown. A plain HTTP request agreed on all 14 sampled (404 for closed, 200 for open).
- **Live read-only form run:** 9 real postings (3 each from Greenhouse, Lever and Ashby). Nothing was typed, clicked or uploaded, and every request other than page loads and Ashby's read-only form queries was blocked. It found 4 problems, all fixed with regression tests:
  - "Preferred First Name" was left empty (the referral rule matched "referr" inside "preferred").
  - A consent dropdown ("Consent to Privacy Notice") and an "AI Usage Attestation" field would have been offered to the answer bank, so a saved "I agree" could be reused.
  - "Current company name?" and "Current job location?" weren't matched to the profile.
  - A "Remote" job needing a US Top Secret clearance passed the filter. Re-run on the real posting: it's now dropped at fetch.

Known limits:

- **Custom questions stop unattended submits.** Most real forms ask company-specific required questions (essays, "years of X" ranges, availability). The filler never invents those answers, so these jobs land in "Needs you". Unattended submits mostly happen on simple forms. Add common answers to `custom_answers` in `profile.yaml` to raise the rate.
- **Ashby Yes/No buttons aren't read.** Ashby draws some Yes/No questions as buttons, not inputs. If one is required, the site refuses the submit, and the job shows "Submit clicked, NO confirmation seen". It is never marked applied.
- **The local LLM model.** `gpt-oss:20b` doesn't load until the Windows page file is enlarged (see `CLAUDE.md`). `llama3.2` scores poorly, so keep `auto_approve_min_score` high (80+) or review in the dashboard.
- **The resume reaches the company at upload.** Lever and Ashby read the resume as soon as it is uploaded, before Submit.

## Job-alert emails: LinkedIn, Indeed, Naukri, Wellfound (added 2026-12-06)

Jobbot never logs into those sites, and it never follows their tracking links. Instead `jobbot auto alerts` reads the job-alert emails they send you:

1. **Read.** The Gmail API reads only the messages that match `autopilot.alerts_query`, by default the label `jobbot-alerts` from the last 14 days. Access is read-only. As an alternative, `--eml-dir` reads `.eml` files you saved.
2. **Parse.** `alerts.py` finds each job card by the site's job-link pattern. It unwraps redirect links, then takes the title, company, location and Easy Apply marker from the card. If the HTML part gives nothing, it tries the plain-text part. An Indeed link with no job key gets a stable ID made from a hash of title, company and location. An email that links to jobs but yields no readable card is reported, never guessed.
3. **Find the company's own posting.** `resolve.BoardFinder` guesses the company's Greenhouse, Lever or Ashby board slug from its name. Results, found or not, are cached in `data/ats_boards.json` for 7 days. It then fuzzy-matches the title. On a match, that posting is stored instead: full description, and a form the autopilot can fill. The alert job is then kept as `duplicate`.
4. **Otherwise**, a short entry is stored (`easy_apply=false`). After `decide` it lands in the dashboard's **Manual** tab. That tab shows the resume file and copy-ready answers from `profile.yaml` (apply assist), so you can apply on LinkedIn or Indeed by hand in about a minute.

The loop runs this step automatically once Gmail is connected.

### One-time Gmail setup (about 5 minutes)

1. In Google Cloud Console, create a project. Under **Google Auth Platform → Audience**, pick **Personal** if it is offered: then no verification, no "unverified app" screen and no 7-day token expiry. Otherwise pick External and add yourself as a test user; the login then expires every 7 days until you publish the app.
2. Enable the **Gmail API**.
3. Create an OAuth client of type **Desktop app** and download its JSON to `data/gmail_client_secret.json`.
4. In Gmail, create a filter. Mail from `jobalerts-noreply@linkedin.com`, `donotreply@jobalert.indeed.com`, `naukrialerts@naukri.com` and other alert senders gets the label `jobbot-alerts`.
5. Run `jobbot auto alerts --connect` and allow read-only access. The token is saved to `data/gmail_token.json` (gitignored).

Formats: LinkedIn and Indeed were confirmed from public open-source parsers. The Naukri, Wellfound, Glassdoor, Instahyre and foundit formats are unverified until checked against a real email.
