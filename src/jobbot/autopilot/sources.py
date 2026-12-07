"""Job feeds: each fetcher turns one public feed into `Job`s with a plain-text description.

All feeds are documented public APIs or RSS meant for programs to read. Fetchers take a
`keep(job)` pre-filter (title + location) so detail calls are made only for relevant jobs.
Network errors raise `SourceError`; the caller skips that feed and carries on.
"""

from __future__ import annotations

import html
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from datetime import UTC, datetime

import httpx
from bs4 import BeautifulSoup

from jobbot.models import Job

USER_AGENT = "jobbot-personal-job-search/0.1 (single user, low volume)"
TIMEOUT_S = 40.0

Keep = Callable[[Job], bool]

# platform -> True if `jobbot auto apply` can fill its application form.
FORM_FILL_PLATFORMS = {"greenhouse": True, "lever": True, "ashby": True}

# Company-board platforms (need a company slug from config/companies.yaml).
BOARD_PLATFORMS = ("greenhouse", "lever", "ashby", "smartrecruiters", "keka")
# Remote-job feeds (no slug).
FEED_PLATFORMS = ("himalayas", "remotive", "remoteok", "jobicy", "weworkremotely")

WWR_FEEDS = (
    "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
    "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
)
HIMALAYAS_QUERIES = ("software engineer", "java", "backend", "devops", "developer")
JOBICY_TAGS = ("java", "python", "devops", "backend", "software")


class SourceError(RuntimeError):
    """A feed could not be read (HTTP error, timeout, unexpected JSON)."""


_BLOCK_TAGS = [
    "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table",
    "section", "article", "blockquote", "pre", "header", "footer", "dd", "dt",
]  # fmt: skip


def html_to_text(raw: str | None) -> str:
    if not raw:
        return ""
    soup = BeautifulSoup(html.unescape(raw), "html.parser")
    # New lines only at block boundaries, so inline tags (<b>, <a>, <span>) don't split
    # sentences: "As an <b>IT Engineer</b>, you" stays one line.
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(_BLOCK_TAGS):
        block.insert_before("\n")
        block.insert_after("\n")
    text = soup.get_text("")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _iso(value: object) -> str | None:
    """ISO date from an epoch (s or ms) or an ISO-ish string."""
    if value in (None, ""):
        return None
    if isinstance(value, int | float) or (isinstance(value, str) and value.isdigit()):
        n = float(value)
        if n > 1e12:
            n /= 1000
        return datetime.fromtimestamp(n, UTC).date().isoformat()
    return str(value)[:10]


class Feeds:
    """Thin polite HTTP client: one request at a time with a pause between requests."""

    def __init__(self, delay_s: float = 1.0, client: httpx.Client | None = None) -> None:
        self.delay_s = delay_s
        self.client = client or httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_S, follow_redirects=True
        )
        self._last = 0.0
        self._ashby_boards: dict[str, list[dict]] = {}

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Feeds:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _get(self, url: str, **params: object) -> httpx.Response:
        wait = self._last + self.delay_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.client.get(url, params={k: v for k, v in params.items() if v is not None})
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            raise SourceError(f"{url}: {e}") from e
        finally:
            self._last = time.monotonic()
        if r.status_code == 404:
            raise SourceError(f"{url}: not found (404) - check the company slug")
        if r.status_code >= 400:
            raise SourceError(f"{url}: HTTP {r.status_code}")
        return r

    def json(self, url: str, **params: object) -> object:
        r = self._get(url, **params)
        try:
            return r.json()
        except ValueError as e:
            raise SourceError(f"{url}: not JSON") from e

    # ------------------------------------------------------------ company boards

    def greenhouse(self, slug: str, keep: Keep) -> Iterator[Job]:
        data = self.json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", content="true")
        for j in _list(data, "jobs"):
            job = greenhouse_job(j, slug)
            if keep(job):
                yield job

    def lever(self, slug: str, keep: Keep) -> Iterator[Job]:
        data = self.json(f"https://api.lever.co/v0/postings/{slug}", mode="json")
        if not isinstance(data, list):
            raise SourceError(f"lever {slug}: unexpected response")
        for j in data:
            if isinstance(j, dict):
                job = lever_job(j, slug)
                if keep(job):
                    yield job

    def ashby(self, slug: str, keep: Keep) -> Iterator[Job]:
        for j in self._ashby_board(slug):
            if j.get("isListed") is False:
                continue
            job = ashby_job(j, slug)
            if keep(job):
                yield job

    def _ashby_board(self, slug: str) -> list[dict]:
        """An Ashby board's jobs, read once per run (Ashby has no one-job endpoint)."""
        if slug not in self._ashby_boards:
            data = self.json(
                f"https://api.ashbyhq.com/posting-api/job-board/{slug}", includeCompensation="true"
            )
            self._ashby_boards[slug] = _list(data, "jobs")
        return self._ashby_boards[slug]

    def one_job(self, platform: str, slug: str, job_id: str) -> Job | None:
        """One posting, fresh from the company's own public job API (Greenhouse, Lever,
        Ashby). None when the posting is gone: the job is closed."""
        try:
            if platform == "greenhouse":
                j = self.json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{job_id}")
                return greenhouse_job(j, slug) if isinstance(j, dict) and j.get("id") else None
            if platform == "lever":
                j = self.json(f"https://api.lever.co/v0/postings/{slug}/{job_id}", mode="json")
                return lever_job(j, slug) if isinstance(j, dict) and j.get("id") else None
            if platform == "ashby":
                for j in self._ashby_board(slug):
                    if str(j.get("id")) == job_id and j.get("isListed") is not False:
                        return ashby_job(j, slug)
                return None
        except SourceError as e:
            if "(404)" in str(e):
                return None
            raise
        raise ValueError(f"no one-job API for '{platform}'")

    def smartrecruiters(self, company: str, keep: Keep) -> Iterator[Job]:
        base = f"https://api.smartrecruiters.com/v1/companies/{company}/postings"
        offset = 0
        while True:
            data = self.json(base, limit=100, offset=offset)
            items = _list(data, "content")
            for j in items:
                loc = j.get("location") or {}
                job = Job(
                    platform="smartrecruiters",
                    job_key=f"{company}:{j.get('id')}",
                    title=str(j.get("name") or ""),
                    company=str((j.get("company") or {}).get("name") or company),
                    location=", ".join(str(x) for x in (loc.get("city"), loc.get("country")) if x),
                    description="",
                    url=f"https://jobs.smartrecruiters.com/{company}/{j.get('id')}",
                    easy_apply=False,
                    remote=bool(loc.get("remote")),
                    posted_at=_iso(j.get("releasedDate")),
                )
                if str(loc.get("country") or "").lower() == "in":
                    job.location += " (India)"
                if not keep(job):
                    continue
                try:
                    detail = self.json(f"{base}/{j.get('id')}")
                except SourceError:
                    continue  # this posting's detail is gone; the others still count
                sections = ((detail or {}).get("jobAd") or {}).get("sections") or {}
                job.description = "\n\n".join(
                    f"{s.get('title', '')}\n{html_to_text(s.get('text'))}"
                    for s in sections.values()
                    if isinstance(s, dict) and s.get("text")
                ).strip()
                yield job
            offset += len(items)
            total = int((data or {}).get("totalFound") or 0)
            if not items or offset >= total or offset >= 1000:
                break

    def keka(self, tenant: str, keep: Keep) -> Iterator[Job]:
        """Keka Hire careers page JSON (used by many Indian companies)."""
        data = self.json(f"https://{tenant}.keka.com/careers/api/jobs/default/active")
        if not isinstance(data, list):
            raise SourceError(f"keka {tenant}: unexpected response")
        for j in data:
            if not isinstance(j, dict):
                continue
            places = []
            for loc in j.get("jobLocations") or []:
                parts = [loc.get("city"), loc.get("state"), loc.get("countryName")]
                places.append(", ".join(str(x) for x in parts if x))
            text = html_to_text(j.get("description"))
            if j.get("experience"):  # e.g. "7 -12 Years": lets the experience filter see it
                text = f"Experience: {j['experience']}\n\n{text}"
            job = Job(
                platform="keka",
                job_key=f"{tenant}:{j.get('id')}",
                title=str(j.get("title") or ""),
                company=tenant,
                location="; ".join(places),
                description=text,
                url=f"https://{tenant}.keka.com/careers/jobdetails/{j.get('id')}",
                easy_apply=False,
                remote="remote" in " ".join(places).lower(),
                posted_at=_iso(j.get("publishedOn")),
            )
            if keep(job):
                yield job

    # ------------------------------------------------------------ remote boards

    def himalayas(self, keep: Keep) -> Iterator[Job]:
        seen: set[str] = set()
        for q in HIMALAYAS_QUERIES:
            data = self.json("https://himalayas.app/jobs/api/search", q=q, country="IN")
            for j in _list(data, "jobs"):
                guid = str(j.get("guid") or j.get("applicationLink") or "")
                if not guid or guid in seen:
                    continue
                seen.add(guid)
                places = j.get("locationRestrictions") or []
                job = Job(
                    platform="himalayas",
                    job_key=guid.rstrip("/").rsplit("/companies/", 1)[-1],
                    title=str(j.get("title") or ""),
                    company=str(j.get("companyName") or ""),
                    location="Remote - " + (", ".join(places) if places else "Worldwide"),
                    description=html_to_text(j.get("description")),
                    url=guid,
                    easy_apply=False,
                    remote=True,
                    salary=_salary(j.get("minSalary"), j.get("maxSalary"), j.get("currency")),
                    posted_at=_iso(j.get("pubDate")),
                )
                if keep(job):
                    yield job

    def remotive(self, keep: Keep) -> Iterator[Job]:
        data = self.json("https://remotive.com/api/remote-jobs", category="software-dev")
        for j in _list(data, "jobs"):
            job = Job(
                platform="remotive",
                job_key=str(j.get("id")),
                title=str(j.get("title") or ""),
                company=str(j.get("company_name") or ""),
                location="Remote - " + str(j.get("candidate_required_location") or "Worldwide"),
                description=html_to_text(j.get("description")),
                url=j.get("url"),
                easy_apply=False,
                remote=True,
                salary=j.get("salary") or None,
                posted_at=_iso(j.get("publication_date")),
            )
            if keep(job):
                yield job

    def remoteok(self, keep: Keep) -> Iterator[Job]:
        data = self.json("https://remoteok.com/api")
        if not isinstance(data, list):
            raise SourceError("remoteok: unexpected response")
        for j in data[1:]:  # element 0 is the legal notice
            if not isinstance(j, dict) or not j.get("id"):
                continue
            job = Job(
                platform="remoteok",
                job_key=str(j.get("id")),
                title=str(j.get("position") or ""),
                company=str(j.get("company") or ""),
                location="Remote - " + str(j.get("location") or "Worldwide"),
                description=html_to_text(j.get("description")),
                url=j.get("url"),
                easy_apply=False,
                remote=True,
                salary=_salary(j.get("salary_min"), j.get("salary_max"), "USD"),
                posted_at=_iso(j.get("date")),
            )
            if keep(job):
                yield job

    def jobicy(self, keep: Keep) -> Iterator[Job]:
        seen: set[str] = set()
        for tag in JOBICY_TAGS:
            data = self.json("https://jobicy.com/api/v2/remote-jobs", count=50, tag=tag)
            for j in _list(data, "jobs"):
                key = str(j.get("id"))
                if key in seen:
                    continue
                seen.add(key)
                job = Job(
                    platform="jobicy",
                    job_key=key,
                    title=html.unescape(str(j.get("jobTitle") or "")),
                    company=str(j.get("companyName") or ""),
                    location="Remote - " + str(j.get("jobGeo") or "Anywhere"),
                    description=html_to_text(j.get("jobDescription")),
                    url=j.get("url"),
                    easy_apply=False,
                    remote=True,
                    posted_at=_iso(j.get("pubDate")),
                )
                if keep(job):
                    yield job

    def weworkremotely(self, keep: Keep) -> Iterator[Job]:
        for feed in WWR_FEEDS:
            r = self._get(feed)
            try:
                root = ET.fromstring(r.content)
            except ET.ParseError as e:
                raise SourceError(f"{feed}: bad RSS ({e})") from e
            for item in root.iter("item"):
                raw_title = item.findtext("title") or ""
                company, _, title = raw_title.partition(": ")
                link = item.findtext("link") or item.findtext("guid") or ""
                job = Job(
                    platform="weworkremotely",
                    job_key=link.rstrip("/").rsplit("/", 1)[-1],
                    title=title or raw_title,
                    company=company if title else "",
                    location="Remote - " + (item.findtext("region") or "Anywhere"),
                    description=html_to_text(item.findtext("description")),
                    url=link,
                    easy_apply=False,
                    remote=True,
                    posted_at=None,
                )
                if job.job_key and keep(job):
                    yield job


def greenhouse_job(j: dict, slug: str) -> Job:
    """A Greenhouse job-board API job (list item with content, or the one-job response)."""
    job = Job(
        platform="greenhouse",
        job_key=f"{slug}:{j.get('id')}",
        title=str(j.get("title") or ""),
        company=str(j.get("company_name") or slug),
        location=str((j.get("location") or {}).get("name") or ""),
        description=html_to_text(j.get("content")),
        url=j.get("absolute_url"),
        easy_apply=True,
        posted_at=_iso(j.get("first_published") or j.get("updated_at")),
    )
    job.remote = "remote" in job.location.lower()
    return job


def lever_job(j: dict, slug: str) -> Job:
    """A Lever postings API posting."""
    cats = j.get("categories") or {}
    locs = cats.get("allLocations") or [cats.get("location") or ""]
    parts = [j.get("descriptionPlain") or html_to_text(j.get("description"))]
    for section in j.get("lists") or []:
        parts.append(f"{section.get('text', '')}\n{html_to_text(section.get('content'))}")
    parts.append(j.get("additionalPlain") or "")
    job = Job(
        platform="lever",
        job_key=f"{slug}:{j.get('id')}",
        title=str(j.get("text") or ""),
        company=slug,
        location=", ".join(str(x) for x in locs if x),
        description="\n\n".join(p for p in parts if p).strip(),
        url=j.get("hostedUrl"),
        easy_apply=True,
        remote=(j.get("workplaceType") == "remote"),
        posted_at=_iso(j.get("createdAt")),
    )
    country = {"IN": "India"}.get(j.get("country") or "", j.get("country") or "")
    if country and country.lower() not in job.location.lower():
        job.location = f"{job.location} ({country})".strip()
    return job


def ashby_job(j: dict, slug: str) -> Job:
    """An Ashby posting-API job."""
    addr = ((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")
    locs = [j.get("location") or ""] + [
        s.get("location", "") for s in j.get("secondaryLocations") or []
    ]
    location = ", ".join(x for x in locs if x)
    if addr and addr.lower() not in location.lower():
        location = f"{location} ({addr})"
    comp = (j.get("compensation") or {}).get("compensationTierSummary")
    return Job(
        platform="ashby",
        job_key=f"{slug}:{j.get('id')}",
        title=str(j.get("title") or ""),
        company=slug,
        location=location,
        description=j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml")),
        url=j.get("jobUrl"),
        easy_apply=True,
        remote=bool(j.get("isRemote")),
        salary=comp,
        posted_at=_iso(j.get("publishedAt")),
    )


def _list(data: object, key: str) -> list[dict]:
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        raise SourceError(f"unexpected response (no '{key}' list)")
    return [x for x in data[key] if isinstance(x, dict)]


def _salary(lo: object, hi: object, currency: object) -> str | None:
    try:
        low, high = int(float(lo or 0)), int(float(hi or 0))
    except (TypeError, ValueError):
        return None
    if not low and not high:
        return None
    cur = f" {currency}" if currency else ""
    return f"{low:,}-{high:,}{cur}" if low and high and low != high else f"{max(low, high):,}{cur}"
