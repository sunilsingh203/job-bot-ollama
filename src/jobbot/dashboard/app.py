"""The review page. Run it with `jobbot dashboard` (Streamlit, 127.0.0.1 only, no telemetry).

Rules (review-dashboard spec):
- Review only: no LLM, no browser, no Indeed, no scan/decide (BR-2). Only `streamlit`,
  `jobbot.config`, `jobbot.db`, `jobbot.resumes.library` and `jobbot.dashboard.view` are imported.
- Every write is a `JobStore` method; the store checks the transition (BR-5).
- Untrusted text (scraped job data, LLM reasons) is shown with `st.text` / `st.dataframe` only.
  Labels and alert boxes, where Streamlit renders Markdown, get `md_escape`. No raw HTML.
  The only link is the job's own https Indeed URL (BR-14).
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path

import streamlit as st

from jobbot.autopilot.answers import ANSWERS_FILE, QUESTIONS_FILE, AnswerBank, QuestionLog
from jobbot.config import PROFILE_PATH, ConfigError, load_profile, load_settings
from jobbot.dashboard.view import (
    JobCard,
    bulk_message,
    counts_line,
    job_card,
    md_escape,
    ready_answers,
    resume_choices,
    safe_job_url,
    yes_no,
)
from jobbot.db import REVIEW_NOTE_MAX_CHARS, JobStore, ReviewError, effective_resume
from jobbot.resumes.library import ResumeLibrary, load_library

DB_BUSY = "Database busy (a scan or decide may be running); try again."
NO_JOBS = "No jobs yet: run `jobbot scan`, then `jobbot decide`."
SKIPPED_STATUSES = ("skipped", "filtered_out", "failed", "duplicate")
FLASH = "flash"

# ---------------------------------------------------------------- actions (button callbacks)


def _flash(kind: str, message: str) -> None:
    st.session_state[FLASH] = (kind, message)


def _run(db_path: Path, action: Callable[[JobStore], str]) -> None:
    """Run one store action and leave a message for the next rerun. Nothing is half-written:
    every store write is one transaction."""
    try:
        with JobStore(db_path) as store:
            _flash("success", action(store))
    except ReviewError as e:
        _flash("error", f"{e}. Nothing changed; the page shows the current state.")
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
        _flash("error", DB_BUSY)


def _note(key: str) -> str | None:
    return st.session_state.get(key) or None


def _on_approve(db_path: Path, job_id: int, effective: str | None, known: list[str] | None):
    chosen = st.session_state.get(f"resume-{job_id}")
    resume_id = chosen if chosen and chosen != effective else None
    note = _note(f"note-{job_id}")

    def act(store: JobStore) -> str:
        row = store.approve(job_id, resume_id=resume_id, note=note, known_resume_ids=known)
        return f"Approved job #{job_id} with resume {effective_resume(row)}."

    _run(db_path, act)


def _on_reject(db_path: Path, job_id: int) -> None:
    note = _note(f"note-{job_id}")

    def act(store: JobStore) -> str:
        store.reject(job_id, note=note)
        return f"Rejected job #{job_id}."

    _run(db_path, act)


def _on_change_resume(db_path: Path, job_id: int, known: list[str] | None) -> None:
    chosen = st.session_state.get(f"resume-{job_id}")
    if not chosen:
        _flash("error", f"Pick a resume for job #{job_id} first.")
        return

    def act(store: JobStore) -> str:
        store.change_resume(job_id, chosen, known_resume_ids=known)
        return f"Job #{job_id} will use resume {chosen}."

    _run(db_path, act)


def _selected(shown: Sequence[int]) -> list[int]:
    return [job_id for job_id in shown if st.session_state.get(f"sel-{job_id}")]


def _on_select_all(shown: Sequence[int]) -> None:
    value = bool(st.session_state.get("select-all"))
    for job_id in shown:
        st.session_state[f"sel-{job_id}"] = value


def _on_bulk(db_path: Path, verb: str, shown: Sequence[int], known: list[str] | None) -> None:
    ids = _selected(shown)
    if not ids:
        _flash("error", "Select at least one job first.")
        return
    note = _note("bulk-note")

    def act(store: JobStore) -> str:
        if verb == "approved":
            return bulk_message(verb, store.approve_many(ids, note=note, known_resume_ids=known))
        return bulk_message(verb, store.reject_many(ids, note=note))

    _run(db_path, act)
    st.session_state["select-all"] = False
    for job_id in ids:
        st.session_state[f"sel-{job_id}"] = False


def _on_undo(db_path: Path, job_id: int) -> None:
    def act(store: JobStore) -> str:
        store.undo_review(job_id)
        return f"Job #{job_id} is back in the review queue."

    _run(db_path, act)


def _on_mark_applied(db_path: Path, job_id: int) -> None:
    def act(store: JobStore) -> str:
        store.mark_applied(job_id)
        return f"Job #{job_id} marked as applied (by hand)."

    _run(db_path, act)


def _on_undo_applied(db_path: Path, job_id: int) -> None:
    def act(store: JobStore) -> str:
        store.undo_applied(job_id)
        return f"Job #{job_id} is back in the manual list."

    _run(db_path, act)


# ---------------------------------------------------------------- page


def _load(resumes_dir: Path) -> tuple[ResumeLibrary | None, str | None]:
    try:
        return load_library(resumes_dir), None
    except ConfigError as e:
        return None, str(e)


def _show_flash() -> None:
    flash = st.session_state.pop(FLASH, None)
    if flash is None:
        return
    kind, message = flash
    (st.success if kind == "success" else st.error)(md_escape(message))


def _limit_note(shown: int, total: int) -> None:
    if total > shown:
        st.text(f"Showing the first {shown} of {total}.")


def _job_link(url: str | None, link: str | None, key: str) -> None:
    if link:
        st.link_button("Open job page", link, key=key)
    elif url:
        st.text(f"Link (not an https Indeed URL, so not clickable): {url}")


def _review_card(
    card: JobCard, db_path: Path, library: ResumeLibrary | None, known: list[str] | None
) -> None:
    with st.container(border=True):
        st.checkbox(md_escape(f"#{card.id} {card.title} @ {card.company}"), key=f"sel-{card.id}")
        st.text(
            f"{card.location or '-'} | Easily apply: {yes_no(card.easy_apply)} | "
            f"remote: {yes_no(card.remote)}"
        )
        score = "-" if card.score is None else str(card.score)
        st.text(
            f"Score: {score} | resume: {card.resume_id or '-'} | "
            f"role track: {card.role_track or '-'}"
        )
        st.text(f"Reason: {card.reason}")
        for warning in card.warnings:
            st.warning(md_escape(warning))
        _job_link(card.raw_url, card.link, key=f"link-{card.id}")
        with st.expander("Description", expanded=False):
            st.text(card.description or "(no description)")

        col_resume, col_note = st.columns(2)
        with col_resume:
            if library is not None:
                choices = resume_choices(library, card.role_track)
                ids = [c.id for c in choices]
                labels = {c.id: c.label for c in choices}
                st.selectbox(
                    "Resume",
                    ids,
                    index=ids.index(card.resume_id) if card.resume_id in ids else None,
                    format_func=lambda rid: labels.get(rid, rid),
                    key=f"resume-{card.id}",
                    placeholder="Pick a resume",
                )
            else:
                st.selectbox(
                    "Resume (library not loaded)",
                    [card.resume_id or "-"],
                    disabled=True,
                    key=f"resume-{card.id}",
                )
        with col_note:
            st.text_input("Note (optional)", key=f"note-{card.id}", max_chars=REVIEW_NOTE_MAX_CHARS)

        b1, b2, b3 = st.columns(3)
        b1.button(
            "Approve",
            key=f"approve-{card.id}",
            type="primary",
            on_click=_on_approve,
            args=(db_path, card.id, card.resume_id, known),
        )
        b2.button("Reject", key=f"reject-{card.id}", on_click=_on_reject, args=(db_path, card.id))
        b3.button(
            "Save resume",
            key=f"resume-save-{card.id}",
            disabled=library is None,
            on_click=_on_change_resume,
            args=(db_path, card.id, known),
        )


def _review_tab(
    store: JobStore,
    db_path: Path,
    library: ResumeLibrary | None,
    known: list[str] | None,
    total: int,
    limit: int,
) -> None:
    cards = [job_card(row, library) for row in store.list_statuses(["pending_review"], limit)]
    if not cards:
        st.text("The review queue is empty.")
        return
    shown = [c.id for c in cards]
    _limit_note(len(cards), total)
    with st.container(border=True):
        st.checkbox("Select all shown", key="select-all", on_change=_on_select_all, args=(shown,))
        st.text_input(
            "Note for the selected jobs (optional)",
            key="bulk-note",
            max_chars=REVIEW_NOTE_MAX_CHARS,
        )
        c1, c2 = st.columns(2)
        c1.button(
            "Approve selected",
            key="bulk-approve",
            on_click=_on_bulk,
            args=(db_path, "approved", shown, known),
        )
        c2.button(
            "Reject selected",
            key="bulk-reject",
            on_click=_on_bulk,
            args=(db_path, "rejected", shown, known),
        )
        st.caption("Bulk approve uses each job's saved resume (use Save resume first).")
    for card in cards:
        _review_card(card, db_path, library, known)


def _answers_panel(profile_path: Path | None) -> None:
    """Apply assist: profile.yaml answers with copy buttons, for forms you fill by hand
    (Indeed / LinkedIn Easy Apply, company sites). Nothing is sent anywhere."""
    try:
        answers = ready_answers(load_profile(profile_path))
    except ConfigError as e:
        st.caption(md_escape(f"Answers unavailable: {e}"))
        return
    with st.expander(f"Answers to copy ({len(answers)} from profile.yaml)"):
        for label, value in answers:
            st.text(label)
            st.code(value, language=None)


def _manual_tab(
    store: JobStore,
    db_path: Path,
    total: int,
    limit: int,
    library: ResumeLibrary | None,
    profile_path: Path | None = None,
) -> None:
    rows = store.list_statuses(["manual"], limit)
    st.subheader("Apply on the job's own site")
    st.caption(
        "LinkedIn / Indeed / Naukri jobs from alert emails and remote-board jobs: open the job, "
        "apply yourself with the resume shown and the answers below, then Mark as applied."
    )
    if profile_path is not None:
        _answers_panel(profile_path)
    if not rows:
        st.text("No manual jobs.")
    _limit_note(len(rows), total)
    for row in rows:
        with st.container(border=True):
            st.text(f"#{row['id']} {row['title']} @ {row['company']} | {row['location'] or '-'}")
            resume_id = effective_resume(row)
            entry = library.get(resume_id) if (library and resume_id) else None
            st.text(f"Resume: {resume_id or '-'}")
            if entry is not None:
                st.code(str(library.path_of(entry)), language=None)
            _job_link(row["url"], safe_job_url(row["url"]), key=f"mlink-{row['id']}")
            st.button(
                "Mark as applied",
                key=f"applied-{row['id']}",
                on_click=_on_mark_applied,
                args=(db_path, row["id"]),
            )
    st.subheader("Applied by hand")
    hand = store.hand_applied(limit)
    if not hand:
        st.text("Nothing marked as applied by hand.")
    for row in hand:
        with st.container(border=True):
            st.text(f"#{row['id']} {row['title']} @ {row['company']} | applied {row['updated_at']}")
            st.button(
                "Undo applied",
                key=f"undo-applied-{row['id']}",
                on_click=_on_undo_applied,
                args=(db_path, row["id"]),
            )


NO_CHOICE = "(choose)"
QUESTIONS_SHOWN = 100  # most-waited-on questions shown at once


def _on_save_answer(answers_dir: Path, question: str, options: list[str], widget: str) -> None:
    value = str(st.session_state.get(widget) or "").strip()
    if not value or value == NO_CHOICE:
        _flash("error", "Type or pick an answer first.")
        return
    try:
        AnswerBank(answers_dir / ANSWERS_FILE).set(question, value, options)
    except (ValueError, OSError) as e:
        _flash("error", f"Not saved: {e}")
        return
    _flash("success", f"Saved. Used from now on for: {question[:80]}")


def _on_delete_answer(answers_dir: Path, key: str) -> None:
    try:
        AnswerBank(answers_dir / ANSWERS_FILE).remove(key)
    except (ValueError, OSError) as e:
        _flash("error", f"Not deleted: {e}")
        return
    _flash("success", "Answer deleted.")


def _widget_key(prefix: str, key: str) -> str:
    return f"{prefix}-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _questions_tab(
    store: JobStore, answers_dir: Path, open_qs: list[dict], bank: AnswerBank
) -> None:
    st.subheader("Questions jobbot could not answer")
    st.caption(
        "Required questions from company forms that profile.yaml does not answer. Answer each "
        "one once: it is saved in data/answers.yaml, used for this exact question on every "
        "later form, and the jobs waiting on it are filled again by the next auto apply / loop."
    )
    if not open_qs:
        st.text("No unanswered questions.")
    _limit_note(min(len(open_qs), QUESTIONS_SHOWN), len(open_qs))
    for q in open_qs[:QUESTIONS_SHOWN]:
        widget = _widget_key("qa", q["key"])
        with st.container(border=True):
            st.text(q["question"])
            names = []
            for job_id in q["job_ids"][:5]:
                row = store.get(job_id)
                if row is not None:
                    names.append(f"{row['company']} ({row['title']})")
            more = f" +{len(q['job_ids']) - 5} more" if len(q["job_ids"]) > 5 else ""
            st.caption(md_escape(f"{len(q['job_ids'])} job(s) waiting: " + "; ".join(names) + more))
            if q["did_not_fit"]:
                st.caption(
                    md_escape(f"Your saved answer '{q['did_not_fit']}' did not fit this form.")
                )
            if q["options"]:
                st.selectbox("Your answer", [NO_CHOICE, *q["options"]], key=widget)
            elif q["kind"] == "textarea":
                st.text_area("Your answer", key=widget)
            else:
                st.text_input("Your answer", key=widget)
            st.button(
                "Save answer",
                key=f"{widget}-save",
                on_click=_on_save_answer,
                args=(answers_dir, q["question"], q["options"], widget),
            )
    with st.expander(f"Saved answers ({len(bank.entries)})"):
        for key, entry in sorted(bank.entries.items(), key=lambda kv: kv[1]["question"].lower()):
            choices = f"  [{' / '.join(entry['options'])}]" if entry["options"] else ""
            st.text(f"{entry['question']}{choices}\n-> {entry['answer']}")
            st.button(
                "Delete",
                key=_widget_key("qa-del", key),
                on_click=_on_delete_answer,
                args=(answers_dir, key),
            )


def _history_tab(store: JobStore, db_path: Path, limit: int) -> None:
    st.subheader("Reviewed")
    reviewed = store.reviewed(limit)
    if not reviewed:
        st.text("Nothing reviewed yet.")
    for row in reviewed:
        with st.container(border=True):
            st.text(
                f"#{row['id']} {row['status']} | {row['title']} @ {row['company']} | "
                f"resume: {effective_resume(row) or '-'} | {row['reviewed_at'] or ''}"
            )
            if row["review_note"]:
                st.text(f"Note: {row['review_note']}")
            st.button("Undo", key=f"undo-{row['id']}", on_click=_on_undo, args=(db_path, row["id"]))
    st.subheader("Events")
    events = store.history(limit)
    if not events:
        st.text("No review actions yet.")
        return
    st.dataframe(
        [
            {
                "time": e["created_at"],
                "job": e["job_id"],
                "title": e["title"],
                "company": e["company"],
                "action": e["action"],
                "change": f"{e['from_status']} -> {e['to_status']}",
                "resume": e["resume_id"] or "",
                "note": e["note"] or "",
            }
            for e in events
        ],
        hide_index=True,
    )


def _skipped_tab(store: JobStore, limit: int) -> None:
    rows = store.list_statuses(SKIPPED_STATUSES, limit)
    if not rows:
        st.text("No skipped, filtered, failed or duplicate jobs.")
        return
    st.dataframe(
        [
            {
                "id": r["id"],
                "status": r["status"],
                "score": r["score"],
                "title": r["title"],
                "company": r["company"],
                "reason / error": r["error"] or r["reason"] or "",
            }
            for r in rows
        ],
        hide_index=True,
    )


def render(
    db_path: Path,
    resumes_dir: Path,
    *,
    list_limit: int,
    profile_path: Path | None = None,
    answers_dir: Path | None = None,
) -> None:
    """The whole page. One `JobStore` per rerun; no data caching (fresh from the DB)."""
    st.set_page_config(page_title="jobbot review", layout="wide")
    st.title("jobbot review")
    st.button("Refresh", key="refresh")
    library, library_error = _load(resumes_dir)
    known = library.ids if library is not None else None

    if not db_path.exists():  # don't create an empty DB just by looking
        st.text(counts_line({}))
        _show_flash()
        st.info(md_escape(NO_JOBS))
        return

    try:
        with JobStore(db_path) as store:
            _page(
                store,
                db_path,
                library,
                known,
                library_error,
                list_limit,
                profile_path,
                answers_dir,
            )
    except sqlite3.OperationalError as e:
        if "locked" not in str(e):
            raise
        st.error(md_escape(DB_BUSY))


def _page(
    store: JobStore,
    db_path: Path,
    library: ResumeLibrary | None,
    known: list[str] | None,
    library_error: str | None,
    list_limit: int,
    profile_path: Path | None = None,
    answers_dir: Path | None = None,
) -> None:
    """Header counts and the tabs, read from one open store."""
    counts = store.counts()
    st.text(counts_line(counts))
    _show_flash()
    if library_error:
        st.warning(md_escape(f"Change resume is off: {library_error}"))
    if not counts:
        st.info(md_escape(NO_JOBS))

    pending = counts.get("pending_review", 0)
    manual = counts.get("manual", 0)
    skipped = sum(counts.get(s, 0) for s in SKIPPED_STATUSES)
    names = [
        f"Review ({pending})",
        f"Manual ({manual})",
        "History",
        f"Skipped / filtered / failed ({skipped})",
    ]
    bank, open_qs, answers_error = None, [], None
    if answers_dir is not None:
        try:
            bank = AnswerBank(answers_dir / ANSWERS_FILE)
            open_qs = QuestionLog(answers_dir / QUESTIONS_FILE).open_questions(bank)
        except (ValueError, OSError) as e:
            answers_error = str(e)
        names.append(f"Questions ({len(open_qs)})")
    review, manual_t, history, skipped_t, *rest = st.tabs(names)
    with review:
        _review_tab(store, db_path, library, known, pending, list_limit)
    with manual_t:
        _manual_tab(store, db_path, manual, list_limit, library, profile_path)
    with history:
        _history_tab(store, db_path, list_limit)
    with skipped_t:
        _skipped_tab(store, list_limit)
    if rest:
        with rest[0]:
            if answers_error:
                st.error(md_escape(answers_error))
            elif bank is not None and answers_dir is not None:
                _questions_tab(store, answers_dir, open_qs, bank)


def main() -> None:
    try:
        settings = load_settings()
    except ConfigError as e:
        st.error(md_escape(str(e)))
        return
    render(
        settings.data_dir / "jobs.db",
        settings.resumes_dir,
        list_limit=settings.dashboard.list_limit,
        profile_path=PROFILE_PATH,
        answers_dir=settings.data_dir,
    )


if __name__ == "__main__":
    main()
