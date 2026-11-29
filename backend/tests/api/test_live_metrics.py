"""Live presenting metrics (#263): valid EMF, bounded labels, no content."""

import json

from buddy_api.observability import emit_live_metric, live_outcome


def events(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_decision_metric_is_valid_emf_with_phases(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    emit_live_metric(
        feature="decision",
        outcome="paced",
        duration_ms=387,
        phases={"session": 71, "selection": 162, "validation": 58, "evil": 1},
    )
    (event,) = events(capsys)
    spec = event["_aws"]["CloudWatchMetrics"][0]
    assert spec["Namespace"] == "Buddy/Live"
    names = {m["Name"] for m in spec["Metrics"]}
    assert names == {
        "Count",
        "DurationMs",
        "Phase_session_Ms",
        "Phase_selection_Ms",
        "Phase_validation_Ms",
    }
    assert (event["Environment"], event["Feature"], event["Outcome"]) == (
        "staging",
        "decision",
        "paced",
    )
    assert event["Count"] == 1 and event["DurationMs"] == 387


def test_labels_stay_bounded_and_carry_no_content(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "staging")
    emit_live_metric(feature="search", outcome="who invented the internet")
    emit_live_metric(feature="speech", outcome="session_401")
    emit_live_metric(feature="not-a-feature", outcome="success")
    first, second = events(capsys)
    assert first["Outcome"] == "other" and "internet" not in json.dumps(first)
    assert second["Outcome"] == "session_error"
    assert live_outcome("stored") == "stored"


def test_unknown_environment_emits_nothing(capsys, monkeypatch):
    monkeypatch.setenv("BUDDY_ENVIRONMENT", "laptop")
    emit_live_metric(feature="decision", outcome="action")
    assert events(capsys) == []
