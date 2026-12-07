"""Open job datasets: one small download a day instead of visiting thousands of job boards.

`open-apply-jobs` (Hugging Face, MIT licence, refreshed daily) is a snapshot of the public job
boards of tens of thousands of companies on Greenhouse, Lever, Ashby, Workday, SmartRecruiters,
Rippling and Gem. Source name in settings: `openapply`. jobbot:

1. finds the newest daily snapshot;
2. reads only the small columns (title, locations, link) of each file with HTTP range requests
   (a few MB instead of 15-155 MB) and keeps the rows that pass the title + location filter
   and are not in the database yet;
3. gets each kept job's full text:
   - Greenhouse / Lever / Ashby: from the company's own public job API, one request per job.
     This also shows the job is still open: a posting that is gone is skipped.
   - the others: from the snapshot file's description column (their files are small).

Jobs are stored under their own platform (greenhouse, lever, ...) with the same job key the
board feeds use, so a job never comes in twice. Jobs looked at and not kept are remembered in
`data/dataset_skipped.json` for `SKIP_DAYS`, so they are not fetched again every day.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

import httpx
import pyarrow.parquet as pq

from jobbot.autopilot.sources import FORM_FILL_PLATFORMS, Feeds, SourceError, html_to_text
from jobbot.models import Job

DATASET = "edwarddgao/open-apply-jobs"
TREE_URL = f"https://huggingface.co/api/datasets/{DATASET}/tree/main/data"
FILE_URL = f"https://huggingface.co/datasets/{DATASET}/resolve/main/"
DATASET_PLATFORMS = (
    "greenhouse",
    "lever",
    "ashby",
    "workday",
    "smartrecruiters",
    "rippling",
    "gem",
)
# Job systems whose full posting is fetched from the company's own API (also a "still open"
# check). The others take the description from the snapshot file.
ONE_JOB_API = ("greenhouse", "lever", "ashby")
SMALL_FILE_BYTES = 40_000_000  # read descriptions from the file only up to this file size
MAX_READ_BYTES = 80_000_000  # never read more than this from one file
SKIPPED_FILE = "dataset_skipped.json"
SKIP_DAYS = 45

_SLIM_COLUMNS = (
    "id", "source_slug", "title", "apply_url", "locations", "remote", "posted_at",
    "salary_min", "salary_max", "salary_currency", "salary_period",
)  # fmt: skip
_DATE_DIR = re.compile(r"date=(\d{4}-\d{2}-\d{2})$")

Notify = Callable[[str], None]
Known = Callable[[str, str], bool]  # (platform, job_key) -> already in the database


class Filter(Protocol):
    """The title + location filter (`fetch.Relevance`)."""

    def title_ok(self, title: str) -> bool: ...
    def location_ok(self, job: Job) -> bool: ...
    def __call__(self, job: Job) -> bool: ...


class RangeFile(io.RawIOBase):
    """A remote file read with HTTP range requests, for pyarrow: it reads the footer, then
    only the column chunks asked for. Refuses to read more than `max_bytes` in total."""

    def __init__(
        self, client: httpx.Client, url: str, size: int, max_bytes: int = MAX_READ_BYTES
    ) -> None:
        super().__init__()
        self.client, self.url, self.size, self.max_bytes = client, url, size, max_bytes
        self.pos = 0
        self.fetched = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self.pos, io.SEEK_END: self.size}[whence]
        self.pos = max(0, base + offset)
        return self.pos

    def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            n = self.size - self.pos
        end = min(self.pos + n, self.size)
        if end <= self.pos:
            return b""
        if self.fetched + (end - self.pos) > self.max_bytes:
            raise SourceError(f"{self.url}: would read more than {self.max_bytes // 1_000_000} MB")
        try:
            r = self.client.get(self.url, headers={"Range": f"bytes={self.pos}-{end - 1}"})
        except httpx.HTTPError as e:
            raise SourceError(f"{self.url}: {e}") from e
        if r.status_code != 206:
            raise SourceError(f"{self.url}: range request answered HTTP {r.status_code}")
        data = r.content[: end - self.pos]
        self.pos += len(data)
        self.fetched += len(data)
        return data

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)


class SkipList:
    """Jobs looked at and not kept (closed, region-locked, no description): {key: date}."""

    def __init__(self, path: Path | None, today: date | None = None) -> None:
        self.path = path
        self.today = today or date.today()
        self.items: dict[str, str] = {}
        if path and path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            oldest = (self.today - timedelta(days=SKIP_DAYS)).isoformat()
            if isinstance(raw, dict):
                self.items = {
                    str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v >= oldest
                }

    def __contains__(self, key: str) -> bool:
        return key in self.items

    def add(self, key: str) -> None:
        self.items[key] = self.today.isoformat()

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, indent=0, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)


def _tree(feeds: Feeds, url: str) -> list[dict]:
    data = feeds.json(url)
    if not isinstance(data, list):
        raise SourceError(f"{url}: unexpected listing")
    return [x for x in data if isinstance(x, dict)]


def snapshot_dates(feeds: Feeds) -> list[str]:
    """Daily snapshot dates, newest first."""
    dates = []
    for entry in _tree(feeds, TREE_URL):
        m = _DATE_DIR.search(str(entry.get("path") or ""))
        if entry.get("type") == "directory" and m:
            dates.append(m.group(1))
    if not dates:
        raise SourceError("open-apply-jobs: no daily snapshot found")
    return sorted(dates, reverse=True)


def snapshot_files(
    feeds: Feeds, platform: str, dates: list[str]
) -> tuple[str, list[tuple[str, int]]]:
    """The newest snapshot of one job system: (date, [(path, size), ...]). Falls back to the
    day before when today's folder is missing (the daily upload may still be running)."""
    last_error: SourceError | None = None
    for day in dates[:2]:
        try:
            entries = _tree(feeds, f"{TREE_URL}/date={day}/source={platform}")
        except SourceError as e:
            last_error = e
            continue
        files = []
        for e in entries:
            path = str(e.get("path") or "")
            if e.get("type") == "file" and path.endswith(".parquet"):
                size = e.get("size") or (e.get("lfs") or {}).get("size") or 0
                files.append((path, int(size)))
        if files:
            return day, files
    raise last_error or SourceError(f"open-apply-jobs: no {platform} files")


def job_from_row(platform: str, row: dict) -> Job | None:
    """A dataset row as a Job with no description yet. None if the id is not this system's."""
    rid = str(row.get("id") or "")
    if not rid.startswith(f"{platform}:"):
        return None
    key = rid.removeprefix(f"{platform}:")  # "{slug}:{native id}": the board feeds' key too
    slug = str(row.get("source_slug") or key.split(":", 1)[0])
    places = [str(x).strip() for x in (row.get("locations") or []) if x and str(x).strip()]
    location = "; ".join(dict.fromkeys(places))
    remote = bool(row.get("remote")) or "remote" in location.lower()
    if remote and not location:
        location = "Remote"
    posted = row.get("posted_at")
    return Job(
        platform=platform,
        job_key=key,
        title=" ".join(str(row.get("title") or "").split()),
        company=_pretty(slug),
        location=location,
        description="",
        url=row.get("apply_url") or None,
        easy_apply=platform in FORM_FILL_PLATFORMS,
        remote=remote,
        salary=_salary(row),
        posted_at=str(posted)[:10] if posted else None,
    )


def _pretty(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def _salary(row: dict) -> str | None:
    lo, hi = row.get("salary_min"), row.get("salary_max")
    if not lo and not hi:
        return None
    cur = row.get("salary_currency") or ""
    per = f" per {str(row['salary_period']).lower()}" if row.get("salary_period") else ""
    nums = [f"{float(x):,.0f}" for x in (lo, hi) if x]
    return f"{cur} {'-'.join(dict.fromkeys(nums))}{per}".strip()


def _full_posting(feeds: Feeds, job: Job) -> Job | None:
    """The job fresh from the company's own API; None if the posting is gone."""
    assert job.platform and job.job_key
    slug, _, native_id = job.job_key.partition(":")
    fresh = feeds.one_job(job.platform, slug, native_id)
    if fresh is None:
        return None
    if fresh.company == slug:
        fresh.company = _pretty(slug)
    if not fresh.location:
        fresh.location, fresh.remote = job.location, job.remote
    fresh.salary = fresh.salary or job.salary
    return fresh


def openapply(
    feeds: Feeds,
    keep: Filter,
    *,
    platform: str,
    known: Known,
    skipped: SkipList,
    dates: list[str] | None = None,
    max_age_days: int | None = None,
    notify: Notify = print,
) -> Iterator[Job]:
    """New relevant jobs of one job system from the newest open-apply-jobs snapshot."""
    if platform not in DATASET_PLATFORMS:
        have = ", ".join(DATASET_PLATFORMS)
        raise SourceError(f"open-apply-jobs has no '{platform}' (it has {have})")
    dates = dates or snapshot_dates(feeds)
    day, files = snapshot_files(feeds, platform, dates)
    # Postings older than this are skipped: evergreen ads and ghost jobs rarely answer.
    oldest = (date.today() - timedelta(days=max_age_days)).isoformat() if max_age_days else None
    for path, size in files:
        yield from _read_file(
            feeds, platform, FILE_URL + path, size, keep, known, skipped, oldest, notify
        )
    notify(f"    (snapshot of {day})")


def _read_file(
    feeds: Feeds,
    platform: str,
    url: str,
    size: int,
    keep: Filter,
    known: Known,
    skipped: SkipList,
    oldest: str | None,
    notify: Notify,
) -> Iterator[Job]:
    source = RangeFile(feeds.client, url, size)
    pf = pq.ParquetFile(source)
    names = set(pf.schema_arrow.names)
    columns = [c for c in _SLIM_COLUMNS if c in names]
    if "id" not in names or "title" not in names:
        raise SourceError(f"{url}: unexpected columns")
    from_file = (
        platform not in ONE_JOB_API and "description_html" in names and size <= SMALL_FILE_BYTES
    )
    for group in range(pf.num_row_groups):
        rows = pf.read_row_group(group, columns=columns).to_pylist()
        hits: list[tuple[int, Job]] = []
        for i, row in enumerate(rows):
            job = job_from_row(platform, row)
            if job is None or not job.title or not job.job_key:
                continue
            skip_key = f"{platform}:{job.job_key}"
            if skip_key in skipped or known(platform, job.job_key):
                continue
            if oldest and job.posted_at and job.posted_at < oldest:
                continue
            if keep.title_ok(job.title) and keep.location_ok(job):
                hits.append((i, job))
        if not hits:
            continue
        descriptions = None
        if from_file:
            descriptions = pf.read_row_group(group, columns=["description_html"]).column(0)
        for i, job in hits:
            skip_key = f"{platform}:{job.job_key}"
            if platform in ONE_JOB_API:
                try:
                    full = _full_posting(feeds, job)
                except SourceError as e:  # network trouble: try again on the next run
                    notify(f"    {job.title} @ {job.company}: {e}")
                    continue
            else:
                if descriptions is not None:
                    job.description = html_to_text(descriptions[i].as_py())
                full = job
            if full is None or not full.description.strip() or not keep(full):
                skipped.add(skip_key)  # closed, no text, or locked to another region
                continue
            yield full
