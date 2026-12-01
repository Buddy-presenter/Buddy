import io
import json
from pathlib import Path
from runpy import run_path
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[2]
TRACE = run_path(str(ROOT / "scripts" / "decision_trace.py"))
SAMPLES = ROOT / "docs" / "traces"
DECISION = "0b4f00ea-f759-4890-b155-8b246d59e99f"
OTHER = "3f2a8ff8-73a9-4bbb-b1d2-5d4bb9f1e787"


def desktop_lines(decision=DECISION, *, slide="slide-b", tool="next_slide", outcome="completed"):
    prefix = "2026-12-02 01:08:31,744 INFO buddy_desktop.present_widget "
    return [
        prefix + f"presentation_latency event=proposal_received decision_id={decision} "
        f"tool={tool} reason=topic capture_to_submit_ms=203 submit_to_proposal_ms=484 "
        "capture_to_proposal_ms=687 server_elapsed_ms=437",
        prefix + f"presentation_latency event=preflight_skipped decision_id={decision} "
        "source_format=pdf reason=validated_navigation",
        prefix + f"presentation_latency event=player_state decision_id={decision} "
        f"source_format=pdf outcome={outcome} reason=- target_slide=slide-b slide={slide} "
        "view=slide region=-",
        prefix + f"presentation_latency event=action_finished decision_id={decision} "
        f"source_format=pdf tool={tool} action=- outcome={outcome} capture_to_action_ms=765 "
        "proposal_to_action_ms=78 preflight_ms=0 executor_ms=62",
    ]


def backend_line(decision=DECISION, **changes):
    event = {
        "event": "presentation_agent_decision",
        "decision_id": decision,
        "request_id": "r",
        "tool": "next_slide",
        "search": None,
        "panel": None,
        "reason": "topic",
        "elapsed_ms": 437,
        "model": "jev-1.14.0",
        "decision_source": "model",
        "phase": "validation",
        "phase_timings_ms": {"session": 78, "selection": 328},
        "failure_detail": None,
        **changes,
    }
    return json.dumps(event, separators=(",", ":"))


def otlp(decision=DECISION, tool="next_slide", reason="topic"):
    def attribute(key, value):
        if isinstance(value, list):
            return {
                "key": key,
                "value": {"arrayValue": {"values": [{"stringValue": v} for v in value]}},
            }
        return {"key": key, "value": {"stringValue": value}}

    metadata = {"reason": reason, "model": "jev-1.14.0", "confidence": 0.66}
    return json.dumps(
        {
            "resourceSpans": [
                {
                    "resource": {"attributes": [attribute("service.name", "buddy-api")]},
                    "scopeSpans": [
                        {
                            "spans": [
                                {
                                    "traceId": UUID(decision).hex,
                                    "name": "live-decision",
                                    "startTimeUnixNano": "1000000000",
                                    "endTimeUnixNano": "1437000000",
                                    "attributes": [
                                        attribute("langfuse.trace.tags", ["action", "jev"]),
                                        attribute(
                                            "langfuse.observation.output",
                                            json.dumps({"outcome": "action", "tool": tool}),
                                        ),
                                        *(
                                            attribute(f"langfuse.trace.metadata.{k}", json.dumps(v))
                                            for k, v in metadata.items()
                                        ),
                                    ],
                                }
                            ]
                        }
                    ],
                }
            ]
        }
    )


def write(tmp_path, desktop, backend, spans):
    files = [tmp_path / "desktop.log", tmp_path / "backend.log", tmp_path / "spans.jsonl"]
    for path, lines in zip(files, (desktop, backend, spans), strict=True):
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return files


def test_joins_all_four_sources_for_one_decision_only(tmp_path):
    files = write(
        tmp_path,
        desktop_lines(OTHER, slide="slide-a") + desktop_lines(),
        ["INFO: unrelated", backend_line(OTHER, tool="no_action"), backend_line()],
        [otlp(OTHER, "no_action"), otlp()],
    )
    trace = TRACE["build"](DECISION, files)
    assert trace["verdict"] == "applied"
    assert trace["missing"] == []
    assert all(check["ok"] for check in trace["checks"])
    assert trace["decision"] == {
        "tool": "next_slide",
        "reason": "topic",
        "decision_source": "model",
        "model": "jev-1.14.0",
        "confidence": 0.66,
        "search": None,
        "panel": None,
        "failure_detail": None,
    }
    assert trace["executed"]["outcome"] == "completed"
    assert trace["player_state"]["slide"] == "slide-b"
    assert trace["timings"]["capture_to_action_ms"] == 765
    assert trace["records"]["langfuse"]["duration_ms"] == 437
    assert trace["sources"] == [
        "desktop.log:5",
        "desktop.log:6",
        "desktop.log:7",
        "desktop.log:8",
        "backend.log:3",
        "spans.jsonl:2",
    ]


def test_flags_disagreements_between_layers_and_the_player(tmp_path):
    files = write(
        tmp_path,
        desktop_lines(tool="go_to_slide", slide="slide-c"),
        [backend_line()],
        [otlp(reason="explicit")],
    )
    trace = TRACE["build"](DECISION, files)
    failed = {check["check"] for check in trace["checks"] if not check["ok"]}
    assert failed == {
        "desktop_received_backend_tool",
        "langfuse_matches_backend",
        "executed_decided_tool",
        "player_reached_target_slide",
    }
    text = TRACE["markdown"](trace)
    assert "✗ player_reached_target_slide (target slide-b / player shows slide-c)" in text


def test_reports_what_is_missing_and_failed_decisions(tmp_path):
    files = write(
        tmp_path,
        [],
        [backend_line(tool="no_action", reason="deadline", decision_source="fallback")],
        [],
    )
    trace = TRACE["build"](DECISION, files)
    assert trace["verdict"] == "decision_failed"
    assert trace["missing"] == ["desktop_proposal", "langfuse_trace", "player_state"]
    assert trace["player_state"] is None
    assert "**Missing:** desktop_proposal, langfuse_trace, player_state" in TRACE["markdown"](trace)


def test_player_state_keeps_identifiers_as_text_and_parses_regions(tmp_path):
    line = (
        f"x INFO y presentation_latency event=player_state decision_id={DECISION} "
        "source_format=pptx outcome=completed reason=- target_slide=256 slide=256 "
        "view=zoom_region region=10,20.5,300,180"
    )
    finished = (
        f"x INFO y presentation_latency event=action_finished decision_id={DECISION} "
        "source_format=pptx tool=zoom_region action=chart%20one outcome=completed"
    )
    files = write(tmp_path, [line, finished], [backend_line(tool="zoom_region")], [])
    trace = TRACE["build"](DECISION, files)
    assert trace["player_state"]["slide"] == "256"
    assert trace["player_state"]["region"] == {"x": 10, "y": 20.5, "width": 300, "height": 180}
    assert trace["executed"]["action"] == "chart one"
    assert {c["check"]: c["ok"] for c in trace["checks"]}["player_view_matches_tool"]
    assert "region 10,20.5 300×180" in TRACE["markdown"](trace)


def test_langfuse_api_uses_environment_keys_only(monkeypatch):
    requests = []

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(request):
        requests.append(request)
        body = {
            "name": "live-decision",
            "latency": 0.437,
            "tags": ["action"],
            "output": json.dumps({"outcome": "action", "tool": "next_slide"}),
            "metadata": {"confidence": "0.66", "reason": '"topic"'},
            "sessionId": "s",
        }
        return Response(json.dumps(body).encode())

    for name in ("BUDDY_LANGFUSE_PUBLIC_KEY", "BUDDY_LANGFUSE_SECRET_KEY", "BUDDY_LANGFUSE_HOST"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        TRACE["fetch_langfuse"](UUID(DECISION).hex, opener)
    monkeypatch.setenv("BUDDY_LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setenv("BUDDY_LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setenv("BUDDY_LANGFUSE_HOST", "http://insecure.example")
    with pytest.raises(SystemExit):
        TRACE["fetch_langfuse"](UUID(DECISION).hex, opener)
    monkeypatch.setenv("BUDDY_LANGFUSE_HOST", "https://langfuse.example/")
    trace = TRACE["fetch_langfuse"](UUID(DECISION).hex, opener)
    assert (
        requests[0].full_url == f"https://langfuse.example/api/public/traces/{UUID(DECISION).hex}"
    )
    assert requests[0].get_header("Authorization") == "Basic cGs6c2s="
    assert trace["metadata"] == {"confidence": 0.66, "reason": "topic"}
    assert trace["output"]["tool"] == "next_slide"
    assert trace["duration_ms"] == 437


def test_command_line_prints_json_or_markdown(tmp_path, capsys):
    files = write(tmp_path, desktop_lines(), [backend_line()], [otlp()])
    assert TRACE["main"]([DECISION, *map(str, files)]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "applied"
    assert TRACE["main"]([DECISION, *map(str, files), "--format", "markdown"]) == 0
    assert capsys.readouterr().out.startswith(f"## Decision `{DECISION}`")
    assert TRACE["main"]([OTHER.replace("3", "4"), *map(str, files)]) == 1
    with pytest.raises(SystemExit):
        TRACE["main"](["not-a-uuid", str(files[0])])


@pytest.mark.parametrize("folder", sorted(p for p in SAMPLES.glob("*/") if p.is_dir()))
def test_committed_sample_traces_match_their_raw_records(folder):
    raw = [folder / "desktop.log", folder / "backend.log", folder / "langfuse-otlp.jsonl"]
    expected = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
    trace = TRACE["build"](expected["decision_id"], raw)
    assert trace == expected
    assert TRACE["markdown"](trace) == (folder / "trace.md").read_text(encoding="utf-8")
    assert trace["missing"] == []
    # Raw records hold only the content-free decision events.
    for line in raw[0].read_text(encoding="utf-8").splitlines():
        assert any(f" presentation_{kind} " in line for kind in ("latency", "policy", "speech"))
    for line in raw[1].read_text(encoding="utf-8").splitlines():
        assert json.loads(line)["event"] == "presentation_agent_decision"


def test_samples_cover_a_success_and_a_failure():
    verdicts = {
        json.loads(path.read_text(encoding="utf-8"))["verdict"]
        for path in SAMPLES.glob("*/trace.json")
    }
    assert {"applied", "decision_failed"} <= verdicts
