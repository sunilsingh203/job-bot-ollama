"""Turn job-alert emails (LinkedIn, Indeed, Naukri, Wellfound, Glassdoor, Instahyre,
foundit) into jobs.

The emails are the user's own; jobbot never visits those sites (not even to follow a
tracking link). Each alert is a list of job cards whose links carry the site's job id,
sometimes wrapped in redirects (google.com/url?q=..., encoded once or twice). Parsing:

1. HTML: unwrap every link, find the site's job-id pattern, group the links of one job, take
   the title from the link text and company / location from the card's other text lines
   (the largest ancestor that holds no other job's link).
2. If the HTML gives nothing, the plain-text part: blocks separated by blank or dashed lines
   whose last URL is a job link; line 1 = title, line 2 = "Company · Location" or
   "Company - Location".

Indeed sometimes uses opaque tracking links with no job key; then the id is a hash of
title + company + location and the original link is kept. A card that can't be read is
skipped, never guessed; an email with job links but no readable card is reported.

Research notes (2026-12-06): LinkedIn alerts come from jobalerts-noreply@linkedin.com with
links linkedin.com/comm/jobs/view/<id>; Indeed from donotreply@jobalert.indeed.com with
jk=<16 hex>; Naukri links naukri.com/job-listings-<slug>-<12 digits>; the other sites'
formats are unverified until a real email is seen.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlsplit

from bs4 import BeautifulSoup, Tag

from jobbot.models import Job

Notify = Callable[[str], None]


@dataclass(frozen=True)
class Site:
    name: str  # platform name stored in the DB
    sender: re.Pattern[str]  # matched against the From header
    job_link: re.Pattern[str]  # group 1 = the site's job id, searched in unwrapped links
    url: str | None  # clean job URL with {id}; None = keep the matched link itself
    any_link: re.Pattern[str]  # any link to the site (for the "jobs but none read" guard)


def _site(name: str, sender: str, job_link: str, url: str | None, host: str) -> Site:
    return Site(
        name,
        re.compile(sender, re.I),
        re.compile(job_link, re.I),
        url,
        re.compile(host, re.I),
    )


SITES: tuple[Site, ...] = (
    _site(
        "linkedin",
        r"linkedin\.com",
        r"linkedin\.com/(?:comm/)?jobs/view/(?:[\w-]*?-)?(\d{6,})",
        "https://www.linkedin.com/jobs/view/{id}/",
        r"linkedin\.com/(?:comm/)?jobs/view",
    ),
    _site(
        "indeed",
        r"indeed\.|indeedemail\.com|indeedmail\.com",
        r"indeed\.[a-z.]+/[^\s\"'<>]*?[?&](?:jk|vjk)=([0-9a-f]{16})",
        "https://in.indeed.com/viewjob?jk={id}",
        r"indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead/clk|f/a/)|engage\.indeed\.com",
    ),
    _site(
        "naukri",
        r"naukri\.com",
        r"(?:www\.|m\.)?naukri\.com/(job-listings-[\w-]*?-(\d{8,}))(?=[/?#\"'&\s]|$)",
        None,
        r"naukri\.com/job-listings-",
    ),
    _site(
        "wellfound",
        r"wellfound\.com|angel\.co",
        r"(?:wellfound\.com|angel\.co)/(?:company/[\w-]+/)?jobs/(\d{4,})",
        "https://wellfound.com/jobs/{id}",
        r"(?:wellfound\.com|angel\.co)/(?:company/[\w-]+/)?jobs/",
    ),
    _site(
        "glassdoor",
        r"glassdoor\.",
        r"glassdoor\.[a-z.]+/[^\s\"'<>]*?[?&](?:jl|jobListingId)=(\d{6,})",
        "https://www.glassdoor.co.in/job-listing/?jl={id}",
        r"glassdoor\.[a-z.]+/(?:job-listing|partner/joblisting)",
    ),
    _site(
        "instahyre",
        r"instahyre\.com",
        r"instahyre\.com/(job-\d+[\w-]*)",
        "https://www.instahyre.com/{id}/",
        r"instahyre\.com/job-",
    ),
    _site(
        "foundit",
        r"foundit\.in|monsterindia\.com",
        r"foundit\.in/job/([a-z0-9-]+-\d{6,})",
        "https://www.foundit.in/job/{id}",
        r"foundit\.in/job/",
    ),
)

# Senders of these sites that are NOT job alerts (applications you made, messages).
_NOT_ALERTS = re.compile(
    r"jobs-noreply@linkedin\.com|messages-noreply@linkedin\.com|invitations@linkedin\.com"
    r"|security|account",
    re.I,
)
# Query keys whose value may hold the real target of a tracking redirect.
_TARGET_KEYS = {
    "url", "u", "q", "redirect", "redirecturl", "dest", "destination", "target", "link",
    "continue", "next", "r",
}  # fmt: skip

# Link texts that are buttons, not titles.
_BUTTON = re.compile(
    r"^(apply( now)?|easy apply|easily apply|view( job| jobs| all.*| details)?|view$"
    r"|see (all|more).*|save( job)?|unsubscribe|more jobs?|show more|manage alerts?"
    r"|.*job alert.*|\d+ new jobs?.*|search .*|apply on company site)$",
    re.I,
)
_SEPARATORS = re.compile(r"\s+[·•|]\s+|\s+[–—-]\s+")
_WORK_MODE = re.compile(r"\((remote|hybrid|on-?site)\)\s*$", re.I)
_NOTE_LINE = re.compile(
    r"^(easy apply|easily apply|apply now|actively recruiting|promoted|new|be an early applicant"
    r"|this company is actively hiring|apply with resume|\d+ (applicants?|connections?|alumni)"
    r".*|.*\bago\b|just posted|today|hiring multiple.*|urgently hiring|responsive employer"
    r"|view job|save job|.*\bjob alert\b.*|do not share this email.*)$",
    re.I,
)
_SALARY = re.compile(
    r"(₹|\brs\.?\s|\binr\b|\blpa\b|lakh|\$|\busd\b|per (month|year|annum|hour)|/yr|/mo|/hr)", re.I
)
_EXPERIENCE = re.compile(r"^\d+\s*[-–]\s*\d+\s*(yrs?|years)$", re.I)
_URL = re.compile(r"https?://[^\s<>\"')\]]+")


@dataclass
class AlertJob:
    site: str
    job_id: str
    title: str
    link: str  # clean job URL (or the original tracking link when no id could be read)
    company: str = ""
    location: str = ""
    salary: str = ""
    work_mode: str = ""
    lines: list[str] = field(default_factory=list)  # other card text (snippet, markers)

    @property
    def easy_apply(self) -> bool:
        return any(re.search(r"easy apply|easily apply", ln, re.I) for ln in self.lines)

    def stub(self) -> Job:
        """A short job for the manual list: the alert's own facts, nothing invented."""
        where = f"{self.location} ({self.work_mode})" if self.work_mode else self.location
        facts = [self.title, self.company, where, self.salary, *self.lines]
        text = "\n".join(x for x in facts if x)
        text += f"\n\n(From a {self.site} job alert email. Full description not fetched.)"
        return Job(
            platform=self.site,
            job_key=self.job_id,
            title=self.title,
            company=self.company,
            location=where,
            description=text,
            url=self.link,
            salary=self.salary or None,
            easy_apply=False,  # applied by hand on the site (apply assist)
            remote=bool(re.search(r"\bremote\b", where, re.I)),
        )


def site_for(sender: str) -> Site | None:
    if _NOT_ALERTS.search(sender or ""):
        return None
    return next((s for s in SITES if s.sender.search(sender or "")), None)


def unwrap(href: str) -> list[str]:
    """The link plus every URL hidden in it: tracking redirects put the real target in a
    query value (url=, q=, dest=...), often URL-encoded once or twice."""
    out: list[str] = []
    todo = [href]
    while todo and len(out) < 10:
        url = todo.pop().strip()
        if not url or url in out:
            continue
        out.append(url)
        decoded = unquote(url)
        if decoded != url:
            todo.append(decoded)
        try:
            query = urlsplit(url).query
        except ValueError:
            continue
        for key, value in parse_qsl(query, keep_blank_values=False):
            if key.lower() in _TARGET_KEYS or value.startswith(("http://", "https://")):
                if "://" in value or "%2F" in value.upper():
                    todo.append(value)
    return out


def _match(site: Site, href: str) -> tuple[str, str] | None:
    """(job id, clean URL) if this link points at one of the site's jobs."""
    for url in unwrap(href):
        m = site.job_link.search(url)
        if not m:
            continue
        if site.url is None:  # e.g. Naukri: the path itself is the stable link
            return m.group(2), f"https://www.naukri.com/{m.group(1)}"
        return m.group(1), site.url.format(id=m.group(1))
    return None


_EASY = re.compile(r"^(easy apply|easily apply)$", re.I)


def _button_line(line: str) -> bool:
    """A button's text inside a card. "Easy Apply" / "Easily apply" are kept: they are a
    fact about the job (recorded in AlertJob.lines), not noise."""
    return bool(_BUTTON.match(line)) and not _EASY.match(line)


def _clean(text: str) -> str:
    return " ".join(text.split())


def _lines(node: Tag) -> list[str]:
    return [ln for ln in (_clean(x) for x in node.get_text("\n").split("\n")) if ln]


def _card(anchor: Tag, job_id: str, site: Site) -> Tag:
    """The largest ancestor of the job's link that holds no other job's link (and is not
    the whole email)."""
    best = anchor
    node = anchor.parent
    for _ in range(10):
        if not isinstance(node, Tag) or node.name in ("body", "html", "[document]"):
            break
        ids = {m[0] for a in node.find_all("a", href=True) if (m := _match(site, a["href"]))}
        if ids - {job_id} or len(node.get_text(" ")) > 1500:
            break
        best = node
        node = node.parent
    return best


def _hash_id(*parts: str) -> str:
    return "h" + hashlib.sha1("|".join(p.lower() for p in parts).encode()).hexdigest()[:15]


def parse_alert(html: str, sender: str, text: str = "") -> list[AlertJob]:
    """Every job card in one alert email. [] if the sender is not a known job-alert sender."""
    site = site_for(sender)
    if site is None:
        return []
    jobs = _parse_html(site, html) if html else []
    if not jobs and text:
        jobs = _parse_text(site, text)
    return jobs


def has_job_links(sender: str, html: str, text: str = "") -> bool:
    """Does this email link to the site's jobs at all? (guard: links but nothing parsed)"""
    site = site_for(sender)
    return bool(site and (site.any_link.search(html or "") or site.any_link.search(text or "")))


def _parse_html(site: Site, html: str) -> list[AlertJob]:
    soup = BeautifulSoup(html, "html.parser")
    groups: dict[str, tuple[str, list[Tag]]] = {}
    opaque: list[Tag] = []
    for a in soup.find_all("a", href=True):
        hit = _match(site, a["href"])
        if hit:
            job_id, link = hit
            groups.setdefault(job_id, (link, []))[1].append(a)
        elif site.any_link.search(a["href"]) and not _BUTTON.match(_clean(a.get_text(" "))):
            opaque.append(a)  # e.g. Indeed engage.indeed.com/f/a/... with no job key
    jobs: list[AlertJob] = []
    for job_id, (link, anchors) in groups.items():
        job = _from_card(site, job_id, link, anchors)
        if job:
            jobs.append(job)
    for a in opaque:
        title = _clean(a.get_text(" "))
        if not title or len(title) > 160:
            continue
        card = _card(a, "", site)
        job = AlertJob(site.name, "", title, a["href"].strip())
        _fill_from_lines(job, [ln for ln in _lines(card) if ln != title])
        job.job_id = _hash_id(job.title, job.company, job.location)
        if all(j.job_id != job.job_id for j in jobs):
            jobs.append(job)
    return jobs


def _from_card(site: Site, job_id: str, link: str, anchors: list[Tag]) -> AlertJob | None:
    texts = [_clean(a.get_text(" ")) for a in anchors]
    titles = [t for t in texts if t and not _BUTTON.match(t) and len(t) <= 160]
    if not titles:
        return None
    title = max(titles, key=len)
    card = _card(anchors[0], job_id, site)
    rest = [ln for ln in _lines(card) if ln != title and not _button_line(ln)]
    job = AlertJob(site.name, job_id, title, link)
    _fill_from_lines(job, rest)
    return job


def _parse_text(site: Site, text: str) -> list[AlertJob]:
    blocks = re.split(r"\n\s*(?:-{6,}|={6,})?\s*\n", text.replace("\r\n", "\n"))
    jobs: list[AlertJob] = []
    seen: set[str] = set()
    for block in blocks:
        lines = [_clean(ln) for ln in block.split("\n") if _clean(ln)]
        urls = [u for ln in lines for u in _URL.findall(ln)]
        hit = next((h for u in urls if (h := _match(site, u))), None)
        if hit is None or hit[0] in seen:
            continue
        words = [
            ln
            for ln in lines
            if not _URL.search(ln)
            and not _button_line(ln)
            and not ln.lower().startswith("view job")
        ]
        if not words:
            continue
        job = AlertJob(site.name, hit[0], words[0], hit[1])
        _fill_from_lines(job, words[1:])
        seen.add(hit[0])
        jobs.append(job)
    return jobs


def _fill_from_lines(job: AlertJob, lines: Iterable[str]) -> None:
    """Card text after the title: 'Company · Location (Hybrid)' or 'Company - Location',
    or company and location on separate lines; then salary / notes."""
    facts: list[str] = []
    for ln in lines:
        if _SALARY.search(ln) and not job.salary and len(ln) < 60:
            job.salary = ln
            continue
        if _NOTE_LINE.match(ln) or _EXPERIENCE.match(ln) or len(ln) > 120:
            if len(ln) <= 300:
                job.lines.append(ln)
            continue
        facts.extend(p.strip() for p in _SEPARATORS.split(ln) if p.strip())
    if facts:
        job.company = facts[0]
    if len(facts) > 1:
        loc = facts[1]
        mode = _WORK_MODE.search(loc)
        if mode:
            job.work_mode = mode.group(1).title()
            loc = loc[: mode.start()].strip()
        job.location = loc
    job.lines.extend(facts[2:6])


# ---------------------------------------------------------------- ingest


@dataclass
class IngestStats:
    emails: int = 0
    alert_emails: int = 0
    jobs: int = 0  # job cards found
    known: int = 0  # already in the database
    filtered: int = 0  # title / location not relevant
    on_company_form: int = 0  # matched to the company's own Greenhouse/Lever/Ashby posting
    manual: int = 0  # stored as an alert stub (apply yourself on the site)
    errors: list[str] = field(default_factory=list)


def ingest(messages, store, relevance, finder=None, notify: Notify = print) -> IngestStats:
    """Store the jobs of these alert emails. `finder` (resolve.BoardFinder) is optional."""
    from jobbot.autopilot.fetch import store_job

    stats = IngestStats()
    for msg in messages:
        stats.emails += 1
        try:
            found = parse_alert(msg.html, msg.sender, msg.text)
        except Exception as e:  # noqa: BLE001 - one odd email must not stop the rest
            stats.errors.append(f"{msg.subject[:60]}: {type(e).__name__}")
            continue
        if found:
            stats.alert_emails += 1
        elif has_job_links(msg.sender, msg.html, msg.text):
            # The email links to jobs but no card could be read: the template changed.
            stats.errors.append(f"could not read the jobs in '{msg.subject[:60]}' ({msg.sender})")
        for aj in found:
            stats.jobs += 1
            if store.get_by_key(aj.site, aj.job_id) is not None:
                stats.known += 1
                continue
            stub = aj.stub()
            if not relevance.title_ok(aj.title):
                stats.filtered += 1
                _remember(store, stub, "filtered_out", "title not relevant (autopilot filter)")
                continue
            match = None
            if finder is not None and aj.company:
                try:
                    match = finder.find(aj.company, aj.title)
                except Exception as e:  # noqa: BLE001 - a board lookup error: fall back to stub
                    stats.errors.append(f"{aj.company}: {type(e).__name__}")
            if match is not None and relevance(match):
                status = store_job(store, match)
                stats.on_company_form += 1
                note = f"same job on {match.platform} ({match.job_key})"
                _remember(store, stub, "duplicate", note)
                notify(
                    f"  {aj.site}: {aj.title} @ {aj.company} -> {match.platform} form ({status})"
                )
                continue
            if not relevance.location_ok(stub) and aj.location:
                stats.filtered += 1
                _remember(store, stub, "filtered_out", "location not relevant (autopilot filter)")
                continue
            if store_job(store, stub) == "new":
                stats.manual += 1
    return stats


def _remember(store, stub: Job, status: str, why: str) -> None:
    """Store the alert job with a final status so it is not processed again next time."""
    if store.upsert_listing(stub, snippet=None, search_name=f"alert:{stub.platform}"):
        row = store.get_by_key(stub.platform, stub.job_key)
        store.close_unreviewed(row["id"], status, why)
