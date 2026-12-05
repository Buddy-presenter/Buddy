"""Encrypted account CRUD, isolation, explicit failure, and managed fallback boundaries."""

import asyncio
from uuid import uuid4

import pytest
from backend.tests.support.database import database_settings as database_settings
from backend.tests.support.database import migrate
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.exceptions import HTTPException

from buddy_api.app import create_app
from buddy_api.auth import Principal, authenticated
from buddy_api.config import Environment, Settings
from buddy_api.persistence.database import Database
from buddy_api.persistence.models import ProviderCredential, User
from buddy_api.provider_keys import KeySettings, PersonalKeys, selected_key


class KMS:
    def __init__(self):
        self.values = {}
        self.fail = False

    def encrypt(self, *, KeyId, Plaintext, EncryptionContext):
        token = uuid4().bytes
        self.values[token] = (Plaintext, EncryptionContext)
        return {"CiphertextBlob": token}

    def decrypt(self, *, KeyId, CiphertextBlob, EncryptionContext):
        if self.fail:
            raise ValueError("private-key-must-not-escape")
        key, context = self.values[CiphertextBlob]
        assert context == EncryptionContext
        return {"Plaintext": key}


@pytest.mark.postgres
def test_account_crud_encryption_isolation_replacement_and_failure(database_settings):
    kms = KMS()

    async def scenario():
        await migrate(database_settings)
        db = Database(database_settings)
        keys = PersonalKeys(db, KeySettings("eu-central-1", "key"), client=kms)
        owners = [uuid4(), uuid4()]
        try:
            async with db.sessions() as session, session.begin():
                session.add_all([User(id=o, subject=str(o)) for o in owners])
            assert (await keys.status(owners[0]))["available"]
            for provider in ("claude", "cohere", "deepgram"):
                await keys.save(owners[0], provider, "private-first")
                assert await keys.get(owners[1], provider) is None
                assert await keys.get(owners[0], provider) == "private-first"
                await keys.save(owners[0], provider, "private-replacement")
                assert await keys.get(owners[0], provider) == "private-replacement"
            async with db.sessions() as session:
                ciphertexts = (await session.scalars(select(ProviderCredential.ciphertext))).all()
                assert len(ciphertexts) == 3
                assert all(b"private" not in c for c in ciphertexts)

            async def operation(owner, expected):
                async with keys.scope(owner, "claude"):
                    await asyncio.sleep(0)
                    assert selected_key("claude", "managed") == expected
                    assert await asyncio.to_thread(selected_key, "claude", "managed") == expected
                assert selected_key("claude", "managed") == "managed"

            await asyncio.gather(
                operation(owners[0], "private-replacement"), operation(owners[1], "managed")
            )
            kms.fail = True
            with pytest.raises(HTTPException) as failed:
                async with keys.scope(owners[0], "claude"):
                    pytest.fail("Broken personal key silently fell back")
            assert failed.value.detail == "personal_key_unavailable"
            assert "private" not in str(failed.value)
            kms.fail = False
            await keys.remove(owners[0], "claude")
            assert await keys.get(owners[0], "claude") is None
            assert await keys.get(owners[0], "cohere") == "private-replacement"
            await migrate(database_settings, "check")
        finally:
            await db.close()

    asyncio.run(scenario())


def test_routes_are_authenticated_redacted_and_status_only():
    app = create_app(Settings(Environment.TEST))
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/v1/account/provider-keys").status_code in {401, 503}
        app.dependency_overrides[authenticated] = lambda: Principal(uuid4(), "test@example.com")
        result = client.get("/api/v1/account/provider-keys")
        assert result.status_code == 200 and not result.json()["available"]
        assert result.headers["cache-control"] == "no-store"
        for provider in ("claude", "cohere", "deepgram", "other"):
            response = client.put(
                "/api/v1/account/provider-keys/" + provider, json={"api_key": "private-value"}
            )
            assert response.status_code in {422, 503}
            assert "private-value" not in response.text
        response = client.put(
            "/api/v1/account/provider-keys/claude", json={"api_key": "private bad"}
        )
        assert response.status_code == 422 and "private bad" not in response.text


@pytest.mark.postgres
@pytest.mark.parametrize("source_format", ["pdf", "pptx"])
def test_queued_analysis_resolves_persisted_job_owner_key(database_settings, source_format):
    from backend.tests.processing.test_powerpoint import processor
    from backend.tests.processing.test_worker import (
        PDF,
        S3,
        SQS,
        UPLOADS,
        WORKER,
        make_processor,
        row,
        seed,
    )
    from backend.tests.support.powerpoint import source

    from buddy_api.provider_keys import selected_key
    from buddy_api.uploads.storage import SourceStorage

    async def scenario():
        await migrate(database_settings)
        db = Database(database_settings)
        kms = KMS()
        keys = PersonalKeys(db, KeySettings("eu-central-1", "test-key"), client=kms)
        try:
            content = source()[0] if source_format == "pptx" else PDF.read_bytes()
            owner, deck, job = await seed(db, content=content, source_format=source_format)
            await keys.save(owner.id, "claude", "owner-claude-key")
            if source_format == "pptx":
                worker, queue, _ = processor(db, content)
            else:
                queue = SQS()
                worker = make_processor(db, SourceStorage(UPLOADS, S3(content)), WORKER, queue)
            worker.credentials = keys
            generate = worker._generate_analysis
            calls = []

            async def check(*args):
                calls.append(selected_key("claude"))
                return await generate(*args)

            worker._generate_analysis = check
            await worker.maintain()
            assert "owner-claude-key" not in str(queue.messages)
            await worker.run_message(queue.messages[0])
            assert (await row(db, job.id)).status == "analysis_ready"
            assert calls == ["owner-claude-key"]
            assert selected_key("claude") is None
        finally:
            await db.close()

    asyncio.run(scenario())
