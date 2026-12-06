"""Plain-Chrome helpers for `jobbot login` (ADR-0008) and the no-hidden-automation guards.

No real Chrome, Playwright browser or process is started.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from jobbot import browser
from jobbot.browser import (
    CHROME_EXE_SUBPATH,
    CHROME_HANDOFF_S,
    BrowserError,
    ChromeExit,
    ChromeNotFound,
    find_chrome,
    plain_chrome_command,
    start_plain_chrome,
    wait_for_chrome_exit,
)
from jobbot.config import PROJECT_ROOT, BrowserSettings

# ---------------------------------------------------------------- fakes


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakeProc:
    """Exits once the fake clock reaches `exit_at` (None = never). Records kill attempts."""

    def __init__(self, clock: FakeClock, exit_at: float | None) -> None:
        self.clock = clock
        self.exit_at = exit_at
        self.calls: list[str] = []

    def poll(self) -> int | None:
        if self.exit_at is not None and self.clock.now >= self.exit_at:
            return 0
        return None

    def terminate(self) -> None:
        self.calls.append("terminate")

    def kill(self) -> None:
        self.calls.append("kill")

    def wait(self, timeout: float | None = None) -> int:
        self.calls.append("wait")
        return 0


def _exe(root: Path) -> Path:
    exe = root / CHROME_EXE_SUBPATH
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")
    return exe


# ---------------------------------------------------------------- find_chrome (AC-C2)


def test_find_chrome_uses_configured_path(tmp_path):
    exe = tmp_path / "my" / "chrome.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    other = _exe(tmp_path / "pf")
    found = find_chrome(BrowserSettings(chrome_path=exe), env={"PROGRAMFILES": str(other)})
    assert found == exe


def test_find_chrome_configured_path_missing_names_key(tmp_path):
    missing = tmp_path / "nope" / "chrome.exe"
    _exe(tmp_path / "pf")
    with pytest.raises(ChromeNotFound) as err:
        find_chrome(
            BrowserSettings(chrome_path=missing), env={"PROGRAMFILES": str(tmp_path / "pf")}
        )
    assert "browser.chrome_path" in str(err.value)
    assert str(missing) in str(err.value)


def test_find_chrome_search_order(tmp_path):
    roots = {
        var: tmp_path / var.replace("(", "_").replace(")", "")
        for var in browser.CHROME_INSTALL_ENV_VARS
    }
    for root in roots.values():
        _exe(root)
    env = {var: str(root) for var, root in roots.items()}
    settings = BrowserSettings()

    assert find_chrome(settings, env=env) == roots["PROGRAMFILES"] / CHROME_EXE_SUBPATH
    (roots["PROGRAMFILES"] / CHROME_EXE_SUBPATH).unlink()
    assert find_chrome(settings, env=env) == roots["PROGRAMFILES(X86)"] / CHROME_EXE_SUBPATH
    (roots["PROGRAMFILES(X86)"] / CHROME_EXE_SUBPATH).unlink()
    assert find_chrome(settings, env=env) == roots["LOCALAPPDATA"] / CHROME_EXE_SUBPATH


def test_find_chrome_search_order_constant():
    assert browser.CHROME_INSTALL_ENV_VARS == ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")


def test_find_chrome_skips_unset_env_vars(tmp_path):
    local = _exe(tmp_path / "local")
    env = {"PROGRAMFILES": "", "LOCALAPPDATA": str(tmp_path / "local")}
    assert find_chrome(BrowserSettings(), env=env) == local


def test_find_chrome_none_found(tmp_path):
    env = {var: str(tmp_path / "empty") for var in browser.CHROME_INSTALL_ENV_VARS}
    with pytest.raises(ChromeNotFound) as err:
        find_chrome(BrowserSettings(), env=env)
    assert str(err.value) == (
        "Google Chrome not found. Set browser.chrome_path in config/settings.yaml."
    )


# ---------------------------------------------------------------- command and start (AC-C3, AC-C9)


def test_plain_chrome_command_exact(tmp_path):
    chrome = tmp_path / "chrome.exe"
    profile = tmp_path / "browser_profile"
    assert plain_chrome_command(chrome, profile, "https://in.indeed.com/account/login") == [
        str(chrome),
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "https://in.indeed.com/account/login",
    ]


def test_start_plain_chrome_no_shell():
    calls: list[tuple[list[str], dict]] = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return "proc"

    command = ["chrome.exe", "--user-data-dir=x", "--no-first-run", "u"]
    assert start_plain_chrome(command, popen=fake_popen) == "proc"

    (args, kwargs) = calls[0]
    assert args == command
    assert "shell" not in kwargs
    assert kwargs["stdin"] == kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def test_start_oserror_becomes_browser_error():
    def fake_popen(args, **kwargs):
        raise FileNotFoundError(2, "The system cannot find the file specified")

    with pytest.raises(BrowserError) as err:
        start_plain_chrome([r"C:\x\chrome.exe", "u"], popen=fake_popen)
    msg = str(err.value)
    assert msg.startswith(r"Could not start Chrome (C:\x\chrome.exe): ")
    assert "\n" not in msg


# ---------------------------------------------------------------- waiting (AC-C5, AC-C7, AC-C8)


def _wait(exit_after: float | None, timeout_s: float = 60.0) -> tuple[ChromeExit, FakeProc]:
    clock = FakeClock()
    exit_at = None if exit_after is None else clock.now + exit_after
    proc = FakeProc(clock, exit_at)
    result = wait_for_chrome_exit(proc, timeout_s, clock=clock, sleep=clock.sleep)
    return result, proc


def test_wait_closed_after_handoff_window():
    result, proc = _wait(30.0)
    assert result is ChromeExit.CLOSED
    assert proc.calls == []


def test_wait_handoff_when_exit_is_quick():
    clock = FakeClock()
    proc = FakeProc(clock, clock.now + 4.9)
    result = wait_for_chrome_exit(
        proc, 60, clock=clock, sleep=lambda s: setattr(clock, "now", clock.now + 4.9)
    )
    assert result is ChromeExit.HANDOFF
    assert CHROME_HANDOFF_S == 5.0


def test_wait_exit_at_exactly_handoff_is_closed():
    clock = FakeClock()
    proc = FakeProc(clock, clock.now + CHROME_HANDOFF_S)
    result = wait_for_chrome_exit(
        proc, 60, clock=clock, sleep=lambda s: setattr(clock, "now", clock.now + CHROME_HANDOFF_S)
    )
    assert result is ChromeExit.CLOSED


def test_wait_immediate_exit_is_handoff():
    result, _ = _wait(0.0)
    assert result is ChromeExit.HANDOFF


def test_wait_timeout_never_kills():
    result, proc = _wait(None, timeout_s=7.0)
    assert result is ChromeExit.TIMEOUT
    assert proc.calls == []


def test_wait_lets_keyboard_interrupt_through():
    clock = FakeClock()
    proc = FakeProc(clock, None)

    def interrupt(_seconds: float) -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        wait_for_chrome_exit(proc, 60, clock=clock, sleep=interrupt)
    assert proc.calls == []


# ---------------------------------------------------------------- guards (AC-C10)


def test_open_browser_launch_args_unchanged(tmp_path, monkeypatch):
    launches: list[tuple[tuple, dict]] = []

    class FakeContext:
        pages: list = ["page"]

        def close(self) -> None:
            pass

    class FakeChromium:
        def launch_persistent_context(self, *args, **kwargs):
            launches.append((args, kwargs))
            return FakeContext()

    class FakePlaywright:
        chromium = FakeChromium()

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            return None

    monkeypatch.setattr(browser, "sync_playwright", FakePlaywright)
    settings = BrowserSettings(profile_dir=tmp_path / "profile", channel="chrome")

    with browser.open_browser(settings) as (_, page):
        assert page == "page"

    assert launches == [
        (
            (str(tmp_path / "profile"),),
            {
                "channel": "chrome",
                "headless": False,
                # Chrome's own security sandbox on (2026-12-06, changes/2026-12-06-cloudflare-wait).
                "chromium_sandbox": True,
                "viewport": {"width": 1366, "height": 900},
            },
        )
    ]


_HIDDEN_AUTOMATION_RE = re.compile(
    r"AutomationControlled|ignore_default_args|remote-debugging|stealth", re.IGNORECASE
)


def test_no_stealth_in_src():
    hits = []
    for path in sorted((PROJECT_ROOT / "src").rglob("*.py")):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if _HIDDEN_AUTOMATION_RE.search(line):
                hits.append(f"{path.relative_to(PROJECT_ROOT)}:{number}: {line.strip()}")
    assert hits == []
