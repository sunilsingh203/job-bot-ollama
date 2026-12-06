# Implementation plan: indeed-description-pane

> Lane C. Written by Claude, 2026-12-02. Branch `fix/indeed-job-description` (from `develop` `fdfc320`).

## Diagnosis (from the 15 local snapshots, structure only)
- None of the pages has `#jobDescriptionText` (`parse.SEL_DESCRIPTION`).
- The right-hand pane (`#jobsearch-ViewjobPaneWrapper`) did show the clicked job in all 15: a
  "Full job description" heading (`data-testid="vj-job-description-heading"`) followed by
  `div.simple-job-description-html` holding the text (853 to 7,598 characters). That div also
  holds two `<style>` blocks; `html_to_text` drops their content (BeautifulSoup `get_text` skips
  style strings), checked on 3 snapshots.
- In the results list, the open job's card sits in a `.vjs-highlight` container and its link has
  `aria-pressed="true"` (all 15).
- **Not knowable from snapshots:** whether the page URL still gains `vjk=<jobkey>` after a click
  (V-6 requires it). The snapshot HTML holds no URL. So the fix must not depend on it alone.

## Changes
1. `parse.py`
   - `SEL_DESCRIPTION = "#jobDescriptionText, .simple-job-description-html"`: old and new markup
     (Indeed may serve either; both are CSS, so Playwright and BeautifulSoup take the list).
   - New `SEL_OPEN_CARD = ".vjs-highlight a[data-jk]"`: the card whose job the pane shows.
2. `scanner.py`
   - New `_is_open(jk)`: `vjk={jk}` in the URL **or** the open-card marker is on that job's card.
   - `_click_and_read` uses it both for "already open" and for accepting the pane text (V-6:
     the "pane text differs from before the click" condition is unchanged).
   - No change to clicking, pacing, waits, retries, snapshots or challenge handling.
3. `tests/fakes.py`: the fake page can drop `vjk=` from the URL (`url_vjk=False`), marks the
   clicked card as open, and can leave the highlight on the old card (`stale_highlight`).
4. Tests
   - `tests/fixtures/indeed/job_pane_new.html`: a **synthetic** page in the new markup (made-up
     text, no personal data, not copied from a snapshot), with a `<style>` block.
   - `test_indeed_parse.py`: new markup parsed, no CSS in the text; old markup still parsed.
   - `test_indeed_scanner.py`: descriptions read when the URL has no `vjk=`; the first card,
     already open on load, is read without a click; a pane whose highlight didn't move to the
     clicked card is not accepted (no wrong description stored).
5. Docs: indeed-scanner spec (AC-7, AC-12, V-6, BR-10 note, "Observed 2026-12-02"),
   `changelog.md`, `.claude/rules/indeed.md` (selector line). `CLAUDE.md` line 101 names
   `#jobDescriptionText`: proposed edit only, needs the developer's OK.

Not changed: DB schema, statuses, prompts, config, safety rules, `jobbot login`.

## Risks
- If Indeed also changed how clicking a card works (e.g. it now opens `/viewjob`), the existing
  `/viewjob` path handles it; otherwise snapshots will show it on the next scan.
- Merge: the open `change/indeed-scanner-google-sign-in` branch also edits the spec and
  changelog; expect a small text conflict in whichever PR merges second.

## Verify
`pytest`, `ruff check src tests`, `ruff format --check src tests`; then the developer runs the
scan in "Done when" 2.
