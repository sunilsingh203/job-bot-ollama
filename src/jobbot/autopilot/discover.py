"""Find which job board each candidate company uses, and whether it has jobs in India.

One cheap list request per (company, board). Results are merged into config/companies.yaml.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml

from jobbot.autopilot.fetch import COMPANIES_FILE, load_companies
from jobbot.autopilot.sources import Feeds, SourceError

CANDIDATES_FILE = "company_candidates.txt"
INDIA_WORDS = (
    "india", "bengaluru", "bangalore", "hyderabad", "pune", "chennai", "mumbai", "gurugram",
    "gurgaon", "noida", "delhi", "kolkata", "ahmedabad", "kochi", "jaipur", "remote",
)  # fmt: skip


@dataclass
class Hit:
    platform: str
    slug: str
    jobs: int
    india_jobs: int


def _locations(platform: str, data: object) -> list[str]:
    if platform == "greenhouse" and isinstance(data, dict):
        return [str((j.get("location") or {}).get("name") or "") for j in data.get("jobs") or []]
    if platform == "lever" and isinstance(data, list):
        out = []
        for j in data:
            cats = j.get("categories") or {}
            out.append(f"{cats.get('location') or ''} {j.get('country') or ''}")
        return out
    if platform == "ashby" and isinstance(data, dict):
        return [
            f"{j.get('location') or ''} "
            f"{((j.get('address') or {}).get('postalAddress') or {}).get('addressCountry') or ''}"
            for j in data.get("jobs") or []
        ]
    if platform == "keka" and isinstance(data, list):
        return [
            " ".join(
                f"{loc.get('city', '')} {loc.get('countryName', '')}"
                for loc in j.get("jobLocations") or []
            )
            for j in data
            if isinstance(j, dict)
        ]
    return []


_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{slug}",
    "keka": "https://{slug}.keka.com/careers/api/jobs/default/active",
}


def probe(feeds: Feeds, slug: str) -> list[Hit]:
    hits = []
    for platform, url in _URLS.items():
        try:
            data = feeds.json(url.format(slug=slug))
        except SourceError:
            continue
        locs = _locations(platform, data)
        if not locs:
            continue
        india = sum(
            1 for loc in locs if any(w in loc.lower() for w in INDIA_WORDS) or loc.endswith(" IN")
        )
        hits.append(Hit(platform, slug, len(locs), india))
    return hits


def load_candidates(config_dir: Path) -> list[str]:
    path = config_dir / CANDIDATES_FILE
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return list(
        dict.fromkeys(ln.strip().lower() for ln in lines if ln.strip() and not ln.startswith("#"))
    )


def discover(
    feeds: Feeds,
    config_dir: Path,
    slugs: list[str],
    *,
    min_india_jobs: int = 1,
    notify: Callable[[str], None] = print,
) -> list[Hit]:
    found: list[Hit] = []
    for i, slug in enumerate(slugs, 1):
        for hit in probe(feeds, slug):
            notify(
                f"[{i}/{len(slugs)}] {hit.platform}/{slug}: {hit.jobs} jobs, "
                f"{hit.india_jobs} in India/remote"
            )
            if hit.india_jobs >= min_india_jobs:
                found.append(hit)
    companies = load_companies(config_dir)
    for hit in found:
        lst = companies.setdefault(hit.platform, [])
        if hit.slug not in lst:
            lst.append(hit.slug)
    path = config_dir / COMPANIES_FILE
    header = (
        "# Company job boards read by `jobbot auto fetch` (public, keyless APIs).\n"
        "# Slugs come from careers-page URLs: job-boards.greenhouse.io/<slug>,\n"
        "# jobs.lever.co/<slug>, jobs.ashbyhq.com/<slug>, jobs.smartrecruiters.com/<Company>.\n"
        "# `jobbot auto discover` adds companies with open jobs in India.\n"
    )
    body = yaml.safe_dump({k: sorted(v) for k, v in companies.items()}, sort_keys=True)
    path.write_text(header + body, encoding="utf-8")
    return found
