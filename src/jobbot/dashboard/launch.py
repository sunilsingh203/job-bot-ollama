"""Builds the `streamlit run` command for `jobbot dashboard` (pure; no Streamlit import).

Local only (spec BR-13): the server binds to 127.0.0.1 and Streamlit's usage statistics, which
default to ON, are switched off by both a flag and an environment variable.
"""

from __future__ import annotations

import socket
import sys
from collections.abc import Mapping
from pathlib import Path

APP_PATH: Path = Path(__file__).with_name("app.py")
LOCAL_HOST = "127.0.0.1"


def streamlit_command(port: int, app_path: Path = APP_PATH) -> list[str]:
    return [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app_path),
        "--server.address",
        LOCAL_HOST,
        "--server.port",
        str(port),
        # No browser auto-open and no first-run "enter your email" prompt.
        "--server.headless",
        "true",
        # Streamlit's default is true: it would send usage statistics.
        "--browser.gatherUsageStats",
        "false",
        # Hides "Deploy" and the other streamlit.io links from the toolbar.
        "--client.toolbarMode",
        "minimal",
    ]


def streamlit_env(base: Mapping[str, str]) -> dict[str, str]:
    env = dict(base)
    env["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
    env["STREAMLIT_SERVER_ADDRESS"] = LOCAL_HOST
    return env


def port_in_use(port: int) -> bool:
    """True if something already listens on 127.0.0.1:port (checked by trying to bind)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((LOCAL_HOST, port))
        except OSError:
            return True
    return False
