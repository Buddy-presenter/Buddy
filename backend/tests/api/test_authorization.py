"""Real persisted owner/cross-account boundaries with deterministic identity responses."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from backend.tests.support.database import database_settings as database_settings
from backend.tests.support.database import migrate
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from starlette.exceptions import HTTPException

from buddy_api import authorization, presentation_sessions
from buddy_api.analysis.contracts import EvidenceReference, ValidationInput, digest
from buddy_api.app import create_app
from buddy_api.auth import CognitoVerifier, Principal, VerifiedIdentity
from buddy_api.config import Environment, Settings
from buddy_api.contracts import ErrorResponse
from buddy_api.persistence.database import Database
from buddy_api.persistence.models import (
    AnalysisSlide,
    AnalysisVersion,
    Deck,
    PresentationSession,
    ProcessingJob,
    RenderedAsset,
)
from buddy_api.presentation_sessions import current_ready_analysis
from buddy_identity.config import IdentityConfig, SessionExpired

CONFIG = IdentityConfig(
    "eu-central-1",
    "eu-central-1_Example",
    "client123",
    "https://buddy.auth.eu-central-1.amazoncognito.com",
)


@pytest.mark.parametrize(
    ("publication", "job_status"),
    [
        ("partial", "analysis_partial"),
        ("awaiting_validation", "analysis_partial"),
        ("awaiting_validation", "analysis_ready"),
        ("published", "analysis_partial"),
    ],
)
def test_partial_pdf_session_analysis_requires_current_complete_source_map(publication, job_status):
    deck_id, owner_id, job_id, analysis_id = uuid4(), uuid4(), uuid4(), uuid4()
    deck = SimpleNamespace(
        id=deck_id,
        source_key="source-key",
        source_revision="revision-1",
        source_sha256="a" * 64,
        source_version_id="version-1",
        source_slide_count=2,
        source_format="pdf",
    )
    job = SimpleNamespace(status=job_status, source_revision="revision-1", id=job_id)
    slide_ids = ["slide-a", "slide-b"]
    analysis = SimpleNamespace(
        id=analysis_id,
        publication=publication,
        job_id=job_id,
        source_format="pdf",
        extraction_id=uuid4(),
        provenance={
            "source_revision": "revision-1",
            "source_sha256": "a" * 64,
            "manifest": {
                "deck_id": str(deck_id),
                "slides": [{"slide_id": slide_id} for slide_id in slide_ids],
            },
        },
    )
    slides = [SimpleNamespace(slide_id=slide_id) for slide_id in slide_ids]

    class Database:
        def __init__(self):
            self.records = iter((job, analysis))

        async def scalar(self, _query):
            return next(self.records)

        async def scalars(self, _query):
            return SimpleNamespace(all=lambda: slides)

    async def presentable():
        return await current_ready_analysis(Database(), deck, owner_id)

    result, returned_slides = asyncio.run(presentable())
    assert result is analysis
    assert returned_slides == slides


@pytest.fixture
def private_api(database_settings, monkeypatch):
    asyncio.run(migrate(database_settings))
    database = Database(database_settings)

    async def seed():
        async with database.transaction() as repos:
            owner = await repos.users.create("owner")
            other = await repos.users.create("other")
            deck = await repos.decks.create(
                owner_id=owner.id, title="private", source_key="secret-key"
            )
            job = await repos.jobs.create(owner_id=owner.id, deck_id=deck.id)
            from backend.tests.support.analysis import create

            analysis = await create(
                repos, owner_id=owner.id, deck_id=deck.id, job_id=job.id, version=1
            )
            presentation = await repos.sessions.create(
                owner_id=owner.id, deck_id=deck.id, analysis_version_id=analysis.id
            )
        async with database.sessions() as session, session.begin():
            asset = RenderedAsset(
                owner_id=owner.id,
                deck_id=deck.id,
                storage_key="secret-render",
                content_type="image/png",
                size_bytes=23,
            )
            session.add(asset)
            await session.flush()
        await database.close()
        return (
            owner.id,
            other.id,
            {
                "decks": deck.id,
                "analyses": analysis.id,
                "jobs": job.id,
                "sessions": presentation.id,
                "assets": asset.id,
            },
        )

    owner, other, identifiers = asyncio.run(seed())

    def verify(self, token):
        if token not in ("owner", "other"):
            raise SessionExpired("revoked")
        return VerifiedIdentity(token, f"{token}@example.test")

    monkeypatch.setattr(CognitoVerifier, "verify", verify)
    with TestClient(
        create_app(
            Settings(Environment.TEST, ("testserver",), database=database_settings, identity=CONFIG)
        )
    ) as client:
        yield client, identifiers, owner, other


@pytest.mark.postgres
@pytest.mark.parametrize("kind", ["decks", "analyses", "assets", "sessions", "jobs"])
def test_each_resource_denies_cross_account_reads_writes_and_deletes(private_api, kind):
    client, identifiers, _, _ = private_api
    path = f"/api/v1/resources/{kind}/{identifiers[kind]}"
    for method, kwargs in [("get", {}), ("patch", {"json": {"title": "stolen"}}), ("delete", {})]:
        response = getattr(client, method)(
            path, headers={"Authorization": "Bearer other"}, **kwargs
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        assert "private" not in response.text and "secret" not in response.text
    response = client.get(path, headers={"Authorization": "Bearer owner"})
    assert response.status_code == 200
    assert "secret-key" not in response.text and "secret-render" not in response.text


@pytest.mark.postgres
def test_verified_owner_writes_persist_and_no_owner_override(private_api):
    client, ids, _, other = private_api
    path = f"/api/v1/resources/decks/{ids['decks']}"
    headers = {"Authorization": "Bearer owner"}
    assert (
        client.patch(
            path, headers=headers, json={"title": "renamed", "owner_id": str(other)}
        ).status_code
        == 422
    )
    assert client.patch(path, headers=headers, json={"title": "renamed"}).status_code == 200
    assert client.get(path, headers=headers).json()["data"]["title"] == "renamed"
    assert client.delete(path, headers=headers).status_code == 409
    session_path = f"/api/v1/resources/sessions/{ids['sessions']}"
    assert (
        client.patch(
            session_path, headers=headers, json={"status": "active", "state_version": 0}
        ).status_code
        == 403
    )


@pytest.fixture
def ready_session_api(private_api, database_settings):
    client, identifiers, owner, other = private_api
    database = client.app.state.database

    async def prepare():
        async with database.sessions() as db, db.begin():
            record = await db.get(PresentationSession, identifiers["sessions"])
            deck = await db.get(Deck, identifiers["decks"])
            analysis = await db.get(AnalysisVersion, record.analysis_version_id)
            job = await db.get(ProcessingJob, analysis.job_id)
            slides = list(
                (
                    await db.scalars(
                        select(AnalysisSlide)
                        .where(AnalysisSlide.analysis_id == analysis.id)
                        .order_by(AnalysisSlide.position)
                    )
                ).all()
            )
            revision = (analysis.provenance or {})["source_revision"]
            digest = (analysis.provenance or {})["source_sha256"]
            deck.source_key = "ready-source"
            deck.source_revision = revision
            deck.source_sha256 = digest
            deck.source_size_bytes = 1024
            deck.source_version_id = "version-1"
            deck.source_slide_count = len(slides)
            job.status = "succeeded"
            job.source_revision = revision
            analysis.publication = "published"
            record.status = "active"
            record.state_version = 4
            record.active_slide_id = slides[0].slide_id

    client.portal.call(prepare)
    return client, identifiers, owner, other, database_settings


@pytest.mark.postgres
def test_session_lifecycle_is_durable_owner_scoped_and_versioned(ready_session_api):
    client, ids, owner_id, _, database_settings = ready_session_api
    headers = {"Authorization": "Bearer owner"}
    path = "/api/v1/sessions"
    deck_path = f"{path}"
    started = client.post(deck_path, headers=headers, json={"deck_id": str(ids["decks"])})
    assert started.status_code == 200
    first = started.json()["data"]
    assert first["status"] == "active"
    assert first["state_version"] == 4
    assert first["state"]["focus_view"] == "slide"
    assert first["state"]["autonomy_mode"] == "manual"
    assert "transcript" not in first["state"]

    duplicate = client.post(deck_path, headers=headers, json={"deck_id": str(ids["decks"])})
    assert duplicate.status_code == 200
    assert duplicate.json()["data"]["id"] == first["id"]
    assert duplicate.json()["data"]["state_version"] == first["state_version"]

    state_path = f"{path}/{first['id']}/state"
    region = {"x": 20, "y": 30, "width": 300, "height": 180}
    changed = client.patch(
        state_path,
        headers=headers,
        json={
            "expected_state_version": 4,
            "active_slide_id": first["state"]["active_slide_id"],
            "focus_view": "zoom_region",
            "focus_region": region,
            "autonomy_mode": "assisted",
            "last_accepted_action_id": None,
        },
    )
    assert changed.status_code == 200
    assert changed.json()["data"]["state_version"] == 5
    assert changed.json()["data"]["state"]["focus_region"] == region

    stale = client.patch(
        state_path,
        headers=headers,
        json={
            "expected_state_version": 4,
            "active_slide_id": first["state"]["active_slide_id"],
            "focus_view": "slide",
            "focus_region": None,
            "autonomy_mode": "manual",
            "last_accepted_action_id": None,
        },
    )
    assert stale.status_code == 409
    resumed = client.post(f"{path}/{first['id']}/resume", headers=headers)
    assert resumed.status_code == 200
    assert resumed.json()["data"]["state_version"] == 5
    read = client.get(f"{path}/{first['id']}", headers=headers)
    assert read.status_code == 200
    assert read.json()["data"]["state"]["focus_region"] == region

    # A fresh database engine sees the same state, like a service restart.
    previous_database = client.app.state.database
    client.portal.call(previous_database.close)
    client.app.state.database = Database(database_settings)
    restored = client.get(f"{path}/{first['id']}", headers=headers)
    assert restored.status_code == 200
    assert restored.json()["data"]["state_version"] == 5
    ended = client.post(
        f"{path}/{first['id']}/end",
        headers=headers,
        json={"expected_state_version": 5},
    )
    assert ended.status_code == 200
    assert ended.json()["data"]["status"] == "ended"
    assert ended.json()["data"]["state_version"] == 6
    assert client.post(f"{path}/{first['id']}/resume", headers=headers).status_code == 409
    retained = client.get(f"{path}/{first['id']}", headers=headers)
    assert retained.status_code == 200
    assert retained.json()["data"]["status"] == "ended"

    async def verify_ready_after_end():
        async with client.app.state.database.sessions() as db:
            deck = await db.get(Deck, ids["decks"])
            assert deck is not None
            analysis, slides = await current_ready_analysis(db, deck, owner_id)
            return str(analysis.id), len(slides)

    # Ending one session does not invalidate the ready analysis needed by a new session.
    assert client.portal.call(verify_ready_after_end) == (first["analysis_version_id"], 2)
    restarted = client.post(deck_path, headers=headers, json={"deck_id": str(ids["decks"])})
    assert restarted.status_code == 200, restarted.text
    assert restarted.json()["data"]["id"] != first["id"]
    assert restarted.json()["data"]["state"]["focus_region"] is None
    client.portal.call(client.app.state.database.close)


@pytest.mark.postgres
@pytest.mark.parametrize("publication", ["partial", "awaiting_validation", "published"])
def test_partial_pdf_analysis_can_start_presentation_session(ready_session_api, publication):
    client, ids, _, _, _ = ready_session_api
    database = client.app.state.database

    async def make_partial():
        async with database.sessions() as db, db.begin():
            analysis = await db.get(AnalysisVersion, ids["analyses"])
            job = await db.get(ProcessingJob, ids["jobs"])
            previous_session = await db.get(PresentationSession, ids["sessions"])
            job.status = "analysis_partial"
            analysis.publication = publication
            previous_session.status = "ended"

    client.portal.call(make_partial)
    response = client.post(
        "/api/v1/sessions",
        headers={"Authorization": "Bearer owner"},
        json={"deck_id": str(ids["decks"])},
    )
    assert response.status_code == 200, response.text
    session = response.json()["data"]
    assert session["status"] == "active"
    assert session["id"] != str(ids["sessions"])
    assert session["analysis_version_id"] == str(ids["analyses"])
    assert session["state"]["active_slide_id"]


@pytest.mark.postgres
def test_session_routes_require_owner_ready_deck_and_valid_typed_state(ready_session_api):
    client, ids, _, _, _ = ready_session_api
    base = "/api/v1/sessions"
    foreign = client.post(
        base,
        headers={"Authorization": "Bearer other"},
        json={"deck_id": str(ids["decks"])},
    )
    assert foreign.status_code == 403
    assert client.post(base, json={"deck_id": str(ids["decks"])}).status_code == 401

    database = client.app.state.database

    async def make_unready():
        async with database.sessions() as db, db.begin():
            record = await db.get(PresentationSession, ids["sessions"])
            job = await db.get(
                ProcessingJob, (await db.get(AnalysisVersion, record.analysis_version_id)).job_id
            )
            job.status = "running"

    client.portal.call(make_unready)
    unready = client.post(
        base, headers={"Authorization": "Bearer owner"}, json={"deck_id": str(ids["decks"])}
    )
    assert unready.status_code == 409

    invalid = client.post(
        base,
        headers={"Authorization": "Bearer owner"},
        json={"deck_id": str(ids["decks"]), "transcript": "must not persist"},
    )
    assert invalid.status_code == 422


@pytest.mark.postgres
def test_session_rejects_execution_only_pdf_action(ready_session_api):
    client, ids, owner_id, _, _ = ready_session_api
    database = client.app.state.database

    async def publish_execution_only_pdf_analysis():
        from backend.tests.support.analysis import prepare as prepare_analysis

        async with database.transaction() as repos:
            document = await prepare_analysis(
                repos,
                owner_id=owner_id,
                deck_id=ids["decks"],
                job_id=ids["jobs"],
                actions=True,
            )
            saved = await repos.analyses.create(
                owner_id=owner_id,
                deck_id=ids["decks"],
                version=2,
                document=document,
            )
            result = await repos.analyses.read(saved.id, owner_id=owner_id)
            assert result.inputs is not None
            action_ids = []
            for slide in result.slides:
                for action in slide.actions:
                    execution = ValidationInput(
                        validation_id=uuid4(),
                        analysis_id=result.id,
                        analysis_sha256=result.analysis_sha256,
                        instance_id=action.action.instance_id,
                        action_sha256=digest(action.action),
                        validator_version=result.inputs.validator_version,
                        renderer_version=result.inputs.renderer_version,
                        display_profile=result.inputs.display_profile,
                        validation_kind="execution",
                        semantic_verified=False,
                        state="validated",
                        evidence=(
                            EvidenceReference(id=uuid4(), kind="executor_result", sha256="e" * 64),
                        ),
                    )
                    result = await repos.analyses.record_validation(
                        owner_id=owner_id, result=execution
                    )
                    action_ids.append((slide.slide_id, action.action.instance_id))
            # Processing is complete, but execution proof alone never enables live use (#53).
            assert result.publication == "published"
            assert all(not action.usable for slide in result.slides for action in slide.actions)
            return result.id, action_ids[0]

    analysis_id, (slide_id, action_id) = client.portal.call(publish_execution_only_pdf_analysis)
    headers = {"Authorization": "Bearer owner"}
    started = client.post("/api/v1/sessions", headers=headers, json={"deck_id": str(ids["decks"])})
    assert started.status_code == 200, started.text
    session = started.json()["data"]
    assert str(session["analysis_version_id"]) == str(analysis_id)
    rejected = client.patch(
        f"/api/v1/sessions/{session['id']}/state",
        headers=headers,
        json={
            "expected_state_version": session["state_version"],
            "active_slide_id": slide_id,
            "focus_view": "slide",
            "focus_region": None,
            "autonomy_mode": "manual",
            "last_accepted_action_id": action_id,
        },
    )
    assert rejected.status_code == 422


@pytest.mark.postgres
def test_resume_does_not_resurrect_created_session_ended_during_lock_wait(
    ready_session_api, monkeypatch
):
    client, ids, _, _, _ = ready_session_api
    database = client.app.state.database

    async def make_created():
        async with database.sessions() as db, db.begin():
            record = await db.get(PresentationSession, ids["sessions"])
            assert record is not None
            record.status = "created"
            record.state_version = 0
            record.active_slide_id = None

    client.portal.call(make_created)

    async def race_end_and_resume():
        deck_locked = asyncio.Event()
        continue_resume = asyncio.Event()
        original_find_deck = presentation_sessions.find_deck

        async def pause_after_deck_lock(db, principal, identifier):
            deck = await original_find_deck(db, principal, identifier)
            deck_locked.set()
            await continue_resume.wait()
            return deck

        monkeypatch.setattr(presentation_sessions, "find_deck", pause_after_deck_lock)
        headers = {"Authorization": "Bearer owner"}
        session_path = f"/api/v1/sessions/{ids['sessions']}"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.app), base_url="http://testserver"
        ) as api:
            resume_task = asyncio.create_task(api.post(f"{session_path}/resume", headers=headers))
            try:
                await asyncio.wait_for(deck_locked.wait(), timeout=5)
                ended = await api.post(
                    f"{session_path}/end",
                    headers=headers,
                    json={"expected_state_version": 0},
                )
            finally:
                continue_resume.set()
            resumed = await resume_task
            final = await api.get(session_path, headers=headers)
            return ended, resumed, final

    ended, resumed, final = client.portal.call(race_end_and_resume)
    assert ended.status_code == 200, ended.text
    assert ended.json()["data"]["status"] == "ended"
    assert resumed.status_code == 409, resumed.text
    assert final.status_code == 200
    assert final.json()["data"]["status"] == "ended"
    assert final.json()["data"]["state_version"] == 1


@pytest.mark.postgres
def test_subscription_rejects_another_account_and_invalid_tokens(private_api):
    client, ids, _, _ = private_api
    path = f"/api/v1/sessions/{ids['sessions']}/events"
    assert client.get(path, headers={"Authorization": "Bearer other"}).status_code == 403
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer expired"}).status_code == 401


@pytest.mark.parametrize("kind", ["decks", "analyses", "assets", "sessions", "jobs"])
def test_missing_identity_cannot_reach_private_handlers(kind):
    with TestClient(create_app(Settings(Environment.TEST, ("testserver",)))) as client:
        path = f"/api/v1/resources/{kind}/{uuid4()}"
        for method, kwargs in [("get", {}), ("patch", {"json": {"title": "x"}}), ("delete", {})]:
            result = getattr(client, method)(path, **kwargs)
            assert result.status_code == 401
            assert result.headers["WWW-Authenticate"] == "Bearer"


def test_stream_rechecks_authentication_and_stops_on_revocation(monkeypatch):
    calls = []

    async def identify(request, header):
        calls.append(header)
        if len(calls) > 1:
            raise HTTPException(401)
        return Principal(uuid4(), "verified@example.test")

    async def snapshot(*args):
        return authorization.ResourceResponse(data={"status": "active"}, request_id="request")

    async def connected():
        return False

    async def immediate(_):
        return None

    monkeypatch.setattr(authorization, "authenticated", identify)
    monkeypatch.setattr(authorization, "operate", snapshot)
    monkeypatch.setattr(authorization.asyncio, "sleep", immediate)
    request = SimpleNamespace(headers={"authorization": "Bearer test"}, is_disconnected=connected)

    async def collect():
        return [item async for item in authorization.session_events(request, uuid4())]

    events = asyncio.run(collect())
    assert len(events) == 2
    assert events[0].startswith("event: snapshot")
    assert events[1] == 'event: access_closed\ndata: {"status":401}\n\n'
    assert calls == ["Bearer test", "Bearer test"]


@pytest.mark.postgres
def test_users_sharing_one_proxy_do_not_share_resource_or_bootstrap_budgets(
    private_api, monkeypatch
):
    client, ids, _, _ = private_api
    path = f"/api/v1/resources/decks/{ids['decks']}"
    # Both identities use the same TestClient peer, as unrelated ALB users do.
    for _ in range(36):
        assert client.get(path, headers={"Authorization": "Bearer owner"}).status_code == 200
        assert client.get(path, headers={"Authorization": "Bearer other"}).status_code == 403
    for _ in range(30):
        assert (
            client.get("/api/v1/auth/me", headers={"Authorization": "Bearer owner"}).status_code
            == 200
        )
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": "Bearer owner"}).status_code == 429
    )
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": "Bearer other"}).status_code == 200
    )
    assert client.get(path, headers={"Authorization": "Bearer owner"}).status_code == 200

    async def connected():
        return False

    async def immediate(_):
        return None

    # Exercise every real authentication/DB snapshot after the bootstrap budget is spent.
    # Replace only this module's clock, not asyncio.sleep throughout the DB event loop.
    monkeypatch.setattr(authorization, "asyncio", SimpleNamespace(sleep=immediate))
    request = SimpleNamespace(
        app=client.app,
        headers={"authorization": "Bearer owner"},
        state=SimpleNamespace(request_id=str(uuid4())),
        is_disconnected=connected,
        client=SimpleNamespace(host="same-proxy"),
    )

    async def collect():
        return [event async for event in authorization.session_events(request, ids["sessions"])]

    events = client.portal.call(collect)
    assert len(events) == 30
    assert all(event.startswith("event: snapshot") for event in events)


@pytest.mark.postgres
def test_validation_schema_matches_actual_body_and_uuid_errors(private_api):
    client, ids, _, other = private_api
    headers = {"Authorization": "Bearer owner"}
    responses = [
        client.patch(
            f"/api/v1/resources/decks/{ids['decks']}",
            headers=headers,
            json={"owner_id": str(other), "title": "spoofed"},
        ),
        client.get("/api/v1/resources/decks/not-a-uuid", headers=headers),
        client.get("/api/v1/sessions/not-a-uuid/events", headers=headers),
    ]
    for response in responses:
        assert response.status_code == 422
        assert ErrorResponse.model_validate(response.json()).error.code == "validation_error"
    paths = client.app.openapi()["paths"]
    for path in ("/api/v1/resources/{kind}/{identifier}", "/api/v1/sessions/{identifier}/events"):
        for operation in paths[path].values():
            schema = operation["responses"]["422"]["content"]["application/json"]["schema"]
            assert schema == {"$ref": "#/components/schemas/ErrorResponse"}
            assert operation["responses"]["422"]["description"] == "Request validation failed."


STORED_MODELS = {
    "decks": Deck,
    "analyses": AnalysisVersion,
    "assets": RenderedAsset,
    "sessions": PresentationSession,
    "jobs": ProcessingJob,
}


def stored_row(client, model, identifier):
    """Re-read every column of one row from PostgreSQL in a new database session."""

    async def read():
        async with client.app.state.database.sessions() as db:
            record = await db.get(model, identifier)
            if record is None:
                return None
            return {
                column.key: getattr(record, column.key)
                for column in inspect(model).mapper.column_attrs
            }

    return client.portal.call(read)


@pytest.mark.postgres
@pytest.mark.parametrize("kind", list(STORED_MODELS))
def test_denied_cross_account_changes_leave_the_stored_row_unchanged(private_api, kind):
    client, ids, _, _ = private_api
    model, path = STORED_MODELS[kind], f"/api/v1/resources/{kind}/{ids[kind]}"
    before = stored_row(client, model, ids[kind])
    assert before is not None
    other = {"Authorization": "Bearer other"}
    for method, kwargs in [
        ("patch", {"json": {"title": "stolen"}}),
        ("patch", {"json": {"status": "ended"}}),
        ("delete", {}),
    ]:
        assert getattr(client, method)(path, headers=other, **kwargs).status_code == 403
        assert stored_row(client, model, ids[kind]) == before


@pytest.mark.postgres
def test_owner_rename_persists_after_another_account_is_denied(private_api):
    client, ids, _, _ = private_api
    other, owner = {"Authorization": "Bearer other"}, {"Authorization": "Bearer owner"}
    resource, library = f"/api/v1/resources/decks/{ids['decks']}", f"/api/v1/decks/{ids['decks']}"
    before = stored_row(client, Deck, ids["decks"])
    assert client.patch(resource, headers=other, json={"title": "stolen"}).status_code == 403
    assert client.patch(library, headers=other, json={"title": "stolen"}).status_code == 404
    assert stored_row(client, Deck, ids["decks"]) == before

    assert (
        client.patch(library, headers=owner, json={"title": "Quarterly review"}).status_code == 200
    )
    assert stored_row(client, Deck, ids["decks"]) == {**before, "title": "Quarterly review"}
    assert client.patch(resource, headers=owner, json={"title": "Final review"}).status_code == 200
    assert stored_row(client, Deck, ids["decks"]) == {**before, "title": "Final review"}


@pytest.mark.postgres
def test_owner_session_state_change_persists_after_another_account_is_denied(ready_session_api):
    client, ids, _, _, _ = ready_session_api
    path = f"/api/v1/sessions/{ids['sessions']}/state"
    before = stored_row(client, PresentationSession, ids["sessions"])
    change = {
        "expected_state_version": before["state_version"],
        "active_slide_id": before["active_slide_id"],
        "focus_view": "zoom_region",
        "focus_region": {"x": 20, "y": 30, "width": 300, "height": 180},
        "autonomy_mode": "assisted",
        "last_accepted_action_id": None,
    }
    other = {"Authorization": "Bearer other"}
    assert client.patch(path, headers=other, json=change).status_code == 403
    end = {"expected_state_version": before["state_version"]}
    assert (
        client.post(f"/api/v1/sessions/{ids['sessions']}/end", headers=other, json=end).status_code
        == 403
    )
    assert stored_row(client, PresentationSession, ids["sessions"]) == before

    changed = client.patch(path, headers={"Authorization": "Bearer owner"}, json=change)
    assert changed.status_code == 200
    after = stored_row(client, PresentationSession, ids["sessions"])
    assert after["state_version"] == before["state_version"] + 1
    assert after["event_sequence"] > before["event_sequence"]
    assert (after["focus_view"], after["focus_region"], after["autonomy_mode"]) == (
        "zoom_region",
        change["focus_region"],
        "assisted",
    )
    updated = {"state_version", "event_sequence", "focus_view", "focus_region", "autonomy_mode"}
    assert {key: value for key, value in after.items() if key not in updated} == {
        key: value for key, value in before.items() if key not in updated
    }


@pytest.mark.postgres
def test_owner_can_delete_an_ended_session_another_account_could_not(ready_session_api):
    client, ids, _, _, _ = ready_session_api
    owner = {"Authorization": "Bearer owner"}
    version = stored_row(client, PresentationSession, ids["sessions"])["state_version"]
    ended = client.post(
        f"/api/v1/sessions/{ids['sessions']}/end",
        headers=owner,
        json={"expected_state_version": version},
    )
    assert ended.status_code == 200
    before = stored_row(client, PresentationSession, ids["sessions"])
    path = f"/api/v1/resources/sessions/{ids['sessions']}"
    assert client.delete(path, headers={"Authorization": "Bearer other"}).status_code == 403
    assert stored_row(client, PresentationSession, ids["sessions"]) == before

    assert client.delete(path, headers=owner).status_code == 200
    assert stored_row(client, PresentationSession, ids["sessions"]) is None


@pytest.mark.postgres
def test_checks_that_publish_a_partial_analysis_mark_the_job_ready(ready_session_api):
    """#304: the job follows the analysis, so Library, Review and Present agree."""
    client, ids, owner_id, _, _ = ready_session_api
    database = client.app.state.database

    async def publish_from_partial_job():
        from backend.tests.support.analysis import prepare as prepare_analysis

        async with database.transaction() as repos:
            document = await prepare_analysis(
                repos,
                owner_id=owner_id,
                deck_id=ids["decks"],
                job_id=ids["jobs"],
                actions=True,
            )
            saved = await repos.analyses.create(
                owner_id=owner_id, deck_id=ids["decks"], version=2, document=document
            )
            job = await repos.analyses.session.get(ProcessingJob, ids["jobs"])
            job.status = "analysis_partial"  # processing finished before any check ran
            result = await repos.analyses.read(saved.id, owner_id=owner_id)
            assert result.inputs is not None
            for slide in result.slides:
                for action in slide.actions:
                    result = await repos.analyses.record_validation(
                        owner_id=owner_id,
                        result=ValidationInput(
                            validation_id=uuid4(),
                            analysis_id=result.id,
                            analysis_sha256=result.analysis_sha256,
                            instance_id=action.action.instance_id,
                            action_sha256=digest(action.action),
                            validator_version=result.inputs.validator_version,
                            renderer_version=result.inputs.renderer_version,
                            display_profile=result.inputs.display_profile,
                            validation_kind="execution",
                            semantic_verified=False,
                            state="validated",
                            evidence=(
                                EvidenceReference(
                                    id=uuid4(), kind="executor_result", sha256="e" * 64
                                ),
                            ),
                        ),
                    )
            assert result.publication == "published"
            return (await repos.analyses.session.get(ProcessingJob, ids["jobs"])).status

    assert client.portal.call(publish_from_partial_job) == "analysis_ready"
    started = client.post(
        "/api/v1/sessions",
        headers={"Authorization": "Bearer owner"},
        json={"deck_id": str(ids["decks"])},
    )
    assert started.status_code == 200, started.text
