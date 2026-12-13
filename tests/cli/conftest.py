"""Fixtures for the command line's tests (#270)."""

import pytest


@pytest.fixture(autouse=True)
def no_session_log(monkeypatch):
    """Commands log to stderr only: no session log file, crash file or exception hooks."""
    from kipi.gui import app
    monkeypatch.setattr(app, "setup_logging", lambda *a, **k: None)
