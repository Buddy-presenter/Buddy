"""Temporary staging bridge over the pinned pre-analysis image; no DDL or data rewrite."""

import runpy

from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from buddy_api.persistence import database
from buddy_api.persistence.errors import PersistenceUnavailable
from buddy_api.persistence.models import Base

OLD_HEAD = "0003_extractions"
FEATURE_HEAD = "0008_rollback_compatibility"
WORKER_HEAD = "0009_pdf_workers"
ANALYSIS_WORKER_HEAD = "0010_analysis_worker"
VISUAL_QA_HEAD = "0011_visual_qa_pending"
POWERPOINT_HEAD = "0012_powerpoint_analysis"
POWERPOINT_TOOLS_HEAD = "0013_powerpoint_tools"
POWERPOINT_ZOOM_HEAD = "0014_powerpoint_zoom"
SESSION_STATE_HEAD = "0014_session_state"
DECK_DELETION_HEAD = "0015_deck_deletion"
TOMBSTONE_ANALYSIS_CLEANUP_HEAD = "0016_tombstone_analysis_cleanup"
PDF_ACTION_POSITION_HEAD = "0017_pdf_action_position_limit"
SESSION_EVENTS_HEAD = "0018_session_events"
CANDIDATE_INDEX_HEAD = "0019_candidate_indexes"
PDF_CHECKPOINT_HEAD = "0020_pdf_checkpoints"
AGENT_QUOTA_HEAD = "0021_agent_quotas"
AGENT_REQUEST_WINDOW_HEAD = "0022_agent_request_window"
ANALYSIS_CORRECTIONS_HEAD = "0023_analysis_corrections"
PREFLIGHT_PUBLICATION_HEAD = "0024_preflight_publication"
MANUAL_ACTION_APPROVAL_HEAD = "0025_manual_action_approvals"
ACTION_NAME_OVERRIDE_HEAD = "0026_action_name_overrides"
PERSONAL_PROVIDER_KEYS_HEAD = "0027_personal_provider_keys"


async def check_ready(self):
    """Accept only the explicitly tested schemas, checking every legacy mapped column."""
    try:
        async with self.engine.connect() as connection:
            heads = set(
                (
                    await connection.execute(text("SELECT version_num FROM alembic_version"))
                ).scalars()
            )
            if heads not in (
                {OLD_HEAD},
                {FEATURE_HEAD},
                {WORKER_HEAD},
                {ANALYSIS_WORKER_HEAD},
                {VISUAL_QA_HEAD},
                {POWERPOINT_HEAD},
                {POWERPOINT_TOOLS_HEAD},
                {POWERPOINT_ZOOM_HEAD},
                {SESSION_STATE_HEAD},
                {DECK_DELETION_HEAD},
                {TOMBSTONE_ANALYSIS_CLEANUP_HEAD},
                {PDF_ACTION_POSITION_HEAD},
                {SESSION_EVENTS_HEAD},
                {CANDIDATE_INDEX_HEAD},
                {PDF_CHECKPOINT_HEAD},
                {AGENT_QUOTA_HEAD},
                {AGENT_REQUEST_WINDOW_HEAD},
                {ANALYSIS_CORRECTIONS_HEAD},
                {PREFLIGHT_PUBLICATION_HEAD},
                {MANUAL_ACTION_APPROVAL_HEAD},
                {ACTION_NAME_OVERRIDE_HEAD},
                {PERSONAL_PROVIDER_KEYS_HEAD},
            ):
                raise PersistenceUnavailable("Database is outside the tested compatibility window.")
            for table in Base.metadata.sorted_tables:
                await connection.execute(select(table).limit(0))
    except (SQLAlchemyError, OSError, TimeoutError):
        raise PersistenceUnavailable("Database compatibility readiness failed.") from None


def install() -> None:
    # Installed only in the bridge image. The normal application retains its
    # exact-head policy; no environment flag can enable this in feature images.
    database.Database.check_ready = check_ready


if __name__ == "__main__":
    install()
    runpy.run_module("buddy_api", run_name="__main__")
