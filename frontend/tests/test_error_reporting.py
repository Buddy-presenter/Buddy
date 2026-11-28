"""Sentry reporting is optional and never carries presentation content (#263)."""

import sentry_sdk

from buddy_desktop import error_reporting
from buddy_desktop.error_reporting import init_error_reporting, scrub


def test_off_without_a_dsn(monkeypatch):
    monkeypatch.delenv("BUDDY_SENTRY_DSN", raising=False)
    assert init_error_reporting("desktop") is False


def test_scrub_removes_bodies_headers_locals_breadcrumbs_and_users():
    event = {
        "request": {
            "method": "POST",
            "url": "https://api.example/api/v1/sessions/x/agent?token=secret",
            "data": {"segments": [{"text": "our revenue grew"}]},
            "headers": {"Authorization": "Bearer secret"},
            "cookies": "c=1",
            "query_string": "token=secret",
        },
        "user": {"id": "owner"},
        "extra": {"slide": "Q4 revenue"},
        "breadcrumbs": {"values": [{"message": "Revenue came in at 48 million"}]},
        "exception": {"values": [{"stacktrace": {"frames": [{"vars": {"text": "secret"}}]}}]},
    }
    cleaned = scrub(event)
    assert cleaned["request"] == {
        "method": "POST",
        "url": "https://api.example/api/v1/sessions/x/agent",
    }
    assert "user" not in cleaned and "extra" not in cleaned
    assert cleaned["breadcrumbs"] == {"values": []}
    assert "vars" not in cleaned["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert "revenue" not in str(cleaned).lower() and "secret" not in str(cleaned)


def test_reported_errors_pass_through_the_scrubber(monkeypatch):
    sent = []
    monkeypatch.setenv("BUDDY_SENTRY_DSN", "https://public@o0.ingest.sentry.io/0")
    monkeypatch.setattr(
        error_reporting, "scrub", lambda event, hint=None: sent.append(scrub(event)) or None
    )
    assert init_error_reporting("desktop") is True
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        sentry_sdk.capture_exception()
    sentry_sdk.flush(2)
    sentry_sdk.init(dsn=None)  # Turn reporting off again for the rest of the suite.
    assert sent and sent[0]["exception"]["values"][0]["type"] == "RuntimeError"
