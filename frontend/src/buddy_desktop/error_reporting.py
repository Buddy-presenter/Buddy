"""Optional Sentry error reporting for the Buddy desktop app (#263).

Off unless ``BUDDY_SENTRY_DSN`` is set (environment or the bundled deployment file). Only
errors are sent (no performance traces), and every event is scrubbed: no request bodies,
query strings, cookies or headers, no local variables, no log breadcrumbs (they can quote
presentation text) and no user identity.
Slide content, speech, transcripts and provider keys never leave Buddy through Sentry.
"""

import os
from collections.abc import Mapping
from typing import Any

_KEPT_REQUEST_FIELDS = {"method", "url"}


def scrub(event: dict[str, Any], _hint: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Remove anything that could carry presentation content or credentials."""
    request = event.get("request")
    if isinstance(request, dict):
        event["request"] = {
            key: value for key, value in request.items() if key in _KEPT_REQUEST_FIELDS
        }
        url = event["request"].get("url")
        if isinstance(url, str):
            event["request"]["url"] = url.split("?", 1)[0]
    event.pop("user", None)
    event.pop("extra", None)
    event["breadcrumbs"] = {"values": []}
    for exception in (event.get("exception") or {}).get("values") or []:
        for frame in (exception.get("stacktrace") or {}).get("frames") or []:
            frame.pop("vars", None)
    return event


def init_error_reporting(service: str) -> bool:
    """Start Sentry when configured; return True when reporting is on."""
    dsn = os.environ.get("BUDDY_SENTRY_DSN", "").strip()
    if not dsn:
        return False
    import sentry_sdk

    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get("BUDDY_ENVIRONMENT", "development"),
        release=os.environ.get("BUDDY_RELEASE") or None,
        server_name=service,
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        max_breadcrumbs=0,
        traces_sample_rate=0.0,
        before_send=scrub,  # type: ignore[arg-type]
    )
    sentry_sdk.set_tag("service", service)
    return True
