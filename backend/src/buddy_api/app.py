"""Factory for a small real service; no private domain workflows in this increment."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from buddy_api import __version__
from buddy_api.agent_provider import (
    AgentSettings,
    CohereDecisionProvider,
    ConfidentFirstProvider,
    DecisionProvider,
    JevDecisionProvider,
)
from buddy_api.analysis.api import analysis_router
from buddy_api.auth import Authentication, auth_router
from buddy_api.authorization import private_router
from buddy_api.browser_return import browser_return_router
from buddy_api.config import Environment, Settings
from buddy_api.contracts import (
    ErrorData,
    ErrorDetail,
    ErrorResponse,
    HealthData,
    HealthResponse,
    LegacyHealthResponse,
    ReadyData,
    ReadyResponse,
    VersionData,
    VersionResponse,
)
from buddy_api.decision_tracing import DecisionTracer
from buddy_api.embeddings import CohereEmbeddings, EmbeddingFailure
from buddy_api.handoff import HandoffLimitMiddleware, handoff_router
from buddy_api.information_search import InformationSearchService, information_search_router
from buddy_api.library import library_router
from buddy_api.middleware import RequestContextMiddleware
from buddy_api.persistence.database import Database, DatabaseProbe
from buddy_api.preflight.api import preflight_router
from buddy_api.preflight.service import PreflightService
from buddy_api.presentation_agent import AgentConflict, AgentRuntime, agent_router
from buddy_api.presentation_candidates import CandidateAnalyses, candidate_router
from buddy_api.presentation_sessions import session_router
from buddy_api.processing.api import processing_router
from buddy_api.processing.queue import Queue
from buddy_api.processing.service import Processor
from buddy_api.provider_keys import PersonalKeys, provider_keys_router
from buddy_api.readiness import DependencyProbe, check_dependencies, validate_probes
from buddy_api.semantic_candidates import SemanticCandidates
from buddy_api.session_events import (
    SessionCommandLimitMiddleware,
    cleanup_events,
    session_event_router,
)
from buddy_api.slide_images import SlideImages, slide_image_router
from buddy_api.speech import DeepgramProvider, speech_router
from buddy_api.uploads.contracts import UploadError
from buddy_api.uploads.router import UploadMetadataLimitMiddleware, upload_router
from buddy_api.uploads.service import UploadService
from buddy_api.uploads.storage import SourceStorage, StorageProbe
from buddy_api.validation.api import validation_router
from buddy_api.validation.service import ValidationService
from buddy_api.validation.visual_qa import VisualQAService

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Malformed or disallowed request."},
    404: {"model": ErrorResponse, "description": "Resource not found."},
    405: {"model": ErrorResponse, "description": "Method not allowed."},
    422: {"model": ErrorResponse, "description": "Request validation failed."},
    500: {"model": ErrorResponse, "description": "An unexpected error occurred."},
    503: {"model": ErrorResponse, "description": "Service is not ready."},
}


def request_id(request: Request) -> str:
    identifier: str = request.state.request_id
    return identifier


logger = logging.getLogger(__name__)


def decision_providers(
    settings: AgentSettings, semantic: SemanticCandidates | None
) -> tuple[DecisionProvider, dict[str, DecisionProvider]]:
    """The server's default decider and the ones a presenter may pick (#243, #245).

    Jev decides by default; Cohere stays selectable. Without a Jev key only Cohere exists,
    so every choice decides with Cohere.
    """
    if settings.candidate_mode == "direct_current":
        assert settings.jev_api_key is not None
        jev_only = JevDecisionProvider(settings.jev_api_key, threshold=settings.jev_confidence)
        return jev_only, {"jev": jev_only}
    cohere = CohereDecisionProvider(
        settings, client=semantic.provider.client if semantic is not None else None
    )
    if settings.jev_api_key is None:
        if settings.decision_provider != "cohere":
            logger.warning("presentation_agent event=jev_unavailable decided_by=cohere")
        return cohere, {"cohere": cohere}
    jev = JevDecisionProvider(
        settings.jev_api_key,
        threshold=settings.jev_confidence,
        presenting_floor=settings.jev_presenting_floor,
    )
    default: DecisionProvider = (
        cohere
        if settings.decision_provider == "cohere"
        else jev
        if settings.decision_provider == "jev"
        else ConfidentFirstProvider(jev, cohere, settings.jev_confidence)
    )
    return default, {"jev": jev, "cohere": cohere}


def decision_provider(
    settings: AgentSettings, semantic: SemanticCandidates | None
) -> DecisionProvider:
    return decision_providers(settings, semantic)[0]


def create_app(
    settings: Settings | None = None,
    *,
    probes: Sequence[DependencyProbe] = (),
    upload_storage: SourceStorage | None = None,
) -> FastAPI:
    config = settings if settings is not None else Settings.from_environment()
    database = Database(config.database) if config.database is not None else None
    personal_keys = PersonalKeys(database, config.personal_keys)
    storage = upload_storage or (SourceStorage(config.uploads) if config.uploads else None)
    uploads = (
        UploadService(
            database,
            config.uploads,
            storage,
            owner_job_quota=config.worker.owner_quota if config.worker else 4,
        )
        if database and config.uploads and storage
        else None
    )
    dependencies = (
        DatabaseProbe(database),
        *((StorageProbe(storage),) if storage else ()),
        *probes,
    )
    validate_probes(dependencies)
    validator = (
        ValidationService(uploads, config.validator) if uploads and config.validator else None
    )
    visual_qa = (
        VisualQAService(uploads, validator, config.worker.region, credentials=personal_keys)
        if uploads is not None and validator is not None and config.worker is not None
        else None
    )
    # PDF checks run on the server (#135); PowerPoint checks are captured on the
    # owner's desktop and judged here with the API's own Bedrock access.
    preflight = (
        PreflightService(
            uploads,
            config.preflight,
            visual_qa=visual_qa,
            judge_region=config.worker.region if config.worker else None,
            credentials=personal_keys,
        )
        if uploads
        else None
    )
    started = False
    queue = Queue(config.worker) if config.worker and uploads else None
    processor = (
        Processor(database, storage, config.worker, queue, credentials=personal_keys)
        if database and storage and config.worker and queue
        else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal started
        started = True
        reconciler = asyncio.create_task(uploads.run_reconciliation()) if uploads else None

        async def reconcile_validation() -> None:
            while True:
                try:
                    assert validator is not None
                    await validator.reconcile()
                except UploadError:
                    pass  # Durable cleanup reservations remain for the next bounded retry.
                await asyncio.sleep(30)

        validation_cleanup = asyncio.create_task(reconcile_validation()) if validator else None
        preflight_worker = asyncio.create_task(preflight.run()) if preflight else None
        dispatch = asyncio.create_task(processor.dispatch()) if processor else None
        event_cleanup = asyncio.create_task(cleanup_events(database)) if database else None
        try:
            yield
        finally:
            started = False
            if preflight_worker:
                preflight_worker.cancel()
                with suppress(asyncio.CancelledError):
                    await preflight_worker
            if event_cleanup:
                event_cleanup.cancel()
                with suppress(asyncio.CancelledError):
                    await event_cleanup
            if dispatch:
                dispatch.cancel()
                with suppress(asyncio.CancelledError):
                    await dispatch
            if queue:
                queue.close()
            if reconciler:
                reconciler.cancel()
                with suppress(asyncio.CancelledError):
                    await reconciler
            if validation_cleanup:
                validation_cleanup.cancel()
                with suppress(asyncio.CancelledError):
                    await validation_cleanup
            if storage:
                await asyncio.to_thread(storage.close)
            semantic = getattr(_app.state, "semantic_candidates", None)
            semantic_provider = getattr(semantic, "provider", None)
            if semantic_provider is not None:
                await semantic_provider.aclose()
            if _app.state.presentation_agent is not None:
                await _app.state.presentation_agent.aclose()
            if _app.state.decision_tracer is not None:
                await _app.state.decision_tracer.aclose()
            if database is not None:
                await database.close()

    app = FastAPI(
        title="Buddy API",
        version=__version__,
        description="Versioned service foundation for the Buddy desktop client and workers.",
        lifespan=lifespan,
        docs_url="/docs"
        if config.environment not in {Environment.STAGING, Environment.PRODUCTION}
        else None,
        redoc_url=None,
        openapi_url="/openapi.json"
        if config.environment not in {Environment.STAGING, Environment.PRODUCTION}
        else None,
    )
    app.add_middleware(UploadMetadataLimitMiddleware)
    app.add_middleware(SessionCommandLimitMiddleware)
    app.add_middleware(HandoffLimitMiddleware)
    app.add_middleware(RequestContextMiddleware, allowed_hosts=config.allowed_hosts)
    app.state.personal_keys = personal_keys
    app.state.database = database
    app.state.candidate_analyses = CandidateAnalyses()
    app.state.authentication = Authentication(config.identity)
    app.state.speech_provider = DeepgramProvider(config.speech) if config.speech else None
    app.state.semantic_candidates = (
        SemanticCandidates(database, CohereEmbeddings(config.embeddings), credentials=personal_keys)
        if database is not None
        and config.embeddings is not None
        and not (config.agent and config.agent.candidate_mode == "direct_current")
        else None
    )
    app.state.uploads = uploads
    app.state.slide_images = SlideImages()
    # Optional Langfuse traces of live decisions, content-free (#263).
    app.state.decision_tracer = DecisionTracer.from_environment()
    app.state.presentation_agent = (
        AgentRuntime(config.agent, *decision_providers(config.agent, app.state.semantic_candidates))
        if config.agent
        else None
    )

    async def reserve_information_search_call() -> None:
        if database is not None and app.state.presentation_agent is not None:
            await app.state.presentation_agent.reserve(database)

    app.state.information_search = (
        InformationSearchService(
            config.agent,
            app.state.presentation_agent.provider.client,
            reserve_model_call=reserve_information_search_call,
        )
        if config.agent is not None and app.state.presentation_agent is not None
        else None
    )
    app.state.validator = validator
    app.state.preflight = preflight
    app.state.visual_qa = visual_qa
    app.state.worker_settings = config.worker
    app.include_router(provider_keys_router())
    app.include_router(auth_router(config.identity))
    app.include_router(session_event_router())
    app.include_router(browser_return_router())
    app.include_router(handoff_router(storage))
    app.include_router(private_router())
    app.include_router(library_router())
    app.include_router(analysis_router())
    app.include_router(session_router())
    app.include_router(candidate_router())
    app.include_router(agent_router())
    app.include_router(slide_image_router())
    app.include_router(speech_router(config.allowed_hosts))
    app.include_router(upload_router())
    app.include_router(validation_router())
    app.include_router(preflight_router())
    app.include_router(processing_router())
    app.include_router(information_search_router())

    @app.exception_handler(UploadError)
    async def upload_error(request: Request, exc: UploadError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after is not None else {}
        return JSONResponse(
            exc.body(request_id(request)).model_dump(), status_code=exc.status, headers=headers
        )

    @app.exception_handler(EmbeddingFailure)
    async def embedding_error(request: Request, exc: EmbeddingFailure) -> JSONResponse:
        messages = {
            "embedding_budget_exhausted": "The configured embedding call allowance is exhausted.",
            "embedding_index_not_ready": "Prepare this presentation before semantic retrieval.",
            "embedding_query_busy": "A recent query is still active; wait before retrying.",
            "embedding_preparation_busy": "Presentation preparation is busy; retry shortly.",
            "embedding_rate_limited": "The embedding provider is rate limited; retry later.",
        }
        known = set(messages) | {
            "embedding_document_limit",
            "embedding_input_limit",
            "embedding_provider_unavailable",
            "embedding_invalid_response",
            "embedding_invalid_index",
        }
        code = exc.code if exc.code in known else "embedding_provider_unavailable"
        body = ErrorResponse(
            error=ErrorData(
                code=code,
                message=messages.get(
                    code, "Semantic retrieval unavailable; retry with fresh context."
                ),
            ),
            request_id=request_id(request),
        )
        return JSONResponse(
            body.model_dump(), status_code=503, headers={"Cache-Control": "no-store"}
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        codes = {
            401: "unauthenticated",
            403: "forbidden",
            409: "conflict",
            404: "not_found",
            405: "method_not_allowed",
        }
        messages = {
            401: "Authentication required.",
            403: "Access denied.",
            409: "Operation conflicts with stored data.",
            404: "Resource not found.",
            405: "Method not allowed.",
        }
        code = (
            exc.code
            if isinstance(exc, AgentConflict)
            else codes.get(exc.status_code, "request_rejected")
        )
        message = (
            exc.public_message
            if isinstance(exc, AgentConflict)
            else messages.get(exc.status_code, "Request rejected.")
        )
        body = ErrorResponse(
            error=ErrorData(code=code, message=message), request_id=request_id(request)
        )
        return JSONResponse(body.model_dump(), status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Keep locations/types, never echo a submitted value or arbitrary validator message.
        details = [
            ErrorDetail(location=".".join(map(str, item["loc"])), code=item["type"])
            for item in exc.errors()
        ]
        body = ErrorResponse(
            error=ErrorData(
                code="validation_error", message="Request validation failed.", details=details
            ),
            request_id=request_id(request),
        )
        return JSONResponse(body.model_dump(), status_code=422)

    router = APIRouter(prefix="/api/v1", responses=ERROR_RESPONSES)

    @router.get("/health", response_model=HealthResponse, tags=["operations"])
    async def health(request: Request) -> HealthResponse:
        return HealthResponse(data=HealthData(), request_id=request_id(request))

    @router.get("/ready", response_model=ReadyResponse, tags=["operations"])
    async def ready(request: Request) -> ReadyResponse | JSONResponse:
        results = (
            await check_dependencies(dependencies, config.readiness_timeout) if started else []
        )
        if not started or any(result.status == "unavailable" for result in results):
            details = [
                ErrorDetail(location=result.name, code="dependency_unavailable")
                for result in results
                if result.status == "unavailable"
            ]
            if not started:
                details.insert(0, ErrorDetail(location="application", code="not_started"))
            body = ErrorResponse(
                error=ErrorData(code="not_ready", message="Service is not ready.", details=details),
                request_id=request_id(request),
            )
            return JSONResponse(body.model_dump(), status_code=503)
        return ReadyResponse(data=ReadyData(dependencies=results), request_id=request_id(request))

    @router.get("/version", response_model=VersionResponse, tags=["operations"])
    async def version(
        request: Request, api_version: str = Query("v1", pattern="^v1$")
    ) -> VersionResponse:
        # A small, useful typed query exercises request validation without adding a domain workflow.
        return VersionResponse(
            data=VersionData(version=__version__), request_id=request_id(request)
        )

    app.include_router(router)

    @app.get(
        "/health",
        response_model=LegacyHealthResponse,
        tags=["compatibility"],
        responses=ERROR_RESPONSES,
    )
    async def desktop_health(request: Request) -> LegacyHealthResponse:
        return LegacyHealthResponse(request_id=request_id(request))

    return app
