"""Owner-authorized, bounded reads for the saved presentation review workspace."""

import hashlib
import http.client
import json
import math
from dataclasses import dataclass
from importlib.resources import files
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
from uuid import UUID, uuid4

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from buddy_desktop.config import AppConfig
from buddy_desktop.library_service import LibraryAccessExpired
from buddy_desktop.presentation_service import DownloadedPDF, PresentationService
from buddy_desktop.services import NoRedirects, ServiceError

MAX_ANALYSIS_BYTES = 16 * 1024 * 1024 + 65536
MAX_EVIDENCE_BYTES = 16 * 1024 * 1024
VISUAL_QA_REQUEST_TIMEOUT = 180.0


@dataclass(frozen=True)
class ReviewSummary:
    status: str
    text: str | None
    reason: str | None


@dataclass(frozen=True)
class ReviewEvidence:
    id: UUID
    kind: str
    sha256: str


@dataclass(frozen=True)
class ReviewAction:
    instance_id: str
    purpose: str
    action_type: str
    version: str
    region: tuple[float, float, float, float]
    state: str
    usable: bool
    validation_kind: str
    semantic_verified: bool
    evidence: tuple[ReviewEvidence, ...]
    reasons: tuple[str, ...]
    profile: str
    validator_version: str
    renderer_version: str
    validation_id: UUID | None
    raw: dict[str, Any] | None = None
    runtime_version: str | None = None
    action_sha256: str | None = None
    corrected: bool = False
    runtime_platform: str | None = None
    # Slide text the action shows: PDF grounding quote or PowerPoint target/shape text.
    # Used only to match spoken commands on the device (#239); never logged.
    shown_text: str | None = None
    manual_approved: bool = False
    voice_name: str | None = None


@dataclass(frozen=True)
class ReviewSlide:
    slide_id: str
    width: float
    height: float
    summary: ReviewSummary
    actions: tuple[ReviewAction, ...]
    native_slide_id: int = 0


@dataclass(frozen=True)
class ReviewAnalysis:
    id: UUID
    deck_id: UUID
    version: int
    publication: str
    action_limit_reached: bool
    source_revision: str | None
    source_sha256: str | None
    presentation_summary: ReviewSummary
    slides: tuple[ReviewSlide, ...]
    source_format: str = "pdf"
    render_id: str = ""
    office_safe: bool = False
    analysis_sha256: str | None = None


@dataclass(frozen=True)
class DownloadedPowerPoint:
    content: bytes
    deck_id: str
    revision: str


def _dict(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError
    return value


def _text(value: object, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 16000:
        raise ValueError
    return value


def _required_text(value: object) -> str:
    result = _text(value)
    assert result is not None
    return result


def _summary(value: object) -> ReviewSummary:
    row = _dict(value)
    status = row.get("status")
    if status not in {"pending", "available", "unavailable"}:
        raise ValueError
    text = _text(row.get("text"), optional=True)
    reason = _text(row.get("reason"), optional=True)
    if status == "available" and (text is None or reason is not None):
        raise ValueError
    if status != "available" and text is not None:
        raise ValueError
    if status == "unavailable" and reason is None:
        raise ValueError
    return ReviewSummary(status, text, reason)


def parse_analysis(payload: object, expected_deck: UUID) -> ReviewAnalysis:
    data = _dict(_dict(payload).get("data"))
    identifier, deck_id = UUID(str(data["id"])), UUID(str(data["deck_id"]))
    if deck_id != expected_deck:
        raise ValueError
    action_limit_reached = data.get("action_limit_reached", False)
    if type(action_limit_reached) is not bool:
        raise ValueError
    inputs = data.get("inputs")
    source_format = data.get("source_format", "pdf")
    if source_format not in {"pdf", "pptx"}:
        raise ValueError
    powerpoint = source_format == "pptx"
    native_ids: dict[str, int] = {}
    render_id = ""
    office_safe = False
    summary = ReviewSummary("unavailable", None, "This analysis predates the review format.")
    source_revision = source_sha256 = None
    widths: dict[str, tuple[float, float]] = {}
    shown_texts: dict[str, str] = {}
    if inputs is not None:
        input_data = _dict(inputs)
        grounding = input_data.get("grounding")
        # Optional metadata: a malformed entry is skipped, never fatal to the review.
        for entry in grounding[:1000] if isinstance(grounding, list) else ():
            trace = entry.get("trace") if isinstance(entry, dict) else None
            text = trace.get("target_text") if isinstance(trace, dict) else None
            grounded_id = entry.get("instance_id") if isinstance(entry, dict) else None
            if isinstance(grounded_id, str) and isinstance(text, str) and text.strip():
                shown_texts[grounded_id] = " ".join(text.split())[:300]
        if input_data.get("source_format", "pdf") != source_format:
            raise ValueError
        if powerpoint:
            if (
                input_data.get("schema_version") != "buddy.powerpoint.analysis.v2"
                or input_data.get("catalog_version") != "powerpoint-2"
                or input_data.get("renderer_version") != "desktop-powerpoint-2"
                or input_data.get("display_profile") != "windows-powerpoint-2"
                or input_data.get("validator_version") != "powerpoint-executor-2"
            ):
                raise ValueError
            office_safe = input_data.get("office_safe") is True
        source_revision = _required_text(input_data.get("source_revision"))
        source_sha256 = _required_text(input_data.get("source_sha256"))
        if len(source_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in source_sha256
        ):
            raise ValueError
        manifest = _dict(input_data["manifest"])
        render_id = _required_text(manifest.get("render_id"))
        if powerpoint and (
            manifest.get("source_format") != "pptx" or manifest.get("version") != "powerpoint-2"
        ):
            raise ValueError
        if str(manifest["deck_id"]) != str(deck_id):
            raise ValueError
        rendered = manifest["slides"]
        if not isinstance(rendered, list) or not 1 <= len(rendered) <= 500:
            raise ValueError
        for slide in rendered:
            slide = _dict(slide)
            source = _dict(slide["source"])
            if not powerpoint and source.get("units", "source_pixels") != "source_pixels":
                raise ValueError
            width, height = source["width"], source["height"]
            current_slide_id = _required_text(slide.get("slide_id"))
            if (
                (type(width) not in (int, float) if powerpoint else type(width) is not int)
                or (type(height) not in (int, float) if powerpoint else type(height) is not int)
                or not math.isfinite(width)
                or not math.isfinite(height)
                or min(width, height) <= 0
                or max(width, height) > 16384
                or current_slide_id in widths
            ):
                raise ValueError
            widths[current_slide_id] = (width, height)
            if powerpoint:
                native = slide.get("native_slide_id")
                if type(native) is not int or native <= 0 or source.get("units") != "slide_points":
                    raise ValueError
                native_ids[current_slide_id] = native
        summary = _summary(input_data["presentation_summary"])
    raw_slides = data.get("slides")
    if not isinstance(raw_slides, list) or len(raw_slides) > 500:
        raise ValueError
    slides: list[ReviewSlide] = []
    for raw in raw_slides:
        row = _dict(raw)
        slide_id = _required_text(row.get("slide_id"))
        if slide_id not in widths:
            raise ValueError
        raw_actions = row.get("actions")
        if not isinstance(raw_actions, list) or len(raw_actions) > 1000:
            raise ValueError
        actions: list[ReviewAction] = []
        for item in raw_actions:
            result = _dict(item)
            action = _dict(result.get("action"))
            if action.get("source_format", "pdf") != source_format:
                raise ValueError
            if powerpoint:
                definition = json.loads(
                    files("buddy_desktop")
                    .joinpath("powerpoint_contracts", "action-v2.schema.json")
                    .read_text()
                )
                try:
                    Draft202012Validator(definition).validate(action)
                except Exception:
                    raise ValueError("Invalid PowerPoint action") from None
            elif action.get("version") != "1.1":
                raise ValueError
            params = _dict(action.get("params"))
            if not powerpoint and set(params) != {"region"}:
                raise ValueError
            region = _dict(params.get("region"))
            rect: list[float] = []
            for key in ("x", "y", "width", "height"):
                value = region.get(key)
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    raise ValueError
                rect.append(float(value))
            x, y, width, height = rect
            if not all(math.isfinite(value) for value in (x, y, width, height)):
                raise ValueError
            page_width, page_height = widths[slide_id]
            if (
                min(x, y) < 0
                or min(width, height) <= 0
                or x + width > page_width
                or y + height > page_height
            ):
                raise ValueError
            validation = result.get("validation")
            evidence: list[ReviewEvidence] = []
            reasons: tuple[str, ...] = ()
            validation_id = None
            runtime_version = None
            validation_kind = "execution"
            semantic_verified = False
            profile = _required_text(_dict(inputs).get("display_profile")) if inputs else "unknown"
            validator = (
                _required_text(_dict(inputs).get("validator_version")) if inputs else "unknown"
            )
            renderer = (
                _required_text(_dict(inputs).get("renderer_version")) if inputs else "unknown"
            )
            if validation is not None:
                validation = _dict(validation)
                validation_kind = validation.get("validation_kind", "execution")
                semantic_verified = validation.get("semantic_verified", False)
                if (
                    validation_kind not in {"execution", "visual"}
                    or type(semantic_verified) is not bool
                ):
                    raise ValueError
                if semantic_verified and not (
                    validation_kind == "visual" and validation.get("state") == "validated"
                ):
                    raise ValueError
                if (
                    validation_kind == "visual"
                    and validation.get("state") == "validated"
                    and not semantic_verified
                ):
                    raise ValueError
                validation_id = UUID(str(validation["validation_id"]))
                if validation.get("validator_version") == "desktop-preflight-1" and (
                    validation.get("display_profile") not in {"wide-1x", "wide-2x"}
                    or (
                        validation.get("state") == "validated"
                        and validation.get("runtime_platform") not in {"win32", "darwin"}
                    )
                ):
                    raise ValueError
                if validation.get("source_format", "pdf") != source_format:
                    raise ValueError
                runtime_version = _text(validation.get("runtime_version"), optional=True)
                if powerpoint and result.get("state") == "validated" and not runtime_version:
                    raise ValueError
                if (
                    validation.get("analysis_id") != str(identifier)
                    or validation.get("analysis_sha256") != data.get("analysis_sha256")
                    or validation.get("instance_id") != action.get("instance_id")
                    or validation.get("action_sha256")
                    != hashlib.sha256(
                        json.dumps(
                            action, sort_keys=True, separators=(",", ":"), allow_nan=False
                        ).encode()
                    ).hexdigest()
                    or (
                        validation_kind != "visual" and validation.get("display_profile") != profile
                    )
                    or (
                        validation.get("validator_version") != validator
                        and not (
                            validation_kind == "visual"
                            and validation.get("validator_version") == "desktop-preflight-1"
                        )
                        and not (
                            powerpoint
                            and action.get("type") == "zoom_region"
                            and validator == "powerpoint-executor-2"
                            and validation.get("validator_version")
                            in {"powerpoint-executor-3", "powerpoint-executor-4"}
                        )
                    )
                    or validation.get("renderer_version") != renderer
                ):
                    raise ValueError
                evidence_rows = validation.get("evidence")
                raw_reasons = validation.get("reasons")
                if (
                    validation.get("state") != result.get("state")
                    or not isinstance(evidence_rows, list)
                    or len(evidence_rows) > 20
                    or not isinstance(raw_reasons, list)
                    or len(raw_reasons) > 20
                ):
                    raise ValueError
                for evidence_row in evidence_rows:
                    evidence_data = _dict(evidence_row)
                    kind = _required_text(evidence_data.get("kind"))
                    evidence_sha256 = _required_text(evidence_data.get("sha256"))
                    if kind not in {"executor_result", "before_image", "after_image", "report"}:
                        raise ValueError
                    if len(evidence_sha256) != 64 or any(
                        char not in "0123456789abcdef" for char in evidence_sha256
                    ):
                        raise ValueError
                    evidence.append(
                        ReviewEvidence(
                            UUID(str(evidence_data["id"])),
                            kind,
                            evidence_sha256,
                        )
                    )
                reasons = tuple(_required_text(reason) for reason in raw_reasons)
            if not powerpoint and action.get("type") not in {"zoom_region", "highlight_region"}:
                raise ValueError
            if inputs is not None:
                manifest = _dict(_dict(inputs)["manifest"])
                if (
                    str(action.get("deck_id")) != str(deck_id)
                    or str(action.get("render_id")) != str(manifest["render_id"])
                    or str(action.get("slide_id")) != slide_id
                ):
                    raise ValueError
            if result.get("state") not in {"candidate", "validated", "rejected", "needs-review"}:
                raise ValueError
            if type(result.get("usable")) is not bool:
                raise ValueError
            result_semantic_verified = result.get("semantic_verified", semantic_verified)
            if (
                type(result_semantic_verified) is not bool
                or result_semantic_verified != semantic_verified
            ):
                raise ValueError
            # A PowerPoint action can be execution validated today and may later
            # receive independent visual proof. Keep those two claims distinct.
            manual_approved = result.get("manual_approved", False)
            if type(manual_approved) is not bool:
                raise ValueError
            voice_name = result.get("voice_name")
            if voice_name is not None and (
                not isinstance(voice_name, str) or not voice_name.strip() or len(voice_name) > 128
            ):
                raise ValueError
            usable = manual_approved or (
                result["state"] == "validated" and result_semantic_verified
            )
            legacy_execution = (
                "semantic_verified" not in result
                and isinstance(validation, dict)
                and "semantic_verified" not in validation
                and "validation_kind" not in validation
            )
            if result["usable"] != usable and not legacy_execution:
                raise ValueError
            if (
                powerpoint
                and result["usable"]
                and not manual_approved
                and validation_kind != "visual"
                and (
                    validation is None
                    or not evidence
                    or reasons
                    or not runtime_version
                    or profile != "windows-powerpoint-2"
                    or validator != "powerpoint-executor-2"
                    or renderer != "desktop-powerpoint-2"
                )
            ):
                raise ValueError
            if result["state"] == "validated" and not semantic_verified:
                reasons = (*reasons, "visual_verification_required")
            actions.append(
                ReviewAction(
                    _required_text(action.get("instance_id")),
                    _required_text(action.get("purpose")),
                    _required_text(action.get("type")),
                    _required_text(action.get("version")),
                    (x, y, width, height),
                    result["state"],
                    usable,
                    validation_kind,
                    result_semantic_verified,
                    tuple(evidence),
                    tuple(r for r in reasons if r is not None),
                    validation.get("display_profile", profile)
                    if isinstance(validation, dict)
                    else profile,
                    validation.get("validator_version", validator)
                    if isinstance(validation, dict)
                    else validator,
                    renderer,
                    validation_id,
                    action,
                    runtime_version,
                    hashlib.sha256(
                        json.dumps(
                            action, sort_keys=True, separators=(",", ":"), allow_nan=False
                        ).encode()
                    ).hexdigest(),
                    bool(isinstance(validation, dict) and validation.get("executed_action")),
                    validation.get("runtime_platform") if isinstance(validation, dict) else None,
                    shown_texts.get(str(action.get("instance_id")))
                    or next(
                        (
                            " ".join(value.split())[:300]
                            for key in ("target_text", "text")
                            if isinstance(value := params.get(key), str) and value.strip()
                        ),
                        None,
                    ),
                    manual_approved,
                    voice_name,
                )
            )
        slides.append(
            ReviewSlide(
                slide_id,
                *widths[slide_id],
                _summary(row["summary"]),
                tuple(actions),
                native_ids.get(slide_id, 0),
            )
        )
    if inputs is not None and [slide.slide_id for slide in slides] != list(widths):
        raise ValueError
    if type(data.get("version")) is not int or data["version"] < 1:
        raise ValueError
    if data.get("publication") not in {"legacy", "partial", "awaiting_validation", "published"}:
        raise ValueError
    if inputs is None and (data["publication"] != "legacy" or slides):
        raise ValueError
    analysis_sha256 = _text(data.get("analysis_sha256"), optional=True)
    if analysis_sha256 is not None and (
        len(analysis_sha256) != 64
        or any(char not in "0123456789abcdef" for char in analysis_sha256)
    ):
        raise ValueError
    return ReviewAnalysis(
        identifier,
        deck_id,
        data["version"],
        data["publication"],
        action_limit_reached,
        source_revision,
        source_sha256,
        summary,
        tuple(slides),
        source_format,
        render_id,
        office_safe,
        analysis_sha256,
    )


class PDFAnalysisUpgradeRequired(ServiceError):
    """The server requires the versioned PDF analysis endpoint."""


class ReviewService:
    def __init__(self, config: AppConfig, access: str):
        self.config, self.access = config, access

    def _get(
        self, path: str, *, accept: str, limit: int, allowed_types: set[str] | None = None
    ) -> tuple[bytes, Any]:
        request = Request(
            self.config.api_url + path,
            headers={"Authorization": "Bearer " + self.access, "Accept": accept},
        )
        timeout = (
            max(120.0, self.config.request_timeout)
            if path.endswith("/powerpoint-source") or "/evidence/" in path
            else self.config.request_timeout
        )
        try:
            with build_opener(NoRedirects()).open(request, timeout=timeout) as response:
                content = response.read(limit + 1)
                if len(content) > limit or response.headers.get_content_type() not in (
                    allowed_types or {accept}
                ):
                    raise ValueError
                return content, response.headers
        except HTTPError as exc:
            status = exc.code
            exc.close()
            if status in {401, 403}:
                raise LibraryAccessExpired("Sign in again to access this saved review.") from None
            if status == 404:
                raise ServiceError(
                    "No saved analysis is available for this presentation yet."
                ) from None
            if status == 409:
                raise PDFAnalysisUpgradeRequired(
                    "The saved review requires a newer contract."
                ) from None
            if status == 429:
                raise ServiceError("Too many requests. Wait a minute, then retry.") from None
            raise ServiceError(
                "Saved review unavailable. Check the backend and try again."
            ) from None
        except (URLError, OSError, http.client.HTTPException):
            raise ServiceError(
                "Cannot reach the saved review. Check the backend and retry."
            ) from None
        except ValueError:
            raise ServiceError(
                "The backend returned an invalid or oversized review response."
            ) from None

    def analysis(self, deck_id: UUID, source_format: str = "pdf") -> ReviewAnalysis:
        if source_format not in {"pdf", "pptx"}:
            raise ServiceError("Unsupported saved analysis format.")
        path = (
            f"/api/v2/analyses/powerpoint/by-deck/{deck_id}"
            if source_format == "pptx"
            else f"/api/v1/analyses/by-deck/{deck_id}"
        )
        try:
            content, _ = self._get(path, accept="application/json", limit=MAX_ANALYSIS_BYTES)
        except PDFAnalysisUpgradeRequired:
            if source_format != "pdf":
                raise
            content, _ = self._get(
                f"/api/v2/analyses/pdf/by-deck/{deck_id}",
                accept="application/json",
                limit=MAX_ANALYSIS_BYTES,
            )
        try:
            result = parse_analysis(json.loads(content), deck_id)
            if result.source_format != source_format:
                raise ValueError("The saved analysis format differs from its read contract.")
            return result
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ServiceError(
                "The saved analysis is inconsistent. Refresh or contact support."
            ) from None

    def correct_action(
        self,
        analysis: ReviewAnalysis,
        action: ReviewAction,
        *,
        region: tuple[float, float, float, float] | None = None,
        disable: bool = False,
    ) -> ReviewAnalysis:
        """Persist an owner correction, then fetch the new immutable revision."""
        if (region is None) == (not disable) or action.raw is None or not action.action_sha256:
            raise ServiceError("Select a supported action correction.")
        if analysis.analysis_sha256 is None:
            raise ServiceError("This analysis cannot be edited. Refresh the saved review.")
        body: dict[str, Any] = {
            "expected_analysis_sha256": analysis.analysis_sha256,
            "expected_action_sha256": action.action_sha256,
            "operation": "disable" if disable else "set_region",
        }
        if region is not None:
            body["region"] = dict(zip(("x", "y", "width", "height"), region, strict=True))
        path = f"/api/v1/analyses/{analysis.id}/actions/{action.instance_id}/correction"
        request = Request(
            self.config.api_url + path,
            data=json.dumps(body, separators=(",", ":"), allow_nan=False).encode(),
            headers={
                "Authorization": "Bearer " + self.access,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            method="POST",
        )
        try:
            with build_opener(NoRedirects()).open(
                request, timeout=self.config.request_timeout
            ) as response:
                content = response.read(65537)
                if (
                    len(content) > 65536
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
            result = _dict(json.loads(content))
            data = _dict(result.get("data"))
            if (
                data.get("source_analysis_id") != str(analysis.id)
                or data.get("source_version") != analysis.version
                or data.get("result_version") != analysis.version + 1
                or data.get("operation") != body["operation"]
            ):
                raise ValueError
            updated = self.analysis(analysis.deck_id, analysis.source_format)
            if updated.version != data["result_version"]:
                raise ValueError
            return updated
        except HTTPError as exc:
            status = exc.code
            message = "Correction could not be saved. Refresh the review and try again."
            try:
                error_body = json.loads(exc.read(65536))
                detail = error_body.get("detail") if isinstance(error_body, dict) else None
                if isinstance(detail, str) and detail:
                    message = detail[:500]
            except (ValueError, OSError):
                pass
            exc.close()
            if status in {401, 403}:
                raise LibraryAccessExpired("Sign in again to edit this saved review.") from None
            if status == 409:
                raise ServiceError(message) from None
            if status == 404:
                raise ServiceError("This action or presentation is no longer available.") from None
            if status == 422:
                raise ServiceError(message) from None
            raise ServiceError(
                "Correction could not be saved. Check the backend and retry."
            ) from None
        except (URLError, OSError, http.client.HTTPException):
            raise ServiceError("Cannot reach saved Review. Retry the correction.") from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ServiceError("The backend returned an invalid correction result.") from None

    def set_manual_approval(
        self, analysis: ReviewAnalysis, action: ReviewAction, *, approve: bool
    ) -> ReviewAnalysis:
        """Change explicit owner approval, then read the persisted action state."""
        if action.raw is None or not action.action_sha256 or not analysis.analysis_sha256:
            raise ServiceError("This action cannot be manually approved. Refresh Review.")
        body = {
            "expected_analysis_sha256": analysis.analysis_sha256,
            "expected_action_sha256": action.action_sha256,
            "operation": "approve" if approve else "revoke",
        }
        path = f"/api/v2/analyses/{analysis.id}/actions/{action.instance_id}/manual-approval"
        request = Request(
            self.config.api_url + path,
            data=json.dumps(body, separators=(",", ":"), allow_nan=False).encode(),
            headers={
                "Authorization": "Bearer " + self.access,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            method="POST",
        )
        try:
            with build_opener(NoRedirects()).open(
                request, timeout=self.config.request_timeout
            ) as response:
                content = response.read(65537)
                if (
                    len(content) > 65536
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
            data = _dict(_dict(json.loads(content)).get("data"))
            if (
                data.get("analysis_id") != str(analysis.id)
                or data.get("action_instance_id") != action.instance_id
                or data.get("operation") != body["operation"]
                or data.get("manual_approved") is not approve
            ):
                raise ValueError
            updated = self.analysis(analysis.deck_id, analysis.source_format)
            if updated.id != analysis.id or updated.version != analysis.version:
                raise ValueError
            return updated
        except HTTPError as exc:
            status = exc.code
            message = "Action approval could not be saved. Refresh Review and try again."
            try:
                body_data = json.loads(exc.read(65536))
                detail = body_data.get("detail") if isinstance(body_data, dict) else None
                if isinstance(detail, str) and detail:
                    message = detail[:500]
            except (ValueError, OSError):
                pass
            exc.close()
            if status in {401, 403}:
                raise LibraryAccessExpired("Sign in again to edit this saved review.") from None
            if status in {404, 409, 422}:
                raise ServiceError(message) from None
            raise ServiceError("Action approval could not be saved. Check the backend.") from None
        except (URLError, OSError, http.client.HTTPException):
            raise ServiceError("Cannot reach saved Review. Retry the action approval.") from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ServiceError("The backend returned an invalid approval result.") from None

    def set_action_name(
        self, analysis: ReviewAnalysis, action: ReviewAction, *, name: str
    ) -> ReviewAnalysis:
        """Persist an owner-authored voice label and reload the canonical analysis."""
        if action.raw is None or not action.action_sha256 or not analysis.analysis_sha256:
            raise ServiceError("This action cannot be renamed. Refresh Review.")
        name = " ".join(name.split())
        if not name or len(name) > 128:
            raise ServiceError("Action names must contain 1 to 128 characters.")
        body = {
            "expected_analysis_sha256": analysis.analysis_sha256,
            "expected_action_sha256": action.action_sha256,
            "name": name,
        }
        path = f"/api/v2/analyses/{analysis.id}/actions/{action.instance_id}/name"
        request = Request(
            self.config.api_url + path,
            data=json.dumps(body, separators=(",", ":"), allow_nan=False).encode(),
            headers={
                "Authorization": "Bearer " + self.access,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            method="POST",
        )
        try:
            with build_opener(NoRedirects()).open(
                request, timeout=self.config.request_timeout
            ) as response:
                content = response.read(65537)
                if (
                    len(content) > 65536
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
            data = _dict(_dict(json.loads(content)).get("data"))
            if (
                data.get("analysis_id") != str(analysis.id)
                or data.get("action_instance_id") != action.instance_id
                or data.get("name") != name
            ):
                raise ValueError
            updated = self.analysis(analysis.deck_id, analysis.source_format)
            updated_action = next(
                (
                    a
                    for slide in updated.slides
                    for a in slide.actions
                    if a.instance_id == action.instance_id
                ),
                None,
            )
            if (
                updated.id != analysis.id
                or updated_action is None
                or updated_action.voice_name != name
            ):
                raise ValueError
            return updated
        except HTTPError as exc:
            status = exc.code
            message = "Action name could not be saved. Refresh Review and try again."
            try:
                body_data = json.loads(exc.read(65536))
                detail = body_data.get("detail") if isinstance(body_data, dict) else None
                if isinstance(detail, str) and detail:
                    message = detail[:500]
            except (ValueError, OSError):
                pass
            exc.close()
            if status in {401, 403}:
                raise LibraryAccessExpired("Sign in again to edit this saved review.") from None
            if status in {404, 409, 422}:
                raise ServiceError(message) from None
            raise ServiceError("Action name could not be saved. Check the backend.") from None
        except (URLError, OSError, http.client.HTTPException):
            raise ServiceError("Cannot reach saved Review. Retry the action name change.") from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ServiceError("The backend returned an invalid action name result.") from None

    def visual_qa(self, analysis: ReviewAnalysis, action: ReviewAction) -> ReviewAnalysis:
        """Ask the backend to execute, inspect and persist a visual verdict."""
        if analysis.source_format != "pdf":
            raise ServiceError("Visual verification is currently available for PDF actions only.")
        if action.raw is None or not action.instance_id:
            raise ServiceError("Select a saved action to verify.")
        path = f"/api/v1/analyses/{analysis.id}/actions/{action.instance_id}/visual-qa"
        request = Request(
            self.config.api_url + path,
            data=b"{}",
            headers={
                "Authorization": "Bearer " + self.access,
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
            },
            method="POST",
        )
        try:
            with build_opener(NoRedirects()).open(
                request, timeout=max(VISUAL_QA_REQUEST_TIMEOUT, self.config.request_timeout)
            ) as response:
                content = response.read(MAX_ANALYSIS_BYTES + 1)
                if (
                    len(content) > MAX_ANALYSIS_BYTES
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
            updated = parse_analysis(json.loads(content), analysis.deck_id)
            if (
                updated.id != analysis.id
                or updated.source_revision != analysis.source_revision
                or updated.source_sha256 != analysis.source_sha256
            ):
                raise ValueError
            if not any(
                candidate.instance_id == action.instance_id
                for slide in updated.slides
                for candidate in slide.actions
            ):
                raise ValueError
            return updated
        except HTTPError as exc:
            status = exc.code
            message = "Visual verification could not be completed. Retry from Review."
            try:
                body = json.loads(exc.read(65536))
                detail = body.get("detail") if isinstance(body, dict) else None
                if isinstance(detail, str) and detail:
                    message = detail[:500]
            except (ValueError, OSError):
                pass
            exc.close()
            if status in {401, 403}:
                raise LibraryAccessExpired("Sign in again to verify this saved action.") from None
            if status == 409:
                raise ServiceError(message) from None
            if status == 404:
                raise ServiceError("This saved action is no longer available.") from None
            raise ServiceError(message) from None
        except (URLError, OSError, http.client.HTTPException):
            raise ServiceError("Cannot reach saved Review to verify this action.") from None
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise ServiceError("The backend returned an invalid visual QA result.") from None

    def source(
        self, deck_id: UUID, source_format: str = "pdf"
    ) -> DownloadedPDF | DownloadedPowerPoint:
        if source_format == "pptx":
            content, headers = self._get(
                f"/api/v1/decks/{deck_id}/powerpoint-source",
                accept="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                limit=64 * 1024 * 1024,
            )
            revision = headers.get("X-Source-Revision")
            if (
                not isinstance(revision, str)
                or not 1 <= len(revision) <= 128
                or headers.get("X-Source-Format") != "pptx"
                or not content.startswith(b"PK")
                or hashlib.sha256(content).hexdigest() != headers.get("X-Source-Sha256")
            ):
                raise ServiceError("Saved PowerPoint integrity check failed.")
            return DownloadedPowerPoint(content, str(deck_id), revision)
        if source_format != "pdf":
            raise ServiceError("Unsupported saved source format.")
        return PresentationService(self.config, self.access).download(str(deck_id))

    def evidence(
        self,
        validation_id: UUID,
        artifact_id: UUID,
        expected_sha256: str,
        *,
        visual: bool = False,
    ) -> tuple[bytes, str]:
        collection = "preflights" if visual else "action-validations"
        content, headers = self._get(
            f"/api/v1/{collection}/{validation_id}/evidence/{artifact_id}",
            accept="*/*",
            limit=MAX_EVIDENCE_BYTES,
            allowed_types={"image/png", "application/json"},
        )
        if hashlib.sha256(content).hexdigest() != expected_sha256:
            raise ServiceError("Validation evidence integrity check failed.")
        return content, headers.get_content_type()
