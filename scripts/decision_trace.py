"""Join everything Buddy recorded about one live decision into a single trace.

Given a ``decision_id``, this reads Buddy's content-free logs and joins:

- the desktop ``presentation_latency`` and ``presentation_policy`` lines (timings, what the
  desktop policy did with the proposal, the executed action and the final ``player_state``);
- the backend ``presentation_agent_decision`` JSON event (tool, reason, model, phases);
- the Langfuse span from ``buddy_api.decision_tracing`` (confidence, outcome), either from
  captured OTLP request bodies in the given files or fetched from Langfuse with
  ``--langfuse`` (keys only from ``BUDDY_LANGFUSE_PUBLIC_KEY``/``BUDDY_LANGFUSE_SECRET_KEY``).

It prints JSON, or a short markdown rendering with ``--format markdown``. Nothing here reads
speech or slide text: the inputs never contain any.
"""

import argparse
import base64
import json
import os
import re
import sys
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import unquote
from uuid import UUID

PROTOCOL = "buddy-decision-trace.v1"
_PREFIXES = ("presentation_latency ", "presentation_policy ")
_FIELDS = re.compile(r"([a-z_]+)=(\S+)")
_TIMESTAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?)\s")
_INTEGER = re.compile(r"-?\d+")
_NAVIGATION = {"next_slide", "previous_slide", "go_to_slide"}
_VIEWS = {"zoom_region": "zoom_region", "highlight_region": "highlight_region"}


def _value(name: str, text: str) -> object:
    if text == "-":
        return None
    # Durations and counters are numbers; identifiers (PowerPoint slide IDs are numeric)
    # stay strings.
    if (name.endswith(("_ms", "_bytes")) or name.startswith("state_version")) and (
        _INTEGER.fullmatch(text)
    ):
        return int(text)
    return unquote(text)


def _desktop_event(line: str) -> dict[str, Any] | None:
    for prefix in _PREFIXES:
        if prefix in line:
            head, body = line.split(prefix, 1)
            fields: dict[str, Any] = {
                name: _value(name, value) for name, value in _FIELDS.findall(body)
            }
            if "event" not in fields:
                return None
            fields["channel"] = prefix.strip()
            stamp = _TIMESTAMP.match(head)
            if stamp:
                fields["logged_at"] = stamp.group(1)
            return fields
    return None


def _json_object(line: str) -> dict[str, Any] | None:
    start = line.find("{")
    if start < 0:
        return None
    try:
        value = json.loads(line[start:])
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def _attribute_value(value: dict[str, Any]) -> object:
    if "stringValue" in value:
        return value["stringValue"]
    if "arrayValue" in value:
        return [_attribute_value(v) for v in value["arrayValue"].get("values", [])]
    for key in ("intValue", "doubleValue", "boolValue"):
        if key in value:
            return value[key]
    return None


def _decoded(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    return value


def langfuse_from_otlp(body: dict[str, Any], trace_id: str) -> dict[str, Any] | None:
    """The decision's span from an OTLP/JSON body as ``DecisionTracer`` posts it."""
    for resource in body.get("resourceSpans", []):
        resource_attributes = {
            a["key"]: _attribute_value(a["value"])
            for a in resource.get("resource", {}).get("attributes", [])
        }
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                if str(span.get("traceId", "")).lower() != trace_id:
                    continue
                attributes = {
                    a["key"]: _attribute_value(a["value"]) for a in span.get("attributes", [])
                }
                prefix = "langfuse.trace.metadata."
                start, end = span.get("startTimeUnixNano"), span.get("endTimeUnixNano")
                return {
                    "source": "otlp",
                    "trace_id": trace_id,
                    "name": span.get("name"),
                    "service": resource_attributes.get("service.name"),
                    "environment": resource_attributes.get("deployment.environment"),
                    "duration_ms": (int(end) - int(start)) // 1_000_000
                    if start is not None and end is not None
                    else None,
                    "tags": attributes.get("langfuse.trace.tags") or [],
                    "output": _decoded(attributes.get("langfuse.observation.output")),
                    "metadata": {
                        key[len(prefix) :]: _decoded(value)
                        for key, value in attributes.items()
                        if key.startswith(prefix)
                    },
                    "session_id": attributes.get("langfuse.session.id"),
                }
    return None


def langfuse_from_api(trace: dict[str, Any], trace_id: str) -> dict[str, Any]:
    """Normalize a trace from Langfuse's public API to the OTLP shape above."""
    metadata = trace.get("metadata")
    latency = trace.get("latency")
    return {
        "source": "langfuse_api",
        "trace_id": trace_id,
        "name": trace.get("name"),
        "service": None,
        "environment": trace.get("environment"),
        "duration_ms": round(float(latency) * 1000) if isinstance(latency, int | float) else None,
        "tags": trace.get("tags") or [],
        "output": _decoded(trace.get("output")),
        "metadata": {key: _decoded(value) for key, value in metadata.items()}
        if isinstance(metadata, dict)
        else {},
        "session_id": trace.get("sessionId"),
    }


def fetch_langfuse(
    trace_id: str,
    opener: Callable[[urllib.request.Request], Any] = urllib.request.urlopen,
) -> dict[str, Any] | None:
    """Read one trace from Langfuse; keys come only from the environment."""
    public = os.environ.get("BUDDY_LANGFUSE_PUBLIC_KEY", "").strip()
    secret = os.environ.get("BUDDY_LANGFUSE_SECRET_KEY", "").strip()
    host = os.environ.get("BUDDY_LANGFUSE_HOST", "").strip() or "https://cloud.langfuse.com"
    if not public or not secret:
        raise SystemExit("--langfuse needs BUDDY_LANGFUSE_PUBLIC_KEY and BUDDY_LANGFUSE_SECRET_KEY")
    if not host.startswith("https://"):
        raise SystemExit("BUDDY_LANGFUSE_HOST must be an https:// URL")
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    request = urllib.request.Request(
        host.rstrip("/") + "/api/public/traces/" + trace_id,
        headers={"Authorization": "Basic " + token, "Accept": "application/json"},
    )
    try:
        with opener(request) as response:
            trace = json.loads(response.read())
    except (OSError, ValueError):
        return None
    return langfuse_from_api(trace, trace_id) if isinstance(trace, dict) else None


def collect(decision_id: str, lines: Iterable[tuple[str, int, str]]) -> dict[str, Any]:
    """Every record of one decision found in ``(source, line number, text)`` lines."""
    trace_id = UUID(decision_id).hex
    desktop: list[dict[str, Any]] = []
    backend: dict[str, Any] | None = None
    langfuse: dict[str, Any] | None = None
    sources: list[str] = []
    for source, number, line in lines:
        if any(prefix in line for prefix in _PREFIXES):
            event = _desktop_event(line)
            if event is not None and event.get("decision_id") == decision_id:
                desktop.append(event)
                sources.append(f"{source}:{number}")
            continue
        value = _json_object(line)
        if value is None:
            continue
        if value.get("event") == "presentation_agent_decision":
            if value.get("decision_id") == decision_id and backend is None:
                backend = value
                sources.append(f"{source}:{number}")
        elif "resourceSpans" in value and langfuse is None:
            langfuse = langfuse_from_otlp(value, trace_id)
            if langfuse is not None:
                sources.append(f"{source}:{number}")
    return {"desktop": desktop, "backend": backend, "langfuse": langfuse, "sources": sources}


def _first(events: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((e for e in events if e.get("event") == name), None)


def _strip(event: dict[str, Any] | None) -> dict[str, Any] | None:
    if event is None:
        return None
    return {k: v for k, v in event.items() if k not in {"decision_id", "channel"}}


def join(decision_id: str, records: dict[str, Any]) -> dict[str, Any]:
    """Build the joined trace and its consistency checks."""
    desktop: list[dict[str, Any]] = records["desktop"]
    backend: dict[str, Any] | None = records["backend"]
    langfuse: dict[str, Any] | None = records["langfuse"]
    proposal = _first(desktop, "proposal_received") or _first(desktop, "local_navigation")
    finished = _first(desktop, "action_finished")
    state = _first(desktop, "player_state")
    policy = [
        _strip(e)
        for e in desktop
        if e.get("channel") == "presentation_policy" or e.get("event") == "preflight_skipped"
    ]
    region = state.get("region") if state else None
    player_state = (
        {
            "source_format": state.get("source_format"),
            "outcome": state.get("outcome"),
            "reason": state.get("reason"),
            "target_slide": state.get("target_slide"),
            "slide": state.get("slide"),
            "view": state.get("view"),
            "region": dict(
                zip(("x", "y", "width", "height"), map(float, region.split(",")), strict=True)
            )
            if isinstance(region, str)
            else None,
            "logged_at": state.get("logged_at"),
        }
        if state
        else None
    )
    metadata = (langfuse or {}).get("metadata", {})
    output = (langfuse or {}).get("output")
    tool = (
        (backend or {}).get("tool")
        or (output.get("tool") if isinstance(output, dict) else None)
        or (proposal or {}).get("tool")
    )
    decision = {
        "tool": tool,
        "reason": (backend or {}).get("reason") or metadata.get("reason"),
        "decision_source": (backend or {}).get("decision_source")
        or metadata.get("decision_source"),
        "model": (backend or {}).get("model") or metadata.get("model"),
        "confidence": metadata.get("confidence"),
        "search": (backend or {}).get("search"),
        "panel": (backend or {}).get("panel"),
        "failure_detail": (backend or {}).get("failure_detail") or metadata.get("failure_detail"),
    }
    executed = (
        {
            "tool": finished.get("tool"),
            "action": finished.get("action"),
            "outcome": finished.get("outcome"),
            "source_format": finished.get("source_format"),
        }
        if finished
        else None
    )
    timings = {
        "capture_to_submit_ms": (proposal or {}).get("capture_to_submit_ms"),
        "submit_to_proposal_ms": (proposal or {}).get("submit_to_proposal_ms"),
        "capture_to_proposal_ms": (proposal or {}).get("capture_to_proposal_ms"),
        "server_elapsed_ms": (backend or {}).get("elapsed_ms"),
        "server_phases_ms": (backend or {}).get("phase_timings_ms"),
        "preflight_ms": (finished or {}).get("preflight_ms"),
        "executor_ms": (finished or {}).get("executor_ms"),
        "capture_to_action_ms": (finished or {}).get("capture_to_action_ms"),
    }
    missing = [
        name
        for name, present in (
            ("desktop_proposal", proposal),
            ("backend_decision", backend),
            ("langfuse_trace", langfuse),
            ("player_state", state),
        )
        if not present
    ]
    return {
        "protocol": PROTOCOL,
        "decision_id": decision_id,
        "verdict": _verdict(decision, player_state, executed),
        "decision": decision,
        "executed": executed,
        "player_state": player_state,
        "policy": policy,
        "timings": timings,
        "checks": _checks(decision, proposal, backend, langfuse, executed, player_state),
        "missing": missing,
        "records": {
            "desktop": [_strip(e) for e in desktop],
            "backend": backend,
            "langfuse": langfuse,
        },
        "sources": records["sources"],
    }


def _verdict(
    decision: dict[str, Any],
    state: dict[str, Any] | None,
    executed: dict[str, Any] | None,
) -> str:
    outcome = (state or {}).get("outcome") or (executed or {}).get("outcome")
    if outcome == "completed":
        return "applied"
    if outcome == "failed":
        return "execution_failed"
    if decision.get("decision_source") == "fallback":
        # The server could not decide (deadline, provider, pacing...): see the reason.
        return "decision_failed"
    if decision.get("search") or decision.get("panel"):
        return "search_or_panel"
    if decision.get("tool") == "no_action":
        return "no_action"
    if outcome in {"rejected", "dropped"}:
        return "not_applied"
    return "unknown"


def _checks(
    decision: dict[str, Any],
    proposal: dict[str, Any] | None,
    backend: dict[str, Any] | None,
    langfuse: dict[str, Any] | None,
    executed: dict[str, Any] | None,
    state: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append({"check": name, "ok": ok, "detail": detail})

    tool = decision.get("tool")
    if proposal and backend:
        check(
            "desktop_received_backend_tool",
            proposal.get("tool") == backend.get("tool"),
            f"desktop {proposal.get('tool')} / backend {backend.get('tool')}",
        )
        if "server_elapsed_ms" in proposal:
            check(
                "server_time_matches",
                proposal.get("server_elapsed_ms") == backend.get("elapsed_ms"),
                f"desktop saw {proposal.get('server_elapsed_ms')} ms / "
                f"backend {backend.get('elapsed_ms')} ms",
            )
    if langfuse and backend:
        output = langfuse.get("output")
        traced = output.get("tool") if isinstance(output, dict) else None
        check(
            "langfuse_matches_backend",
            traced == backend.get("tool")
            and langfuse.get("metadata", {}).get("reason") == backend.get("reason"),
            f"langfuse {traced}/{langfuse.get('metadata', {}).get('reason')} / "
            f"backend {backend.get('tool')}/{backend.get('reason')}",
        )
    if executed:
        check(
            "executed_decided_tool",
            executed.get("tool") == tool,
            f"executed {executed.get('tool')} / decided {tool}",
        )
    if state and state.get("outcome") == "completed":
        target, slide = state.get("target_slide"), state.get("slide")
        check(
            "player_reached_target_slide",
            target is not None and target == slide,
            f"target {target} / player shows {slide}",
        )
        expected_view = _VIEWS.get(str(tool), "slide")
        if tool in _NAVIGATION or tool in _VIEWS or tool == "reset_view":
            check(
                "player_view_matches_tool",
                state.get("view") == expected_view,
                f"{tool} expects {expected_view} / player shows {state.get('view')}",
            )
    return checks


def markdown(trace: dict[str, Any]) -> str:
    """A short readable rendering for an issue or a chat thread."""
    decision, timings = trace["decision"], trace["timings"]
    state, executed = trace["player_state"], trace["executed"]

    def show(value: object) -> str:
        return "—" if value is None else str(value)

    confidence = decision.get("confidence")
    lines = [
        f"## Decision `{trace['decision_id']}`",
        "",
        f"**Verdict:** {trace['verdict']}",
        "",
        "| Step | What happened |",
        "| --- | --- |",
        "| Decided | {} by {} ({}), reason {}, confidence {}{} |".format(
            show(decision.get("tool")),
            show(decision.get("model")),
            show(decision.get("decision_source")),
            show(decision.get("reason")),
            f"{confidence:.2f}" if isinstance(confidence, int | float) else "—",
            f", failure {decision['failure_detail']}" if decision.get("failure_detail") else "",
        ),
    ]
    for event in trace["policy"]:
        if event is None:
            continue
        label = event.get("event")
        reason = event.get("reason")
        lines.append(f"| Desktop policy | {label}{f' ({reason})' if reason else ''} |")
    if executed:
        action = f" (saved action {executed['action']})" if executed.get("action") else ""
        lines.append(
            f"| Executed | {show(executed.get('tool'))}{action} on "
            f"{show(executed.get('source_format'))}: {show(executed.get('outcome'))} |"
        )
    if state:
        region = state.get("region")
        lines.append(
            "| Player state | slide {} (target {}), view {}{} after {} |".format(
                show(state.get("slide")),
                show(state.get("target_slide")),
                show(state.get("view")),
                ", region {x:g},{y:g} {width:g}×{height:g}".format(**region) if region else "",
                show(state.get("outcome"))
                + (f" ({state['reason']})" if state.get("reason") else ""),
            )
        )
    phases = timings.get("server_phases_ms") or {}
    lines += [
        "",
        "**Timings (ms):** capture→proposal {}, server {}{}, capture→action {}".format(
            show(timings.get("capture_to_proposal_ms")),
            show(timings.get("server_elapsed_ms")),
            " (" + ", ".join(f"{k} {v}" for k, v in phases.items()) + ")" if phases else "",
            show(timings.get("capture_to_action_ms")),
        ),
        "",
    ]
    failed = [c for c in trace["checks"] if not c["ok"]]
    lines.append(
        "**Checks:** "
        + (
            "all {} passed".format(len(trace["checks"]))
            if not failed
            else "; ".join(f"✗ {c['check']} ({c['detail']})" for c in failed)
        )
    )
    if trace["missing"]:
        lines.append("")
        lines.append("**Missing:** " + ", ".join(trace["missing"]))
    return "\n".join(lines) + "\n"


def _lines(paths: list[Path]) -> Iterable[tuple[str, int, str]]:
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            yield path.name, number, line


def build(decision_id: str, paths: list[Path], *, langfuse: bool = False) -> dict[str, Any]:
    records = collect(decision_id, _lines(paths))
    if langfuse and records["langfuse"] is None:
        records["langfuse"] = fetch_langfuse(UUID(decision_id).hex)
    return join(decision_id, records)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("decision_id", help="The decision_id shared by all records")
    parser.add_argument("logs", nargs="+", type=Path, help="Desktop/backend logs, OTLP bodies")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument(
        "--langfuse",
        action="store_true",
        help="Fetch the trace from Langfuse when the files do not contain its span",
    )
    args = parser.parse_args(argv)
    try:
        decision_id = str(UUID(args.decision_id))
    except ValueError:
        parser.error("decision_id must be a UUID")
    missing = [path for path in args.logs if not path.is_file()]
    if missing:
        parser.error("file does not exist: " + ", ".join(str(path) for path in missing))
    trace = build(decision_id, args.logs, langfuse=args.langfuse)
    if not trace["sources"]:
        print(f"No records for decision {decision_id}", file=sys.stderr)
        return 1
    if args.format == "markdown":
        sys.stdout.write(markdown(trace))
    else:
        print(json.dumps(trace, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
