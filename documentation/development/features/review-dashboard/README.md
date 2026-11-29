# Review dashboard

> **Drafted by the AI from the developer's chat description, 2026-11-28.** The developer's
> answers in chat are below in plain English. The developer reviews and edits this file; it is
> theirs. It doesn't count as final until they OK it.

| | |
|---|---|
| Written by | the developer (drafted by the AI from their chat answers) |
| Date | 2026-11-28 |
| Kind | new feature (Lane A), step 3 of the pipeline |

## What I want
A local web page (Streamlit) where I go through the jobs the bot wants to apply to, and decide
for each one. I approve it, reject it, or approve it with a different resume. Approved jobs are
what the future form filler will work on. The same page also shows me the other lists I care
about, so I don't need the CLI to see what the bot did.

## Why
Today the only way to see the bot's picks is `jobbot jobs` / `jobbot show ID` in the terminal,
and there's no way to approve anything. Every application must be approved by me before the
bot fills it. That's a non-negotiable rule, and this page is where the approval happens.

## Must have
- **Review queue** of jobs waiting for me (`pending_review`). For each job, show:
  - title, company, location (plus Easily-apply / remote)
  - the score and the LLM's reason
  - the chosen resume (and role track)
  - the full job description (expandable) and a link to the job on Indeed
- **Actions on a job:** approve, reject, change the resume (pick another one from the library).
- **Bulk approve / reject:** select several jobs and do it at once.
- **Undo:** move an approved or rejected job back to the queue.
- **Manual apply list:** "Apply on company site" jobs, with the link and the chosen resume, and a
  way to mark one as applied by hand.
- **History:** what I approved or rejected, and when.
- **Skipped / filtered / failed list:** so I can spot jobs the bot wrongly skipped, and LLM failures.
- **Summary counts:** how many jobs are in each status, at the top of the page.

## Nice to have
- (none given yet)

## Not now
- Starting a scan or a decide run from the dashboard. It's **review only**: scanning and deciding
  stay as `jobbot scan` / `jobbot decide`.
- Filling the application forms. That's step 4 (form filler), a separate feature.
- Any login or user accounts. It's a local tool for me only.

## Done when
I run the dashboard and see my pending jobs with their score, reason, resume and description.
I approve one, reject one, and change the resume on a third. Their statuses change in the
database, and they show up in the history. I can undo one of them, and it goes back to the
queue. A "company site" job shows up in the manual list, and I can mark it as applied.

## Questions / notes
- When should undo stop being possible? (Probably once the form filler has started on the job.)
- Should rejecting ask for a short reason, for later tuning of the LLM?
- Marking a manual job as applied: is that the same `applied` status the form filler will use later?
- Can I also approve a job from the "skipped" list, overriding the bot?
