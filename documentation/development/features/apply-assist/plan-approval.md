# Plan approval: apply-assist

> **Recorded by the AI from the developer's chat approval** (ADR-0005). The AI did not approve
> this plan; the developer did, in chat.

| Field | Value |
|---|---|
| Approver | the developer (repo owner) |
| Date | 2026-12-06 |
| Approved commit hash | `4e1fde2` |
| Specification / change definition | [specification.md](specification.md) (Q-1..Q-3 decided in chat 2026-12-06; Q-4 resolved by the spec; A-1..A-6) |
| Implementation plan | [implementation-plan.md](implementation-plan.md) (10 steps; assumptions A-7..A-13) |

## Developer's words (chat, 2026-12-06)
> "pls approve that"

This was the reply to the AI's `/implement-feature apply-assist` message, which stopped because
`plan-approval.md` was missing. That message offered: *"approve in chat: reply with something
like 'I approve the apply-assist implementation plan', and I'll record it in `plan-approval.md`"*.

## Scope approved
The README, specification and implementation plan at commit `4e1fde2`, as written:
- Step 4 of the pipeline becomes **apply assist** in place of a Playwright form filler: the
  developer applies on Indeed in their own normal Chrome; jobbot never fills or submits on Indeed.
- A new **Apply** tab in the dashboard lists `approved` jobs (oldest approval first). Each job shows
  a safe **Open on Indeed** link, the resume to upload with an **open folder** button (Windows
  Explorer started with an argument list, never a shell; the path is checked to be inside
  `resumes/`), ready answers from `profile.yaml` with copy buttons ("not in profile" when a key is
  missing), and **Mark applied** / **Undo applied**, logged in `job_events`.
- New `JobStore` transitions `approved → applied` and undo, with `mark_applied`, `undo_applied`,
  `approved_queue` and `applied_today`. `hand_applied` gets an `origin` argument.
- **Applied today** count against `apply.daily_limit` (default 25): a warning only (Q-1).
- New optional `profile.yaml` answer fields (Q-2) and `profile.example.yaml` placeholders;
  `load_profile` wraps validation errors as `ConfigError`.
- New modules `src/jobbot/answers.py` and `src/jobbot/dashboard/files.py`; `applier.py` and the
  `filling` / `ready_to_submit` statuses are dropped from the design.
- **No migration** (`SCHEMA_VERSION` stays 2), no LLM (Q-3: later, as its own change), no new
  dependency, no network calls.
- ADR-0009 "Apply assist instead of a bot form filler", plus the doc updates in plan step 8.

## Conditions / notes
- The plan's assumptions A-7..A-13 and the spec's A-1..A-6 are accepted as written, unless the
  developer says otherwise.
- Editing `CLAUDE.md` and `.claude/rules/{indeed,safety}.md` (plan step 9) still needs the
  developer's OK at implementation time (A-13).
- `origin/develop` has moved ahead since the plan's base commit `fdfc320` (PR #6 indeed job
  description fix, PR #8 indeed-scanner google sign-in, which brings ADR-0008). Merging it in
  before implementation is recommended; the plan's text-conflict risk (ADR index, `CLAUDE.md`)
  applies. ADR-0008 is now on `develop`, so ADR-0009 remains the next free number.
- If the spec or plan changes after `4e1fde2`, `/implement-feature` lists the diff and asks again.

## Signature
Approved by: the developer (in chat; recorded by the AI)   Date: 2026-12-06
