# Archived application-path rubric crosswalk

For the current submission evidence, see the [application rubric](agent-review.md)
and [submission audit](submission-audit.md). This crosswalk records the evidence
available for the earlier offline run linked in the manifest.

This guide points each LLM-scored application criterion to the strongest evidence in
this repository. The application path is used throughout. The rubric scores each item
from 0 to 5; this crosswalk does not assign or predict the professor's score. A test,
design description, or synthetic replay is only evidence for the scope it actually covers.

## Evidence by criterion

| # | Criterion | Strongest repository evidence | What it supports | Remaining evidence gap |
|---|---|---|---|---|
| 1 | User and workflow | [Technical report](report.md#user-problem-and-workflow); [demo plan](demo-poster.md) | Presenter workflow and divided-attention problem are explicit. | Frequency/severity is not quantified with representative user observations or external evidence. |
| 2 | Success and user value | [Evaluation and limits](report.md#evaluation-and-what-it-establishes); [replay protocol](../presentation-replay.md) | Metrics, decision outcomes, and failure costs are described. | No validated fresh-user success threshold, workload reduction, or learning outcome. |
| 3 | Agentic design | [Agent contracts](../presentation-agent.md); [technical report](report.md#where-agency-is-useful-and-where-it-stops) | Bounded proposal menu, abstention, deterministic guards, explicit human control, and the earlier shortlist comparison are documented. | The largest provider results use synthetic text and do not establish general real-speech intent understanding. |
| 4 | Baseline and test design | [Jev/Cohere evaluation](../../evaluation/jev-only-at-scale/README.md); [native execution evaluation](../../evaluation/native-execution/README.md); [evidence ledger](evidence.md#results-and-provenance) | Inputs, comparison, repeated cases, corrected paired denominator, and substitutions are reported. | Northwind case authoring/holdout provenance is undocumented; it is not established as a blinded human benchmark. Several generated cases repeat and later runs reuse the same corpus. |
| 5 | Task completion | [Native execution evaluation](../../evaluation/native-execution/README.md); [saved-action record](../verification/powerpoint-actions-153.md); [success trace](../traces/success-topic-move/trace.md) | Local player completion and selected real PDF/Windows PowerPoint execution outcomes are recorded separately from model selection. | No clean, fresh human task set measures end-to-end completion across representative presentations. |
| 6 | Tools, state, and interface | [Architecture](../architecture.md); [API contract](../api/openapi.json); [transition policy](../transition-policy.md); [replay tests](../../backend/tests/evaluation/test_replay.py) | Component boundaries, typed proposals, ownership, freshness, eligibility, stale-state handling, and failure contracts are inspectable. | Some deployed/native interface boundaries are substituted in automated checks and are not all verified in a fresh live workflow. |
| 7 | Traces and diagnosis | [Successful contextual move](../traces/success-topic-move/trace.md); [Jev deadline failure](../traces/failure-jev-deadline/trace.md); [failure matrix](evidence.md#failure-matrix) | Traces connect input, choice, guard, execution, and resulting state, including abstention on timeout. | A complete matched fault-to-fix retest across a representative live case set is not established. |
| 8 | Operating constraint and cost | [Continuous-listening results](../../evaluation/continuous-listening/README.md); [latency evidence](evidence.md#latency-and-cost); [latency guide](../presentation-latency.md) | Jev decision timing and run-level provider usage/cost were measured over two repeated 276-case authored-text runs; limits are stated. | Current microphone-to-visible p50/p95 and billed cost per successful task are unmeasured. These are not human speech results or per-task cost. |
| 9 | Failure handling | [Failure matrix](evidence.md#failure-matrix); [native execution evaluation](../../evaluation/native-execution/README.md); [deadline trace](../traces/failure-jev-deadline/trace.md) | A real Windows foreground-blocked Office zoom and a safe timeout/no-action trace are documented with recovery expectations. | The wider matrix is partly regression-covered, unsupported, or not run end to end; not every recovery has a fresh user-visible trace. |
| 10 | Security and human control | [Threat model](../course-threat-model.md); [security regressions](../../backend/tests/api/test_security_privacy.py); [technical report](report.md#security-privacy-and-supported-limits) | Threats map to ownership, bounded inputs, tool allowlists, privacy limits, and tests; presenter controls remain explicit. | Automated regressions do not certify every live deployed boundary or provider's retention behavior. |
| 11 | Error analysis and regression | [Jev evaluation](../../evaluation/jev-only-at-scale/README.md); [continuous listening evaluation](../../evaluation/continuous-listening/README.md); [failure matrix](evidence.md#failure-matrix) | Misses, false actions, wrong targets, context categories, repeated runs, and known corrections are separated. | Remaining failure frequency on a locked, independent live human set is unknown. |
| 12 | Engineering quality | [Architecture](../architecture.md); [CI and repository verification](results/manifest.json) | Separate packages, explicit contracts, reproducible checks, and targeted regression results are linked to exact source. | A passing selected suite is not a claim that every workflow or platform was independently verified. |
| 13 | Reproducibility and report | [Reproduction guide](reproduce.md); [evidence manifest](results/manifest.json); this crosswalk | Commands, fixture provenance, hashes, environment, limitations, and evidence locations are provided. | Independent teammate clean-checkout walkthrough remains pending. |

## Interpretation rules

- The two 21-frame replay partitions check a frozen legacy Cohere adapter contract. Their
  100% agreement is not Jev accuracy, human accuracy, speech recognition, or task completion.
- The Jev corpus contains 720 generated cases over three synthetic decks plus 300 labelled
  Northwind cases. Northwind authorship and blinded holdout independence are undocumented.
  Native execution cases are generated text. Repeated executions of the same cases are
  useful for repeatability analysis but are not independent examples.
- PDF and native Windows PowerPoint results have different toolchains and denominators;
  report them separately. The observed Office zoom block remains a failure in the record.
- Missing live human, latency, cost, or deployed recovery evidence stays **unmeasured**.
  Do not infer values from a design, a test fixture, or a successful unrelated task.

For the underlying results, provenance, and dated finalization checklist, see the
[evidence ledger](evidence.md).
