"""Read every configured feed, keep relevant jobs, store new ones as `new` for `decide`."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jobbot.autopilot.datasets import SKIPPED_FILE, SkipList, openapply, snapshot_dates
from jobbot.autopilot.sources import BOARD_PLATFORMS, FEED_PLATFORMS, Feeds, SourceError
from jobbot.config import AutopilotSettings, ConfigError, read_yaml
from jobbot.db import JobStore, ReviewError
from jobbot.models import Job

COMPANIES_FILE = "companies.yaml"
DATASET_SOURCE = "openapply"  # the open-apply-jobs daily snapshot (datasets.py)
# Remote jobs whose location says one of these are open to someone in India.
_OPEN_REMOTE = re.compile(r"worldwide|anywhere|global|\b(apac|asia|india)\b", re.IGNORECASE)
# ... unless it also names another region without India/APAC ("Anywhere in the US").
_OTHER_REGION = re.compile(
    r"\b(us|usa|u\.s\.?|united states|canada|uk|united kingdom|europe|eu|emea|latam"
    r"|americas|north america|germany|france|spain|brazil|mexico|australia)\b",
    re.IGNORECASE,
)
_INDIA_REGION = re.compile(r"\b(india|apac|asia)\b", re.IGNORECASE)
# Job text that locks a "remote / worldwide" job to another region (feeds' region field is
# not reliable): "must be based in the US", "US-only", "open to candidates in Canada".
_REGION = (
    r"(us|usa|u\.s\.|united states|canada|uk|united kingdom|europe|eu|latam|mexico|turkey"
    r"|brazil|chile|colombia|argentina|germany|poland|australia|north america)"
)
_REGION_LOCK = re.compile(
    rf"(must|need to|required to|should)\s+(be\s+)?(based|located|reside|live|residing)"
    rf"\s+(in|within)\s+(the\s+)?{_REGION}\b"
    rf"|\b{_REGION}[\s-]+only\b"
    rf"|\bonly\s+(open\s+to|accepting|hiring)\b.{{0,40}}\b{_REGION}\b"
    rf"|\b(authori[sz]ed|eligible)\s+to\s+work\s+in\s+(the\s+)?{_REGION}\b"
    r"|\b(top secret|ts\s*/\s*sci|(us|u\.s\.)\s+(security\s+)?clearance|security clearance)\b",
    re.IGNORECASE,
)

Notify = Callable[[str], None]


class Relevance:
    """Title + location pre-filter, from `autopilot` settings. Cheap; runs before storing."""

    def __init__(self, s: AutopilotSettings) -> None:
        self.include = [re.compile(p, re.IGNORECASE) for p in s.title_include]
        self.exclude = [re.compile(p, re.IGNORECASE) for p in s.title_exclude]
        # Whole words only: "india" must not match "Indianapolis" or "Indiana".
        self.places = [
            re.compile(rf"\b{re.escape(p)}\b", re.IGNORECASE) for p in s.locations_include
        ]
        self.remote_ok = s.remote_worldwide_ok

    def title_ok(self, title: str) -> bool:
        if any(p.search(title) for p in self.exclude):
            return False
        return any(p.search(title) for p in self.include)

    def location_ok(self, job: Job) -> bool:
        loc = job.location.lower()
        if any(p.search(loc) for p in self.places):
            return True
        if not (self.remote_ok and (job.remote or loc.startswith("remote"))):
            return False
        where = loc.removeprefix("remote").strip(" -–:,()")
        if not where:
            return True  # plain "Remote"
        if _OTHER_REGION.search(where) and not _INDIA_REGION.search(where):
            return False
        return bool(_OPEN_REMOTE.search(where))

    @staticmethod
    def region_locked(job: Job) -> bool:
        """A remote job whose own text limits it to another region (and never says India)."""
        text = job.description[:20000]
        return bool(_REGION_LOCK.search(text)) and not re.search(r"\bindia\b", text, re.I)

    def __call__(self, job: Job) -> bool:
        if not (self.title_ok(job.title) and self.location_ok(job)):
            return False
        in_india = any(p.search(job.location.lower()) for p in self.places)
        return in_india or not self.region_locked(job)


def load_companies(config_dir: Path) -> dict[str, list[str]]:
    """config/companies.yaml: {greenhouse: [slug, ...], lever: [...], ashby: [...], ...}."""
    path = config_dir / COMPANIES_FILE
    if not path.exists():
        return {}
    data = read_yaml(path)
    out: dict[str, list[str]] = {}
    for platform, slugs in data.items():
        if platform not in BOARD_PLATFORMS:
            known = ", ".join(BOARD_PLATFORMS)
            raise ConfigError(f"{path}: unknown platform '{platform}' ({known})")
        if not isinstance(slugs, list) or not all(isinstance(s, str) for s in slugs):
            raise ConfigError(f"{path}: '{platform}' must be a list of company slugs")
        out[platform] = list(dict.fromkeys(s.strip() for s in slugs if s.strip()))
    return out


@dataclass
class SourceStats:
    seen: int = 0
    new: int = 0
    duplicates: int = 0
    error: str | None = None


@dataclass
class FetchStats:
    by_source: dict[str, SourceStats] = field(default_factory=dict)
    stopped_at_cap: bool = False

    @property
    def new(self) -> int:
        return sum(s.new for s in self.by_source.values())

    @property
    def seen(self) -> int:
        return sum(s.seen for s in self.by_source.values())


def _pretty(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").title()


def store_job(store: JobStore, job: Job) -> str | None:
    """Insert a new job with its description. Returns its status, or None if already known."""
    assert job.platform and job.job_key
    if not job.description.strip():
        return None  # nothing for the LLM to read; not stored (it would sit as `new` forever)
    if store.get_by_key(job.platform, job.job_key) is None and store.same_job_elsewhere(
        job.title, job.company
    ):
        return "duplicate"  # the same job already came in from another feed; not stored
    if not store.upsert_listing(job, snippet=None, search_name=f"auto:{job.platform}"):
        return None
    row = store.get_by_key(job.platform, job.job_key)
    assert row is not None
    try:
        return store.set_description(row["id"], job.description)
    except ReviewError:
        return None


def fetch_all(
    store: JobStore,
    feeds: Feeds,
    settings: AutopilotSettings,
    companies: dict[str, list[str]],
    *,
    only: list[str] | None = None,
    data_dir: Path | None = None,
    notify: Notify = print,
) -> FetchStats:
    keep = Relevance(settings)
    stats = FetchStats()
    sources = [s for s in settings.sources if not only or s in only]
    total_new = 0

    def run(label: str, jobs_iter) -> bool:
        nonlocal total_new
        st = stats.by_source.setdefault(label, SourceStats())
        try:
            for job in jobs_iter:
                st.seen += 1
                status = store_job(store, job)
                if status is None:
                    continue
                if status == "duplicate":
                    st.duplicates += 1
                else:
                    st.new += 1
                    total_new += 1
                if total_new >= settings.max_new_per_run:
                    stats.stopped_at_cap = True
                    return False
        except SourceError as e:
            st.error = str(e)
            notify(f"  {label}: skipped - {e}")
        except Exception as e:  # noqa: BLE001 - a feed changed shape: skip it, keep going
            st.error = f"{type(e).__name__}: {e}"
            notify(f"  {label}: skipped - unexpected data ({st.error[:150]})")
        if st.seen or st.error is None:
            notify(f"  {label}: {st.seen} relevant, {st.new} new")
        return True

    for platform in sources:
        if platform in BOARD_PLATFORMS:
            fetcher = getattr(feeds, platform)
            for slug in companies.get(platform, []):

                def renamed(slug=slug, fetcher=fetcher):
                    for job in fetcher(slug, keep):
                        if job.company == slug:
                            job.company = _pretty(slug)
                        yield job

                if not run(f"{platform}/{slug}", renamed()):
                    return stats
        elif platform in FEED_PLATFORMS:
            if not run(platform, getattr(feeds, platform)(keep)):
                return stats
        elif platform == DATASET_SOURCE:
            if not _run_dataset(store, feeds, settings, keep, run, stats, data_dir, notify):
                return stats
        else:
            notify(f"  unknown source '{platform}' in autopilot.sources; skipped")
    return stats


def _run_dataset(store, feeds, settings, keep, run, stats, data_dir, notify) -> bool:
    """The open-apply-jobs snapshot, one job system at a time. False when the run cap was hit."""
    try:
        dates = snapshot_dates(feeds)
    except SourceError as e:
        stats.by_source[DATASET_SOURCE] = SourceStats(error=str(e))
        notify(f"  {DATASET_SOURCE}: skipped - {e}")
        return True
    skipped = SkipList(data_dir / SKIPPED_FILE if data_dir else None)

    def known(platform: str, key: str) -> bool:
        return store.get_by_key(platform, key) is not None

    try:
        for platform in settings.dataset_platforms:
            jobs = openapply(
                feeds,
                keep,
                platform=platform,
                known=known,
                skipped=skipped,
                dates=dates,
                max_age_days=settings.dataset_max_age_days,
                notify=notify,
            )
            if not run(f"{DATASET_SOURCE}/{platform}", jobs):
                return False
        return True
    finally:
        skipped.save()
