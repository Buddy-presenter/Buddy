"""Personal key controls never persist secrets locally or accept stale account responses."""

import json

import pytest
from PySide6.QtWidgets import QLineEdit

from buddy_desktop.config import AppConfig
from buddy_desktop.provider_keys import PROVIDERS, ProviderKeyService, ProviderKeysWidget
from buddy_desktop.services import ServiceError


def test_personal_key_widget_load_save_replace_remove_and_signout(qtbot, monkeypatch):
    modes = dict.fromkeys(PROVIDERS, "managed")
    calls = []

    def request(self, provider="", key=None, *, remove=False):
        calls.append((provider, key, remove, self.access()))
        if provider:
            modes[provider] = "managed" if remove else "personal"
            return {"provider": provider, "mode": modes[provider]}
        return {"available": True, "providers": dict(modes)}

    monkeypatch.setattr(ProviderKeyService, "request", request)
    widget = ProviderKeysWidget("https://buddy.example")
    qtbot.addWidget(widget)
    widget.show()
    assert all(not key.isEnabled() for key in widget.keys.values())
    widget.configure("https://buddy.example", "owner", lambda: "fresh-access")
    qtbot.waitUntil(lambda: not widget.runner.busy)
    for provider in PROVIDERS:
        assert widget.keys[provider].echoMode() == QLineEdit.EchoMode.Password
        for value in ["first-key", "replacement-key"]:
            widget.keys[provider].setText(value)
            widget._change(provider, False)
            assert not widget.keys[provider].text()
            qtbot.waitUntil(lambda: not widget.runner.busy)
            assert widget.statuses[provider].text() == "Personal key saved"
        widget._change(provider, True)
        qtbot.waitUntil(lambda: not widget.runner.busy)
        assert widget.statuses[provider].text() == "Managed by Buddy"
    assert all(c[3] == "fresh-access" for c in calls)
    widget.keys["claude"].setText("unsaved-secret")
    widget.configure("https://buddy.example", None, None)
    assert not widget.keys["claude"].text()
    widget.pending = (1, ("https://buddy.example", "old-owner"), "claude")
    widget._completed(1, {"provider": "claude", "mode": "personal"})
    assert widget.statuses["claude"].text() == "Sign in to check"


def test_key_transport_is_fixed_authenticated_and_status_only(monkeypatch):
    requests = []

    class Response:
        def __init__(self, data):
            from email.message import Message

            self.data = data
            self.headers = Message()
            self.headers["Content-Type"] = "application/json"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            return json.dumps(self.data).encode()

    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return Response({"provider": "claude", "mode": "personal"})

    monkeypatch.setattr("buddy_desktop.provider_keys.build_opener", lambda *_: Opener())
    service = ProviderKeyService(AppConfig("https://buddy.example"), lambda: "fresh-token")
    assert service.request("claude", "personal-value") == {"provider": "claude", "mode": "personal"}
    request = requests[0]
    assert request.full_url == "https://buddy.example/api/v1/account/provider-keys/claude"
    assert request.get_header("Authorization") == "Bearer fresh-token"
    assert request.method == "PUT" and json.loads(request.data) == {"api_key": "personal-value"}
    with pytest.raises(ServiceError):
        service.request("arbitrary", "key")
    with pytest.raises(ServiceError):
        service.request("claude", "bad key")


def test_window_waits_for_pending_key_request_before_closing(desktop_window, qtbot, monkeypatch):
    from threading import Event

    started, release = Event(), Event()

    def request(self, *args, **kwargs):
        started.set()
        assert release.wait(5)
        return {"available": True, "providers": dict.fromkeys(PROVIDERS, "managed")}

    monkeypatch.setattr(ProviderKeyService, "request", request)
    window = desktop_window()
    widget = window.preferences.provider_keys
    widget.configure("https://buddy.example", "owner", lambda: "synthetic-access")
    widget.load()
    try:
        qtbot.waitUntil(started.is_set)
        window.close()
        assert window._closing and window.isVisible()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not window.isVisible())
    assert not widget.runner.busy
