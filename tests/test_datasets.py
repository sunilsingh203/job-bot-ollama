"""Open job dataset source (open-apply-jobs): range reads, filtering, one-job API, skip list."""

from __future__ import annotations

import io
import json
from datetime import date, timedelta

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from jobbot.autopilot.datasets import (
    FILE_URL,
    TREE_URL,
    RangeFile,
    SkipList,
    job_from_row,
    openapply,
    snapshot_dates,
    snapshot_files,
)
from jobbot.autopilot.fetch import Relevance, fetch_all
from jobbot.autopilot.sources import Feeds, SourceError
from jobbot.config import AutopilotSettings
from jobbot.db import JobStore

TODAY = date.today()
RECENT = (TODAY - timedelta(days=3)).isoformat()
OLD = (TODAY - timedelta(days=400)).isoformat()
DAY = "2026-12-06"
LEVER_PATH = f"data/date={DAY}/source=lever/part-0.parquet"
WORKDAY_PATH = f"data/date={DAY}/source=workday/part-0.parquet"


def _row(id_, title, locations, *, remote=False, posted=RECENT, desc=None, slug="acme"):
    return {
        "id": id_,
        "source_slug": slug,
        "title": title,
        "apply_url": f"https://example.test/{id_}",
        "description_html": desc,
        "locations": locations,
        "remote": remote,
        "posted_at": posted,
        "salary_min": None,
        "salary_max": None,
        "salary_currency": None,
        "salary_period": None,
    }


def _parquet(rows: list[dict]) -> bytes:
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buf)
    return buf.getvalue()


LEVER_ROWS = [
    _row("lever:acme:in1", "Java Developer", ["Pune, India"]),
    _row("lever:acme:us1", "Java Developer", ["Austin, TX"]),
    _row("lever:acme:sr1", "Senior Java Developer", ["Pune, India"]),
    _row("lever:acme:gone", "Backend Developer", ["Bengaluru, India"]),
    _row("lever:acme:old", "Backend Developer", ["Bengaluru, India"], posted=OLD),
    _row("lever:acme:known", "Backend Developer", ["Bengaluru, India"]),
    _row("greenhouse:x:1", "Java Developer", ["Pune, India"]),  # another system's id
]
WORKDAY_ROWS = [
    _row("workday:bigco:R1", "Software Engineer", ["Hyderabad, India"], desc="<p>Java</p>"),
    _row("workday:bigco:R2", "Software Engineer", ["Hyderabad, India"], desc=None),
]
LEVER_POSTING = {
    "id": "in1",
    "text": "Java Developer",
    "categories": {"location": "Pune"},
    "country": "IN",
    "descriptionPlain": "Spring Boot services.",
    "hostedUrl": "https://jobs.lever.co/acme/in1",
    "createdAt": 1764547200000,
}


class FakeHub:
    """Hugging Face tree API + range-served files + Lever's one-job API."""

    def __init__(self, files: dict[str, bytes], dates=(DAY,), missing=()):
        self.files, self.dates, self.missing = files, dates, set(missing)
        self.lever_calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == TREE_URL:
            return self._json([{"type": "directory", "path": f"data/date={d}"} for d in self.dates])
        if url.startswith(TREE_URL + "/"):
            folder = url.removeprefix(TREE_URL + "/")
            if folder in self.missing:
                return httpx.Response(404)
            entries = [
                {"type": "file", "path": p, "size": len(b)}
                for p, b in self.files.items()
                if p.startswith(f"data/{folder}/")
            ]
            return self._json(entries) if entries else httpx.Response(404)
        if url.startswith(FILE_URL):
            data = self.files[url.removeprefix(FILE_URL)]
            start, end = request.headers["Range"].removeprefix("bytes=").split("-")
            return httpx.Response(206, content=data[int(start) : int(end) + 1])
        if url.startswith("https://api.lever.co/v0/postings/acme/"):
            job_id = url.split("/postings/acme/")[1].split("?")[0]
            self.lever_calls.append(job_id)
            return self._json(LEVER_POSTING) if job_id == "in1" else httpx.Response(404)
        return httpx.Response(404)

    @staticmethod
    def _json(body) -> httpx.Response:
        return httpx.Response(200, content=json.dumps(body).encode())

    def feeds(self) -> Feeds:
        return Feeds(delay_s=0, client=httpx.Client(transport=httpx.MockTransport(self.handler)))


@pytest.fixture
def keep():
    return Relevance(AutopilotSettings())


def _run(hub, keep, platform, *, known=(), skipped=None, max_age=60):
    with hub.feeds() as feeds:
        return list(
            openapply(
                feeds,
                keep,
                platform=platform,
                known=lambda p, k: k in known,
                skipped=skipped if skipped is not None else SkipList(None),
                max_age_days=max_age,
                notify=lambda m: None,
            )
        )


def test_lever_rows_filtered_then_fetched_from_the_company_api(keep):
    hub = FakeHub({LEVER_PATH: _parquet(LEVER_ROWS)})
    skipped = SkipList(None)
    jobs = _run(hub, keep, "lever", known={"acme:known"}, skipped=skipped)
    assert [j.job_key for j in jobs] == ["acme:in1"]
    job = jobs[0]
    assert job.platform == "lever" and job.easy_apply is True
    assert job.company == "Acme"  # slug made readable
    assert "Spring Boot" in job.description  # full text from Lever's own API
    # Only relevant, unknown, recent rows reach the API: not the US, senior, old, known ones.
    assert sorted(hub.lever_calls) == ["gone", "in1"]
    assert "lever:acme:gone" in skipped  # closed posting remembered


def test_skipped_jobs_are_not_fetched_again(keep, tmp_path):
    path = tmp_path / "skipped.json"
    hub = FakeHub({LEVER_PATH: _parquet(LEVER_ROWS)})
    first = SkipList(path)
    _run(hub, keep, "lever", skipped=first)
    first.save()
    hub.lever_calls.clear()
    _run(hub, keep, "lever", skipped=SkipList(path))
    assert "gone" not in hub.lever_calls


def test_skip_list_forgets_old_entries(tmp_path):
    path = tmp_path / "skipped.json"
    path.write_text(json.dumps({"lever:a:1": OLD, "lever:a:2": RECENT}), encoding="utf-8")
    s = SkipList(path)
    assert "lever:a:1" not in s and "lever:a:2" in s


def test_skip_list_keeps_entries_for_skip_days(tmp_path):
    from jobbot.autopilot.datasets import SKIP_DAYS

    today = date(2026, 12, 8)
    path = tmp_path / "skipped.json"
    edge = (today - timedelta(days=SKIP_DAYS)).isoformat()
    past = (today - timedelta(days=SKIP_DAYS + 1)).isoformat()
    path.write_text(json.dumps({"lever:a:1": edge, "lever:a:2": past}), encoding="utf-8")
    s = SkipList(path, today=today)
    assert "lever:a:1" in s and "lever:a:2" not in s


def test_workday_description_comes_from_the_file(keep):
    hub = FakeHub({WORKDAY_PATH: _parquet(WORKDAY_ROWS)})
    skipped = SkipList(None)
    jobs = _run(hub, keep, "workday", skipped=skipped)
    assert [j.job_key for j in jobs] == ["bigco:R1"]
    assert jobs[0].easy_apply is False  # not auto-fillable: goes to the manual list
    assert jobs[0].description == "Java"
    assert "workday:bigco:R2" in skipped  # no description in the snapshot


def test_newest_folder_missing_falls_back_to_the_day_before(keep):
    older = "2026-12-05"
    path = f"data/date={older}/source=lever/part-0.parquet"
    hub = FakeHub(
        {path: _parquet(LEVER_ROWS)},
        dates=(DAY, older),
        missing={f"date={DAY}/source=lever"},
    )
    with hub.feeds() as feeds:
        dates = snapshot_dates(feeds)
        assert dates == [DAY, older]
        day, files = snapshot_files(feeds, "lever", dates)
    assert day == older and files[0][0] == path


def test_range_file_refuses_to_read_too_much():
    data = b"x" * 100
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(206, content=data[:50]))
    )
    f = RangeFile(client, "https://example.test/f", size=100, max_bytes=60)
    assert f.read(50) == data[:50]
    with pytest.raises(SourceError, match="more than"):
        f.read(50)


def test_job_from_row_keeps_the_board_feeds_key():
    job = job_from_row("greenhouse", _row("greenhouse:acme:42", "SDE", [], remote=True))
    assert job is not None and job.job_key == "acme:42" and job.location == "Remote"
    assert job_from_row("lever", _row("greenhouse:acme:42", "SDE", [])) is None


def test_fetch_all_stores_dataset_jobs_and_saves_the_skip_list(tmp_path):
    hub = FakeHub({LEVER_PATH: _parquet(LEVER_ROWS)})
    settings = AutopilotSettings(sources=["openapply"], dataset_platforms=["lever"])
    with JobStore(tmp_path / "jobs.db") as store, hub.feeds() as feeds:
        stats = fetch_all(store, feeds, settings, {}, data_dir=tmp_path, notify=lambda m: None)
        row = store.get_by_key("lever", "acme:in1")
    assert stats.by_source["openapply/lever"].new == 1
    assert row is not None and row["status"] == "new"
    assert "lever:acme:gone" in json.loads((tmp_path / "dataset_skipped.json").read_text())
