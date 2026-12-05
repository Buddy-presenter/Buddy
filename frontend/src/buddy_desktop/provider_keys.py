"""Account-scoped optional provider keys; only encrypted backend storage persists keys."""

import http.client
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from buddy_desktop.config import AppConfig
from buddy_desktop.library_service import AccessProvider
from buddy_desktop.services import NoRedirects, ServiceError
from buddy_desktop.tasks import TaskRunner
from buddy_desktop.visuals import command

PROVIDERS = {"deepgram": "Deepgram", "cohere": "Cohere", "claude": "Claude"}


class ProviderKeyService:
    def __init__(self, config: AppConfig, access: AccessProvider):
        self.config, self.access = config, access

    def request(
        self, provider: str = "", key: str | None = None, *, remove: bool = False
    ) -> dict[str, object]:
        if provider and provider not in PROVIDERS:
            raise ServiceError("Choose a supported provider.")
        if key is not None and (
            not key or len(key) > 4096 or any(not 33 <= ord(c) <= 126 for c in key)
        ):
            raise ServiceError("Enter an API key without whitespace.")
        request = Request(
            self.config.api_url
            + "/api/v1/account/provider-keys"
            + ("/" + provider if provider else ""),
            data=json.dumps({"api_key": key}).encode() if key is not None else None,
            method="DELETE" if remove else "PUT" if key is not None else "GET",
            headers={
                "Authorization": "Bearer " + self.access(),
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Cache-Control": "no-store",
            },
        )
        try:
            with build_opener(NoRedirects()).open(
                request, timeout=max(15, self.config.request_timeout)
            ) as response:
                content = response.read(8193)
                if len(content) > 8192 or response.headers.get_content_type() != "application/json":
                    raise ValueError
                result = json.loads(content)
            if not isinstance(result, dict):
                raise ValueError
            if provider:
                if result != {"provider": provider, "mode": "managed" if remove else "personal"}:
                    raise ValueError
            elif (
                type(result.get("available")) is not bool
                or not isinstance(result.get("providers"), dict)
                or set(result["providers"]) != set(PROVIDERS)
                or any(v not in {"managed", "personal"} for v in result["providers"].values())
            ):
                raise ValueError
            return result
        except HTTPError as exc:
            code = exc.code
            exc.close()
            if code in {401, 403}:
                raise ServiceError("Sign in to manage your personal keys.") from None
            if code == 404:
                raise ServiceError("Update the Buddy backend to manage personal keys.") from None
            raise ServiceError("Could not update provider access. Please retry.") from None
        except (ValueError, URLError, OSError, http.client.HTTPException):
            raise ServiceError(
                "Provider access unavailable. Check your connection and retry."
            ) from None


class ProviderKeysWidget(QWidget):
    def __init__(self, api_url: str):
        super().__init__()
        self.config = AppConfig(api_url)
        self.closing = False
        self.identity: tuple[str, str] | None = None
        self.service: ProviderKeyService | None = None
        self.pending: tuple[int, tuple[str, str], str] | None = None
        self.runner = TaskRunner(self)
        self.runner.succeeded.connect(self._completed)
        self.runner.failed.connect(self._failed)
        self.runner.idle.connect(self._idle)
        layout = QFormLayout(self)
        hint = QLabel(
            "Optional keys for your account. Stored encrypted on Buddy’s backend. "
            "PDF and PowerPoint use the same processing steps. "
            "Removing a key restores managed access. "
            "Deepgram changes apply when you next start the microphone."
        )
        hint.setWordWrap(True)
        layout.addRow(hint)
        self.keys: dict[str, QLineEdit] = {}
        self.buttons: list[QPushButton] = []
        self.statuses: dict[str, QLabel] = {}
        for provider, name in PROVIDERS.items():
            key = QLineEdit()
            key.setEchoMode(QLineEdit.EchoMode.Password)
            key.setMaxLength(4096)
            key.setPlaceholderText("Enter a new personal key")
            key.setAccessibleName(name + " personal API key")
            self.keys[provider] = key
            status = QLabel("Managed by Buddy")
            self.statuses[provider] = status
            layout.addRow(name, status)
            layout.addRow("Personal key", key)
            row = QHBoxLayout()
            for remove, title, icon in [(False, "Save key", "save"), (True, "Remove key", "x")]:
                button = QPushButton(title)
                button.setAccessibleName(title + " for " + name)
                command(button, icon)
                button.clicked.connect(
                    lambda checked=False, p=provider, r=remove: self._change(p, r)
                )
                self.buttons.append(button)
                row.addWidget(button)
            layout.addRow(row)
        self.refresh = QPushButton("Refresh provider access")
        self.refresh.setAccessibleName("Refresh provider access")
        command(self.refresh, "refresh-cw")
        self.refresh.clicked.connect(self.load)
        layout.addRow(self.refresh)
        self.feedback = QLabel("Sign in to manage personal keys.")
        self.feedback.setWordWrap(True)
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow(self.feedback)
        self._enabled(False)

    def configure(self, api_url: str, account: str | None, access: AccessProvider | None) -> None:
        if self.closing:
            return
        identity = (api_url, account) if account and access else None
        if identity == self.identity:
            return
        self.identity = identity
        self.config = AppConfig(api_url)
        self.service = ProviderKeyService(self.config, access) if access else None
        for key in self.keys.values():
            key.clear()
        for status in self.statuses.values():
            status.setText("Managed by Buddy" if identity else "Sign in to check")
        self._enabled(False)
        if identity:
            self.feedback.setText("Open Settings or refresh to check provider access.")
            if self.isVisible():
                self.load()
        else:
            self.feedback.setText("Sign in to manage personal keys.")

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.load()

    def shutdown(self) -> None:
        self.closing = True
        for key in self.keys.values():
            key.clear()
        self.runner.stop()

    def _enabled(self, enabled: bool) -> None:
        for button in self.buttons:
            button.setEnabled(enabled)
        for key in self.keys.values():
            key.setEnabled(enabled)
        self.refresh.setEnabled(self.identity is not None and not self.runner.busy)

    def load(self) -> None:
        if self.closing or self.service is None or self.identity is None or self.runner.busy:
            return
        service = self.service
        self.pending = (self.runner.submit(service.request), self.identity, "")
        self._enabled(False)
        self.feedback.setText("Checking provider access…")

    def _change(self, provider: str, remove: bool) -> None:
        if self.closing or self.service is None or self.identity is None or self.runner.busy:
            return
        service, key = self.service, self.keys[provider].text()
        self.keys[provider].clear()
        self.pending = (
            self.runner.submit(
                lambda: service.request(provider, None if remove else key, remove=remove)
            ),
            self.identity,
            provider,
        )
        self._enabled(False)
        self.feedback.setText("Saving provider access…")

    def _completed(self, identifier: int, result: object) -> None:
        if (
            not self.pending
            or self.pending[:2] != (identifier, self.identity)
            or not isinstance(result, dict)
        ):
            return
        provider = self.pending[2]
        if provider:
            self.statuses[provider].setText(
                "Personal key saved" if result["mode"] == "personal" else "Managed by Buddy"
            )
        else:
            for name, mode in result["providers"].items():
                self.statuses[name].setText(
                    "Personal key saved" if mode == "personal" else "Managed by Buddy"
                )
        self._available = bool(result.get("available", True))
        self.feedback.setText(
            "Access saved. New operations use this selection."
            if provider
            else "Provider access loaded."
            if self._available
            else "Personal keys are unavailable on this backend."
        )

    def _failed(self, identifier: int, message: str) -> None:
        if self.pending and self.pending[:2] == (identifier, self.identity):
            self._available = False
            self.feedback.setText(message)

    def _idle(self) -> None:
        stale = self.pending is not None and self.pending[1] != self.identity
        self.pending = None
        self._enabled(self.identity is not None and getattr(self, "_available", False))
        if stale and self.isVisible():
            self.load()
