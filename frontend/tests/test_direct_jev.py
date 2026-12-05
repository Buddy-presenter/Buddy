"""Cross-session snapshot swaps fail before a provider call, without server dependencies."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from buddy_desktop.direct_jev import DirectJevEngine
from buddy_desktop.services import ServiceError


@pytest.mark.parametrize("field", ["id", "deck_id"])
def test_snapshot_swap_between_binding_check_and_read_is_rejected(field):
    session = SimpleNamespace(
        owner_id=str(uuid4()),
        id=str(uuid4()),
        analysis_version_id=str(uuid4()),
        deck_id=str(uuid4()),
        status="active",
        state=object(),
    )
    engine = DirectJevEngine("test-key")
    engine.binding = (session.owner_id, session.id, session.analysis_version_id)
    engine.snapshot = dict(id=session.analysis_version_id, deck_id=session.deck_id, slides=[])
    engine.snapshot[field] = str(uuid4())
    with pytest.raises(ServiceError, match="snapshot_changed"):
        engine.source(session)


def test_managed_access_never_reads_a_native_key_by_default(monkeypatch):
    from buddy_desktop.jev_access import JevAccess

    class Settings:
        def value(self, name, default):
            return default

    monkeypatch.setattr("buddy_desktop.jev_access.QSettings", Settings)
    access = JevAccess("https://buddy.example")
    monkeypatch.setattr(access, "backend", lambda: pytest.fail("Managed access read a key"))
    assert access.read() is None
    assert not DirectJevEngine().personal


def test_personal_key_only_enters_native_vault_and_can_be_removed(monkeypatch):
    from buddy_desktop.jev_access import JevAccess

    preferences, vault = {}, {}

    class Settings:
        def value(self, name, default):
            return preferences.get(name, default)

        def setValue(self, name, value):
            preferences[name] = value

    class Vault:
        def get_password(self, service, user):
            return vault.get((service, user))

        def set_password(self, service, user, value):
            vault[(service, user)] = value

        def delete_password(self, service, user):
            del vault[(service, user)]

    monkeypatch.setattr("buddy_desktop.jev_access.QSettings", Settings)
    access = JevAccess("https://buddy.example")
    monkeypatch.setattr(access, "backend", Vault)
    access.save("personal", "test-personal-secret")
    assert access.read() == "test-personal-secret"
    assert "test-personal-secret" not in repr(preferences)
    assert JevAccess("https://other.example").read() is None
    access.save("managed", "")
    assert access.read() is None
    access.remove()
    assert not vault


def test_expired_personal_context_fails_closed():
    session = SimpleNamespace(
        owner_id="owner",
        id="session",
        analysis_version_id="analysis",
        deck_id="deck",
        status="active",
        state=object(),
    )
    engine = DirectJevEngine("test-key")
    engine.binding = ("owner", "session", "analysis")
    engine.snapshot = {"id": "analysis", "deck_id": "deck", "slides": []}
    with pytest.raises(ServiceError, match="context_expired"):
        engine.source(session)


def test_old_refresh_cannot_reinstall_context_after_clear():
    engine = DirectJevEngine()
    generation = engine._generation
    engine.clear()
    with pytest.raises(ServiceError, match="Presentation changed"):
        engine.prepare(None, "not-used", None, expected_generation=generation)
    assert engine.snapshot is None


def test_personal_answer_is_discarded_if_snapshot_changes(monkeypatch):
    engine = DirectJevEngine("test-key")
    engine.snapshot = {}
    engine._identity = "old"
    request = {"questions": {"action": {"criteria": {"c0": "Do nothing"}}}}
    monkeypatch.setattr(engine, "build", lambda *args: (request, ()))

    class Connection:
        def post(self, *args, **kwargs):
            engine._identity = "changed"
            return b'{"answers":{"action":{"choice":"c0","probabilities":{"c0":0.9}}}}'

    engine.connection = Connection()
    with pytest.raises(ServiceError, match="snapshot_changed"):
        engine.decide(None, {"operator": True})
