"""`jobbot dashboard`: local-only launch, no telemetry, no LLM/browser imports (AC-14, 15, 17)."""

from __future__ import annotations

import socket
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from rich.console import Console
from typer.testing import CliRunner

from jobbot import cli
from jobbot.config import DashboardSettings, Settings
from jobbot.dashboard import launch
from jobbot.dashboard.launch import APP_PATH, port_in_use, streamlit_command, streamlit_env

DASHBOARD_DIR = Path(launch.__file__).parent


def _flag(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def test_command_binds_localhost_and_disables_stats():
    command = streamlit_command(8765)
    assert command[:5] == [sys.executable, "-m", "streamlit", "run", str(APP_PATH)]
    assert _flag(command, "--server.address") == "127.0.0.1"
    assert _flag(command, "--server.port") == "8765"
    assert _flag(command, "--browser.gatherUsageStats") == "false"
    assert _flag(command, "--server.headless") == "true"
    assert _flag(command, "--client.toolbarMode") == "minimal"
    assert APP_PATH.name == "app.py" and APP_PATH.exists()


def test_env_disables_stats():
    base = {"PATH": "x", "STREAMLIT_BROWSER_GATHER_USAGE_STATS": "true"}
    env = streamlit_env(base)
    assert env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] == "false"
    assert env["STREAMLIT_SERVER_ADDRESS"] == "127.0.0.1"
    assert env["PATH"] == "x"
    assert base["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] == "true"  # input not changed


def test_port_in_use_detects_a_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))  # a free port picked by the OS, on loopback only
        sock.listen()
        port = sock.getsockname()[1]
        assert port_in_use(port)
    assert not port_in_use(port)


def test_dashboard_settings_bounds():
    assert DashboardSettings().port == 8501 and DashboardSettings().list_limit == 200
    assert Settings().dashboard.port == 8501
    for bad in ({"port": 80}, {"port": 70000}, {"list_limit": 0}):
        with pytest.raises(ValidationError):
            DashboardSettings.model_validate(bad)


# ------------------------------------------------------------------ CLI


@pytest.fixture
def dashboard_cli(tmp_path, monkeypatch):
    runs: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(cli, "console", Console(width=400))
    monkeypatch.setattr(
        cli,
        "load_settings",
        lambda: Settings(data_dir=tmp_path / "data", dashboard=DashboardSettings(port=8600)),
    )
    monkeypatch.setattr(cli, "port_in_use", lambda port: port == 8700)

    def fake_run(command, env):
        runs.append((command, env))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return runs


def test_cli_dashboard_runs_streamlit_with_port(dashboard_cli):
    result = CliRunner().invoke(cli.app, ["dashboard"])
    assert result.exit_code == 0, result.output
    assert "Review dashboard: http://127.0.0.1:8600" in result.output
    [(command, env)] = dashboard_cli
    assert _flag(command, "--server.port") == "8600"  # from dashboard.port
    assert _flag(command, "--server.address") == "127.0.0.1"
    assert env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] == "false"

    result = CliRunner().invoke(cli.app, ["dashboard", "--port", "8650"])
    assert result.exit_code == 0
    assert _flag(dashboard_cli[-1][0], "--server.port") == "8650"


def test_cli_dashboard_port_in_use(dashboard_cli):
    result = CliRunner().invoke(cli.app, ["dashboard", "--port", "8700"])
    assert result.exit_code == 1
    assert "port 8700 is already in use" in result.output
    assert "Try --port 8701" in result.output
    assert dashboard_cli == []  # Streamlit not started


@pytest.mark.parametrize("port", ["0", "80", "1023", "65536"])
def test_cli_dashboard_port_out_of_range(dashboard_cli, port):
    """Review F-7: --port has the same 1024-65535 bounds as dashboard.port; 0 isn't the default."""
    result = CliRunner().invoke(cli.app, ["dashboard", "--port", port])
    assert result.exit_code == 2  # Typer usage error
    assert dashboard_cli == []  # Streamlit not started


def test_cli_dashboard_passes_exit_code_and_ctrl_c(dashboard_cli, monkeypatch):
    monkeypatch.setattr(
        cli.subprocess, "run", lambda command, env: subprocess.CompletedProcess(command, 3)
    )
    assert CliRunner().invoke(cli.app, ["dashboard"]).exit_code == 3

    def interrupted(command, env):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.subprocess, "run", interrupted)
    assert CliRunner().invoke(cli.app, ["dashboard"]).exit_code == 0


# ------------------------------------------------------------------ AC-15, AC-17


def test_dashboard_source_has_no_raw_html():
    for path in DASHBOARD_DIR.glob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "unsafe_allow_html" not in source, path
        assert "st.html" not in source, path
        assert "st.write(" not in source, path
        assert "st.markdown(" not in source, path


def test_app_imports_no_llm_browser_or_platform():
    forbidden = [
        "jobbot.llm",
        "jobbot.matcher",
        "jobbot.browser",
        "jobbot.platforms",
        "jobbot.cli",
        "jobbot.pipeline",
        "playwright",
        "httpx",
    ]
    code = (
        "import sys, jobbot.dashboard.app\n"
        f"forbidden = {forbidden!r}\n"
        "bad = [m for m in sys.modules\n"
        "       if any(m == f or m.startswith(f + '.') for f in forbidden)]\n"
        "print(','.join(sorted(bad)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True
    )
    assert result.stdout.strip() == ""
