# Apply assist

> **Drafted by the AI from the developer's chat, 2026-12-06.** The developer reviews and edits
> this file; it is theirs. It doesn't count as final until they OK it.

| | |
|---|---|
| Written by | the developer (drafted by the AI from their chat answers) |
| Date | 2026-12-06 |
| Kind | new feature (Lane A), step 4 of the pipeline. Replaces the planned Playwright form filler |

## What I want
For every job I approved in the dashboard, jobbot gets everything ready so that applying takes
me a minute or two. I open the job on Indeed in my **normal** Chrome and go through Indeed's
apply form myself. jobbot tells me which resume to upload (and opens its folder), and shows
ready answers to the usual screening questions, with copy buttons. When I've submitted, I mark
the job as applied in jobbot.

## Why
I want to apply to Indeed jobs without getting my account banned. Cloudflare already blocks the
Playwright-controlled scanner (2026-12-06), and a bot filling and sending application forms would
be watched even more closely. If I do the clicks in my own browser, Indeed only sees a person
applying. jobbot still does the slow part: finding jobs, reading descriptions, choosing
apply/skip and the right resume.

## Must have
- An **"Apply"** list in the dashboard with my `approved` jobs, oldest approval first.
- For each job:
  - an **Open on Indeed** link (opens in my normal browser, not a bot window)
  - the **resume to upload**: its name and a button that opens its folder on my PC
  - **ready answers** to common screening questions, from `profile.yaml`, each with a copy button
    (experience, notice period, current/expected CTC, current location, willing to relocate,
    remote, ...). Nothing is invented: if `profile.yaml` doesn't have it, it says "not in profile".
  - **Mark applied** (and undo), recorded in the job's history like the other review actions.
- A count of **applications marked today** against a daily limit (default ~25, configurable),
  with a warning when I reach it.
- No browser automation on Indeed at all, no new network calls, nothing leaves my PC.

## Nice to have
- Paste a screening question that isn't in the list and get an answer drafted by the local LLM,
  clearly marked **LLM-generated** so I check it before Submit.
- A cover-letter draft, only when the form requires one (also LLM-generated, also marked).
- "Not applying after all" on an approved job (e.g. the posting is gone).

## Not now
- Any automatic filling or clicking on Indeed (the old form-filler idea). Not planned.
- Other job sites (Greenhouse/Lever/Adzuna APIs): a separate feature later.
- Tracking replies or interviews after applying.

## Done when
I approve a job in the dashboard, open the Apply list, click **Open on Indeed**, open the resume
folder, copy two answers into Indeed's form, submit on Indeed myself, click **Mark applied**,
and the job shows as `applied` in jobbot with a history entry. The "applied today" count goes up.

## Questions / notes
- Should "Mark applied" on an `approved` job use the same `applied` status as the manual
  (company-site) list? (Probably yes.)
- Which screening questions should the fixed list cover? New `profile.yaml` fields may be needed
  (e.g. years per skill, current/expected CTC, notice period are already there).
- Is the daily limit a hard stop or only a warning, given that I do the applying myself?
