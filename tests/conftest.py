"""Shared Pytest fixtures for CoursePilot tests."""

import os
from pathlib import Path
import tempfile

import pytest

# CoursePilot resolves its data folder from the home folder at import time, so the real
# home folder has to be replaced before anything from coursepilot is imported.
_TEST_HOME = tempfile.TemporaryDirectory(prefix="coursepilot-test-home-")
os.environ["HOME"] = os.environ["USERPROFILE"] = _TEST_HOME.name

from coursepilot.config import Settings, get_settings  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    """No test may load settings from the real home, the working folder or the process environment."""
    for key in list(os.environ):
        if key.lower() in Settings.model_fields or key.upper() == "NOTION_SCHEDULER_ENV":
            monkeypatch.delenv(key)
    monkeypatch.chdir(_TEST_HOME.name)
    monkeypatch.setattr("coursepilot.config._settings_instance", None)


@pytest.fixture
def clean_env(monkeypatch):
    """Ensure sensitive environment variables are isolated during tests."""
    for key in [
        "LMS_URL",
        "LMS_PROFILE",
        "LMS_USERNAME",
        "LMS_PASSWORD",
        "NOTION_TOKEN",
        "NOTION_API_KEY",
        "NOTION_DATABASE_ID",
        "NOTION_DATABASE_NAME",
        "HEADLESS",
        "TIMEOUT_MS",
    ]:
        monkeypatch.delenv(key, raising=False)
    # Clear singleton cache
    get_settings(reload=True)
    yield monkeypatch
    get_settings(reload=True)


@pytest.fixture
def sample_settings(tmp_path: Path) -> Settings:
    """Fixture providing a predictable Settings instance."""
    return Settings(
        lms_url="https://lms.kau.ac.kr",
        lms_username="2020123456",
        lms_password="supersecretpassword",
        headless=True,
        timeout_ms=30000,
        notion_token="secret_notion_key_abc123",
        notion_database_id="21d53280-64be-80ec-af4e-000b679f03bb",
        session_cache_path=tmp_path / "session.json",
        course_mappings_path=tmp_path / "course_mappings.json",
    )
