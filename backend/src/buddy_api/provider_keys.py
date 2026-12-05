"""Owner-scoped, KMS-encrypted provider credentials and operation-local key selection."""

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from threading import Lock
from types import MappingProxyType
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from botocore.config import Config  # type: ignore[import-untyped]
from botocore.session import get_session  # type: ignore[import-untyped]
from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, SecretStr, field_validator
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from buddy_api.analysis.contracts import Model
from buddy_api.auth import Principal, authenticated
from buddy_api.persistence.database import Database
from buddy_api.persistence.models import ProviderCredential

type Provider = Literal["deepgram", "cohere", "claude"]
PROVIDERS: tuple[Provider, ...] = ("deepgram", "cohere", "claude")
_SELECTED: ContextVar[Mapping[str, str | None]] = ContextVar(
    "personal_provider_keys", default=MappingProxyType({})
)


def selected_key(provider: str, managed: str | None = None) -> str | None:
    return _SELECTED.get().get(provider) or managed


def personal_billing(provider: str) -> bool:
    family = "claude" if provider.startswith(("bedrock", "anthropic")) else provider.split("_")[0]
    return bool(_SELECTED.get().get(family))


@dataclass(frozen=True)
class KeySettings:
    region: str
    key_arn: str

    @classmethod
    def from_environment(cls, values: Mapping[str, str]) -> "KeySettings | None":
        enabled = values.get("BUDDY_PERSONAL_KEYS_ENABLED", "true") == "true"
        if not enabled or not values.get("BUDDY_DATA_KMS_KEY_ARN"):
            return None
        if (
            values.get("BUDDY_ENVIRONMENT") == "test"
            and "BUDDY_PERSONAL_KEYS_ENABLED" not in values
        ):
            return None
        return cls(values["BUDDY_AWS_REGION"], values["BUDDY_DATA_KMS_KEY_ARN"])


class KeyInput(Model):
    api_key: SecretStr = Field(min_length=1, max_length=4096)

    @field_validator("api_key")
    @classmethod
    def printable_key(cls, value: SecretStr) -> SecretStr:
        if any(not 33 <= ord(c) <= 126 for c in value.get_secret_value()):
            raise ValueError("Enter a nonempty API key without whitespace")
        return value


class PersonalKeys:
    def __init__(
        self, database: Database | None, settings: KeySettings | None, *, client: Any = None
    ):
        self.database, self.settings, self._client = database, settings, client
        self._lock = Lock()

    @property
    def enabled(self) -> bool:
        return self.database is not None and self.settings is not None

    def client(self) -> Any:
        with self._lock:
            if self._client is None:
                assert self.settings is not None
                self._client = get_session().create_client(
                    "kms",
                    region_name=self.settings.region,
                    config=Config(
                        connect_timeout=3, read_timeout=5, retries={"total_max_attempts": 1}
                    ),
                )
        return self._client

    @staticmethod
    def context(owner: UUID, provider: Provider) -> dict[str, str]:
        return {"purpose": "buddy-personal-provider", "owner": str(owner), "provider": provider}

    async def status(self, owner: UUID) -> dict[str, object]:
        if not self.enabled:
            return {"available": False, "providers": {p: "managed" for p in PROVIDERS}}
        assert self.database is not None
        try:
            async with self.database.sessions() as db:
                configured = set(
                    await db.scalars(
                        select(ProviderCredential.provider).where(
                            ProviderCredential.owner_id == owner
                        )
                    )
                )
        except (SQLAlchemyError, OSError, TimeoutError):
            raise HTTPException(503, "personal_keys_unavailable") from None
        return {
            "available": True,
            "providers": {p: "personal" if p in configured else "managed" for p in PROVIDERS},
        }

    async def save(self, owner: UUID, provider: Provider, key: str) -> None:
        if not self.enabled:
            raise HTTPException(503, "personal_keys_unavailable")
        assert self.database is not None and self.settings is not None
        settings = self.settings
        try:
            encrypted = await asyncio.to_thread(
                lambda: self.client().encrypt(
                    KeyId=settings.key_arn,
                    Plaintext=key.encode(),
                    EncryptionContext=self.context(owner, provider),
                )
            )
            ciphertext = encrypted["CiphertextBlob"]
            if not isinstance(ciphertext, bytes) or not 1 <= len(ciphertext) <= 8192:
                raise ValueError
            async with self.database.sessions() as db, db.begin():
                statement = insert(ProviderCredential).values(
                    id=uuid4(),
                    owner_id=owner,
                    provider=provider,
                    ciphertext=ciphertext,
                )
                await db.execute(
                    statement.on_conflict_do_update(
                        index_elements=["owner_id", "provider"],
                        set_={"ciphertext": statement.excluded.ciphertext},
                    )
                )
        except Exception:
            raise HTTPException(503, "personal_key_save_unavailable") from None

    async def remove(self, owner: UUID, provider: Provider) -> None:
        if not self.enabled:
            raise HTTPException(503, "personal_keys_unavailable")
        assert self.database is not None
        try:
            async with self.database.sessions() as db, db.begin():
                await db.execute(
                    delete(ProviderCredential).where(
                        ProviderCredential.owner_id == owner,
                        ProviderCredential.provider == provider,
                    )
                )
        except (SQLAlchemyError, OSError, TimeoutError):
            raise HTTPException(503, "personal_keys_unavailable") from None

    async def get(self, owner: UUID, provider: Provider) -> str | None:
        if not self.enabled:
            return None
        assert self.database is not None and self.settings is not None
        settings = self.settings
        try:
            async with self.database.sessions() as db:
                ciphertext = await db.scalar(
                    select(ProviderCredential.ciphertext).where(
                        ProviderCredential.owner_id == owner,
                        ProviderCredential.provider == provider,
                    )
                )
            if ciphertext is None:
                return None
            decrypted = await asyncio.to_thread(
                lambda: self.client().decrypt(
                    KeyId=settings.key_arn,
                    CiphertextBlob=ciphertext,
                    EncryptionContext=self.context(owner, provider),
                )
            )
            key = decrypted["Plaintext"].decode("ascii")
            return KeyInput(api_key=SecretStr(key)).api_key.get_secret_value()
        except Exception:
            # A selected key failing to load must never spend the managed credential.
            raise HTTPException(503, "personal_key_unavailable") from None

    async def activate(self, owner: UUID, provider: Provider) -> Token[Mapping[str, str | None]]:
        key = await self.get(owner, provider)
        return _SELECTED.set({**_SELECTED.get(), provider: key})

    @staticmethod
    def reset(token: Token[Mapping[str, str | None]]) -> None:
        _SELECTED.reset(token)

    @asynccontextmanager
    async def scope(self, owner: UUID, provider: Provider) -> AsyncIterator[None]:
        token = await self.activate(owner, provider)
        try:
            yield
        finally:
            self.reset(token)


def provider_keys_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1/account/provider-keys", tags=["account"])

    @router.get("")
    async def status(
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        keys: PersonalKeys = request.app.state.personal_keys
        return await keys.status(principal.id)

    @router.put("/{provider}")
    async def save(
        provider: Provider,
        values: KeyInput,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> dict[str, str]:
        response.headers["Cache-Control"] = "no-store"
        await request.app.state.personal_keys.save(
            principal.id, provider, values.api_key.get_secret_value()
        )
        return {"provider": provider, "mode": "personal"}

    @router.delete("/{provider}")
    async def remove(
        provider: Provider,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> dict[str, str]:
        response.headers["Cache-Control"] = "no-store"
        await request.app.state.personal_keys.remove(principal.id, provider)
        return {"provider": provider, "mode": "managed"}

    return router
