# Request: indeed-description-pane

> Lane C. **Drafted by Claude from the developer's chat message (2026-12-02); the developer
> checks it.** Path: `documentation/development/changes/2026-12-02-indeed-description-pane/request.md`.

| | |
|---|---|
| Requested by | the developer |
| Date | 2026-12-02 |
| Related capability | `indeed-scanner` |

## What
`jobbot scan` reads no job descriptions any more. Make it read them again.

## Why
`jobbot scan -s java-india --pages 1` (2026-12-02, signed in) printed `! no description: ...`
for every job and ended with `15 listings, 15 new jobs, 0 descriptions read, 15 failed`. Jobs
without a description are never decided, so nothing reaches the review dashboard.

## Done when
1. `pytest` and `ruff` pass, with a test on the new Indeed pane markup.
2. `jobbot scan -s java-india --pages 1` prints `+ title @ company` lines and
   `N descriptions read` with N > 0 (the developer runs it).
3. `jobbot show <id>` shows a full description without CSS or markup in it.

## Notes
- Developer's words in chat: "pls fix them" (with the scan output pasted).
- Snapshots of all 15 failures are in `data/screenshots/20261202-*_no_description_*` (local only;
  they hold the signed-in page, so never copy them into the repo).
- The 15 jobs are stored with no description and stay `new`; `decide` skips them. The next scan
  of the same search reads their descriptions (`needs_description`).

## Go-ahead
Developer in chat, 2026-12-02: "pls fix them", then chose "Commit + new fix branch": commit the
AC-C13 record, branch `fix/indeed-job-description` from `develop`, write request + short plan,
fix, test, stop before committing.
