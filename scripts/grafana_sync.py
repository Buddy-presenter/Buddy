"""Publish the dashboards in infra/grafana to the team's Grafana (#296).

The repository is the source of truth: every merge to main pushes each dashboard, replacing
the copy in Grafana, so nobody imports JSON by hand. Data source inputs (`${DS_...}`) are
filled from the environment:

    GRAFANA_URL          https://<stack>.grafana.net (no trailing slash)
    GRAFANA_TOKEN        a service-account token with the Editor role (secret)
    GRAFANA_DS_CLOUDWATCH, GRAFANA_DS_SENTRY, GRAFANA_DS_LANGFUSE   data source UIDs
    GRAFANA_SENTRY_URL, GRAFANA_LANGFUSE_URL                         optional project links
    GRAFANA_FOLDER_UID   optional folder

With no URL or token it prints what it would publish and exits 0, so forks and local runs
never fail. It makes no other network calls and never prints the token.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
DASHBOARDS = ROOT / "infra" / "grafana"
INPUT_ENV = {
    "DS_CLOUDWATCH": "GRAFANA_DS_CLOUDWATCH",
    "DS_SENTRY": "GRAFANA_DS_SENTRY",
    "DS_LANGFUSE": "GRAFANA_DS_LANGFUSE",
    "SENTRY_URL": "GRAFANA_SENTRY_URL",
    "LANGFUSE_URL": "GRAFANA_LANGFUSE_URL",
}


def import_inputs(dashboard: dict[str, object], environ: dict[str, str]) -> list[dict[str, str]]:
    """The import inputs for each `__inputs` entry the environment (or a default) can fill."""
    inputs = []
    raw = dashboard.get("__inputs", [])
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", ""))
        value = environ.get(INPUT_ENV.get(name, ""), "") or str(item.get("value", ""))
        if not value:
            continue
        entry = {"name": name, "type": str(item.get("type", "")), "value": value}
        if item.get("pluginId"):
            entry["pluginId"] = str(item["pluginId"])
        inputs.append(entry)
    return inputs


def payload(dashboard: dict[str, object], environ: dict[str, str]) -> dict[str, object]:
    inputs = import_inputs(dashboard, environ)
    replacements = {"${" + item["name"] + "}": item["value"] for item in inputs}

    def resolve(value: object) -> object:
        if isinstance(value, str):
            for placeholder, replacement in replacements.items():
                value = value.replace(placeholder, replacement)
            return value
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if isinstance(value, dict):
            return {key: resolve(item) for key, item in value.items()}
        return value

    body: dict[str, object] = {
        "dashboard": resolve({key: value for key, value in dashboard.items() if key != "__inputs"}),
        "overwrite": True,
        "inputs": import_inputs(dashboard, environ),
    }
    if environ.get("GRAFANA_FOLDER_UID"):
        body["folderUid"] = environ["GRAFANA_FOLDER_UID"]
    return body


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish infra/grafana dashboards.")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    environ = dict(os.environ)
    url = environ.get("GRAFANA_URL", "").rstrip("/")
    token = environ.get("GRAFANA_TOKEN", "")
    files = sorted(DASHBOARDS.glob("*.json"))
    if args.dry_run or not url or not token:
        for path in files:
            dashboard = json.loads(path.read_text(encoding="utf-8"))
            names = [item["name"] for item in import_inputs(dashboard, environ)]
            print(f"would publish {path.name} ({dashboard.get('uid')}) with inputs {names}")
        if not args.dry_run:
            print("GRAFANA_URL or GRAFANA_TOKEN is not set; nothing was published.")
        return 0
    if not url.startswith("https://"):
        print("GRAFANA_URL must be an https:// address.", file=sys.stderr)
        return 2
    failed = 0
    for path in files:
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        request = Request(
            url + "/api/dashboards/import",
            data=json.dumps(payload(dashboard, environ)).encode(),
            method="POST",
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=30) as response:  # noqa: S310 - https checked above
                print(f"published {path.name}: HTTP {response.status}")
        except HTTPError as exc:
            failed += 1
            print(f"could not publish {path.name}: HTTP {exc.code}", file=sys.stderr)
        except URLError as exc:
            failed += 1
            print(f"could not reach Grafana for {path.name}: {exc.reason}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
