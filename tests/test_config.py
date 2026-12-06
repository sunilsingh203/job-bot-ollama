"""Config loading: `browser.chrome_path` (AC-C11) and friendly config errors (review F-3).

Uses tmp_path files only.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from jobbot.config import PROJECT_ROOT, ConfigError, load_searches, load_settings


def _settings_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_chrome_path_default_unset(tmp_path):
    settings = load_settings(_settings_file(tmp_path, "browser:\n  channel: chrome\n"))
    assert settings.browser.chrome_path is None


def test_chrome_path_default_unset_without_file(tmp_path):
    assert load_settings(tmp_path / "missing.yaml").browser.chrome_path is None


def test_chrome_path_relative_resolved_to_project_root(tmp_path):
    settings = load_settings(
        _settings_file(tmp_path, "browser:\n  chrome_path: tools/chrome.exe\n")
    )
    assert settings.browser.chrome_path == PROJECT_ROOT / "tools" / "chrome.exe"


def test_chrome_path_absolute_kept(tmp_path):
    exe = tmp_path / "Chrome" / "chrome.exe"
    settings = load_settings(_settings_file(tmp_path, f"browser:\n  chrome_path: '{exe}'\n"))
    assert settings.browser.chrome_path == exe


def test_chrome_path_not_checked_at_load(tmp_path):
    missing = tmp_path / "nowhere" / "chrome.exe"
    settings = load_settings(_settings_file(tmp_path, f"browser:\n  chrome_path: '{missing}'\n"))
    assert settings.browser.chrome_path == missing
    assert not missing.exists()


def test_example_settings_mentions_chrome_path_commented_out():
    text = (PROJECT_ROOT / "config" / "settings.example.yaml").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in text.splitlines() if "chrome_path:" in ln]
    assert lines and all(ln.startswith("#") for ln in lines)


# ---------------------------------------------------------------- friendly config errors (F-3)


def _searches(tmp_path: Path, body: str) -> Path:
    (tmp_path / "searches.yaml").write_text(body, encoding="utf-8")
    return tmp_path


def test_invalid_search_entry_is_config_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_searches(_searches(tmp_path, "searches:\n  - name: x\n"))
    msg = str(err.value)
    assert msg.startswith(f"Invalid {tmp_path / 'searches.yaml'}:")
    assert "query" in msg


@pytest.mark.parametrize(
    "body",
    [
        "searches: java\n",
        "searches:\n  - java\n",
        "defaults: [1]\nsearches:\n  - {name: a, query: b}\n",
    ],
)
def test_malformed_searches_structure_is_config_error(tmp_path, body):
    with pytest.raises(ConfigError) as err:
        load_searches(_searches(tmp_path, body))
    assert str(err.value).startswith(f"Invalid {tmp_path / 'searches.yaml'}:")


def test_valid_searches_still_load(tmp_path):
    body = "defaults:\n  location: India\nsearches:\n  - {name: a, query: b}\n"
    searches = load_searches(_searches(tmp_path, body))
    assert [(s.name, s.query, s.location) for s in searches] == [("a", "b", "India")]


def test_invalid_settings_value_is_config_error(tmp_path):
    path = _settings_file(tmp_path, "browser:\n  screenshots_keep: 0\n")
    with pytest.raises(ConfigError) as err:
        load_settings(path)
    assert str(err.value).startswith(f"Invalid {path}:")
    assert "screenshots_keep" in str(err.value)
