"""Explicit environment configuration without loading or logging secret files."""

import ipaddress
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from buddy_api.agent_provider import AgentSettings
from buddy_api.embeddings import EmbeddingSettings
from buddy_api.persistence.settings import DatabaseConfigurationError, DatabaseSettings
from buddy_api.preflight.config import PreflightSettings
from buddy_api.processing.config import WorkerSettings
from buddy_api.provider_keys import KeySettings
from buddy_api.speech import SpeechSettings
from buddy_api.uploads.config import UploadSettings
from buddy_api.validation.config import ValidatorSettings
from buddy_identity.config import IdentityConfig, IdentityError


class ConfigurationError(ValueError):
    pass


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"

    @property
    def requires_verified_database(self) -> bool:
        return self in {Environment.STAGING, Environment.PRODUCTION}


def valid_host(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return len(value) <= 253 and all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in value.split(".")
        )


@dataclass(frozen=True)
class Settings:
    environment: Environment
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")
    bind_host: str = "127.0.0.1"
    port: int = 8000
    readiness_timeout: float = 2.0
    database: DatabaseSettings | None = field(default=None, repr=False)
    identity: IdentityConfig | None = None
    uploads: UploadSettings | None = None
    validator: ValidatorSettings | None = None
    worker: WorkerSettings | None = None
    speech: SpeechSettings | None = field(default=None, repr=False)
    embeddings: EmbeddingSettings | None = field(default=None, repr=False)
    agent: AgentSettings | None = field(default=None, repr=False)
    preflight: PreflightSettings | None = None
    personal_keys: KeySettings | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.environment, Environment):
            raise ConfigurationError(
                "BUDDY_ENVIRONMENT must be development, test, staging, or production."
            )
        if not self.allowed_hosts or not all(valid_host(host) for host in self.allowed_hosts):
            raise ConfigurationError(
                "BUDDY_ALLOWED_HOSTS needs exact hosts, without ports/wildcards."
            )
        if not valid_host(self.bind_host):
            raise ConfigurationError("BUDDY_BIND_HOST must be a valid host or IP address.")
        if not 1 <= self.port <= 65535:
            raise ConfigurationError("BUDDY_PORT must be an integer from 1 to 65535.")
        if not math.isfinite(self.readiness_timeout) or not 0.1 <= self.readiness_timeout <= 30:
            raise ConfigurationError("BUDDY_READINESS_TIMEOUT_SECONDS must be from 0.1 to 30.")
        if self.environment.requires_verified_database and (
            self.database is None or not self.database.production
        ):
            raise ConfigurationError(
                "Staging and production require a verified BUDDY_DATABASE_URL."
            )

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> "Settings":
        values = os.environ if environ is None else environ
        try:
            environment = Environment(values["BUDDY_ENVIRONMENT"])
        except (KeyError, ValueError) as exc:
            raise ConfigurationError(
                "Set BUDDY_ENVIRONMENT to development, test, staging, or production "
                "before starting the API."
            ) from exc
        if environment.requires_verified_database and not values.get("BUDDY_ALLOWED_HOSTS"):
            raise ConfigurationError("Staging and production require explicit BUDDY_ALLOWED_HOSTS.")
        hosts = tuple(
            host.strip().lower()
            for host in values.get("BUDDY_ALLOWED_HOSTS", "localhost,127.0.0.1,::1").split(",")
        )
        try:
            port = int(values.get("BUDDY_PORT", "8000"))
            timeout = float(values.get("BUDDY_READINESS_TIMEOUT_SECONDS", "2"))
        except ValueError as exc:
            raise ConfigurationError(
                "API port and readiness timeout must be valid numbers."
            ) from exc
        try:
            database = (
                DatabaseSettings.from_environment(
                    values, production=environment.requires_verified_database
                )
                if values.get("BUDDY_DATABASE_URL")
                else None
            )
        except DatabaseConfigurationError as exc:
            raise ConfigurationError(str(exc)) from None
        try:
            identity = IdentityConfig.from_environment(values)
        except IdentityError as exc:
            raise ConfigurationError(str(exc)) from None
        try:
            uploads = UploadSettings.from_environment(values)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from None
        try:
            validator = (
                ValidatorSettings(python=values["BUDDY_VALIDATOR_PYTHON"])
                if values.get("BUDDY_VALIDATOR_PYTHON")
                else None
            )
        except ValueError:
            raise ConfigurationError("Invalid BUDDY_VALIDATOR_PYTHON executable.") from None
        try:
            speech = SpeechSettings.from_environment(values)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from None
        if values.get("BUDDY_AGENT_ENABLED", "false") not in {"true", "false"}:
            raise ConfigurationError("BUDDY_AGENT_ENABLED must be true or false.")
        if values.get("BUDDY_AGENT_DIAGNOSTICS", "false") not in {"true", "false"}:
            raise ConfigurationError("BUDDY_AGENT_DIAGNOSTICS must be true or false.")
        diagnostic_session = values.get("BUDDY_AGENT_DIAGNOSTICS_SESSION_ID")
        if values.get("BUDDY_AGENT_DIAGNOSTICS") == "true" and not diagnostic_session:
            raise ConfigurationError(
                "BUDDY_AGENT_DIAGNOSTICS_SESSION_ID is required when diagnostics are enabled."
            )
        if values.get("BUDDY_AGENT_DIAGNOSTICS") != "true" and diagnostic_session:
            raise ConfigurationError(
                "BUDDY_AGENT_DIAGNOSTICS_SESSION_ID requires diagnostics to be enabled."
            )
        agent = None
        if values.get("BUDDY_AGENT_ENABLED") == "true":
            try:
                agent = AgentSettings(
                    values.get("BUDDY_COHERE_API_KEY", ""),
                    int(values["BUDDY_AGENT_MONTHLY_LIMIT"])
                    if values.get("BUDDY_AGENT_MONTHLY_LIMIT")
                    else None,
                    int(values.get("BUDDY_AGENT_REQUESTS_PER_MINUTE", "200")),
                    values.get("BUDDY_JEV_API_KEY") or None,
                    float(values.get("BUDDY_JEV_CONFIDENCE", "0.5")),
                    float(values.get("BUDDY_JEV_PRESENTING_FLOOR", "0.4")),
                    values.get("BUDDY_DECISION_PROVIDER", "jev"),
                    values.get("BUDDY_AGENT_DIAGNOSTICS", "false") == "true",
                    UUID(diagnostic_session) if diagnostic_session else None,
                    # Jev decides from every slide and current-slide action whenever a
                    # Jev key is configured: Cohere takes no part in slide decisions.
                    values.get(
                        "BUDDY_AGENT_CANDIDATE_MODE",
                        "direct_current" if values.get("BUDDY_JEV_API_KEY") else "semantic",
                    ),
                )
            except ValueError:
                raise ConfigurationError(
                    "Semantic agent requires a Cohere key; direct_current requires Jev only. "
                    "Agent accepts an optional positive monthly budget, "
                    "rate from 1 to 500 requests per minute, an optional Jev key with "
                    "confidence from 0.5 to 1, presenting-now floor from 0 to 1, and a "
                    "decision provider of jev, cohere or "
                    "jev+cohere."
                ) from None
        preflight = None
        if values.get("BUDDY_PREFLIGHT_ENABLED", "false") not in {"true", "false"}:
            raise ConfigurationError("BUDDY_PREFLIGHT_ENABLED must be true or false.")
        if values.get("BUDDY_PREFLIGHT_ENABLED") == "true":
            try:
                preflight = PreflightSettings.model_validate(
                    dict(
                        python=values["BUDDY_PREFLIGHT_PYTHON"],
                        region=values.get("BUDDY_AWS_REGION", "eu-central-1"),
                        profile=values.get("BUDDY_PREFLIGHT_PROFILE", "wide-1x"),
                        viewport_width=int(values.get("BUDDY_PREFLIGHT_WIDTH", "1280")),
                        viewport_height=int(values.get("BUDDY_PREFLIGHT_HEIGHT", "720")),
                    )
                )
            except (ValueError, KeyError):
                raise ConfigurationError(
                    "Preflight requires an approved installed Python executable."
                ) from None
        return cls(
            environment,
            hosts,
            values.get("BUDDY_BIND_HOST", "127.0.0.1"),
            port,
            timeout,
            database,
            identity,
            uploads,
            validator,
            WorkerSettings.from_environment(values),
            speech,
            EmbeddingSettings(values["BUDDY_COHERE_API_KEY"])
            if values.get("BUDDY_COHERE_API_KEY")
            else None,
            agent,
            preflight,
            KeySettings.from_environment(values),
        )
