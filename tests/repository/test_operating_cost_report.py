import json
from pathlib import Path
from runpy import run_path

report = run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "operating_cost_report.py"))


def _jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _success(route: str, capture: int, last_word: int) -> dict:
    return {
        "route": route,
        "capture_to_action_ms": capture,
        "last_word_to_action_ms": last_word,
    }


def _line(expect: str, result: str, success: dict | None = None, **extra) -> dict:
    return {
        "expect": expect,
        "result": result,
        "success": success,
        "corrected_before": False,
        "speech_ms": 3000,
        **extra,
    }


def _call(decision: dict | None, *jev: dict, status: int = 200) -> dict:
    return {"status": status, "decision": decision, "jev": list(jev)}


def _decision(tool: str, reason: str, elapsed: int) -> dict:
    return {"tool": tool, "reason": reason, "elapsed_ms": elapsed, "search": None, "panel": None}


def _jev(tokens: int | None, provider_ms: int | None = 200) -> dict:
    return {
        "input_tokens": tokens,
        "output_tokens": None if tokens is None else 40,
        "provider_ms": provider_ms,
        "image": tokens is not None,
    }


def write_run(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(
        json.dumps(
            {
                "format": "pdf",
                "started_utc": "2026-12-02T00:00:00+00:00",
                "desktop": {"partial_growth_chars": 10},
            }
        ),
        encoding="utf-8",
    )
    _jsonl(
        folder / "lines.jsonl",
        [
            _line("highlight_region", "correct", _success("local", 300, 500)),
            _line("navigate", "correct", _success("server", 900, 1200)),
            _line("zoom_region", "missed"),
            _line("no_action", "correct_abstention"),
            {"expect": "reset_view", "result": "skipped_no_focus"},
        ],
    )
    _jsonl(
        folder / "calls.jsonl",
        [
            _call(_decision("go_to_slide", "topic", 400), _jev(1000)),
            _call(_decision("no_action", "stay", 300), _jev(3000)),
            _call(_decision("no_action", "busy", 5)),
            # A call that reached Jev but ended before Jev reported its usage.
            _call(_decision("no_action", "deadline", 2000), _jev(None, None)),
            _call(None, status=409),
        ],
    )
    (folder / "desktop.log").write_text(
        "t_ms=1 INFO presentation_latency event=action_finished decision_id=a "
        "source_format=pdf tool=highlight_region action=x outcome=completed "
        "capture_to_action_ms=300 proposal_to_action_ms=10 preflight_ms=0 executor_ms=1\n"
        "t_ms=2 INFO presentation_latency event=action_finished decision_id=b "
        "source_format=pdf tool=go_to_slide action=- outcome=completed "
        "capture_to_action_ms=900 proposal_to_action_ms=10 preflight_ms=0 executor_ms=1\n",
        encoding="utf-8",
    )
    return folder


def test_cost_counts_every_decision_call_against_successful_actions(tmp_path):
    summary = report["summarize_run"](write_run(tmp_path / "every-2-words-pdf"))

    assert summary["successful_actions"] == 2
    assert summary["successful_by_route"] == {"local": 1, "server": 1}
    assert summary["lines"]["commands"] == 3
    assert summary["lines"]["results"]["skipped_no_focus"] == 1
    assert summary["decisions"]["requests"] == 5
    assert summary["decisions"]["answers"] == {
        "action": 1,
        "busy": 1,
        "deadline": 1,
        "http_409": 1,
        "stay": 1,
    }
    tokens = summary["jev"]["input_tokens"]
    # The call without reported usage is charged at the run's mean measured size.
    assert tokens["mean_per_call"] == 2000
    assert tokens["estimated_for_calls_without_usage"] == 2000
    assert tokens["total"] == 6000
    assert summary["jev"]["calls"] == 3
    assert summary["cost_usd"]["total"] == 0.000252
    assert summary["cost_usd"]["per_successful_action"] == 0.000126
    assert summary["per_successful_action"] == {"decision_requests": 2.5, "jev_calls": 1.5}
    latency = summary["latency_ms"]
    assert latency["capture_to_visible"] == {"sample_count": 2, "p50_ms": 300, "p95_ms": 900}
    assert latency["last_word_to_visible"]["p95_ms"] == 1200
    assert latency["by_route"]["local"]["capture_to_visible"]["p50_ms"] == 300
    assert latency["by_kind"]["navigate"]["p50_ms"] == 900
    assert latency["all_completed_actions"]["sample_count"] == 2


def test_report_check_detects_stale_outputs(tmp_path):
    runs = tmp_path / "runs"
    write_run(runs / "every-2-words-pdf")
    summary, table = tmp_path / "summary.json", tmp_path / "results.md"
    paths = ["--runs", str(runs), "--summary", str(summary), "--markdown", str(table)]

    assert report["main"](paths) == 0
    assert report["main"]([*paths, "--check"]) == 0
    assert "every-2-words-pdf" in table.read_text(encoding="utf-8")
    summary.write_text("{}\n", encoding="utf-8")
    assert report["main"]([*paths, "--check"]) == 1


def test_committed_operating_cost_results_match_their_records():
    assert report["main"](["--check"]) == 0
