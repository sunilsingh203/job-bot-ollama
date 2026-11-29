# Plan approval: review-dashboard

> **Recorded by the AI from the developer's chat approval** (ADR-0005). The AI did not approve
> this plan; the developer did, in chat.

| Field | Value |
|---|---|
| Approver | the developer (repo owner) |
| Date | 2026-11-28 |
| Approved commit hash | `a97ac01` |
| Specification / change definition | [specification.md](specification.md) (AC-1..AC-19; Q-1..Q-5 decided in chat 2026-11-28) |
| Implementation plan | [implementation-plan.md](implementation-plan.md) (10 steps) |

## Developer's words (chat, 2026-11-28)
> "it approve pls comit these and make plan-approval"

This was the reply to the AI's message giving the next steps for the review-dashboard
implementation plan. That message offered: *"approve in chat: type something like 'I approve the
review-dashboard implementation plan', and I'll write `plan-approval.md`"*.

## Scope approved
The README, specification and implementation plan at commit `a97ac01`, as written:
- `jobbot dashboard [--port N]` starts a local Streamlit review page. It binds to `127.0.0.1` and
  turns usage statistics off (flag + env var). It makes no LLM, browser or Indeed calls.
- The tabs are Review (approve / reject / change resume, single and bulk), Manual (mark applied,
  undo), History (events + undo of reviews) and Skipped/filtered/failed (read-only). Status counts
  are shown in the header.
- Migration `0002_review.sql` is non-destructive. It adds `review_resume_id`, `review_note` and
  `reviewed_at` to `jobs`, plus the `job_events` table and 2 indexes.
- `JobStore` review methods are enforced through `REVIEW_TRANSITIONS` and raise `ReviewError`.
  Guards on `save_decision` and `set_description` (BR-12) are added. `decide_pending` skips a job
  whose status changed under it (`not_saved`).
- An optional `dashboard:` config section (`port`, `list_limit`) is added.
- New dependency: `streamlit>=1.40,<2`.
- ADR-0007 is written as Proposed.

## Conditions / notes
- The plan's section 9 assumptions are accepted as written, unless the developer says otherwise:
  - queue order is score, then `decided_at`
  - undo lives on the History tab
  - manual jobs keep the bot's resume
  - each tab shows at most 200 rows (Q-6)
- Editing `CLAUDE.md` (Commands, status, Layout) in step 9 still needs the developer's OK at
  implementation time.
- If the step 1 spike shows that `AppTest.from_function(kwargs=...)` doesn't work, the fallback
  in the plan is used and noted in the review.
- If the spec or plan changes after `a97ac01`, `/implement-feature` lists the diff and asks again.

## Signature
Approved by: the developer (in chat; recorded by the AI)   Date: 2026-11-28
