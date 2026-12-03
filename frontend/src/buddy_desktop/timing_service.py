"""Send end-to-end speech-to-slide timings to the server for monitoring (#296).

Each sample is a duration plus two fixed labels: where the action was decided (on this
device or by the server's model) and where the presenter watched it (the main window or
Buddy Mini). No words, slide text or identifiers other than the owned session's ID.
"""

from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import UUID

from buddy_desktop.config import AppConfig
from buddy_desktop.library_service import AccessProvider
from buddy_desktop.services import NoRedirects

MAX_SAMPLES = 50


class TimingService:
    def __init__(self, config: AppConfig) -> None:
        self.config = config

    def send(
        self, access: AccessProvider, session_id: str, samples: list[dict[str, object]]
    ) -> bool:
        if not samples:
            return True
        request = Request(
            f"{self.config.api_url}/api/v1/sessions/{UUID(session_id)}/timings",
            method="POST",
            data=json.dumps(
                {"samples": samples[:MAX_SAMPLES]}, separators=(",", ":"), allow_nan=False
            ).encode(),
            headers={"Authorization": "Bearer " + access(), "Content-Type": "application/json"},
        )
        try:
            with build_opener(NoRedirects()).open(request, timeout=8) as response:
                return bool(response.status == 204)
        except HTTPError as exc:
            exc.close()
            return False
        except (URLError, OSError, TimeoutError, ValueError):
            return False
