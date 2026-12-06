"""`jobbot auto apply`: open each approved company-form job, fill it, wait for Submit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from playwright.sync_api import BrowserContext
from playwright.sync_api import Error as PlaywrightError

from jobbot.autopilot.excel import SUBMITTED_BY_BOT, SUBMITTED_BY_YOU
from jobbot.autopilot.filler import (
    ProfileAnswers,
    apply_url,
    captcha_showing,
    click_submit,
    fill_form,
    wait_for_confirmation,
)
from jobbot.autopilot.sources import FORM_FILL_PLATFORMS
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
    notify: Notify = print,
) -> ApplyStats:
    """Fill approved company-form jobs one by one.

    Attended (default): after filling, wait up to `submit_wait_s` for the user to click
    Submit. Unattended (`jobbot auto loop`): only jobs never tried before; a form that is
    incomplete or shows a CAPTCHA is skipped at once and left approved for the user, and
    Submit is clicked only when `auto_submit` is on and every required field is filled.
    """
    stats = ApplyStats()
    submit_myself = s.auto_submit if auto_submit is None else auto_submit
    budget = remaining_today(store, s)
    if limit is not None:
        budget = min(budget, limit)
    if budget == 0:
        notify(f"Daily limit reached ({s.daily_apply_limit} forms). Try again tomorrow.")
        return stats
    rows = store.approved_for(list(FORM_FILL_PLATFORMS), budget, untried_only=unattended)
    if not rows:
        notify("No approved Greenhouse / Lever / Ashby jobs to apply to.")
        return stats
    answers = ProfileAnswers(profile)
    for i, row in enumerate(rows, 1):
        head = f"[{i}/{len(rows)}] #{row['id']} {row['title']} @ {row['company']}"
        resume_id = effective_resume(row)
        entry = library.get(resume_id) if resume_id else None
        if entry is None or not library.path_of(entry).exists():
            notify(f"{head}: skipped - resume '{resume_id}' not found")
            stats.skipped += 1
            continue
        form_url = apply_url(row["platform"], row["url"] or "")
        notify(f"{head}\n    {form_url}\n    resume: {resume_id}")
        page = ctx.new_page()
        try:
            page.goto(form_url, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(2500)  # let the React forms render
            result = fill_form(page, answers, library.path_of(entry), notify)
        except PlaywrightError as e:
            notify(f"    could not open/fill the form: {str(e).splitlines()[0]}")
            stats.skipped += 1
            _close(page)
            continue
        try:
            store.record_filled(row["id"], result.summary())
        except ReviewError as e:
            notify(f"    status changed meanwhile ({e}); skipped")
            stats.skipped += 1
            _close(page)
            continue
        stats.filled += 1
        notify(f"    {result.summary()}")
        if unattended:
            outcome = _unattended_submit(page, form_url, result.complete, submit_myself, notify)
            _finish(store, row["id"], outcome, result.summary(), stats, notify)
            _close(page)
            if i < len(rows):
                human_pause(5, 15)
            continue
        bot_clicked = False
        if submit_myself and result.complete and not captcha_showing(page):
            notify("    auto_submit is on and every required field is filled: clicking Submit")
            bot_clicked = click_submit(page)
            if not bot_clicked:
                notify("    no Submit button found; please submit by hand")
        else:
            why = "check the form" if result.complete else "fill the missing answers"
            notify(
                f"    -> {why}, then click Submit in the window "
                f"(waiting up to {s.submit_wait_s // 60} min; close the tab to skip this job)"
            )
        outcome = wait_for_confirmation(page, form_url, s.submit_wait_s)
        if outcome == "confirmed":
            who = SUBMITTED_BY_BOT if bot_clicked else SUBMITTED_BY_YOU
            store.record_applied(row["id"], f"{who} | {result.summary()}")
            stats.applied += 1
            notify("    applied (confirmation page seen)")
        elif outcome == "closed":
            stats.skipped += 1
            notify("    tab closed: skipped (job stays approved)")
        else:
            stats.waiting += 1
            notify("    no confirmation seen: job stays approved")
        _close(page)
        if i < len(rows):
            human_pause(3, 8)
    return stats


UNATTENDED_CONFIRM_S = 60  # wait for the thanks page after clicking Submit


def _unattended_submit(page, form_url: str, complete: bool, submit: bool, notify: Notify) -> str:
    if not complete:
        notify("    needs your answers: left approved for you (jobbot auto apply)")
        return "left"
    if not submit:
        notify("    auto_submit is off: left filled-in for you")
        return "left"
    if captcha_showing(page):
        notify("    CAPTCHA showing: skipped (never solved by the bot)")
        return "left"
    if not click_submit(page):
        notify("    no Submit button found: left for you")
        return "left"
    outcome = wait_for_confirmation(page, form_url, UNATTENDED_CONFIRM_S)
    if outcome != "confirmed" and captcha_showing(page):
        notify("    CAPTCHA appeared after Submit: left for you")
    return outcome


def _finish(store: JobStore, job_id: int, outcome: str, summary: str, stats, notify) -> None:
    if outcome == "confirmed":
        store.record_applied(job_id, f"{SUBMITTED_BY_BOT} | {summary}")
        stats.applied += 1
        notify("    applied (confirmation page seen)")
    elif outcome == "closed":
        stats.skipped += 1
    else:
        stats.waiting += 1
        if outcome == "timeout":
            notify("    no confirmation seen: left approved for you")


def _close(page) -> None:
    try:
        if not page.is_closed():
            page.close()
    except PlaywrightError:
        pass
