"""`jobbot auto apply`: open each approved company-form job, fill it, wait for Submit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from playwright.sync_api import BrowserContext
from playwright.sync_api import Error as PlaywrightError

from jobbot.autopilot.answers import AnswerBank, QuestionLog
from jobbot.autopilot.excel import SUBMITTED_BY_BOT, SUBMITTED_BY_YOU
from jobbot.autopilot.filler import (
    FormPage,
    ProfileAnswers,
    apply_url,
    captcha_showing,
    click_submit,
    collect_fields,
    fill_form,
    snapshot_form,
    wait_for_confirmation,
)
from jobbot.autopilot.knockout import knockouts
from jobbot.autopilot.liveness import mark_closed, still_open
from jobbot.autopilot.sources import FORM_FILL_PLATFORMS, Feeds
from jobbot.browser import human_pause
from jobbot.config import AutopilotSettings, Profile
from jobbot.db import JobStore, ReviewError, effective_resume
from jobbot.resumes.library import ResumeLibrary

Notify = Callable[[str], None]
# Events that count against the daily limit (one per filled form).
DAILY_ACTIONS = ("bot_filled",)


@dataclass
class ApplyStats:
    filled: int = 0
    applied: int = 0
    skipped: int = 0
    waiting: int = 0  # filled, but no confirmation seen (still approved)
    closed: int = 0  # posting gone from the company's board: moved to skipped
    not_eligible: int = 0  # a form question your own answer rules out: moved to skipped
    notes: list[str] = field(default_factory=list)


def auto_approve(
    store: JobStore, min_score: int, known_resume_ids: list[str], notify: Notify = print
) -> int:
    """Approve every pending_review company-form job the LLM scored >= min_score."""
    approved = 0
    for row in store.list_jobs("pending_review", limit=10_000):
        if row["platform"] not in FORM_FILL_PLATFORMS or (row["score"] or 0) < min_score:
            continue
        try:
            store.approve(
                row["id"],
                note=f"auto-approved: score {row['score']} >= {min_score}",
                known_resume_ids=known_resume_ids,
            )
        except ReviewError as e:
            notify(f"  #{row['id']} not auto-approved: {e}")
            continue
        approved += 1
    return approved


def remaining_today(store: JobStore, s: AutopilotSettings) -> int:
    return max(0, s.daily_apply_limit - store.actions_today(DAILY_ACTIONS))


class BrowserGone(Exception):
    """The Chrome window (the whole browser context) was closed: stop this run."""


def apply_approved(
    ctx: BrowserContext,
    store: JobStore,
    library: ResumeLibrary,
    profile: Profile,
    s: AutopilotSettings,
    *,
    limit: int | None = None,
    auto_submit: bool | None = None,
    unattended: bool = False,
    bank: AnswerBank | None = None,
    questions: QuestionLog | None = None,
    feeds: Feeds | None = None,
    notify: Notify = print,
) -> ApplyStats:
    """Fill approved company-form jobs one by one.

    Attended (default): after filling, wait up to `submit_wait_s` for the user to click
    Submit. Unattended (`jobbot auto loop`): only jobs never tried before; a form that is
    incomplete or shows a CAPTCHA is skipped at once and left approved for the user, and
    Submit is clicked only when `auto_submit` is on and every required field is filled.
    One job's error never stops the run; a closed browser window does.

    With an answer bank (`bank` + `questions`): unanswered required questions are logged, and
    jobs whose questions you have answered since are tried again (unattended too).

    With `feeds`: each posting is first checked on the company's job API; a closed one is moved
    to `skipped` without opening a browser tab. Unattended, a form with a question your own
    answer rules out (knockout.py) is not filled: the job is moved to `skipped`.
    """
    stats = ApplyStats()
    submit_myself = s.auto_submit if auto_submit is None else auto_submit
    budget = remaining_today(store, s)
    if limit is not None:
        budget = min(budget, max(0, limit))
    if budget <= 0:
        notify(f"Daily limit reached ({s.daily_apply_limit} forms). Try again tomorrow.")
        return stats
    rows = retry_rows(store, bank, questions, budget)
    if rows:
        notify(f"{len(rows)} job(s) to try again: their questions are answered now")
    seen = {r["id"] for r in rows}
    for row in store.approved_for(list(FORM_FILL_PLATFORMS), budget, untried_only=unattended):
        if len(rows) >= budget:
            break
        if row["id"] not in seen:
            rows.append(row)
    if not rows:
        notify("No approved Greenhouse / Lever / Ashby jobs to apply to.")
        return stats
    answers = ProfileAnswers(profile, bank)
    for i, row in enumerate(rows, 1):
        notify(f"[{i}/{len(rows)}] #{row['id']} {row['title']} @ {row['company']}")
        if feeds is not None and still_open(feeds, row["platform"], row["job_key"]) is False:
            notify("    closed: no longer on the company's job board; moved to skipped")
            if mark_closed(store, row["id"], notify):
                stats.closed += 1
            if questions is not None:
                questions.forget_job(row["id"])
            continue
        try:
            _apply_one(
                ctx,
                store,
                library,
                answers,
                s,
                row,
                submit_myself,
                unattended,
                stats,
                notify,
                questions,
            )
        except BrowserGone:
            notify("    the Chrome window was closed: stopping this run")
            break
        except Exception as e:  # noqa: BLE001 - one bad job must not stop the run
            msg = f"{type(e).__name__}: {str(e).splitlines()[0][:150] if str(e) else ''}"
            notify(f"    error, skipped: {msg}")
            stats.skipped += 1
            _note_tried(store, row["id"], f"error: {msg}")
        if i < len(rows):
            human_pause(5, 15) if unattended else human_pause(3, 8)
    return stats


def _apply_one(
    ctx: BrowserContext,
    store: JobStore,
    library: ResumeLibrary,
    answers: ProfileAnswers,
    s: AutopilotSettings,
    row,
    submit_myself: bool,
    unattended: bool,
    stats: ApplyStats,
    notify: Notify,
    questions: QuestionLog | None = None,
) -> None:
    resume_id = effective_resume(row)
    entry = library.get(resume_id) if resume_id else None
    if entry is None or not library.path_of(entry).exists():
        notify(f"    skipped - resume '{resume_id}' not found")
        stats.skipped += 1
        _note_tried(store, row["id"], f"skipped: resume '{resume_id}' not found")
        return
    form_url = apply_url(row["platform"], row["url"] or "", row["job_key"])
    notify(f"    {form_url}\n    resume: {resume_id}")
    try:
        page = ctx.new_page()
    except PlaywrightError as e:
        raise BrowserGone(str(e)) from e
    try:
        try:
            page.goto(form_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(2500)  # let the React forms render
            form = snapshot_form(page)  # before anything is filled or submitted
            fields = collect_fields(page)
            ruled_out = knockouts(fields, answers)
            result = None
            if not (ruled_out and unattended):
                result = fill_form(page, answers, library.path_of(entry), notify, fields=fields)
        except PlaywrightError as e:
            notify(f"    could not open/fill the form: {str(e).splitlines()[0]}")
            stats.skipped += 1
            _note_tried(store, row["id"], f"could not open the form: {str(e).splitlines()[0]}")
            return
        if result is None:  # unattended, and your own answer rules you out: never filled
            _not_eligible(store, row["id"], ruled_out, stats, notify)
            if questions is not None:
                questions.forget_job(row["id"])
            return
        summary = result.summary()
        if ruled_out:
            notify("    careful, your answers may rule you out: " + "; ".join(ruled_out))
            summary += " | may not be eligible: " + "; ".join(ruled_out)
        try:
            store.record_filled(row["id"], summary)
        except ReviewError as e:
            notify(f"    status changed meanwhile ({e}); skipped")
            stats.skipped += 1
            return
        stats.filled += 1
        notify(f"    {summary}")
        if questions is not None:
            questions.record(row["id"], result.questions)
        if unattended:
            outcome, clicked = _unattended_submit(
                page, form, result.complete, submit_myself, s, notify
            )
        else:
            outcome, clicked = _attended_submit(
                page, form, result.complete, submit_myself, s, notify
            )
        _finish(store, row["id"], outcome, clicked, summary, stats, notify)
        if questions is not None and outcome == "confirmed":
            questions.forget_job(row["id"])
    finally:
        _close(page)


def _attended_submit(
    page, form: FormPage, complete: bool, submit: bool, s: AutopilotSettings, notify: Notify
) -> tuple[str, bool]:
    clicked = False
    if submit and complete and not captcha_showing(page):
        notify("    auto_submit is on and every required field is filled: clicking Submit")
        clicked = click_submit(page)
        if not clicked:
            notify("    could not click Submit; please submit by hand")
    else:
        why = "check the form" if complete else "fill the missing answers"
        notify(
            f"    -> {why}, then click Submit in the window "
            f"(waiting up to {_duration(s.submit_wait_s)}; close the tab to skip this job)"
        )
    return wait_for_confirmation(page, form, s.submit_wait_s), clicked


def _duration(seconds: int) -> str:
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min"


def _unattended_submit(
    page, form: FormPage, complete: bool, submit: bool, s: AutopilotSettings, notify: Notify
) -> tuple[str, bool]:
    if not complete:
        notify("    needs your answers: left approved for you (jobbot auto apply)")
        return "left:needs your answers", False
    if not submit:
        notify("    auto_submit is off: left filled-in for you")
        return "left:auto_submit is off - submit it yourself", False
    if captcha_showing(page):
        notify("    CAPTCHA showing: skipped (never solved by the bot)")
        return "left:CAPTCHA - apply yourself", False
    if not click_submit(page):
        notify("    could not click Submit: left for you")
        return "left:could not click Submit - apply yourself", False
    outcome = wait_for_confirmation(page, form, s.confirm_wait_s)
    if outcome != "confirmed" and captcha_showing(page):
        notify("    CAPTCHA appeared after Submit: left for you")
    return outcome, True


def _finish(
    store: JobStore, job_id: int, outcome: str, clicked: bool, summary: str, stats, notify
) -> None:
    if outcome == "confirmed":
        who = SUBMITTED_BY_BOT if clicked else SUBMITTED_BY_YOU
        try:
            store.record_applied(job_id, f"{who} | {summary}")
        except ReviewError as e:  # undone/rejected in the dashboard meanwhile
            notify(f"    applied, but the job's status changed meanwhile ({e})")
            return
        stats.applied += 1
        notify("    applied (confirmation page seen)")
        return
    if outcome == "closed":
        stats.skipped += 1
        notify("    tab closed: skipped (job stays approved)")
        return
    stats.waiting += 1
    if outcome.startswith("left:"):  # say why in the "Needs you" sheet
        _note_tried(store, job_id, f"{outcome.removeprefix('left:')} | {summary}")
    elif clicked:
        # Submit was clicked but no confirmation was seen: the application may or may not
        # have gone through. Say so, so the user checks before applying again.
        _note_tried(
            store,
            job_id,
            f"Submit clicked, NO confirmation seen - check your email first | {summary}",
        )
        notify("    Submit clicked but no confirmation seen: left for you to check")
    elif outcome == "timeout":
        notify("    no confirmation seen: job stays approved")


def _not_eligible(
    store: JobStore, job_id: int, ruled_out: list[str], stats: ApplyStats, notify: Notify
) -> None:
    why = "not eligible: " + "; ".join(ruled_out)
    notify(f"    {why}; moved to skipped (undo: jobbot auto undo {job_id})")
    try:
        store.record_skipped(job_id, why)
    except ReviewError as e:
        notify(f"    status changed meanwhile ({e}); skipped")
        stats.skipped += 1
        return
    stats.not_eligible += 1


def retry_rows(
    store: JobStore, bank: AnswerBank | None, questions: QuestionLog | None, budget: int
) -> list:
    """Approved company-form jobs whose logged questions you have answered since they were
    tried."""
    if bank is None or questions is None:
        return []
    rows = []
    for job_id in questions.ready_jobs(bank):
        row = store.get(job_id)
        if row is None or row["status"] != "approved":
            questions.forget_job(job_id)  # applied, rejected or undone meanwhile
            continue
        if row["platform"] in FORM_FILL_PLATFORMS:
            rows.append(row)
        if len(rows) >= budget:
            break
    return rows


def _note_tried(store: JobStore, job_id: int, note: str) -> None:
    """Log a `bot_filled` event so the unattended loop does not retry this job, and the
    "Needs you" sheet shows why. Never raises."""
    try:
        store.record_filled(job_id, note)
    except Exception:  # noqa: BLE001
        pass


def _close(page) -> None:
    try:
        if not page.is_closed():
            page.close()
    except PlaywrightError:
        pass
