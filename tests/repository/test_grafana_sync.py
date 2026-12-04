"""The dashboards publish from the repository with their data sources filled in (#296)."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("grafana_sync", ROOT / "scripts/grafana_sync.py")
assert spec is not None and spec.loader is not None
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
HOME = json.loads((ROOT / "infra/grafana/buddy-home.json").read_text(encoding="utf-8"))


def test_inputs_come_from_the_environment_and_constants_keep_defaults():
    body = sync.payload(HOME, {"GRAFANA_DS_CLOUDWATCH": "cw-uid", "GRAFANA_FOLDER_UID": "ops"})
    inputs = {item["name"]: item for item in body["inputs"]}
    assert inputs["DS_CLOUDWATCH"]["value"] == "cw-uid"
    assert inputs["DS_CLOUDWATCH"]["pluginId"] == "cloudwatch"
    assert "DS_SENTRY" not in inputs  # unset data sources are left for Grafana to resolve
    assert inputs["SENTRY_URL"]["value"].startswith("https://")
    assert body["overwrite"] is True and body["folderUid"] == "ops"
    assert "__inputs" not in body["dashboard"]


def test_without_grafana_it_publishes_nothing_and_succeeds(capsys, monkeypatch):
    monkeypatch.delenv("GRAFANA_URL", raising=False)
    monkeypatch.delenv("GRAFANA_TOKEN", raising=False)
    assert sync.main([]) == 0
    assert "nothing was published" in capsys.readouterr().out


def test_published_dashboard_resolves_all_inputs_but_preserves_runtime_variables():
    body = sync.payload(HOME, {
        "GRAFANA_DS_CLOUDWATCH": "cw-uid",
        "GRAFANA_DS_SENTRY": "sentry-uid",
        "GRAFANA_DS_LANGFUSE": "langfuse-uid",
    })
    rendered = json.dumps(body["dashboard"])
    assert "${DS_" not in rendered
    assert "${SENTRY_URL}" not in rendered
    assert "${LANGFUSE_URL}" not in rendered
    assert all(uid in rendered for uid in ("cw-uid", "sentry-uid", "langfuse-uid"))
    assert "$environment" in rendered and "${__from:date:iso}" in rendered
    assert "${DS_CLOUDWATCH}" in json.dumps(HOME)  # source stays reusable


def test_dashboard_has_cost_latency_and_log_panels_on_known_metrics():
    titles = {panel["title"] for panel in HOME["panels"]}
    for title in (
        "Estimated spend per day by provider (USD)",
        "Cost per presentation (USD)",
        "Cost per slide action (USD)",
        "End to end: your words to the slide changing (ms)",
        "Buddy Mini vs window (p50 ms, model decisions)",
        "API errors and warnings (latest)",
        "Slowest API requests (last hour)",
        "Uploads and analysis jobs by outcome",
        "Analysis time per stage (p90, ms)",
        "Cost per analysed deck (USD)",
        "Analysis queue",
        "Visual QA: judgements and checks by result",
        "Visual QA time (ms)",
        "Visual QA spend and cost per check (USD)",
    ):
        assert title in titles
    namespaces = {
        target.get("namespace")
        for panel in HOME["panels"]
        for target in panel.get("targets", [])
        if target.get("namespace")
    }
    assert {"Buddy/Live", "Buddy/Cost", "Buddy/Operational", "AWS/SQS"} <= namespaces


def test_cost_summary_expressions_return_time_series_for_cloudwatch():
    # SUM(single metric) returns a scalar, which GetMetricData cannot return.
    summaries = [
        target["expression"]
        for panel in HOME["panels"]
        if panel["type"] == "stat"
        for target in panel.get("targets", [])
        if target.get("metricEditorMode") == 1
    ]
    assert len(summaries) == 7
    assert all(expression.startswith("TIME_SERIES(SUM(") for expression in summaries)
    # Divide time series, not scalar totals: CloudWatch drops zero-denominator
    # points instead of rejecting the entire panel for an invalid scalar.
    assert all("/SUM(" not in expression for expression in summaries)
    assert all("(SUM(c" not in expression.replace("TIME_SERIES(SUM(c", "safe")
               for expression in summaries)
