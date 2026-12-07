# Specification: apply-assist

> Lane A. Path: `documentation/development/features/apply-assist/specification.md`.
> Source of intent: the developer's [README.md](README.md) (drafted from chat, OK'd by the
> developer in chat on 2026-12-06).

| | |
|---|---|
| Status | **Draft** (awaiting the developer's review) |
| Owner | the developer |
| Last updated | 2026-12-06 (Q-1 to Q-3 decided in chat) |
| Branch | `feature/apply-assist` (from `develop` at `fdfc320`, ADR-0006) |
| Related | `CLAUDE.md` non-negotiable rules 1, 3, 5 and Pipeline steps 5–6; ADR-0004 (human approval), ADR-0007 (local Streamlit dashboard); capabilities `review-dashboard`, `job-store`, `resume-matcher`; replaces the planned `form-filler` |

## 1. Purpose
Step 4 of the pipeline, done **without any browser automation on Indeed**. For every job the
developer approved, the dashboard gets everything ready so that applying takes a minute or two:
a link to open the job in the developer's **own** browser, the resume to upload (with a button
that opens its folder), and ready answers to common screening questions from `profile.yaml`, each
easy to copy. The developer fills Indeed's form and clicks Submit themselves, then marks the job
**applied** in jobbot.

It replaces the planned Playwright form filler. On 2026-12-06 Cloudflare blocked the
Playwright-controlled scanner. A bot filling and sending forms would be watched even more closely
and could get the developer's Indeed account banned. With apply assist, Indeed only ever sees a
person applying. *(A new ADR records this; see AC-16.)*

## 2. Actors
| Actor | Role |
|---|---|
| **The developer** (only user) | Opens the Apply list, opens each job on Indeed in their normal browser, fills and submits Indeed's form, marks the job applied (or undoes that). |
| **Dashboard** (`jobbot dashboard`, Streamlit, local) | Shows the Apply list, reads `profile.yaml` and `resumes.yaml`, opens the resume folder on this PC, writes the applied status through `JobStore`. |
| **Indeed** | Not contacted by jobbot in this feature. The developer opens the job link in their own browser. |
| Ollama / LLM | **Not used** (Q-3: LLM-drafted answers come later as their own change). |
| CLI (`scan` / `decide`) | Unchanged. Produces the jobs; may run while the dashboard is open (review-dashboard BR-12). |

## 3. Scope
### In scope
- A new **Apply** tab in the dashboard listing `approved` jobs (BR-2), each with the fields in BR-3.
- **Open resume folder** button (BR-5).
- **Ready answers** from `profile.yaml`, with copy (BR-6, BR-7), and new optional profile fields (BR-8).
- **Mark applied** on an approved job and **Undo applied** (BR-9, section 6).
- **Applied today** count against a configurable daily limit, warning only (BR-10).
- `JobStore` changes for the new transitions, enforced in the store (BR-11). No schema change expected (section 5).
- Docs: a new ADR (apply assist replaces the form filler), lifecycle and pipeline updates.

### Out of scope ("Not now" and decisions)
- **Any filling, clicking or navigation on Indeed by jobbot.** Not planned (README "Not now").
- **LLM-drafted answers** to pasted questions, and cover letters (README "Nice to have";
  **Q-3 decided: later**, as a separate change). The dashboard stays LLM-free (review-dashboard AC-17).
- A separate "Not applying after all" action (README "Nice to have"): already possible with
  **Undo** (approved → pending_review) and then **Reject**. No new action (A-4).
- Other job sites and APIs (Greenhouse, Lever, Adzuna): a separate feature.
- Tracking replies or interviews after applying.
- Detecting Indeed's confirmation page (CLAUDE.md pipeline step 6 assumed a bot window; here the
  developer marks applied by hand).

## 4. Business rules
- **BR-1: The developer does every action on Indeed.** jobbot never opens a browser, never
  contacts Indeed, never fills or submits anything in this feature (rules 1 and 3). The only link
  to Indeed is the job's URL, which opens in the developer's own browser.
- **BR-2: Apply list.** The Apply tab lists the jobs in `approved`, **oldest approval first**
  (`reviewed_at` ascending, then id). The tab title shows the count, like the other tabs.
- **BR-3: Apply card.** Each job shows:
  - title, company, location, and the Easily-apply / remote flags
  - the **effective resume** (the developer's override if set, else the bot's; review-dashboard BR-6), with its file name
  - an **Open on Indeed** link, only for an `https://*.indeed.com` URL (review-dashboard BR-14, `safe_indeed_url`); otherwise the URL as plain text
  - the ready answers (BR-6)
  - the job description, collapsed, as plain text
  - **Mark applied**, with an optional note (same length limit as review notes)
- **BR-4: Untrusted text stays plain text.** Job fields are shown escaped / as plain text, as in
  the rest of the dashboard (review-dashboard BR-14). Profile values are the developer's own data,
  but are also shown as plain text.
- **BR-5: Open resume folder.** A button opens the folder that holds the effective resume file in
  the PC's file manager (on Windows, Explorer with the file selected). The path comes only from
  `resumes/resumes.yaml` through the resume library, must resolve **inside** the resumes folder and
  must exist; otherwise the button is replaced by a message. The file manager is started with an
  argument list, never through a shell. Nothing is uploaded or copied anywhere.
- **BR-6: Ready answers come only from `profile.yaml`** (rule 5). jobbot shows a fixed list of
  common screening questions (BR-7) with answers built from profile fields, plus the developer's
  own question/answer list (BR-8). A question whose field is empty or missing shows **"not in
  profile"**; jobbot never guesses or fills a gap. Each answer can be copied with one click.
- **BR-7: The fixed question list** (labels and wording are set in the plan):
  - total experience in years (`total_experience_years`)
  - years with each skill listed in the profile (BR-8)
  - current location; preferred locations
  - willing to relocate; open to remote
  - notice period in days
  - current CTC and expected CTC (LPA)
  - highest degree and graduation year (BR-8)
  - authorised to work in India (BR-8)
- **BR-8: New optional profile fields** (Q-2, decided 2026-12-06). All optional; an existing
  `profile.yaml` stays valid. Names are proposals, fixed in the plan:
  - `skill_years`: skill → years (e.g. `java: 0.8`)
  - `highest_degree` (text) and `graduation_year` (year)
  - `authorized_to_work_in_india` (yes/no)
  - `custom_answers`: a list of `{question, answer}` pairs the developer grows over time
  `profile.example.yaml` gets these keys with placeholder values (never real data).
- **BR-9: Mark applied.** Moves an `approved` job to `applied`, records the time and a history
  entry (`mark_applied`, `approved → applied`, effective resume, note). It is the **same
  `applied` status** as a hand-marked company-site job (review-dashboard BR-8). The bot never does
  this on its own.
- **BR-10: Applied today, warning only** (Q-1, decided 2026-12-06). The Apply tab shows
  "Applied today: N / L", where L is a new config key (default 25). At or above L it shows a
  warning; **Mark applied still works**, because the developer does the applying. N counts the
  jobs marked applied **from `approved`** today (local date) that are still `applied` (an undone
  one doesn't count). Company-site (`manual`) jobs are not counted (A-2).
- **BR-11: Transitions enforced in the store.** Mark applied and undo are `JobStore` methods that
  check the current status (section 6) and refuse anything else with a clear error. The UI hiding
  buttons isn't enough (as review-dashboard BR-5).
- **BR-12: Undo applied returns to where it came from.** A hand-marked `applied` job can be undone
  only when its latest history entry is that `mark_applied`. It returns to that entry's
  `from_status`: `approved` (this feature) or `manual` (review-dashboard T-5b), with a history entry.
- **BR-13: Local only** (rule 2). No new network calls, no new dependencies expected, no LLM, no
  browser automation. Opening the resume folder is a local OS action on the developer's PC.

## 5. Data entities
See [`architecture/data.md`](../../architecture/data.md).

**Read:** `jobs` (approved rows, effective resume, url, flags, description), `job_events` (latest
event per job; today's `mark_applied` events), `profile.yaml` (`load_profile`), `resumes/resumes.yaml`
(`load_library`, `path_of`), `config/settings.yaml`.

**Write:** `jobs.status`, `updated_at`, the review note, and a `job_events` row, in one transaction
(as the existing review actions).

**Schema:** **no migration expected.** `job_events` already stores `action`, `from_status`,
`to_status` and `created_at`, which is enough for BR-10 and BR-12. If the plan finds a column is
needed, it adds `0003_*.sql` (never edits `0001`/`0002`) and lists it.

**Config:** one new key for the daily limit (e.g. `apply.daily_limit: 25`), in
`config/settings.example.yaml` and `config.py`, validated as an integer ≥ 1.

**Profile:** the optional fields in BR-8 (`Profile` model + `profile.example.yaml`).

## 6. States and transitions
No new statuses. The planned `filling` and `ready_to_submit` are **dropped** (no bot filler);
docs and `db.py`'s lifecycle comment are updated (AC-16).

| # | From | To | Trigger (who) | Allowed |
|---|---|---|---|---|
| T-8 | `approved` | `applied` | Mark applied (developer, Apply tab) | yes |
| T-8b | `applied` | `approved` | Undo applied (developer) | only if the latest history entry is a `mark_applied` from `approved` (BR-12) |
| T-5 / T-5b | `manual` ↔ `applied` | | unchanged (review-dashboard) | T-5b now uses the same "return to `from_status`" rule |
| T-4 | `approved` | `pending_review` | Undo (developer, History tab) | unchanged: always allowed while `approved` (no filler any more) |
| T-9 | any other | `applied` via Mark applied | any | **refused** (BR-11) |

## 7. Permissions and safety
| Rule (`.claude/rules/safety.md`) | How it is kept |
|---|---|
| 1. Never auto-submit | jobbot submits nothing and fills nothing; the developer clicks Submit on Indeed (BR-1). Stronger than the old plan. |
| 2. Everything local | No network calls, no LLM, dashboard still on `127.0.0.1` with telemetry off (BR-13). |
| 3. Protect the Indeed account | No automated traffic to Indeed at all (BR-1). The daily limit is shown as a warning (BR-10). |
| 4. Personal data gitignored | Reads `profile.yaml`, `resumes/`, `data/`; writes only `data/jobs.db`. `profile.example.yaml` gets placeholders only. Tests use `tmp_path` and made-up profiles. |
| 5. Never invent facts | Answers only from `profile.yaml`; missing → "not in profile" (BR-6). No LLM answers in this feature. |
| 6. Untrusted input | Job text shown as plain text; Indeed link only for `https://*.indeed.com`; the resume path comes from `resumes.yaml`, is checked to stay inside `resumes/`, and the file manager gets an argument list, no shell (BR-4, BR-5). SQL parameters only. |
| 7. Approval files | n/a. |

## 8. Validation rules
- Mark applied / undo validate the job id and the current status (section 6), and for undo the latest event (BR-12).
- The note: plain text, trimmed, same maximum as review notes, stored as a parameter.
- `profile.yaml`: new fields validated by pydantic (`skill_years` values ≥ 0, `graduation_year` a
  plausible year, `custom_answers` items need non-empty `question` and `answer`). An invalid
  profile shows the config error in the Apply tab; Mark applied still works.
- The daily limit: integer ≥ 1.
- Resume path: must resolve inside the resumes folder and exist (BR-5).

## 9. Error cases
| Case | Expected behaviour |
|---|---|
| No approved jobs | "No approved jobs. Approve some in the Review tab." |
| `profile.yaml` missing or invalid | The Apply tab shows the error instead of the answers; the list, links, resume button and Mark applied still work. |
| `resumes.yaml` missing/invalid, or the resume file is gone | "Resume file not found: <name>" instead of the button; Mark applied still works. |
| Resume path outside the resumes folder (e.g. `../x.pdf` in `resumes.yaml`) | Refused with a message; no folder is opened. |
| The file manager can't be started (e.g. not Windows) | The page shows the file's path as text to copy. No crash. |
| Job no longer `approved` when Mark applied is clicked (e.g. undone in another tab) | Refused with "job #N is now `<status>`"; page refreshes; nothing changes. |
| Undo applied on an `applied` job whose latest event isn't `mark_applied` | Refused (BR-12). |
| Database busy (scan/decide running) | Same as the other review actions: wait up to the busy timeout, then "Database busy, try again". |
| Daily limit reached | Orange warning; Mark applied still works (BR-10). |

## 10. Acceptance criteria
"Store test" = `pytest` on a `JobStore` in `tmp_path`. "App test" = Streamlit `AppTest` or tests
of pure helpers (no browser, no network). "Helper test" = a unit test of a pure function.

- **AC-1: Apply list.** With jobs in several statuses, the Apply tab lists exactly the `approved`
  jobs, oldest approval first, with the BR-3 fields; the tab title shows the count. *App test.*
- **AC-2: Effective resume.** A job approved with a resume override shows the override; one
  without shows the bot's resume. *App test.*
- **AC-3: Safe link.** An `https://in.indeed.com/...` URL gets an Open on Indeed link; a non-Indeed
  or `http://` URL is shown as plain text only. Job text with Markdown/HTML is shown literally. *App test.*
- **AC-4: Ready answers.** For a made-up profile, the fixed list (BR-7) shows the right values,
  `skill_years` gives one line per skill, and `custom_answers` are listed. An empty field
  (e.g. `current_ctc_lpa: null`) shows "not in profile". *Helper test.*
- **AC-5: Copy.** Each answer is shown in a control with a one-click copy (e.g. a code block's copy
  button). *App test + manual check.*
- **AC-6: Profile compatibility.** An existing `profile.yaml` without the new fields still loads;
  invalid new fields (negative years, empty custom question) are rejected with a clear error.
  `profile.example.yaml` loads and has the new keys. *Unit test.*
- **AC-7: Resume folder.** The button calls the file-manager launcher with the resolved file path
  as an argument list (no shell). A path outside the resumes folder, or a missing file, never calls
  it and shows a message. The launcher is faked in tests. *Helper test.*
- **AC-8: Mark applied.** On an `approved` job it sets `applied`, updates `updated_at`, stores the
  note, and adds a `mark_applied` history entry `approved → applied` with the effective resume.
  *Store test + app test.*
- **AC-9: Undo applied.** Undo of that job returns it to `approved` with a history entry; undo of a
  hand-marked company-site job still returns it to `manual`; undo of an `applied` job whose latest
  event isn't `mark_applied` is refused. *Store test.*
- **AC-10: Transitions enforced.** Mark applied on `pending_review`, `rejected`, `skipped`, `new`
  or `applied` raises an error and changes nothing, called directly on `JobStore`. *Parametrised store test.*
- **AC-11: Applied today.** Two jobs marked applied today from `approved`, one marked yesterday,
  one undone today and one company-site job give "Applied today: 2 / L". At L the warning shows and
  Mark applied still works. *Store test (count) + app test (warning).*
- **AC-12: Config.** The daily-limit key defaults to 25, is read from `settings.yaml`, and rejects
  0 or a non-integer. *Unit test.*
- **AC-13: Errors don't break the tab.** With `profile.yaml` missing, or `resumes.yaml` missing,
  the Apply tab still lists jobs and Mark applied works (section 9). *App test.*
- **AC-14: Still no LLM, no browser.** The dashboard imports neither the Ollama client nor the
  browser/scanner modules (review-dashboard AC-17 still passes). *Existing import test.*
- **AC-15: Existing review behaviour unchanged.** The review-dashboard tests pass unchanged except
  where this spec changes them (T-5b rule now "return to `from_status`"). *Test suite.*
- **AC-16: Docs match the code.** A new ADR "Apply assist instead of a bot form filler"; `CLAUDE.md`
  pipeline steps 5–6, status lifecycle, layout (`applier.py`, `answers.py`), build order and
  Commands (with the developer's OK); `architecture/data.md` (transitions, config key, profile
  fields), `architecture/overview.md` and `security.md`; `db.py` lifecycle comment; the
  review-dashboard spec (T-4/BR-7 note about `filling`); `README.md`; `profile.example.yaml`;
  `config/settings.example.yaml`. *Review grep.*
- **AC-17: Suite passes.** `pytest`, `ruff check` and `ruff format --check` pass with no Ollama,
  no browser and no network. *Run in the review.*
- **AC-18: Manual end-to-end** (README "Done when"). The developer approves a job, opens the Apply
  tab, clicks Open on Indeed, opens the resume folder, copies two answers into Indeed's form,
  submits on Indeed, clicks Mark applied; the job shows `applied` with a history entry and the
  count goes up. *Manual check by the developer.*

## 11. Open questions and assumptions
| # | Question / assumption | Status |
|---|---|---|
| Q-1 | Daily limit: hard stop or warning? | **decided 2026-12-06** (developer, chat): warning only (BR-10) |
| Q-2 | Add new profile fields for answers? | **decided 2026-12-06** (developer, chat): add common optional fields (BR-8) |
| Q-3 | LLM-drafted answers to pasted questions: now or later? | **decided 2026-12-06** (developer, chat): later, as its own change |
| Q-4 | README: is Mark applied on an approved job the same `applied` status as the manual list? | **resolved by this spec:** yes (BR-9), following review-dashboard Q-3 |
| A-1 | The Apply tab sits right after the Review tab. | assumption |
| A-2 | The daily count covers Indeed jobs (`approved` → `applied`) only, because the cap exists to protect the Indeed account (rule 3); company-site jobs don't count. | assumption, not blocking |
| A-3 | Copy uses Streamlit's built-in code-block copy button (no custom JavaScript, nothing external). | assumption, the plan confirms |
| A-4 | "Not applying after all" = Undo (approved → pending_review) then Reject; no new action. | assumption |
| A-5 | Times and "today" use local time, like the existing timestamps. | assumption |
| A-6 | ADR number: the next free one after ADR-0008 (on the unmerged sign-in branch), i.e. ADR-0009. | assumption |

No open question blocks planning.

## 12. Dependencies
- **review-dashboard** (built): the Streamlit app, `effective_resume`, `safe_indeed_url`, plain-text
  helpers, review notes, the History tab and `REVIEW_TRANSITIONS`. This feature adds a tab and two
  transitions.
- **job-store** (built): `JobStore`, `job_events`, busy timeout. No migration expected.
- **resume-matcher** (built): `load_library` / `path_of`; `Profile` / `load_profile` gains optional fields.
- **indeed-scanner** (built): produces the jobs; unchanged.
- **External:** none. No Indeed traffic, no Ollama, no new library.
- Open branches: `fix/indeed-job-description` (scanner only, no overlap) and
  `change/indeed-scanner-google-sign-in` (adds ADR-0008; possible text conflict in `CLAUDE.md` or
  the ADR index).
