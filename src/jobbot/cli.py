"""Command-line entry point: `jobbot --help`."""

from __future__ import annotations

import math
import os
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from jobbot.autopilot.alerts import ingest
from jobbot.autopilot.answers import ANSWERS_FILE, QUESTIONS_FILE, AnswerBank, QuestionLog
from jobbot.autopilot.apply import apply_approved, auto_approve, remaining_today, retry_rows
from jobbot.autopilot.discover import CANDIDATES_FILE, discover, load_candidates
from jobbot.autopilot.excel import export_applications
from jobbot.autopilot.fetch import Relevance, fetch_all, load_companies
from jobbot.autopilot.gmail import TOKEN_FILE as GMAIL_TOKEN_FILE
from jobbot.autopilot.gmail import Gmail, GmailError, read_eml_dir
from jobbot.autopilot.gmail import connect as gmail_connect
from jobbot.autopilot.liveness import sweep_closed
from jobbot.autopilot.resolve import BoardFinder
from jobbot.autopilot.sources import FORM_FILL_PLATFORMS, Feeds
from jobbot.browser import (
    BrowserError,
    ChromeExit,
    HumanActionTimeout,
    PageLoadError,
    display_path,
    find_chrome,
    open_browser,
    plain_chrome_command,
    start_plain_chrome,
    wait_for_chrome_exit,
    wait_for_human,
)
from jobbot.config import (
    DASHBOARD_PORT_MAX,
    DASHBOARD_PORT_MIN,
    PROJECT_ROOT,
    ConfigError,
    Settings,
    load_mnc_list,
    load_profile,
    load_searches,
    load_settings,
    read_yaml,
)
from jobbot.dashboard.launch import port_in_use, streamlit_command, streamlit_env
from jobbot.db import JobStore, ReviewError, row_decision
from jobbot.llm.client import LLMError, OllamaClient
from jobbot.matcher.decide import Matcher
from jobbot.models import Decision, Job
from jobbot.pipeline import decide_pending
from jobbot.platforms.indeed import parse as indeed_parse
from jobbot.platforms.indeed.scanner import IndeedScanner, search_url
from jobbot.resumes.library import load_library
from jobbot.resumes.profiler import build_profiles, load_cached_profiles

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Local-LLM job matcher.")
resumes_app = typer.Typer(no_args_is_help=True, help="Manage the resume library.")
app.add_typer(resumes_app, name="resumes")
console = Console()


@app.callback()
def main(
    model: Annotated[
        str | None, typer.Option(help="Override the Ollama model for this run (e.g. llama3.2).")
    ] = None,
) -> None:
    if model:
        os.environ["JOBBOT_MODEL"] = model


def _fail(msg: str) -> None:
    # `msg` is plain text (config paths, pydantic details like `[type=missing]`): never markup.
    console.print(f"[bold red]Error:[/] {escape(msg)}")
    raise typer.Exit(1)


# ---------------------------------------------------------------- resumes


@resumes_app.command("index")
def resumes_index(
    force: Annotated[bool, typer.Option(help="Re-profile even if cached.")] = False,
) -> None:
    """Parse every resume in resumes.yaml and cache an LLM-built profile of each."""
    try:
        settings = load_settings()
        library = load_library(settings.resumes_dir)
        with OllamaClient(settings.llm) as client:

            def progress(rid: str, status: str, latency: float | None) -> None:
                extra = f" ({latency:.1f}s)" if latency is not None else ""
                console.print(f"  {rid}: {status}{extra}")

            console.print(f"Indexing {len(library.resumes)} resumes with {settings.llm.model}...")
            profiles = build_profiles(
                library, client, settings.data_dir, force=force, on_progress=progress
            )
    except (ConfigError, LLMError) as e:
        _fail(str(e))
    _print_profiles(library, profiles)


@resumes_app.command("show")
def resumes_show() -> None:
    """Show cached resume profiles (no LLM call)."""
    try:
        settings = load_settings()
        library = load_library(settings.resumes_dir)
    except ConfigError as e:
        _fail(str(e))
    profiles = load_cached_profiles(library, settings.data_dir)
    if not profiles:
        _fail("No cached profiles. Run `jobbot resumes index` first.")
    _print_profiles(library, profiles)


def _print_profiles(library, profiles) -> None:
    for r in library.resumes:
        p = profiles.get(r.id)
        if p is None:
            console.print(f"[yellow]{r.id}: not indexed[/]")
            continue
        body = (
            f"[bold]{p.headline}[/]  ({p.seniority}, {p.total_experience_years:g} yrs)\n"
            f"tracks: {', '.join(r.roles)} | company type: {r.company_type} | file: {r.file}\n"
            f"[cyan]core:[/] {', '.join(p.core_skills)}\n"
            f"[cyan]domains:[/] {', '.join(p.domains) or '-'}\n"
            f"{p.summary}"
        )
        console.print(Panel(body, title=r.id, expand=False))


# ---------------------------------------------------------------- matching


def _build_matcher(client: OllamaClient) -> Matcher:
    settings = load_settings()
    library = load_library(settings.resumes_dir)
    profiles = build_profiles(library, client, settings.data_dir)  # no-op when cached
    return Matcher(
        settings,
        load_profile(),
        library,
        profiles,
        client,
        load_mnc_list(settings.config_dir),
    )


def _load_job_file(path: Path) -> tuple[Job, dict]:
    """A .yaml JD file holds Job fields plus an optional `expected` block; .txt is just the JD."""
    if path.suffix.lower() in {".yaml", ".yml"}:
        data = read_yaml(path)
        expected = data.pop("expected", {}) or {}
        return Job.model_validate(data), expected
    return Job(description=path.read_text(encoding="utf-8")), {}


def _print_decision(job: Job, d: Decision) -> None:
    color = "green" if d.decision == "apply" else "red"
    lines = [
        f"[bold {color}]{d.decision.upper()}[/]"
        + (f"  with resume [bold]{d.resume_id}[/]" if d.resume_id else ""),
        f"score: {d.score if d.score is not None else '-'} | role: {d.role_track or '-'} | "
        f"company: {d.company_type} ({d.company_type_source}) | decided by: {d.stage}",
        f"reason: {d.reason}",
    ]
    if d.required_experience_years is not None:
        lines.append(f"JD asks for: {d.required_experience_years:g}+ yrs")
    lines += [f"[yellow]note:[/] {n}" for n in d.notes]
    if d.latency_s is not None:
        lines.append(f"[dim]{d.model} | {d.prompt_version} | {d.latency_s:.1f}s[/]")
    title = " @ ".join(x for x in (job.title, job.company) if x) or "job"
    console.print(Panel("\n".join(lines), title=title, expand=False))


@app.command()
def match(
    jd_file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help=".txt or .yaml")],
    title: Annotated[str | None, typer.Option(help="Job title (for .txt files)")] = None,
    company: Annotated[str | None, typer.Option(help="Company name")] = None,
    location: Annotated[str | None, typer.Option(help="Job location")] = None,
    company_size: Annotated[str | None, typer.Option(help="e.g. '10,000+ employees'")] = None,
) -> None:
    """Decide apply/skip and pick a resume for one job description."""
    job, _ = _load_job_file(jd_file)
    overrides = {
        "title": title,
        "company": company,
        "location": location,
        "company_size": company_size,
    }
    job = job.model_copy(update={k: v for k, v in overrides.items() if v is not None})
    try:
        with OllamaClient(load_settings().llm) as client:
            matcher = _build_matcher(client)
            with console.status("Asking the local model..."):
                decision = matcher.decide(job)
    except (ConfigError, LLMError, ValueError) as e:
        _fail(str(e))
    _print_decision(job, decision)


@app.command("eval")
def eval_cmd(
    jd_dir: Annotated[Path, typer.Argument(exists=True, file_okay=False)] = (
        PROJECT_ROOT / "tests" / "fixtures" / "jds"
    ),
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Print each decision")] = False,
) -> None:
    """Run the matcher on every JD .yaml in a folder and compare with `expected`."""
    files = sorted(jd_dir.glob("*.y*ml"))
    if not files:
        _fail(f"No .yaml files in {jd_dir}")

    table = Table(title=f"Matcher eval ({len(files)} JDs)")
    for col in ("JD", "expected", "got", "score", "by", "secs", "ok"):
        table.add_column(col)

    correct = 0
    latencies: list[float] = []
    try:
        with OllamaClient(load_settings().llm) as client:
            matcher = _build_matcher(client)
            for i, f in enumerate(files, 1):
                job, expected = _load_job_file(f)
                with console.status(f"[{i}/{len(files)}] {f.stem}..."):
                    d = matcher.decide(job)
                if verbose:
                    _print_decision(job, d)
                exp_dec = expected.get("decision")
                exp_res = expected.get("resume_id")
                ok = (exp_dec is None or d.decision == exp_dec) and (
                    exp_res is None or d.resume_id == exp_res
                )
                correct += ok
                if d.latency_s is not None:
                    latencies.append(d.latency_s)
                exp_str = f"{exp_dec or '?'}" + (f" / {exp_res}" if exp_res else "")
                got_str = d.decision + (f" / {d.resume_id}" if d.resume_id else "")
                table.add_row(
                    f.stem,
                    exp_str,
                    got_str,
                    "-" if d.score is None else str(d.score),
                    d.stage,
                    "-" if d.latency_s is None else f"{d.latency_s:.1f}",
                    "[green]yes[/]" if ok else "[red]NO[/]",
                )
    except (ConfigError, LLMError, ValueError) as e:
        _fail(str(e))

    console.print(table)
    avg = (
        f"{sum(latencies) / len(latencies):.1f}s avg per LLM call" if latencies else "no LLM calls"
    )
    console.print(f"[bold]{correct}/{len(files)} correct[/] | {avg}")


# ---------------------------------------------------------------- Indeed + job store

STATUS_COLORS = {
    "pending_review": "green",
    "manual": "cyan",
    "skipped": "red",
    "filtered_out": "dim",
    "duplicate": "dim",
    "failed": "yellow",
    "new": "white",
    "not_saved": "yellow",
    "approved": "green",
    "rejected": "red",
    "applied": "blue",
}


def _store(settings: Settings) -> JobStore:
    return JobStore(settings.data_dir / "jobs.db")


def _plain(msg: str) -> None:
    console.print(msg, markup=False, highlight=False)


def _indeed_logged_in(page, probe: str, base: str, wait_s: float) -> bool | None:
    """Load a results page in the Playwright window and read Indeed's `loggedIn` flag."""
    page.goto(probe, wait_until="domcontentloaded")
    wait_for_human(
        page,
        lambda p: indeed_parse.is_challenge(p.title(), p.content()),
        ">>> Please complete the 'Verify you are human' check in the Chrome window.",
        wait_s,
        _plain,
    )
    page.wait_for_timeout(2500)
    return indeed_parse.parse_search_page(page.content(), base).logged_in


LOGIN_INSTRUCTIONS = (
    "Sign in to Indeed in the Chrome window that just opened.\n"
    "Google or email + one-time code both work.\n"
    'If Indeed shows a "Verify you are human" check, solve it in that window.\n'
    "Close the Chrome window when you're done. jobbot waits for it to close.\n"
    "jobbot never sees your password.\n"
    "If Chrome offers to turn on sync or sign you in to Chrome, choose No thanks\n"
    "(only sign in to Indeed).\n"
    "If jobbot keeps waiting after you closed it, Chrome may still run in the background\n"
    "(system tray): quit it there.\n"
    "Waiting up to {minutes:g} minutes..."
)
LOGIN_STILL_SIGNED_OUT = (
    "Indeed still reports you as signed out. Run jobbot login again. If Google sign-in keeps "
    "failing, sign in to Indeed with your email and a one-time code instead."
)
LOGIN_HANDOFF = (
    "Chrome exited at once: is a jobbot Chrome window (login or scan) still open? "
    "Close it and run jobbot login again. If a Chrome window did open, sign in there, close it, "
    "then run jobbot login again."
)
LOGIN_INTERRUPTED = "Stopped. The Chrome window is left open; close it before running jobbot scan."


@app.command()
def login(
    timeout_min: Annotated[
        float, typer.Option(help="Minutes to wait for you to sign in and close the Chrome window.")
    ] = 10,
) -> None:
    """Sign in to Indeed once, by hand, in a plain Chrome window on the bot's profile.

    jobbot only starts that Chrome and waits for you to close it; nothing automates it, so
    Google sign-in works there. The session is saved in browser_profile/.
    """
    if not (math.isfinite(timeout_min) and timeout_min > 0):
        _fail("--timeout-min must be above 0.")
    deadline_s = timeout_min * 60
    try:
        settings = load_settings()
        base = settings.scan.base_url.rstrip("/")
        probe = search_url(base, load_searches(settings.config_dir)[0], 0)

        # 1. Check in the Playwright window. Leaving the `with` closes it, which frees the
        #    profile for the plain Chrome (Chrome locks a profile to one process).
        with open_browser(settings.browser) as (_, page):
            if _indeed_logged_in(page, probe, base, deadline_s):
                console.print("[green]Already signed in to Indeed.[/] Nothing to do.")
                return

        # 2. Plain Chrome for the manual sign-in: started, then only waited for.
        chrome = find_chrome(settings.browser)
        command = plain_chrome_command(
            chrome, settings.browser.profile_dir, f"{base}/account/login"
        )
        proc = start_plain_chrome(command)
        _plain(LOGIN_INSTRUCTIONS.format(minutes=timeout_min))
        try:
            outcome = wait_for_chrome_exit(proc, deadline_s)
        except KeyboardInterrupt:
            _fail(LOGIN_INTERRUPTED)
        if outcome is ChromeExit.TIMEOUT:
            _fail(
                f"Timed out after {timeout_min:g} min. Close the Chrome window, "
                "then run jobbot login again."
            )
        if outcome is ChromeExit.HANDOFF:
            _fail(LOGIN_HANDOFF)

        # 3. Check again in the Playwright window.
        with open_browser(settings.browser) as (_, page):
            if _indeed_logged_in(page, probe, base, deadline_s):
                console.print("[green]Signed in. The session is saved in browser_profile/.[/]")
                return
        _fail(LOGIN_STILL_SIGNED_OUT)
    except (BrowserError, ConfigError) as e:
        _fail(str(e))


@app.command()
def scan(
    search: Annotated[
        list[str] | None, typer.Option("--search", "-s", help="Only these search names.")
    ] = None,
    pages: Annotated[int | None, typer.Option(help="Override max_pages per search.")] = None,
    decide: Annotated[bool, typer.Option(help="Run the LLM on new jobs after scanning.")] = False,
) -> None:
    """Run Indeed searches from config/searches.yaml and store new jobs with full descriptions."""
    try:
        settings = load_settings()
        searches = load_searches(settings.config_dir)
    except ConfigError as e:
        _fail(str(e))
    if search:
        unknown = set(search) - {s.name for s in searches}
        if unknown:
            _fail(f"Unknown search name(s): {', '.join(sorted(unknown))}")
        searches = [s for s in searches if s.name in search]

    with _store(settings) as store:
        stats = None
        try:
            with open_browser(settings.browser) as (_, page):
                scanner = IndeedScanner(page, store, settings, notify=_plain)
                stats = scanner.run(searches, max_pages=pages)
        except (HumanActionTimeout, PageLoadError) as e:
            stopped = str(e)
            if e.snapshot is not None:
                stopped = f"{stopped.rstrip('.')}. Screenshot: {e.snapshot.describe()}"
            console.print(f"[yellow]Scan stopped:[/] {escape(stopped)} (progress is saved)")
        except BrowserError as e:
            _fail(str(e))
        except KeyboardInterrupt:
            console.print("[yellow]Scan interrupted (progress is saved).[/]")

        if stats:
            signed = {True: "yes", False: "no", None: "unknown"}[stats.logged_in]
            console.print(
                f"\n[bold]Scan done:[/] {stats.pages} pages, {stats.listings_seen} listings, "
                f"{stats.new_jobs} new jobs, {stats.descriptions} descriptions read, "
                f"{stats.description_failures} failed, {stats.duplicates} duplicates | "
                f"signed in: {signed}"
            )
            if stats.stopped_early:
                console.print(f"[yellow]Stopped early:[/] {stats.stopped_early}")
            if stats.dom_fallback_pages:
                snap = stats.dom_fallback_snapshot
                shot = snap.describe() if snap is not None else "not saved"
                console.print(
                    f"[yellow]DOM fallback used on {stats.dom_fallback_pages} pages "
                    f"(job JSON missing).[/] Screenshot: {escape(shot)}"
                )
            if stats.human_timeouts:
                console.print(
                    f"[yellow]Skipped after an unsolved check/sign-in:[/] {stats.human_timeouts}"
                )
        if decide:
            _run_decide(store, settings, limit=None)


@app.command("decide")
def decide_cmd(
    limit: Annotated[int | None, typer.Option(help="Decide at most N jobs.")] = None,
    retry_failed: Annotated[bool, typer.Option(help="Retry jobs that failed before.")] = False,
) -> None:
    """Run the LLM matcher on every new job in the database."""
    settings = load_settings()
    with _store(settings) as store:
        if retry_failed:
            console.print(f"Re-queued {store.reset_failed()} failed jobs.")
        _run_decide(store, settings, limit=limit)


def _run_decide(store: JobStore, settings: Settings, *, limit: int | None) -> None:
    total = len(store.to_decide(limit))
    if total == 0:
        console.print("No new jobs to decide.")
        return
    console.print(f"Deciding {total} jobs with {settings.llm.model}...")

    def on_decision(i, n, job: Job, d: Decision | None, status_or_err: str | None) -> None:
        head = f"[{i}/{n}] {escape(job.title)} @ {escape(job.company)}"
        if d is None:
            console.print(f"{head} -> [yellow]failed[/]: {escape(status_or_err or '')}")
            return
        color = STATUS_COLORS.get(status_or_err or "", "white")
        extra = f" | {d.resume_id}" if d.resume_id else ""
        score = f" | {d.score}" if d.score is not None else ""
        console.print(f"{head} -> [{color}]{status_or_err}[/]{score}{extra}")
        console.print(f"    [dim]{escape(d.reason)}[/]")

    try:
        with OllamaClient(settings.llm) as client:
            matcher = _build_matcher(client)
            stats = decide_pending(store, matcher, limit=limit, on_decision=on_decision)
    except (ConfigError, LLMError, ValueError) as e:
        _fail(str(e))
    summary = ", ".join(f"{k}: {v}" for k, v in sorted(stats.by_status.items())) or "nothing"
    console.print(f"[bold]Decided {stats.decided}[/] ({summary})")
    if stats.aborted:
        cause = "LLM timed out" if stats.timed_out else "LLM unavailable"
        console.print(f"[red]Stopped - {cause}:[/] {escape(stats.aborted)}")


@app.command()
def jobs(
    status: Annotated[str | None, typer.Option(help="Filter, e.g. pending_review, manual.")] = None,
    limit: Annotated[int, typer.Option(help="Max rows.")] = 30,
) -> None:
    """List jobs in the database (status counts + a table)."""
    settings = load_settings()
    with _store(settings) as store:
        counts = store.counts()
        rows = store.list_jobs(status, limit)
    if not counts:
        console.print("Database is empty. Run `jobbot scan` first.")
        return
    console.print(
        "  ".join(
            f"[{STATUS_COLORS.get(k, 'white')}]{k}[/]: {v}" for k, v in sorted(counts.items())
        )
    )
    table = Table(show_lines=False)
    for col in ("id", "status", "score", "resume", "easy", "title", "company", "location"):
        table.add_column(col, overflow="fold")
    for r in rows:
        color = STATUS_COLORS.get(r["status"], "white")
        table.add_row(
            str(r["id"]),
            f"[{color}]{r['status']}[/]",
            "" if r["score"] is None else str(r["score"]),
            r["resume_id"] or "",
            {1: "yes", 0: "no"}.get(r["easy_apply"], "?"),
            escape(r["title"]),
            escape(r["company"]),
            escape(r["location"]),
        )
    console.print(table)


@app.command()
def show(job_id: Annotated[int, typer.Argument(help="Job id from `jobbot jobs`.")]) -> None:
    """Show one job: listing data, decision and full description."""
    settings = load_settings()
    with _store(settings) as store:
        row = store.get(job_id)
    if row is None:
        _fail(f"No job with id {job_id}")
    d = row_decision(row)
    lines = [
        f"[bold]{escape(row['title'])}[/] @ {escape(row['company'])} - {escape(row['location'])}",
        f"status: {row['status']} | easy apply: {bool(row['easy_apply'])} | "
        f"salary: {escape(row['salary'] or '-')} | posted: {row['posted_at'] or '-'}",
        f"url: {row['url']}",
    ]
    if d:
        lines.append(
            f"decision: {d['decision']} | score: {d.get('score')} | resume: {d.get('resume_id')} "
            f"| company type: {d.get('company_type')} ({d.get('company_type_source')})"
        )
        lines.append(f"reason: {escape(d['reason'])}")
        lines += [f"[yellow]note:[/] {escape(n)}" for n in d.get("notes", [])]
    if row["error"]:
        lines.append(f"[yellow]error:[/] {escape(row['error'])}")
    console.print(Panel("\n".join(lines), title=f"job #{job_id}", expand=False))
    console.print(escape(row["description"] or "(no description yet)"), highlight=False)


# ---------------------------------------------------------------- review dashboard


@app.command()
def dashboard(
    port: Annotated[
        int | None,
        typer.Option(
            min=DASHBOARD_PORT_MIN,
            max=DASHBOARD_PORT_MAX,
            help="Port on 127.0.0.1 (default: dashboard.port, 8501).",
        ),
    ] = None,
) -> None:
    """Open the local review page (approve / reject / change resume). No LLM, no browser."""
    try:
        settings = load_settings()
    except ConfigError as e:
        _fail(str(e))
    if port is None:
        port = settings.dashboard.port
    if port_in_use(port):
        _fail(
            f"port {port} is already in use. Is the dashboard already running? "
            f"Try --port {port + 1}."
        )
    console.print(f"Review dashboard: http://127.0.0.1:{port} (Ctrl+C to stop)")
    try:
        result = subprocess.run(streamlit_command(port), env=streamlit_env(os.environ))
    except KeyboardInterrupt:
        raise typer.Exit(0) from None
    raise typer.Exit(result.returncode)


# ---------------------------------------------------------------- autopilot (experiment)

auto_app = typer.Typer(
    no_args_is_help=True,
    help="Autopilot: public job feeds + company-form filler (experiment).",
)
app.add_typer(auto_app, name="auto")


@auto_app.command("discover")
def auto_discover(
    company: Annotated[
        list[str] | None, typer.Option("--company", "-c", help="Only check these slugs.")
    ] = None,
) -> None:
    """Find which job board (Greenhouse/Lever/Ashby) each candidate company uses.

    Candidates: config/company_candidates.txt. Companies with open jobs in India or remote are
    added to config/companies.yaml.
    """
    settings = load_settings()
    slugs = [c.lower() for c in company] if company else load_candidates(settings.config_dir)
    if not slugs:
        _fail(f"No candidates: add company slugs to {settings.config_dir / CANDIDATES_FILE}")
    console.print(f"Checking {len(slugs)} companies on Greenhouse, Lever and Ashby...")
    with Feeds(delay_s=0.35) as feeds:
        hits = discover(feeds, settings.config_dir, slugs, notify=_plain)
    console.print(f"[bold]{len(hits)} boards with jobs in India/remote[/] -> config/companies.yaml")


@auto_app.command("fetch")
def auto_fetch(
    source: Annotated[
        list[str] | None, typer.Option("--source", "-s", help="Only these sources.")
    ] = None,
    decide: Annotated[bool, typer.Option(help="Run the LLM on new jobs afterwards.")] = False,
) -> None:
    """Read every job feed (company boards + remote boards) and store relevant new jobs."""
    try:
        settings = load_settings()
        companies = load_companies(settings.config_dir)
    except ConfigError as e:
        _fail(str(e))
    with _store(settings) as store:
        console.print("Reading job feeds...")
        with Feeds(delay_s=settings.autopilot.request_delay_s) as feeds:
            try:
                stats = fetch_all(
                    store,
                    feeds,
                    settings.autopilot,
                    companies,
                    only=source,
                    data_dir=settings.data_dir,
                    notify=_plain,
                )
            except KeyboardInterrupt:
                console.print("[yellow]Fetch interrupted (progress is saved).[/]")
                raise typer.Exit(1) from None
        errors = [k for k, v in stats.by_source.items() if v.error]
        console.print(
            f"[bold]Fetch done:[/] {stats.seen} relevant jobs, {stats.new} new"
            + (f", {len(errors)} feeds failed" if errors else "")
        )
        if stats.stopped_at_cap:
            console.print(
                f"[yellow]Stopped at autopilot.max_new_per_run "
                f"({settings.autopilot.max_new_per_run}).[/]"
            )
        if decide:
            _run_decide(store, settings, limit=None)
            _maybe_auto_approve(store, settings)


def _maybe_auto_approve(store: JobStore, settings: Settings) -> None:
    threshold = settings.autopilot.auto_approve_min_score
    if threshold is None:
        console.print("Review the new jobs: jobbot dashboard")
        return
    library = load_library(settings.resumes_dir)
    n = auto_approve(store, threshold, library.ids, notify=_plain)
    console.print(f"Auto-approved {n} company-form jobs with score >= {threshold}.")


@auto_app.command("apply")
def auto_apply(
    limit: Annotated[int | None, typer.Option(min=1, help="Fill at most N forms.")] = None,
    submit: Annotated[
        bool | None,
        typer.Option(
            "--submit/--no-submit",
            help="Click Submit yourself when every required field is filled "
            "(default: autopilot.auto_submit, false).",
        ),
    ] = None,
) -> None:
    """Fill approved Greenhouse / Lever / Ashby applications in a visible Chrome window."""
    try:
        settings = load_settings()
        library = load_library(settings.resumes_dir)
        profile = load_profile()
    except ConfigError as e:
        _fail(str(e))
    browser = settings.browser.model_copy(update={"profile_dir": settings.autopilot.profile_dir})
    bank, questions = _answer_store(settings)
    with _store(settings) as store:
        left = remaining_today(store, settings.autopilot)
        console.print(f"Forms left today: {left} / {settings.autopilot.daily_apply_limit}")
        try:
            with (
                Feeds(delay_s=settings.autopilot.request_delay_s) as feeds,
                open_browser(browser) as (ctx, _),
            ):
                stats = apply_approved(
                    ctx,
                    store,
                    library,
                    profile,
                    settings.autopilot,
                    limit=limit,
                    auto_submit=submit,
                    bank=bank,
                    questions=questions,
                    feeds=feeds,
                    notify=_plain,
                )
        except BrowserError as e:
            _fail(str(e))
        except KeyboardInterrupt:
            console.print("[yellow]Stopped (progress is saved).[/]")
            raise typer.Exit(1) from None
        _export(store, settings)
    console.print(
        f"[bold]Done:[/] {stats.filled} filled, {stats.applied} applied, "
        f"{stats.waiting} waiting for you, {stats.skipped} skipped, "
        f"{stats.closed} closed, {stats.not_eligible} not eligible"
    )
    _questions_hint(bank, questions)


@auto_app.command("loop")
def auto_loop(
    every: Annotated[int, typer.Option(min=10, help="Minutes between cycles.")] = 120,
    min_score: Annotated[
        int | None,
        typer.Option(help="Auto-approve jobs scored >= this (default: autopilot setting)."),
    ] = None,
    submit: Annotated[
        bool | None,
        typer.Option(
            "--submit/--no-submit",
            help="Click Submit on complete forms (default: autopilot.auto_submit).",
        ),
    ] = None,
    cycles: Annotated[int | None, typer.Option(help="Stop after N cycles.")] = None,
) -> None:
    """Run unattended: fetch -> decide -> auto-approve -> fill (and submit) -> sleep -> repeat.

    Incomplete forms and CAPTCHAs are skipped and left approved for you. Stops at the daily
    limit until the next day. Keep the laptop awake; Ctrl+C stops it.
    """
    try:
        settings = load_settings()
        companies = load_companies(settings.config_dir)
        library = load_library(settings.resumes_dir)
        profile = load_profile()
    except ConfigError as e:
        _fail(str(e))
    ap = settings.autopilot
    threshold = min_score if min_score is not None else ap.auto_approve_min_score
    if threshold is None:
        _fail("Set a score for auto-approval: --min-score 75 (or autopilot.auto_approve_min_score)")
    do_submit = ap.auto_submit if submit is None else submit
    browser = settings.browser.model_copy(update={"profile_dir": ap.profile_dir})
    console.print(
        f"[bold]Autopilot loop[/]: every {every} min | auto-approve >= {threshold} | "
        f"submit: {'yes' if do_submit else 'no (fill only)'} | "
        f"daily limit {ap.daily_apply_limit}. Ctrl+C to stop."
    )
    n = 0
    try:
        while cycles is None or n < cycles:
            n += 1
            console.rule(f"cycle {n} - {datetime.now():%Y-%m-%d %H:%M}")
            _stage("cycle", lambda: _one_cycle(settings, companies, library, profile, threshold,
                                               do_submit, browser))  # fmt: skip
            if cycles is not None and n >= cycles:
                break
            console.print(f"sleeping {every} min (next cycle {_after(every)})")
            time.sleep(every * 60)
    except KeyboardInterrupt:
        console.print("[yellow]Autopilot stopped (progress is saved).[/]")


def _stage(name: str, fn: Callable[[], object]) -> object:
    """Run one loop stage. Any error (Ollama down, a locked database, a broken feed, a bad
    settings edit...) is printed and the loop carries on with the next stage / cycle: an
    unattended run must not die while nobody is watching. Ctrl+C still stops it."""
    try:
        return fn()
    except KeyboardInterrupt:
        raise
    except BaseException as e:  # noqa: BLE001 - includes typer.Exit from _fail()
        detail = str(e).splitlines()[0][:200] if str(e) else ""
        console.print(f"[red]{name} failed:[/] {escape(type(e).__name__)} {escape(detail)}")
        return None


def _one_cycle(settings, companies, library, profile, threshold, do_submit, browser) -> None:
    ap = settings.autopilot
    with _store(settings) as store:

        def fetch() -> None:
            with Feeds(delay_s=ap.request_delay_s) as feeds:
                stats = fetch_all(
                    store, feeds, ap, companies, data_dir=settings.data_dir, notify=_plain
                )
            console.print(f"fetched: {stats.seen} relevant, {stats.new} new")

        def approve() -> None:
            n = auto_approve(store, threshold, library.ids, notify=_plain)
            console.print(f"auto-approved: {n}")

        def fill() -> None:
            if remaining_today(store, ap) == 0:
                console.print("daily limit reached; filling resumes tomorrow")
                return
            bank, questions = _answer_store(settings)
            if not retry_rows(store, bank, questions, 1) and not store.approved_for(
                list(FORM_FILL_PLATFORMS), 1, untried_only=True
            ):
                console.print("no new approved company-form jobs")
                _questions_hint(bank, questions)
                return
            with Feeds(delay_s=ap.request_delay_s) as feeds, open_browser(browser) as (ctx, _):
                done = apply_approved(
                    ctx, store, library, profile, ap,
                    auto_submit=do_submit, unattended=True,
                    bank=bank, questions=questions, feeds=feeds, notify=_plain,
                )  # fmt: skip
            console.print(
                f"forms: {done.filled} filled, {done.applied} applied, "
                f"{done.waiting} left for you, {done.skipped} skipped, "
                f"{done.closed} closed, {done.not_eligible} not eligible"
            )
            _questions_hint(bank, questions)

        def sweep() -> None:
            with Feeds(delay_s=ap.request_delay_s) as feeds:
                st = sweep_closed(store, feeds, data_dir=settings.data_dir, notify=_plain)
            console.print(f"closed postings: {st.closed} of {st.checked} checked")

        def alerts() -> None:
            if not (settings.data_dir / GMAIL_TOKEN_FILE).exists():
                return  # Gmail not connected: alert emails are optional
            _read_alerts(store, settings, companies, eml_dir=None)

        _stage("fetch", fetch)
        _stage("alerts", alerts)
        _stage("decide", lambda: _run_decide(store, settings, limit=None))
        _stage("closed postings", sweep)
        _stage("auto-approve", approve)
        _stage("fill", fill)
        _stage("excel", lambda: _export(store, settings))


@auto_app.command("alerts")
def auto_alerts(
    connect: Annotated[
        bool, typer.Option("--connect", help="One-time: allow read-only Gmail access.")
    ] = False,
    eml_dir: Annotated[
        Path | None, typer.Option(help="Read saved .eml files from this folder instead of Gmail.")
    ] = None,
    decide: Annotated[bool, typer.Option(help="Run the LLM on new jobs afterwards.")] = False,
) -> None:
    """Read your LinkedIn / Indeed / Naukri / Wellfound job-alert emails into jobbot.

    Jobs also posted on the company's own Greenhouse / Lever / Ashby board are stored as
    that posting (the form filler can apply); the rest go to the dashboard's Manual list.
    Gmail is read-only and only messages matching autopilot.alerts_query are read.
    """
    try:
        settings = load_settings()
        companies = load_companies(settings.config_dir)
    except ConfigError as e:
        _fail(str(e))
    if connect:
        try:
            gmail_connect(settings.data_dir, notify=_plain)
        except GmailError as e:
            _fail(str(e))
        return
    with _store(settings) as store:
        try:
            _read_alerts(store, settings, companies, eml_dir=eml_dir)
        except GmailError as e:
            _fail(str(e))
        if decide:
            _run_decide(store, settings, limit=None)
            _maybe_auto_approve(store, settings)


def _read_alerts(store: JobStore, settings: Settings, companies, *, eml_dir: Path | None) -> None:
    ap = settings.autopilot
    if eml_dir is not None:
        messages = list(read_eml_dir(eml_dir))
        source = f"{len(messages)} .eml files"
    else:
        with Gmail(settings.data_dir) as gmail:
            messages = list(gmail.messages(ap.alerts_query, ap.alerts_max))
        source = f"{len(messages)} emails matching '{ap.alerts_query}'"
    console.print(f"Reading job alerts: {source}")
    with Feeds(delay_s=ap.request_delay_s) as feeds:
        finder = (
            BoardFinder(feeds, settings.data_dir, companies)
            if ap.alerts_find_company_form
            else None
        )
        stats = ingest(messages, store, Relevance(ap), finder, notify=_plain)
        if finder is not None:
            finder.save()
    console.print(
        f"alerts: {stats.alert_emails} alert emails, {stats.jobs} jobs | "
        f"{stats.on_company_form} on a company form (auto-apply), {stats.manual} to apply by "
        f"hand, {stats.known} already known, {stats.filtered} not relevant"
    )
    for err in stats.errors[:5]:
        console.print(f"[yellow]skipped:[/] {escape(err)}")


@auto_app.command("undo")
def auto_undo(job_id: Annotated[int, typer.Argument(help="Job # from the Excel sheet.")]) -> None:
    """Undo what the autopilot recorded: an "applied" (back to approved) or a skip for a
    closed posting / not eligible (back to the review queue)."""
    settings = load_settings()
    with _store(settings) as store:
        row = store.get(job_id)
        if row is None:
            _fail(f"No job #{job_id}.")
        try:
            if row["status"] == "skipped":
                store.undo_bot_skipped(job_id)
                done = f"Job #{job_id} is back in the review queue."
            else:
                store.undo_bot_applied(job_id)
                done = f"Job #{job_id} is back in the approved list."
        except ReviewError as e:
            _fail(str(e))
        _export(store, settings)
    console.print(done)


@auto_app.command("sweep")
def auto_sweep(
    limit: Annotated[int, typer.Option(min=1, help="Check at most N postings.")] = 500,
) -> None:
    """Move closed postings out of the review queue and the approved list.

    Asks each Greenhouse / Lever / Ashby job's own API whether the posting still exists (no
    browser). Closed ones become `skipped` ("closed: ..."); `jobbot auto undo ID` reverses one.
    A posting seen open is not checked again for a day. `auto loop` does this every cycle.
    """
    settings = load_settings()
    with _store(settings) as store:
        with Feeds(delay_s=settings.autopilot.request_delay_s) as feeds:
            st = sweep_closed(store, feeds, limit=limit, data_dir=settings.data_dir, notify=_plain)
        _export(store, settings)
    console.print(
        f"[bold]{st.closed} closed[/] of {st.checked} checked ({st.unknown} could not be checked)"
    )


@auto_app.command("questions")
def auto_questions(
    answer: Annotated[
        bool, typer.Option("--answer", help="Answer them here, one by one (Enter skips one).")
    ] = False,
) -> None:
    """Company-form questions jobbot could not answer, and how many jobs wait on each.

    Each answer is saved in data/answers.yaml and used for that exact question on every later
    form; the jobs waiting on it are filled again by the next `auto apply` / `auto loop`.
    """
    settings = load_settings()
    bank, log = _answer_store(settings)
    if bank is None:
        _fail(f"Fix or delete {display_path(settings.data_dir / ANSWERS_FILE)} first.")
    open_qs = log.open_questions(bank)
    if not open_qs:
        console.print("No unanswered questions.")
        return
    console.print(f"[bold]{len(open_qs)} question(s)[/] waiting for your answer:")
    for n, q in enumerate(open_qs, 1):
        console.print(f"{n}. {escape(q['question'])}  [dim]({len(q['job_ids'])} job(s))[/]")
        if q["options"]:
            console.print("   options: " + escape(" / ".join(q["options"])))
        if q["did_not_fit"]:
            console.print(
                f"   [yellow]your saved answer did not fit:[/] {escape(q['did_not_fit'])}"
            )
    if not answer:
        console.print(
            "Answer them: jobbot auto questions --answer (or the dashboard's Questions tab)"
        )
        return
    saved = 0
    for q in open_qs:
        console.rule()
        console.print(escape(q["question"]))
        for i, option in enumerate(q["options"], 1):
            console.print(f"  {i}. {escape(option)}")
        prompt = "Your answer (number or text; Enter to skip)" if q["options"] else "Your answer"
        reply = typer.prompt(prompt, default="", show_default=False).strip()
        if not reply:
            continue
        if q["options"]:
            if reply.isdigit() and 1 <= int(reply) <= len(q["options"]):
                reply = q["options"][int(reply) - 1]
            else:
                match = [o for o in q["options"] if o.lower() == reply.lower()]
                if not match:
                    console.print("[yellow]Not one of the options; skipped.[/]")
                    continue
                reply = match[0]
        bank.set(q["question"], reply, q["options"])
        saved += 1
    console.print(
        f"[bold]{saved} answer(s) saved[/] to {display_path(settings.data_dir / ANSWERS_FILE)}. "
        "The next auto apply / auto loop fills the waiting jobs again."
    )


def _answer_store(settings: Settings) -> tuple[AnswerBank | None, QuestionLog]:
    """Your saved form answers and the question log (data/). A broken answers.yaml is reported
    and left out: forms are then filled from profile.yaml only."""
    log = QuestionLog(settings.data_dir / QUESTIONS_FILE)
    try:
        return AnswerBank(settings.data_dir / ANSWERS_FILE), log
    except (ValueError, OSError) as e:
        console.print(f"[yellow]Saved answers not used:[/] {escape(str(e))}")
        return None, log


def _questions_hint(bank: AnswerBank | None, log: QuestionLog) -> None:
    if bank is None:
        return
    waiting = log.open_questions(bank)
    if waiting:
        console.print(
            f"[yellow]{len(waiting)} form question(s) need your answer[/]: "
            "jobbot auto questions --answer (or the dashboard's Questions tab)"
        )


@auto_app.command("export")
def auto_export() -> None:
    """Write data/applications.xlsx: applied jobs, jobs that need you, and a summary."""
    settings = load_settings()
    with _store(settings) as store:
        _export(store, settings)


def _export(store: JobStore, settings: Settings) -> None:
    try:
        path = export_applications(store, settings.data_dir, notify=_plain)
    except OSError as e:
        console.print(f"[yellow]Excel export failed:[/] {escape(str(e))}")
        return
    console.print(f"Excel: {display_path(path)}")


def _after(minutes: int) -> str:
    return f"{datetime.now() + timedelta(minutes=minutes):%H:%M}"


if __name__ == "__main__":
    app()
