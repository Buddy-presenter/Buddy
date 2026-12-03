"""Owner-authored voice names for saved actions."""

import hashlib
import json
from uuid import UUID

from pydantic import Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from buddy_api.analysis.contracts import Model
from buddy_api.analysis.store import Analyses
from buddy_api.persistence.errors import PersistenceConflict, RecordNotFound
from buddy_api.persistence.models import ActionNameOverride, AnalysisVersion, Deck, SlideAction


class ActionNameRequest(Model):
    expected_analysis_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_action_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def normalized_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value or len(value) > 128:
            raise ValueError("Action name must contain 1 to 128 characters.")
        return value


class ActionNameOutcome(Model):
    analysis_id: UUID
    action_instance_id: str = Field(min_length=1, max_length=128)
    name: str


def _request_sha256(analysis_id: UUID, instance_id: str, inputs: ActionNameRequest) -> str:
    value = {
        "analysis_id": str(analysis_id),
        "action_instance_id": instance_id,
        **inputs.model_dump(mode="json"),
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


async def set_action_name(
    session: AsyncSession,
    *,
    owner_id: UUID,
    analysis_id: UUID,
    instance_id: str,
    request_id: UUID,
    inputs: ActionNameRequest,
) -> ActionNameOutcome:
    """Append a canonical voice-name override without changing generated action identity."""
    request_sha = _request_sha256(analysis_id, instance_id, inputs)
    prior = await session.scalar(
        select(ActionNameOverride).where(
            ActionNameOverride.owner_id == owner_id, ActionNameOverride.request_id == request_id
        )
    )
    if prior is not None:
        if prior.request_sha256 != request_sha:
            raise PersistenceConflict("Name request ID already has different content.")
        return ActionNameOutcome(
            analysis_id=analysis_id, action_instance_id=instance_id, name=prior.name
        )

    value = await session.scalar(
        select(AnalysisVersion)
        .where(AnalysisVersion.id == analysis_id, AnalysisVersion.owner_id == owner_id)
        .with_for_update()
    )
    if value is None:
        raise RecordNotFound("Owned analysis was not found.")
    latest = await Analyses(session).latest_for_deck(value.deck_id, owner_id=owner_id)
    if latest.id != value.id:
        raise PersistenceConflict("This analysis is no longer current. Refresh Review first.")
    deck = await session.scalar(
        select(Deck).where(Deck.id == value.deck_id, Deck.owner_id == owner_id)
    )
    provenance = value.provenance or {}
    if (
        deck is None
        or deck.source_revision != provenance.get("source_revision")
        or deck.source_sha256 != provenance.get("source_sha256")
        or value.content_sha256 != inputs.expected_analysis_sha256
    ):
        raise PersistenceConflict("The presentation source or analysis changed. Refresh Review.")
    action = await session.scalar(
        select(SlideAction)
        .where(
            SlideAction.analysis_id == value.id,
            SlideAction.owner_id == owner_id,
            SlideAction.instance_id == instance_id,
        )
        .with_for_update()
    )
    if action is None:
        raise RecordNotFound("The action is not part of this analysis.")
    if action.content_sha256 != inputs.expected_action_sha256:
        raise PersistenceConflict("The action changed. Refresh Review and retry.")
    previous = await session.scalar(
        select(ActionNameOverride)
        .where(ActionNameOverride.action_id == action.id)
        .order_by(ActionNameOverride.sequence.desc())
        .limit(1)
        .with_for_update()
    )
    session.add(
        ActionNameOverride(
            owner_id=owner_id,
            action_id=action.id,
            analysis_id=value.id,
            deck_id=value.deck_id,
            sequence=previous.sequence + 1 if previous else 0,
            name=inputs.name,
            action_sha256=action.content_sha256,
            request_id=request_id,
            request_sha256=request_sha,
        )
    )
    await session.flush()
    return ActionNameOutcome(analysis_id=value.id, action_instance_id=instance_id, name=inputs.name)
