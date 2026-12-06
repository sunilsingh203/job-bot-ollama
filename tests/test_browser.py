"""browser.py: the wait-for-human countdown and the Chrome launch options (no real browser)."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from jobbot import browser
from jobbot.browser import HumanActionTimeout, open_browser, wait_for_human
from jobbot.config import BrowserSettings


class Clock:
    """A fake clock: `sleep` moves `monotonic` forward instead of waiting."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class StillBlockedPage:
    """A page whose check never clears; it only counts what the waiter did."""

    def __init__(self, clear_at: float | None = None, clock: Clock | None = None) -> None:
        self.clear_at = clear_at
        self.clock = clock
        self.polls = 0

    def bring_to_front(self) -> None:
        pass

    def is_closed(self) -> bool:
        self.polls += 1
        return False

    def blocked(self, _page: object) -> bool:
        return self.clear_at is None or self.clock.now < self.clear_at


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(browser.time, "monotonic", c.monotonic)
    monkeypatch.setattr(browser.time, "sleep", c.sleep)
    return c


def test_wait_prints_time_left_every_30s_until_timeout(clock):
    page = StillBlockedPage()
    lines: list[str] = []
    with pytest.raises(HumanActionTimeout, match="Still blocked after 100s"):
        wait_for_human(page, page.blocked, ">>> check", 100, lines.append)

    assert lines == [
        ">>> check",
        "  waiting up to 1:40 - close the Chrome window to stop",
        "  still waiting: 1:10 left",
        "  still waiting: 0:40 left",
        "  still waiting: 0:10 left",
    ]
    assert page.polls == 100 // browser.WAIT_POLL_S


def test_wait_that_clears_prints_no_reminder_after_it(clock):
    page = StillBlockedPage(clear_at=clock.now + 45, clock=clock)
    lines: list[str] = []
    assert wait_for_human(page, page.blocked, ">>> check", 300, lines.append) is True
    assert lines == [
        ">>> check",
        "  waiting up to 5:00 - close the Chrome window to stop",
        "  still waiting: 4:30 left",
        "Thanks - continuing.",
    ]


def test_no_wait_and_no_lines_when_not_blocked(clock):
    page = StillBlockedPage()
    lines: list[str] = []
    assert wait_for_human(page, lambda _p: False, ">>> check", 300, lines.append) is False
    assert lines == [] and page.polls == 0


def test_open_browser_keeps_chrome_sandbox_on_and_window_visible(monkeypatch, tmp_path):
    seen: dict[str, object] = {}

    class FakeContext:
        pages: list[object] = ["page"]

        def close(self) -> None:
            seen["closed"] = True

    class FakeChromium:
        def launch_persistent_context(self, user_data_dir: str, **kwargs: object) -> FakeContext:
            seen["dir"] = user_data_dir
            seen.update(kwargs)
            return FakeContext()

    class FakePlaywright:
        chromium = FakeChromium()

    @contextmanager
    def fake_sync_playwright():
        yield FakePlaywright()

    monkeypatch.setattr(browser, "sync_playwright", fake_sync_playwright)
    settings = BrowserSettings(profile_dir=tmp_path / "bp")

    with open_browser(settings) as (_ctx, page):
        assert page == "page"

    assert seen["chromium_sandbox"] is True  # no --no-sandbox flag
    assert seen["headless"] is False
    assert seen["channel"] == settings.channel
    assert "args" not in seen and "ignore_default_args" not in seen
    assert seen["closed"] is True
