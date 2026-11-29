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


def test_reporting_starts_errors_only_with_every_event_scrubbed(monkeypatch):
    # Sentry is not really started here: its web integrations patch Starlette for the whole
    # process and cannot be undone, which hangs later tests.
    calls = {}
    monkeypatch.setenv("BUDDY_SENTRY_DSN", "https://public@o0.ingest.sentry.io/0")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: calls.update(kwargs))
    monkeypatch.setattr(sentry_sdk, "set_tag", lambda *args: None)
    assert init_error_reporting("api") is True
    assert calls["dsn"] == "https://public@o0.ingest.sentry.io/0"
    assert calls["before_send"] is error_reporting.scrub
    assert calls["send_default_pii"] is False
    assert calls["include_local_variables"] is False
    assert calls["max_request_body_size"] == "never"
    assert calls["max_breadcrumbs"] == 0
    assert calls["traces_sample_rate"] == 0.0
