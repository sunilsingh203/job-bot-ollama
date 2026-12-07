"""Find a LinkedIn/Indeed/Naukri job on the company's own ATS board.

Many jobs in alert emails are reposts of a company's Greenhouse / Lever / Ashby posting.
If the same job is on the company's public board, jobbot stores THAT posting (full
description, a form the filler can fill) instead of the alert-email stub. Only the boards'
public read APIs are used; LinkedIn/Indeed are never visited.

Company -> board: first config/companies.yaml (known slugs), then a few slug guesses from
the company name, each checked with one list request per board. Results (found or not) are
cached in data/ats_boards.json for a week so a company is probed once, not every run.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from jobbot.autopilot.sources import Feeds, SourceError
from jobbot.models import Job

CACHE_FILE = "ats_boards.json"
CACHE_TTL_S = 7 * 24 * 3600
FORM_BOARDS = ("greenhouse", "lever", "ashby")
MAX_GUESSES = 3  # slug guesses per company -> at most 9 requests for an unknown company
TITLE_MATCH = 0.86  # similarity needed between the alert title and a board posting title

_SUFFIX = re.compile(
    r"\b(pvt|private|ltd|limited|inc|llc|llp|plc|gmbh|technologies|technology|tech|labs?"
    r"|software|solutions|india|corp|corporation|co|company|group|systems|services|global"
    r"|the|and)\b",
    re.IGNORECASE,
)
_TITLE_NOISE = re.compile(
    r"\(.*?\)|\b(remote|hybrid|onsite|on-site|india|bengaluru|bangalore|hyderabad|pune"
    r"|chennai|mumbai|gurugram|gurgaon|noida|delhi|full[- ]time|urgent|hiring)\b",
    re.IGNORECASE,
)


def norm_company(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", name.lower()).split())


def slug_guesses(company: str) -> list[str]:
    """'Acme Technologies Pvt. Ltd.' -> ['acme', 'acmetechnologies'...]; most likely first."""
    words = norm_company(company).split()
    core = [w for w in words if not _SUFFIX.fullmatch(w)] or words
    guesses = ["".join(core), "-".join(core), core[0] if core else "", "".join(words)]
    out: list[str] = []
    for g in guesses:
        if g and re.fullmatch(r"[a-z0-9-]{2,60}", g) and g not in out:
            out.append(g)
    return out[:MAX_GUESSES]


def norm_title(title: str) -> str:
    t = _TITLE_NOISE.sub(" ", title.lower())
    t = re.sub(r"[^a-z0-9+#]+", " ", t)
    return " ".join(t.split())


def title_score(a: str, b: str) -> float:
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def best_match(postings: list[Job], title: str) -> Job | None:
    scored = sorted(((title_score(title, p.title), p) for p in postings), key=lambda x: -x[0])
    if not scored or scored[0][0] < TITLE_MATCH:
        return None
    top = [p for s, p in scored if s == scored[0][0]]
    india = [p for p in top if re.search(r"\bindia\b|remote", p.location, re.IGNORECASE)]
    return (india or top)[0]


@dataclass
class Board:
    platform: str
    slug: str


class BoardFinder:
    """Company name -> its public ATS board (cached), and the board's postings (per run)."""

    def __init__(self, feeds: Feeds, data_dir: Path, known: dict[str, list[str]]) -> None:
        self.feeds = feeds
        self.path = data_dir / CACHE_FILE
        self.cache: dict[str, dict] = {}
        if self.path.exists():
            try:
                self.cache = json.loads(self.path.read_text(encoding="utf-8"))
            except ValueError:
                self.cache = {}
        self.known = {
            p: set(slugs) for p, slugs in known.items() if p in FORM_BOARDS
        }  # companies.yaml
        self.postings: dict[tuple[str, str], list[Job]] = {}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.cache, indent=0), encoding="utf-8")

    def _list(self, board: Board) -> list[Job]:
        key = (board.platform, board.slug)
        if key not in self.postings:
            fetch = getattr(self.feeds, board.platform)
            self.postings[key] = list(fetch(board.slug, lambda j: True))
        return self.postings[key]

    def board_for(self, company: str) -> Board | None:
        name = norm_company(company)
        if not name:
            return None
        hit = self.cache.get(name)
        if hit and time.time() - hit.get("checked", 0) < CACHE_TTL_S:
            return Board(hit["platform"], hit["slug"]) if hit.get("slug") else None
        guesses = slug_guesses(company)
        for guess in guesses:  # a slug already in companies.yaml needs no probing
            for platform, slugs in self.known.items():
                if guess in slugs:
                    return self._remember(name, Board(platform, guess))
        for guess in guesses:
            for platform in FORM_BOARDS:
                board = Board(platform, guess)
                try:
                    if self._list(board) is not None:
                        return self._remember(name, board)
                except SourceError:
                    continue
        self.cache[name] = {"checked": time.time()}
        return None

    def _remember(self, name: str, board: Board) -> Board:
        self.cache[name] = {"platform": board.platform, "slug": board.slug, "checked": time.time()}
        return board

    def find(self, company: str, title: str) -> Job | None:
        """The company's own posting for this title, or None."""
        board = self.board_for(company)
        if board is None:
            return None
        try:
            postings = self._list(board)
        except SourceError:
            return None
        return best_match(postings, title)
