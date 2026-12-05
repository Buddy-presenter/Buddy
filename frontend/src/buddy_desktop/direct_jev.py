"""Desktop choice preparation with managed access or an optional personal Jev key.

Shared instructions keep both paths aligned. Managed requests are owner-authorized and
compared with current saved evidence on the backend; personal calls use the OS vault key.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Literal, cast
from urllib.error import HTTPError
from uuid import UUID, uuid4

from buddy_decisions.provider import (
    CONTRACT_VERSION,
    PANEL_CHOICES,
    provider_payload,
)
from buddy_desktop.services import ServiceError

type AnalysisResult = Any
type PowerPointAnalysisResult = Any
type SlideResult = Any
type PowerPointSlideResult = Any
type ActionResult = Any
type PowerPointActionResult = Any
type AgentRequest = Any


class AgentFailure(ServiceError):
    def __init__(self, code: str):
        self.code = code
        super().__init__("Live decision: " + code)


@dataclass(frozen=True)
class Region:
    x: float
    y: float
    width: float
    height: float

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return dict(x=self.x, y=self.y, width=self.width, height=self.height)


@dataclass(frozen=True)
class Target:
    tool: str
    slide_id: str
    action_id: str | None = None
    region: Region | None = None

    @classmethod
    def model_validate(cls, value: dict[str, Any]) -> Target:
        return cls(**value)

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return dict(
            tool=self.tool,
            slide_id=self.slide_id,
            action_id=self.action_id,
            region=self.region.model_dump() if self.region else None,
        )


@dataclass(frozen=True)
class Candidate:
    kind: str
    slide_id: str
    reason: str
    score: int
    action_id: str | None = None


@dataclass(frozen=True)
class AgentInput:
    analysis: Any
    current: str
    focus: str
    focus_region: Region | None = None


def node(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"x", "y", "width", "height"}:
            return Region(**value)
        return SimpleNamespace(**{k: node(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(node(v) for v in value)
    return value


def candidate_slides(
    analysis: AnalysisResult | PowerPointAnalysisResult,
) -> tuple[SlideResult | PowerPointSlideResult, ...]:
    return cast(tuple[SlideResult | PowerPointSlideResult, ...], analysis.slides)


def shown_text(
    analysis: AnalysisResult | PowerPointAnalysisResult,
    action: ActionResult | PowerPointActionResult,
) -> str | None:
    """The slide text a region action shows, so speech naming it matches the action.

    PowerPoint highlights quote their target; PowerPoint zooms frame a whole shape whose
    text `CandidateAnalyses` restores from the saved extraction. PDF actions keep their
    quoted text in the analysis grounding record, not in the action parameters.
    """
    params = getattr(action.action, "params", None)
    for value in (getattr(params, "target_text", None), getattr(params, "text", None)):
        if isinstance(value, str) and value.strip():
            return value.strip()
    for item in getattr(getattr(analysis, "inputs", None), "grounding", ()) or ():
        if item.instance_id == action.action.instance_id and item.trace.target_text:
            return str(item.trace.target_text).strip()
    return None


def candidate_action_eligible(action: ActionResult | PowerPointActionResult) -> bool:
    """Use automated visual verification or an explicit owner approval."""
    if not action.usable:
        return False
    if action.action.type not in {"zoom_region", "highlight_region"}:
        return False
    if getattr(action, "manual_approved", False):
        return True
    if action.state != "validated":
        return False
    if hasattr(action, "semantic_verified"):
        return bool(action.semantic_verified)
    evidence = getattr(action, "validation", None)
    return bool(evidence is not None and evidence.semantic_verified)


def region_position(
    analysis: AnalysisResult | PowerPointAnalysisResult, slide_id: str, region: Region | None
) -> str | None:
    """Where a saved region sits on its slide, in words: "top left", "middle right", ..."""
    if region is None:
        return None
    manifest = getattr(getattr(analysis, "inputs", None), "manifest", None)
    plane = next(
        (s.source for s in getattr(manifest, "slides", ()) if s.slide_id == slide_id), None
    )
    if plane is None or plane.width <= 0 or plane.height <= 0:
        return None
    x = (region.x + region.width / 2) / plane.width
    y = (region.y + region.height / 2) / plane.height
    row = "top" if y < 1 / 3 else "bottom" if y > 2 / 3 else "middle"
    column = "left" if x < 1 / 3 else "right" if x > 2 / 3 else "center"
    if row == "middle" and column == "center":
        return "center"
    return f"{row} {column}"


def options(
    source: AgentInput,
    candidates: tuple[Candidate, ...],
    *,
    max_options: int = 10,
    other_slide_items: bool = False,
) -> tuple[tuple[Target, ...], list[dict[str, object]]]:
    slides = list(candidate_slides(source.analysis))
    positions = {s.slide_id: i for i, s in enumerate(slides)}
    if source.current not in positions:
        raise AgentFailure("candidates_unavailable")
    targets = [Target(tool="no_action", slide_id=source.current)]
    descriptions: list[dict[str, object]] = [
        {
            "id": "c0",
            "tool": "no_action",
            "content": "Keep the current view",
            "is_current_view": True,
        }
    ]
    for candidate in candidates:
        slide = next((s for s in slides if s.slide_id == candidate.slide_id), None)
        if slide is None or candidate.kind == "no_change":
            continue
        # Keep the choice request focused: the selector needs a discriminating
        # slide excerpt, not another full summary for every retrieved candidate.
        # The live operator (#284) keeps the whole summary: analysis ends it with the phrases a
        # presenter may use for the slide ("Presenters may say: ...").
        content = (slide.summary.text or "")[: 1200 if other_slide_items else 600]
        if candidate.kind == "slide":
            offset = positions[slide.slide_id] - positions[source.current]
            if offset == 0:
                if source.focus == "slide":
                    continue
                target = Target(tool="reset_view", slide_id=slide.slide_id)
            else:
                target = Target(
                    tool="next_slide"
                    if offset == 1
                    else "previous_slide"
                    if offset == -1
                    else "go_to_slide",
                    slide_id=slide.slide_id,
                )
        else:
            if slide.slide_id != source.current and not other_slide_items:
                # The desktop zooms or highlights only the slide on screen, so an action on
                # another slide could never run (#187). That slide stays reachable through
                # its navigation option; its actions are offered once it is shown. The live
                # operator (#280) offers them anyway and turns a choice into a move there
                # first (see operator_step).
                continue
            action = next(
                (
                    a
                    for a in slide.actions
                    if a.action.instance_id == candidate.action_id
                    and candidate_action_eligible(a)
                    and a.action.type == candidate.kind
                ),
                None,
            )
            if action is None:
                continue
            target = Target(
                tool=candidate.kind,
                slide_id=slide.slide_id,
                action_id=action.action.instance_id,
                region=action.action.params.region,
            )
            # Show the selector the slide text the action targets, so speech that
            # names that content ("$48 million") visibly matches this option.
            shown = shown_text(source.analysis, action)
            action_name = getattr(action, "voice_name", None) or action.action.purpose
            content = (
                f"Slide context: {(slide.summary.text or '')[:800]}\n"
                f"Action purpose: {action_name[:128]}"
            )
            if shown:
                content += f"\nShows: {shown[:256]}"
            where = region_position(source.analysis, slide.slide_id, target.region)
            if where:
                # Links what Jev sees on the slide image to this option (#259).
                content += f"\nPosition: {where}"
        if target in targets:
            continue
        descriptions.append(
            {
                "id": f"c{len(targets)}",
                "tool": target.tool,
                "slide_number": positions[slide.slide_id] + 1,
                "content": content,
                "is_current_view": target.slide_id == source.current
                and target.tool == source.focus
                and target.region == source.focus_region,
            }
        )
        targets.append(target)
    # Natural or multilingual navigation may not resemble any slide summary.
    # Preserve all retrieved alternatives and add the two authoritative neighbors,
    # rather than requiring English command spellings or evicting semantic hits.
    for offset, tool in ((-1, "previous_slide"), (1, "next_slide")):
        position = positions[source.current] + offset
        if not 0 <= position < len(slides):
            continue
        neighbor = slides[position]
        target = Target.model_validate({"tool": tool, "slide_id": neighbor.slide_id})
        if target in targets:
            continue
        descriptions.append(
            {
                "id": f"c{len(targets)}",
                "tool": tool,
                "slide_number": position + 1,
                "content": (neighbor.summary.text or "")[:1200],
                "is_current_view": False,
            }
        )
        targets.append(target)
    if len(targets) > max_options or len(targets) > 255:
        raise AgentFailure("candidates_unavailable")
    return tuple(targets), descriptions


JEV_EXTRA_OPTIONS = 5


def direct_current_options(
    source: AgentInput, *, whole_deck: bool = False
) -> tuple[tuple[Candidate, ...], tuple[Target, ...], list[dict[str, object]]]:
    """Every eligible current-slide action and every slide, without retrieval.

    With ``whole_deck`` (the live operator, #280) the eligible actions of every slide are
    offered too. Reuse the same descriptions, exact saved geometry, and server-owned target
    mapping. Fail closed when the complete menu exceeds Jev's limit; never silently truncate it.
    """
    slides = tuple(candidate_slides(source.analysis))
    actions = tuple(
        (slide.slide_id, action)
        for slide in slides
        if whole_deck or slide.slide_id == source.current
        for action in slide.actions
        if candidate_action_eligible(action)
    )
    # Bound the complete menu before the existing option builder performs lookups.
    # One no-action + every other slide + eligible actions + an optional reset, plus up to
    # five web-search and search-panel options added for Jev: never above its 255 choices.
    if len(slides) + len(actions) + (source.focus != "slide") + JEV_EXTRA_OPTIONS > 255:
        raise AgentFailure("candidates_unavailable")
    candidates = tuple(
        Candidate(kind="slide", slide_id=slide.slide_id, reason="topic", score=0)
        for slide in slides
    ) + tuple(
        Candidate(
            kind=cast(Literal["zoom_region", "highlight_region"], action.action.type),
            slide_id=slide_id,
            action_id=action.action.instance_id,
            reason="purpose",
            score=0,
        )
        for slide_id, action in actions
    )
    targets, descriptions = options(
        source, candidates, max_options=255, other_slide_items=whole_deck
    )
    return candidates, targets, descriptions


def operator_step(source: AgentInput, target: Target) -> Target:
    """The step to take now for a chosen target (#280).

    A zoom or highlight on another slide cannot run where the presenter is, so the step is a
    move to that slide; the desktop asks again from there and Jev then picks the item.
    """
    if target.tool not in {"zoom_region", "highlight_region"} or target.slide_id == source.current:
        return target
    slides = [s.slide_id for s in candidate_slides(source.analysis)]
    offset = slides.index(target.slide_id) - slides.index(source.current)
    return Target(
        tool="next_slide" if offset == 1 else "previous_slide" if offset == -1 else "go_to_slide",
        slide_id=target.slide_id,
    )


def describe_step(label: str, numbers: dict[str, int], purposes: dict[str, str]) -> str | None:
    """A step the desktop already took for this sentence, in words for Jev (#280).

    The desktop sends ``tool:slide_id[:action_id]``; unknown slides or items are dropped, so
    the label is never echoed to the model verbatim.
    """
    tool, _, rest = label.partition(":")
    slide_id, _, action_id = rest.partition(":")
    number = numbers.get(slide_id)
    if number is None:
        return None
    if tool in {"next_slide", "previous_slide", "go_to_slide"}:
        return f"went to slide {number}"
    if tool == "reset_view":
        return f"showed slide {number} in full again"
    if tool in {"zoom_region", "highlight_region"} and action_id in purposes:
        verb = "zoomed into" if tool == "zoom_region" else "highlighted"
        return f"{verb} {purposes[action_id][:200]} on slide {number}"
    return None


def decision_passage(
    source: AgentInput,
    values: AgentRequest,
    descriptions: list[dict[str, object]],
    *,
    operator: bool = False,
) -> dict[str, object]:
    """The production provider input, also used by permissioned offline replay."""
    current_slide = next(
        s for s in candidate_slides(source.analysis) if s.slide_id == source.current
    )
    passage: dict[str, object] = {
        "segments": [s.text for s in values.segments],
        "latest_segment": len(values.segments) - 1,
        "current_view": {
            "slide": source.current,
            "slide_number": next(
                i + 1
                for i, s in enumerate(candidate_slides(source.analysis))
                if s.slide_id == source.current
            ),
            "slide_count": len(source.analysis.slides),
            "focus": source.focus,
            "summary": (current_slide.summary.text or "")[:600],
            "focused_purpose": next(
                (
                    getattr(a, "voice_name", None) or a.action.purpose
                    for a in current_slide.actions
                    if candidate_action_eligible(a)
                    and a.action.type == source.focus
                    and a.action.params.region == source.focus_region
                ),
                None,
            ),
        },
        "options": descriptions,
    }
    if getattr(values, "web_search", False):
        passage["web_search"] = True
        if getattr(values, "search_panel_open", False):
            passage["search_panel_open"] = True
    if operator:
        slides = list(candidate_slides(source.analysis))
        numbers = {s.slide_id: i + 1 for i, s in enumerate(slides)}
        purposes = {
            a.action.instance_id: getattr(a, "voice_name", None) or a.action.purpose
            for s in slides
            for a in s.actions
        }
        start = getattr(values, "sentence_start_slide_id", None)
        passage["operator"] = {
            "start_slide_number": numbers.get(start or source.current, numbers[source.current]),
            "done": [
                described
                for label in getattr(values, "done_this_sentence", ())
                if (described := describe_step(label, numbers, purposes)) is not None
            ],
            "acted_on": getattr(values, "acted_on_text", None),
        }
    # Unfinished speech is sent as it is, with no note that the sentence is unfinished (#270).
    # That note made Jev wait for the sentence to end, so mid-sentence commands ("We go to the next
    # slide, where...") were never acted on, while it hardly prevented early actions.
    return passage


class DirectJevEngine:
    """A bounded, account/session-bound snapshot shared by PDF and PowerPoint."""

    def __init__(self, key: str | None = None):
        from buddy_desktop.agent_service import KeptConnection

        if key is not None and (not key or len(key) > 1000 or any(c.isspace() for c in key)):
            raise ServiceError("Enter a valid personal Jev key.")
        self._key = key
        self.threshold = 0.5
        self.presenting_floor = 0.4
        self.connection = KeptConnection("https://api.typesafe.ai")
        self.snapshot: Any = None
        self.binding: tuple[str, str, str] | None = None
        self.image: tuple[str, str, bytes] | None = None
        self.runtime: dict[str, Any] | None = None
        self._lock = threading.RLock()
        self._generation = 0
        self._refreshed = 0.0
        self._refreshing = False
        self._next_refresh = 0.0
        self._identity: str | None = None

    @property
    def personal(self) -> bool:
        return self._key is not None

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._identity = None
            self.snapshot = None
            self.binding = None
            self.image = None
            self._refreshed = 0.0
            self._next_refresh = 0.0

    def install(
        self, envelope: dict[str, Any], session: Any, runtime: dict[str, Any] | None = None
    ) -> None:
        from buddy_desktop.review_service import parse_analysis

        validated = parse_analysis(envelope, UUID(session.deck_id))
        if str(validated.id) != session.analysis_version_id or session.status != "active":
            raise ServiceError("Direct Jev snapshot does not match the active session.")
        data = copy.deepcopy(envelope["data"])
        # Snapshot preserves complete definitions. Eligibility is rebound to local runtime
        # before each decision, never inherited from a different Office display profile.
        self.snapshot = data
        self.binding = (session.owner_id, session.id, session.analysis_version_id)
        self.runtime = copy.deepcopy(runtime)
        self._refreshed = time.monotonic()

    def prepare(
        self, config: Any, access: str, session: Any, *, expected_generation: int | None = None
    ) -> None:
        from buddy_desktop.agent_service import KeptConnection
        from buddy_desktop.review_service import MAX_ANALYSIS_BYTES

        generation = self._generation if expected_generation is None else expected_generation
        if generation != self._generation:
            raise ServiceError("Presentation changed while loading choices.")
        identity = (
            self._identity
            if self.binding == (session.owner_id, session.id, session.analysis_version_id)
            else None
        )
        state = session.state
        raw = KeptConnection(config.api_url).post(
            f"/api/v1/sessions/{UUID(session.id)}/decision-context",
            json.dumps(
                dict(
                    expected_state_version=session.state_version,
                    active_slide_id=state.active_slide_id if state else None,
                    focus_view=state.focus_view if state else None,
                    focus_region=state.focus_region if state else None,
                    known_identity=identity,
                )
            ).encode(),
            {"Authorization": "Bearer " + access, "Content-Type": "application/json"},
            timeout=6,
            limit=MAX_ANALYSIS_BYTES,
        )
        result = json.loads(raw)
        if (
            result.get("contract") != CONTRACT_VERSION
            or result.get("session_id") != session.id
            or result.get("owner_id") != session.owner_id
        ):
            raise ServiceError("Presentation context changed; reconnect before presenting.")
        threshold, floor = result.get("threshold"), result.get("presenting_floor")
        if (
            type(threshold) not in {float, int}
            or type(floor) not in {float, int}
            or not 0.5 <= threshold <= 1
            or not 0 <= floor < 1
        ):
            raise ServiceError("Unsupported live decision confidence settings.")
        if result.get("unchanged") is True:
            with self._lock:
                if (
                    generation != self._generation
                    or identity != self._identity
                    or identity != result.get("identity")
                    or self.snapshot is None
                ):
                    raise ServiceError("Presentation changed while refreshing choices.")
                self.threshold, self.presenting_floor = threshold, floor
                self._refreshed = time.monotonic()
                self._next_refresh = self._refreshed + 10
            return
        envelope = {"data": result["analysis"]}
        # Validate original action hashes first. Captions supplement prompts only.
        from buddy_desktop.review_service import parse_analysis

        parse_analysis(envelope, UUID(session.deck_id))
        for slide in envelope["data"]["slides"]:
            captions = result.get("captions", {}).get(slide["slide_id"], {})
            for item in slide["actions"]:
                action = item["action"]
                params = action.get("params", {})
                caption = captions.get(action["instance_id"])
                if action["type"] == "zoom_region" and not params.get("text") and caption:
                    params["text"] = caption
        with self._lock:
            if generation != self._generation:
                raise ServiceError("Presentation changed while loading choices.")
            if str(envelope["data"]["id"]) != session.analysis_version_id:
                raise ServiceError("Saved analysis changed; reopen the presentation.")
            self.threshold, self.presenting_floor = threshold, floor
            self._identity = result["identity"]
            self.snapshot = envelope["data"]
            self.binding = (session.owner_id, session.id, session.analysis_version_id)
            self._refreshed = time.monotonic()
            self._next_refresh = self._refreshed + 10

    def refresh_async(self, config: Any, access: Callable[[], str], session: Any) -> None:
        with self._lock:
            if self.snapshot is None or self._refreshing or time.monotonic() < self._next_refresh:
                return
            self._refreshing = True
            self._next_refresh = time.monotonic() + 10
            generation = self._generation

        def refresh() -> None:
            try:
                self.prepare(config, access(), session, expected_generation=generation)
            except (ServiceError, HTTPError, OSError, ValueError, KeyError, TypeError):
                # Never reuse personal snapshots indefinitely after a failed refresh.
                # Managed decisions also check source/evidence authoritatively per call.
                pass
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=refresh, name="Buddy-decision-context", daemon=True).start()

    def source(self, session: Any) -> AgentInput:
        if self.binding != (session.owner_id, session.id, session.analysis_version_id):
            raise AgentFailure("snapshot_changed")
        snapshot = self.snapshot
        if session.status != "active" or session.state is None or snapshot is None:
            raise AgentFailure("session_inactive")
        if (
            str(snapshot.get("id")) != session.analysis_version_id
            or str(snapshot.get("deck_id")) != session.deck_id
        ):
            raise AgentFailure("snapshot_changed")
        if self.personal and time.monotonic() - self._refreshed > 30:
            raise AgentFailure("context_expired")
        analysis = node(snapshot)
        runtime = copy.deepcopy(self.runtime) or {}
        for slide in analysis.slides:
            for action in slide.actions:
                if getattr(action, "manual_approved", False):
                    continue
                evidence = getattr(action, "validation", None)
                if evidence is None:
                    action.usable = False
                elif getattr(evidence, "source_format", "pdf") != "pdf":
                    action.usable = bool(
                        action.usable
                        and evidence.runtime_platform == runtime.get("platform")
                        and evidence.renderer_version == runtime.get("renderer_version")
                        and evidence.display_profile == runtime.get("display_profile")
                    )
        state = session.state
        region = Region(**state.focus_region) if state.focus_region else None
        return AgentInput(analysis, state.active_slide_id, state.focus_view, region)

    def build(
        self, session: Any, payload: dict[str, Any]
    ) -> tuple[dict[str, Any], tuple[Target, ...]]:
        source = self.source(session)
        operator = bool(payload.get("operator"))
        _, targets, descriptions = direct_current_options(source, whole_deck=operator)
        values = node(payload)
        passage = decision_passage(source, values, descriptions, operator=operator)
        request = provider_payload(passage)
        criteria = request["questions"]["action"]["criteria"]
        if not 1 <= len(criteria) <= 255 or len(json.dumps(criteria).encode()) > 256 * 1024:
            raise AgentFailure("candidates_unavailable")
        image = self.image
        if image is not None and image[0] == source.current:
            import base64

            reference = "current-slide"
            request["state"]["current_slide"]["image"] = reference
            request["assets"] = {
                reference: dict(
                    type="image",
                    format=image[1],
                    data_base64=base64.b64encode(image[2]).decode(),
                )
            }
        return request, targets

    def decide(self, session: Any, payload: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        identity = self._identity
        local_runtime = copy.deepcopy(self.runtime)
        request, targets = self.build(session, payload)
        headers = {
            "Authorization": "Bearer " + (self._key or ""),
            "Content-Type": "application/json",
        }
        if "assets" in request:
            headers["TypeSafe-Danger-Zone-Images"] = "true"
        try:
            raw = self.connection.post(
                "/v1/systemone", json.dumps(request).encode(), headers, timeout=2.0, limit=65536
            )
            decoded = json.loads(raw)
            answers = decoded["answers"]
            choice = answers["action"]["choice"]
            probability = float(answers["action"]["probabilities"][choice])
            presenting = (
                1.0 if payload.get("operator") else float(answers["presenting_now"]["noul"])
            )
            if choice not in request["questions"]["action"]["criteria"] or not all(
                math.isfinite(v) and 0 <= v <= 1 for v in (probability, presenting)
            ):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise AgentFailure("invalid_output") from exc
        if self._identity != identity or self.runtime != local_runtime or self.snapshot is None:
            raise AgentFailure("snapshot_changed")
        if time.monotonic() - started > 2.0:
            raise AgentFailure("deadline")
        target = targets[0]
        reason = "stay"
        evidence: list[int] = []
        search = panel = None
        if choice in PANEL_CHOICES:
            panel = PANEL_CHOICES[choice] if probability >= self.threshold else None
            reason = "stay" if panel else "uncertain"
        elif choice in ("search_web", "search_images"):
            search = (
                ("web" if choice == "search_web" else "images")
                if probability >= self.threshold
                else None
            )
            reason = "stay" if search else "uncertain"
        elif presenting < self.presenting_floor:
            probability = 1 - presenting
        elif choice == "c0" or probability < self.threshold:
            reason = "stay" if choice == "c0" else "uncertain"
        else:
            if (
                not choice.startswith("c")
                or not choice[1:].isdigit()
                or int(choice[1:]) >= len(targets)
            ):
                raise AgentFailure("invalid_output")
            target = targets[int(choice[1:])]
            if payload.get("operator"):
                target = operator_step(self.source(session), target)
            reason = "topic"
            evidence = [len(payload["segments"]) - 1]
        result = dict(
            protocol="presentation-agent.v1",
            decision_id=str(uuid4()),
            session_id=session.id,
            analysis_id=session.analysis_version_id,
            state_version=payload["expected_state_version"],
            active_slide_id=payload["active_slide_id"],
            context_epoch=payload["context_epoch"],
            stream_id=payload["stream_id"],
            sequence=payload["sequence"],
            input_sha256=hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest(),
            target=target.model_dump(),
            decision_source="model",
            reason=reason,
            confidence=probability,
            evidence=evidence,
            elapsed_ms=round((time.monotonic() - started) * 1000),
            retry_after_ms=None,
        )
        if search is not None:
            result["search"] = search
        if panel is not None:
            result["panel"] = panel
        return result
