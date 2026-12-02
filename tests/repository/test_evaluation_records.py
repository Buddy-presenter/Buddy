"""Committed evaluation summaries match their per-case records; offline, no provider calls."""

import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVALUATION = ROOT / "evaluation"


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rescore = load("rescore_evaluations", ROOT / "scripts/rescore_evaluations.py")
STUDIES = rescore.studies()


def test_every_study_is_scored():
    names = {folder.name for folder in STUDIES}
    assert {
        "jev-only-at-scale",
        "native-execution",
        "future-plans",
        "reset-requests",
        "slide-image",
        "threshold-sweep",
        "continuous-listening",
    } <= names


@pytest.mark.parametrize("folder", STUDIES, ids=lambda folder: folder.name)
def test_committed_summary_and_readme_match_the_records(folder):
    assert rescore.problems(folder) == []


def test_check_fails_when_a_record_changes(tmp_path):
    study = tmp_path / "future-plans"
    shutil.copytree(EVALUATION / "future-plans", study)
    assert rescore.problems(study) == []
    record = study / "records" / "results.json"
    rows = json.loads(record.read_text("utf-8"))
    rows[0]["result"] = rows[0]["result"] + "-changed"
    record.write_text(json.dumps(rows), encoding="utf-8")
    assert rescore.problems(study) == [
        "summary.json does not match the records",
        "README.md results block does not match the records",
    ]


def test_check_fails_without_a_results_block(tmp_path):
    study = tmp_path / "future-plans"
    shutil.copytree(EVALUATION / "future-plans", study)
    (study / "README.md").write_text("# No generated table\n", encoding="utf-8")
    assert rescore.problems(study) == ["README.md has no generated results block"]


def test_published_numbers_regenerate():
    def summary(name):
        return json.loads((EVALUATION / name / "summary.json").read_text("utf-8"))

    overall = summary("jev-only-at-scale")["overall"]
    assert (overall["jev_only_all"]["correct"], overall["jev_only_all"]["n"]) == (892, 1020)
    published = overall["jev_only_paired_by_text"]
    assert (published["correct"], published["n"]) == (187, 220)
    assert (overall["jev_only_paired_by_case"]["n"], overall["cohere_plus_jev_paired"]["n"]) == (
        210,
        210,
    )
    native = summary("native-execution")["runs"]["three-repeats"]["groups"]
    assert native["pdf:direct_current"]["native_completed"] == 42
    assert native["pptx:direct_current"]["native_completed"] == 37
    assert summary("future-plans")["runs"]["results-after-fix"]["intended"] == 13
    assert summary("reset-requests")["runs"]["results-after-fix"]["intended"] == 16
    shipped = summary("continuous-listening")["big"]["pr_fastconfirm_guards"]["run1"]
    assert shipped["commands_correct_pct"] == 93.3


def test_threshold_rule_matches_the_quality_canary():
    sweep = load("threshold_score", EVALUATION / "threshold-sweep/score.py")
    canary = load("quality_canary", ROOT / "scripts/quality_canary.py")
    recording = json.loads((EVALUATION / "threshold-sweep/records/recording.json").read_text())
    expected = {e for rows in recording.values() for r in rows for e in r.get("accept") or []}
    expected |= {r["expected"] for rows in recording.values() for r in rows}
    for value in expected:
        for got in {value, "slide@" + value.split("@")[-1], "c0"}:
            assert sweep.expected_matches(value, got) == canary.expected_matches(value, got)


SECRET_OR_PERSONAL = re.compile(
    r"[A-Za-z]:[\\/]+Users[\\/]"  # absolute Windows home paths
    r"|/(?:Users|home)/[A-Za-z]"  # absolute macOS/Linux home paths
    r"|AKIA[0-9A-Z]{16}"  # AWS access key ids
    r"|Bearer\s+[A-Za-z0-9._-]{8,}"
    r"|\bsk-[A-Za-z0-9]{16,}"
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"  # e-mail addresses
)


def test_evaluation_files_hold_no_personal_paths_keys_or_addresses():
    offenders = []
    for path in EVALUATION.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".json", ".jsonl", ".md", ".log"}:
            for match in SECRET_OR_PERSONAL.finditer(path.read_text("utf-8")):
                offenders.append(f"{path.relative_to(ROOT)}: {match.group(0)[:20]}")
    assert offenders == []
