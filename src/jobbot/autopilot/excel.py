"""Excel log of applications: data/applications.xlsx (personal data, gitignored).

Rebuilt from the job store each time, so it always matches the database:
- "Applied": every job with status `applied` (autopilot, you, or marked by hand).
- "Needs you": approved jobs the filler tried but could not finish (missing answers, CAPTCHA).
- "Summary": counts per status and applications per day.
Scraped text is written as plain text (never as an Excel formula); only https links are
made clickable.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from jobbot.db import JobStore, effective_resume

FILE_NAME = "applications.xlsx"
SUBMITTED_BY_BOT = "submitted by autopilot"
SUBMITTED_BY_YOU = "submitted by you"
_HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")
_SOURCE_NAMES = {
    "indeed": "Indeed",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "smartrecruiters": "SmartRecruiters",
    "keka": "Keka",
    "himalayas": "Himalayas",
    "remotive": "Remotive",
    "remoteok": "RemoteOK",
    "jobicy": "Jobicy",
    "weworkremotely": "We Work Remotely",
    "linkedin": "LinkedIn (alert email)",
    "naukri": "Naukri (alert email)",
    "wellfound": "Wellfound (alert email)",
    "glassdoor": "Glassdoor (alert email)",
    "instahyre": "Instahyre (alert email)",
    "foundit": "foundit (alert email)",
}

Notify = Callable[[str], None]


def _applied_rows(store: JobStore) -> list[tuple[sqlite3.Row, sqlite3.Row | None]]:
    jobs = store.conn.execute("SELECT * FROM jobs WHERE status = 'applied'").fetchall()
    out = []
    for job in jobs:
        event = store.conn.execute(
            "SELECT * FROM job_events WHERE job_id = ? AND to_status = 'applied' "
            "ORDER BY id DESC LIMIT 1",
            (job["id"],),
        ).fetchone()
        out.append((job, event))
    out.sort(key=lambda pair: pair[1]["created_at"] if pair[1] else "", reverse=True)
    return out


def _needs_you_rows(store: JobStore) -> list[tuple[sqlite3.Row, sqlite3.Row]]:
    rows = store.conn.execute(
        """SELECT j.*, e.created_at AS tried_at, e.note AS tried_note FROM jobs j
           JOIN job_events e ON e.id = (SELECT MAX(id) FROM job_events
                                        WHERE job_id = j.id AND action = 'bot_filled')
           WHERE j.status = 'approved' ORDER BY e.created_at DESC"""
    ).fetchall()
    return [(r, r) for r in rows]


def how_applied(event: sqlite3.Row | None) -> str:
    if event is None:
        return ""
    if event["action"] == "mark_applied":
        return "Marked by hand"
    note = (event["note"] or "").lower()
    if note.startswith(SUBMITTED_BY_BOT):
        return "Autopilot"
    if note.startswith(SUBMITTED_BY_YOU):
        return "You (in the bot's window)"
    return "Autopilot run"


def _text(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, str):  # control characters make openpyxl refuse the whole file
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


def _put(ws, row: int, col: int, value: object, *, link: str | None = None) -> None:
    cell = ws.cell(row=row, column=col, value=_text(value))
    if isinstance(cell.value, str):
        cell.data_type = "s"  # never a formula, whatever the scraped text starts with
    if link and link.startswith("https://") and len(link) < 2000:
        cell.hyperlink = link
        cell.font = Font(color="0563C1", underline="single")


def _sheet(ws, headers: list[str], widths: list[int]) -> None:
    for col, (name, width) in enumerate(zip(headers, widths, strict=True), 1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.font = Font(bold=True)
        cell.fill = _HEADER_FILL
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "A2"


def build_workbook(store: JobStore) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Applied"
    _sheet(
        ws,
        ["Applied on", "Company", "Job title", "Location", "Source", "Resume", "Score",
         "How", "Job link", "Job #", "Notes"],
        [18, 22, 40, 26, 16, 16, 7, 22, 14, 7, 60],
    )  # fmt: skip
    for r, (job, event) in enumerate(_applied_rows(store), 2):
        when = (event["created_at"] if event else job["updated_at"]) or ""
        _put(ws, r, 1, when.replace("T", " "))
        _put(ws, r, 2, job["company"])
        _put(ws, r, 3, job["title"])
        _put(ws, r, 4, job["location"])
        _put(ws, r, 5, _SOURCE_NAMES.get(job["platform"], job["platform"]))
        _put(ws, r, 6, effective_resume(job))
        _put(ws, r, 7, job["score"])
        _put(ws, r, 8, how_applied(event))
        _put(ws, r, 9, "Open" if job["url"] else "", link=job["url"])
        _put(ws, r, 10, job["id"])
        _put(ws, r, 11, event["note"] if event else job["review_note"])
    ws.auto_filter.ref = ws.dimensions

    need = wb.create_sheet("Needs you")
    _sheet(
        need,
        ["Tried on", "Company", "Job title", "Source", "Resume", "What is missing",
         "Job link", "Job #"],
        [18, 22, 40, 16, 16, 70, 14, 7],
    )  # fmt: skip
    for r, (job, _) in enumerate(_needs_you_rows(store), 2):
        _put(need, r, 1, (job["tried_at"] or "").replace("T", " "))
        _put(need, r, 2, job["company"])
        _put(need, r, 3, job["title"])
        _put(need, r, 4, _SOURCE_NAMES.get(job["platform"], job["platform"]))
        _put(need, r, 5, effective_resume(job))
        _put(need, r, 6, job["tried_note"])
        need.cell(row=r, column=6).alignment = Alignment(wrap_text=True, vertical="top")
        _put(need, r, 7, "Open" if job["url"] else "", link=job["url"])
        _put(need, r, 8, job["id"])

    summary = wb.create_sheet("Summary")
    _sheet(summary, ["Status", "Jobs"], [20, 10])
    for r, (status, n) in enumerate(sorted(store.counts().items()), 2):
        _put(summary, r, 1, status)
        _put(summary, r, 2, n)
    start = summary.max_row + 2
    summary.cell(row=start, column=1, value="Applied per day").font = Font(bold=True)
    per_day = store.conn.execute(
        """SELECT substr(e.created_at, 1, 10) AS day, COUNT(*) AS n FROM job_events e
           JOIN jobs j ON j.id = e.job_id
           WHERE e.to_status = 'applied' AND j.status = 'applied'
             AND e.id = (SELECT MAX(id) FROM job_events WHERE job_id = j.id
                         AND to_status = 'applied')
           GROUP BY day ORDER BY day DESC"""
    ).fetchall()
    for i, row in enumerate(per_day, start + 1):
        _put(summary, i, 1, row["day"])
        _put(summary, i, 2, row["n"])
    _put(summary, start + len(per_day) + 2, 1, f"Updated {datetime.now():%Y-%m-%d %H:%M}")
    return wb


def export_applications(store: JobStore, data_dir: Path, notify: Notify = print) -> Path:
    """Write data/applications.xlsx. If Excel has it open (Windows locks it), write a
    side copy instead and say so; the next export will replace the main file."""
    data_dir.mkdir(parents=True, exist_ok=True)
    target = data_dir / FILE_NAME
    tmp = data_dir / f".{FILE_NAME}.tmp"
    build_workbook(store).save(tmp)
    try:
        os.replace(tmp, target)
        return target
    except PermissionError:
        side = data_dir / f"applications-{datetime.now():%Y%m%d-%H%M%S}.xlsx"
        os.replace(tmp, side)
        notify(f"{target.name} is open in Excel; wrote {side.name} instead (close Excel to update)")
        return side
