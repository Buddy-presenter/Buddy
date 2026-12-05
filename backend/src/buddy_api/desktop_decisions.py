"""Owner-scoped desktop preparation; cached objects never replace authorization checks."""

import time
from dataclasses import replace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field, model_validator
from starlette.exceptions import HTTPException

from buddy_api.analysis.contracts import Model
from buddy_api.analysis.store import Analyses
from buddy_api.auth import Principal, authenticated
from buddy_api.presentation_agent import AgentInput, SessionView, read_input, request_focus
from buddy_api.presentation_candidates import shown_text
from buddy_api.presentation_sessions import FocusRegion
from buddy_decisions.provider import CONTRACT_VERSION


class ContextView(Model):
    expected_state_version: int = Field(ge=0, strict=True)
    active_slide_id: str | None = Field(default=None, min_length=1, max_length=128)
    focus_view: str | None = Field(default=None, pattern="^(slide|zoom_region|highlight_region)$")
    focus_region: FocusRegion | None = None
    known_identity: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def coherent(self) -> "ContextView":
        if (self.focus_view in {None, "slide"}) != (self.focus_region is None):
            raise ValueError("Focus must have matching geometry")
        return self


async def cached_input(
    request: Request, principal: Principal, identifier: UUID, values: SessionView
) -> AgentInput:
    runtime = request.app.state.presentation_agent
    if runtime is None or runtime.settings.candidate_mode != "direct_current":
        raise HTTPException(404, "Desktop preparation is unavailable.")
    now = time.monotonic()
    entries = runtime.desktop_inputs
    for key, (last_used, _) in tuple(entries.items()):
        if now - last_used > 60:
            entries.pop(key, None)
    key = (principal.id, identifier)
    cached = entries.get(key)
    previous = cached[1] if cached else None
    if previous is not None:
        current = values.active_slide_id or previous.current
        if current not in {slide.slide_id for slide in previous.analysis.slides}:
            raise HTTPException(422, "Unknown slide.")
        focus, region = request_focus(
            persisted_slide_id=previous.current,
            persisted_focus_view=previous.focus,
            persisted_focus_region=previous.focus_region.model_dump()
            if previous.focus_region
            else None,
            local_slide_id=current,
            local_focus_view=values.focus_view,
            local_focus_region=values.focus_region,
        )
        previous = replace(previous, current=current, focus=focus, focus_region=region)
    # read_input checks ownership, session/source/analysis/runtime/evidence and name
    # revisions in ONE database query on a hit, before reusing the object. A replica
    # miss reloads normally. The existing post-provider authoritative recheck remains.
    source = await read_input(request, principal, identifier, values, previous=previous)
    if len(entries) >= 64 and key not in entries:
        entries.pop(min(entries, key=lambda k: entries[k][0]))
    entries[key] = (now, source)
    return source


def context_router() -> APIRouter:
    router = APIRouter()

    @router.post("/{identifier}/decision-context")
    async def context(
        identifier: UUID,
        values: ContextView,
        request: Request,
        response: Response,
        principal: Annotated[Principal, Depends(authenticated)],
    ) -> dict[str, object]:
        response.headers["Cache-Control"] = "no-store"
        source = await cached_input(request, principal, identifier, values)
        provider = request.app.state.presentation_agent.provider_for(None)
        metadata = {
            "contract": CONTRACT_VERSION,
            "session_id": str(identifier),
            "owner_id": str(principal.id),
            "identity": source.identity,
            "threshold": getattr(provider, "threshold", 0.5),
            "presenting_floor": getattr(provider, "presenting_floor", 0.4),
        }
        if values.known_identity == source.identity:
            return {**metadata, "unchanged": True}
        # Export the canonical definitions for desktop hash/evidence verification.
        # Extraction-derived captions travel separately, so they never mutate hashes.
        async with request.app.state.database.sessions() as db:
            analysis = await Analyses(db).read(source.analysis.id, owner_id=principal.id)
        fresh = await read_input(request, principal, identifier, values, previous=source)
        if fresh.identity != source.identity:
            raise HTTPException(409, "Saved choices changed; retry presentation preparation.")
        return {
            **metadata,
            "unchanged": False,
            "analysis": analysis.model_dump(mode="json"),
            "captions": {
                slide.slide_id: {
                    action.action.instance_id: shown_text(source.analysis, action)
                    for action in slide.actions
                }
                for slide in source.analysis.slides
            },
        }

    return router
