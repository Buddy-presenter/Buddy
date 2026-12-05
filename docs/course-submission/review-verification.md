# Documentation review verification, 5 December 2026

Scope: documentation follow-up [#316](https://github.com/Buddy-presenter/Buddy/issues/316)
on main runtime `a7b813f5cc09e00154d6ed2c78ba7d8468826a74`. The documentation branch
changes no application code, provider settings, evaluation inputs, scoring or raw records.
The branch's final commit identifies these documentation additions; the existing
[November manifest](results/manifest.json) remains unchanged and historical.

Environment: Windows, repository `.venv`, Python 3.14.3, Qt offscreen for the player
tests. Date is Beirut local date. These are author-run checks, not an independent
reviewer reproduction or a fresh cloud/native-Office experiment.

## Commands and observed results

From the repository root with the development environment in
[development](../development.md), invoke `python` from that environment:

| Command | Observed result | What it checks |
| --- | --- | --- |
| `python scripts/rescore_evaluations.py --check` | Exit 0; all seven studies `ok` | Existing per-case scoring and committed summaries agree. No fresh inference. |
| `python scripts/operating_cost_report.py --check` | Exit 0 | Existing raw operating-cost records regenerate their report/summary. No fresh billing. |
| `python -m pytest tests/repository/test_evaluation_records.py tests/repository/test_operating_cost_report.py tests/repository/test_decision_trace.py -q` | 26 passed | Summary provenance/accounting and trace reconstruction, including disagreement/missing-source detection and success/failure samples. |
| `python -m pytest backend/tests/api/test_security_privacy.py backend/tests/evaluation/test_replay.py -q` | 27 passed; one upstream Starlette/httpx deprecation warning | Safe bounded provider failures, private error handling and synthetic replay contracts. No persisted authorization or live provider assertion. |
| `python -m pytest frontend/tests/test_transition_player.py -q` | 59 passed | Qt player/controller guards, manual-state changes, safe rejection, saved-action eligibility, completion and undo. Native Office boundaries are substituted. |
| Both trace-export commands in the [review entry point](agent-review.md#first-ten-minutes) | Success: `applied`, slide-b, 6 checks; failure: `decision_failed`, slide-a, 3 checks | Rebuilt from committed desktop/backend/OTLP records. Model names on fallbacks can reflect the legacy default; use `decision_source` and `reason`. |
| `git diff --check` | Exit 0 | Patch whitespace. |

Total focused automated tests: **112 passed, no skips** (26 + 27 + 59).
The existing tests are meaningful for this change because it directs the reviewer to
their summaries and traces; no new tests were added to mirror prose.

The first trace-export attempt failed on Windows' cp1252 output encoding because the
Markdown contains Unicode arrows. The documented commands now use `python -X utf8`;
both then passed. This is a reviewer setup recovery, not an application runtime fix.

For PowerShell offscreen verification:

```powershell
$env:QT_QPA_PLATFORM = 'offscreen'
python -m pytest frontend/tests/test_transition_player.py -q
Remove-Item Env:QT_QPA_PLATFORM
```

Remove the offscreen setting before using the visible demo. No microphone capture,
paid provider call, database migration, deployment or real Office action was performed
in this documentation review. Database/native/live checks remain subject to their
documented setup and are not represented by the 112 passes.

[5 December trial evidence](december-5-trial-evidence.md) records human PDF use, observed reversals and guard outcomes, staging analysis aggregates, and fresh isolated PDF/PowerPoint owner checks. Use those observations alongside the historical evidence below.

## Full repository audit runs

These additional checks used the same runtime baseline (`a521ccd`) on Windows,
with the disposable PostgreSQL test database for integration tests.

- The full integration directory, excluding the separately invoked trace-capture
  tests, returned **189 passed, 2 failed, 1 skipped, 4 deselected**. The opt-in
  live speech test was skipped. The timed-out child case failed while removing
  its temporary directory and both crash/timeout parameters passed in isolation.
  The library title-width assertion failed at 800x600 under offscreen Qt and
  both sizes passed in a separate run with native Qt. The original full-run
  result remains recorded as failed.
- The [joined trace integration](../../tests/integration/test_decision_trace_capture.py)
  passed for one controlled decision across desktop, backend, Langfuse and
  player state. Both frozen replay partitions passed 21 frames each with
  `release_gate=false`. The committed [baseline comparison](submission-audit.md#paired-explicit-navigation-baseline)
  can be regenerated from the archived rows.
- The [Office smoke matrix](../../tests/integration/smoke_powerpoint_analysis.py)
  ran against installed PowerPoint. All 15 widescreen annotations validated.
  The widescreen zoom action returned `needs-review` with
  `powerpoint_execution_failed`, `stage_zoom_viewport_proof` and
  `PowerPointError` after execution and reset. This run did not establish
  that zoom framed the expected region and reset cleanly. The matrix stopped
  there, so it provides no current 4:3 results. Run
  `python tests/integration/smoke_powerpoint_analysis.py` in the development
  environment with PowerPoint closed to reproduce. The synthetic fixture uses
  no real model calls. Inspect the local `build/issue128/office/matrix.json`
  and action reports after the run.

## Independent review and tolerances

An independent reviewer can rerun the first two checks and both trace exports without
accounts or keys after installing dependencies. Expected aggregate counts, trace
verdicts, final slide/view and check counts must match exactly; pytest durations are
not compared. Capture the full checkout commit, Python/OS versions, commands and
actual results, then attach the review record to #316 or the submission package.

Fresh live runs are different experiments: IDs, confidence and timing can change.
Agree timing tolerances and the acceptable task threshold before running; retain all
attempts and unexpected actions. The [fresh-evidence checklist](agent-review.md#fresh-evidence-needed-for-the-5-point-anchors)
specifies the additional same-session failure/recovery, legitimate/denied access,
fresh baseline comparison, representative users and final-state verification needed.
This record does not assert those checks passed or promise a grade.
