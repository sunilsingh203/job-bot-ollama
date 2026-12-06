"""`jobbot login` flow (ADR-0008, AC-C1..AC-C9). No browser, Chrome or network.

The Playwright window, the `loggedIn` check, Chrome lookup, the process start and the wait are
all replaced by fakes that record what happened in one event list.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from jobbot import cli
from jobbot.browser import BrowserError, ChromeExit, ChromeNotFound
from jobbot.config import BrowserSettings, ConfigError, ScanSettings, Search, Settings
from jobbot.config import load_searches as real_load_searches

BASE = "https://in.indeed.example"
CHROME = Path("C:/fake/Google/Chrome/Application/chrome.exe")


class FakeProc:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def terminate(self) -> None:
        self.calls.append("terminate")

    def kill(self) -> None:
        self.calls.append("kill")


class LoginHarness:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []
        self.checks: list[bool | None] = []  # scripted `loggedIn` results, in order
        self.outcome: ChromeExit | BaseException = ChromeExit.CLOSED
        self.start_error: BaseException | None = None
        self.find_error: BaseException | None = None
        self.commands: list[list[str]] = []
        self.wait_timeouts: list[float] = []
        self.proc = FakeProc()
        self.profile_dir = tmp_path / "profile"
        settings = Settings(
            browser=BrowserSettings(profile_dir=self.profile_dir),
            scan=ScanSettings(base_url=BASE + "/"),
            data_dir=tmp_path / "data",
        )

        monkeypatch.setattr(cli, "console", Console(width=400))
        monkeypatch.setattr(cli, "load_settings", lambda: settings)
        monkeypatch.setattr(cli, "load_searches", lambda d: [Search(name="s1", query="java")])

        @contextmanager
        def fake_open_browser(browser_settings):
            assert browser_settings.profile_dir == self.profile_dir
            self.events.append("open")
            try:
                yield None, object()
            finally:
                self.events.append("close")

        def fake_logged_in(page, probe, base, wait_s):
            assert base == BASE
            self.events.append("check")
            return self.checks.pop(0)

        def fake_find_chrome(browser_settings):
            if self.find_error is not None:
                raise self.find_error
            return CHROME

        def fake_start(command):
            self.events.append("start")
            self.commands.append(command)
            if self.start_error is not None:
                raise self.start_error
            return self.proc

        def fake_wait(proc, timeout_s):
            assert proc is self.proc
            self.events.append("wait")
            self.wait_timeouts.append(timeout_s)
            if isinstance(self.outcome, BaseException):
                raise self.outcome
            return self.outcome

        monkeypatch.setattr(cli, "open_browser", fake_open_browser)
        monkeypatch.setattr(cli, "_indeed_logged_in", fake_logged_in)
        monkeypatch.setattr(cli, "find_chrome", fake_find_chrome)
        monkeypatch.setattr(cli, "start_plain_chrome", fake_start)
        monkeypatch.setattr(cli, "wait_for_chrome_exit", fake_wait)

    def invoke(self, *args: str):
        return CliRunner().invoke(cli.app, ["login", *args])


@pytest.fixture
def login(tmp_path, monkeypatch) -> LoginHarness:
    return LoginHarness(tmp_path, monkeypatch)


def flat(text: str) -> str:
    return " ".join(text.split())


def test_already_signed_in_starts_no_chrome(login):
    login.checks = [True]
    result = login.invoke()
    assert result.exit_code == 0
    assert "Already signed in to Indeed. Nothing to do." in flat(result.output)
    assert login.events == ["open", "check", "close"]
    assert login.commands == []


def test_check_window_closed_before_chrome_starts(login):
    login.checks = [False, True]
    result = login.invoke()
    assert result.exit_code == 0
    assert login.events == ["open", "check", "close", "start", "wait", "open", "check", "close"]
    assert login.commands == [
        [
            str(CHROME),
            f"--user-data-dir={login.profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            f"{BASE}/account/login",
        ]
    ]


def test_instructions_printed(login):
    login.checks = [False, True]
    result = login.invoke("--timeout-min", "7")
    out = flat(result.output)
    assert "Sign in to Indeed in the Chrome window that just opened." in out
    assert "Google or email + one-time code both work." in out
    assert '"Verify you are human" check, solve it in that window' in out
    assert "Close the Chrome window when you're done." in out
    assert "jobbot never sees your password." in out
    assert (
        "If Chrome offers to turn on sync or sign you in to Chrome, choose No thanks "
        "(only sign in to Indeed)."
    ) in out
    assert "Chrome may still run in the background (system tray): quit it there." in out
    assert "Waiting up to 7 minutes..." in out
    assert login.wait_timeouts == [7 * 60]


def test_signed_in_after_chrome_closed(login):
    login.checks = [False, True]
    result = login.invoke()
    assert result.exit_code == 0
    assert "Signed in. The session is saved in browser_profile/." in flat(result.output)
    assert login.wait_timeouts == [10 * 60]


@pytest.mark.parametrize("second", [False, None])
def test_still_signed_out_gives_fallback_hint(login, second):
    login.checks = [False, second]
    result = login.invoke()
    assert result.exit_code == 1
    out = flat(result.output)
    assert (
        "Indeed still reports you as signed out. Run jobbot login again. If Google sign-in "
        "keeps failing, sign in to Indeed with your email and a one-time code instead."
    ) in out
    assert login.events[-1] == "close"


def test_timeout_message_no_second_check(login):
    login.checks = [False]
    login.outcome = ChromeExit.TIMEOUT
    result = login.invoke("--timeout-min", "2.5")
    assert result.exit_code == 1
    assert (
        "Timed out after 2.5 min. Close the Chrome window, then run jobbot login again."
    ) in flat(result.output)
    assert login.events == ["open", "check", "close", "start", "wait"]
    assert login.proc.calls == []


def test_handoff_message_no_second_check(login):
    login.checks = [False]
    login.outcome = ChromeExit.HANDOFF
    result = login.invoke()
    assert result.exit_code == 1
    assert (
        "Chrome exited at once: is a jobbot Chrome window (login or scan) still open? "
        "Close it and run jobbot login again. If a Chrome window did open, sign in there, "
        "close it, then run jobbot login again."
    ) in flat(result.output)
    assert login.events == ["open", "check", "close", "start", "wait"]


def test_chrome_not_found_exits_1(login):
    login.checks = [False]
    login.find_error = ChromeNotFound(
        "Google Chrome not found. Set browser.chrome_path in config/settings.yaml."
    )
    result = login.invoke()
    assert result.exit_code == 1
    assert "Google Chrome not found. Set browser.chrome_path in config/settings.yaml." in flat(
        result.output
    )
    assert "start" not in login.events
    assert "Traceback" not in result.output


def test_start_failure_message_no_traceback(login):
    login.checks = [False]
    login.start_error = BrowserError(r"Could not start Chrome (C:\[x]\chrome.exe): denied")
    result = login.invoke()
    assert result.exit_code == 1
    assert r"Could not start Chrome (C:\[x]\chrome.exe): denied" in flat(result.output)
    assert "wait" not in login.events
    assert "Traceback" not in result.output


def test_ctrl_c_while_waiting_leaves_chrome(login):
    login.checks = [False]
    login.outcome = KeyboardInterrupt()
    result = login.invoke()
    assert result.exit_code == 1
    assert "Stopped. The Chrome window is left open; close it before running jobbot scan." in flat(
        result.output
    )
    assert login.events == ["open", "check", "close", "start", "wait"]
    assert login.proc.calls == []


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf"])
def test_timeout_min_must_be_positive(login, value):
    result = login.invoke("--timeout-min", value)
    assert result.exit_code == 1
    assert "--timeout-min must be above 0." in flat(result.output)
    assert login.events == []


def test_bad_searches_yaml_friendly_error(login, monkeypatch):
    def bad_searches(config_dir):
        raise ConfigError("No searches defined in config/searches.yaml.")

    monkeypatch.setattr(cli, "load_searches", bad_searches)
    result = login.invoke()
    assert result.exit_code == 1
    assert "No searches defined in config/searches.yaml." in flat(result.output)
    assert "Traceback" not in result.output
    assert login.events == []


def test_invalid_search_entry_friendly_error(login, monkeypatch, tmp_path):
    """Review F-3: a schema-invalid search reaches the real `load_searches` -> ConfigError."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "searches.yaml").write_text("searches:\n  - name: x\n", encoding="utf-8")
    monkeypatch.setattr(cli, "load_settings", lambda: Settings(config_dir=config_dir))
    monkeypatch.setattr(cli, "load_searches", real_load_searches)
    result = login.invoke()
    assert result.exit_code == 1
    out = flat(result.output)
    assert "Error: Invalid" in out and "searches.yaml" in out and "query" in out
    assert "[type=missing" in out  # pydantic detail survives Rich (not read as markup)
    assert "Traceback" not in result.output
    assert login.events == []


def test_open_browser_error_after_sign_in(login, monkeypatch):
    """The profile is still in use at the after-check: the existing friendly error, exit 1."""
    login.checks = [False]
    real_open = cli.open_browser
    opened = {"n": 0}

    @contextmanager
    def flaky_open(browser_settings):
        opened["n"] += 1
        if opened["n"] == 2:
            raise BrowserError("Could not start Chrome (chrome). Is another jobbot window open?")
        with real_open(browser_settings) as handle:
            yield handle

    monkeypatch.setattr(cli, "open_browser", flaky_open)
    result = login.invoke()
    assert result.exit_code == 1
    assert "Is another jobbot window open?" in flat(result.output)
    assert "Traceback" not in result.output
