# Evidence ledger and failure matrix

Captured for [#229](README.md) on 28 November 2026. Each row states its scope;
an implementation, passing mock or Project Done card is not a live measurement.

**5 December supplement:** retain the tables below as the 28 November snapshot.
The [current rubric map](agent-review.md) links the newer committed provider/native
records, joined traces and operating-cost sweep. In particular, the newer matched
provider analysis explains the 220-versus-210 pairing discrepancy, and the historical
cost runs now provide per-success cost and completion timing under stated substitutions.
Those runs have their own revisions and do not remeasure current scheduling or human
speech. The older finalization checklist is historical; use the rubric map's
[fresh-evidence checklist](agent-review.md#fresh-evidence-needed-for-the-5-point-anchors)
for outstanding full-credit checks.

## Results and provenance

| Evidence | Result | What it establishes and does not establish |
| --- | --- | --- |
| Current-main rerun, 5 December 2026 | Current main `a7b813f`; two frozen 21-frame replays, 34 focused backend tests, 77 repository tests, 219 desktop tests, startup smoke, format/lint/type checks all pass | Confirms the existing synthetic contract and selected deterministic safeguards still run on the reviewed application revision. It is not current Jev accuracy, live-provider, microphone, native presentation, or release-gate evidence. Full commands, scope, and hashes: [manifest](results/manifest.json), [development report](results/current-main-2026-12-05-development/report.json), [holdout report](results/current-main-2026-12-05-holdout/report.json). |
| Committed evaluation-record audit, 5 December 2026 | `scripts/rescore_evaluations.py --check`: all seven studies match their committed per-case records and generated summaries | Confirms aggregate tables are reproducible from the repository's recorded rows for continuous listening, future plans, Jev-only, native execution, reset requests, slide image, and threshold sweep. This validates data/report consistency; it does not make synthetic cases human evidence or rerun paid providers. |
| Original package replay (28 November): [development-v6](results/development-v6-report.json) and [holdout-v6](results/holdout-v6-report.json) | Each: 21 frames, target agreement 1.0, no-action recall/precision 1.0, outside-menu count 0, contract gates pass | Authored synthetic proposals through the production legacy Cohere adapter. No Jev call, microphone, live retrieval, actual transition or independent human holdout. Corpus/gate/report SHA-256 are in the [manifest](results/manifest.json). |
| Original package replay/security/observability regressions (28 November) | 34 passed, no skips | `test_replay.py`, `test_security_privacy.py`, `test_observability.py`; deterministic external boundaries. No persisted database or deployed alarm claim. Exact commands/environment in manifest. |
| Current-main desktop check | Shell/resampler startup smoke passed offscreen; 219 saved-action/review/presentation/transition/agent regressions passed | Actual Qt shell startup and deterministic player contracts; Office/provider boundaries substituted in tests. No new interactive Office or human walkthrough. Full repository format/lint and strict typing also pass. |
| [Jev direct-menu evaluation](../jev-direct-current-prototype.md#measured-results) | Source reports 87.5% correct / 1,020 cases: 720 generated cases across three synthetic decks plus 300 labelled Northwind cases; 0 provider errors | Historical provider selection, not current whole-application accuracy. The Northwind cases' authoring and holdout independence are not documented, so they cannot be claimed as a blinded human holdout. Source paired-summary denominators differ (220/210); the corrected case-paired comparison is in the study README. Its native 51-case / three-repeat summary reports 98.0% selection and PDF 42/43, PPTX 37/43 chosen actions executed. Repeats are not independent examples. Aggregate source is committed; detailed run artifacts remain local. |
| [Continuous-listening Jev evaluation](../../evaluation/continuous-listening/README.md) | Two real-Jev runs over 276 authored run-on sentences: shipped scheduling mode correctly handles 93.3% / 92.7% of commands; wrong actions 17 / 18 of 111, wrong items 6 / 5 of 165. One run reports 9.6 Jev calls per sentence and USD 0.183 per presenting hour. Median timing relative to command end is -0.59 / -0.58 s; slowest-decile timing is +0.61 / +0.34 s. | Real provider decisions and run-level usage on authored text, with repeated outcomes and measured decision timing. It is not human speech, Deepgram-to-visible latency, a fresh independent set, or per-task billed cost. The older full-sentence mode had fewer false actions, so the comparison exposes a real reliability/early-action tradeoff. |
| [Current-gate retrospective](../presentation-agent.md#decision-provider-jev-alone-243-252) | Captured responses project 140/206 intended actions and 7/39 false actions with 0.5/0.4 gates | One 10-page sample PDF, synthetic transcript events, proposal-only. This is not fresh Jev execution or a general success rate. Revised handoff still needs fresh replay. Do not tune on a held-out evaluation. |
| [Scripted player run, 15 November](../verification/scripted-policy-2026-11-15.json) | One generated-input sample per format; navigation/undo and duplicate suppression passed | Actual local players, substituted speech/eligibility/session transport. Not recognition or independent calibration. |
| [Voice readiness, 17 November](../verification/voice-readiness-2026-11-17.json) | PDF and Office player completion/undo recorded; requester accepted live testing scope | The agent did not independently observe the accepted human live run. Requester acceptance supplies no new per-case accuracy/latency data. |
| [Saved actions, 28 November](../verification/powerpoint-actions-153.md), [aggregate](../verification/powerpoint-actions-153.json) | PDF zoom/highlight and all 15 Office annotation types applied/reset; Office zoom blocked | Real PDF/Office executors, Windows 11, Office 16.0.20625; eligibility HTTP and session transport substituted. No independent semantic verification or authenticated publication measured. Source module hashes are in the aggregate. |
| [#26 threat model](../course-threat-model.md), [#39 monitoring](../operations-monitoring.md), [#29 timings](../presentation-latency.md) | Implemented controls, metrics and reporting commands | Designs and automated checks are available on the baseline. Monitoring guide still leaves staging delivery/recovery acceptance pending; do not infer delivery from resource definitions. [#44](https://github.com/Buddy-presenter/Buddy/issues/44) remains Waiting for review at this snapshot. |

## Latency and cost

| Measurement | Observed value and sample scope | Interpretation |
| --- | --- | --- |
| Fresh offline proposal replay | P95 139 ms, 20 timing observations per partition; cost field USD 0.00224 per partition | **Both are authored synthetic fixture values**, not wall-clock inference latency or actual spending. Rates explicitly say synthetic accounting units. The run makes no paid calls. |
| Historical scripted navigation/undo, 15 November | PDF 239.08 / 290.96 ms; PPTX 278.58 / 978.93 ms; n=1 each | Local completion observations with substituted boundaries. No meaningful distribution or p95. Office animation timing is unknown. |
| Historical voice-readiness navigation/undo, 17 November | PDF 15.01 / 45.84 ms; PPTX 386.63 / 1254.19 ms; n=1 each | A different baseline/run; not a before/after optimization comparison or speech-to-visible benchmark. |
| Historical direct-menu provider work | Approximately 244 ms mean versus approximately 480 ms with the earlier shortlist | Provider/request experiment described by the original guide. Not recognition, warm-app rendering or end-to-end p50/p95; paired denominators need reconciliation. |
| Continuous-listening run-level usage and timing | 9.6 Jev calls/sentence and USD 0.183/presenting hour in one 276-case run; case-relative timing over two runs | Real Jev usage on authored run-on text. The timing origin is the end of the target command, not the microphone/audio start or visible completion. Run-level cost is not cost per successful task. |
| Historical slide-image decision estimate | Source states roughly USD 0.0002/decision and 25–35 ms p50 increase | Reported estimate in the agent guide; no dated billing artifact/rates are bundled. Not verified current cost or cost per successful task. |
| Current repeated speech-to-visible p50/p95; complete task cost | **Not measured in this package** | Collect #29 desktop/backend timings by decision ID, attempts/failures, sample counts, billed usage and dated rates. Include recognition, embeddings/search/analysis when used; do not replace missing usage with zero. |

## Failure matrix

States below are `observed`, `regression-covered`, `unsupported`, or `not-run`.
The latter three do not mean a live failure experiment passed.

| Trigger / boundary | State and evidence | Expected behavior / remaining limitation |
| --- | --- | --- |
| Windows refuses foreground during saved Office zoom | Observed blocked, 28 November saved-action aggregate | Reject zoom with a focus recovery hint; retain reset/manual controls. Never bypass the foreground guard. |
| Native execution misses in older provider comparison | Observed historical: PDF 42/43, PPTX 37/43 chosen actions executed | Keep misses in results; detailed causes require the original local records. No failure cause is inferred from the aggregate. |
| Wrong or missed contextual choice | Observed historical in direct-menu guide; fresh current evaluation not-run | A valid menu target can still be wrong. Preserve manual override/undo and report false actions separately. |
| Negation, quoted commands, ambiguity, injection and invented output | Regression-covered by frozen replay / agent tests | Reject invalid choice/evidence or abstain. Synthetic tests do not establish real-provider injection immunity. |
| Oversized/malformed/error provider response and SQL failure | Regression-covered by fresh `test_security_privacy.py` | Bound body consumption, fail safely, omit SQL parameters/content and error bodies from logs. |
| Manual slide change, correction, sign-out, ended session, stale source | Regression-covered in agent, saved-action and transition tests referenced by the feature guides | Invalidate pending result and require fresh eligible context. Historical/native evidence has its stated substitutions. |
| Cross-account access, expired/revoked token | Existing security regression paths; persisted rerun not-run here | Deny access; run real PostgreSQL cases/CI before claiming persisted enforcement for a new release. |
| Office unavailable, PowerPoint on macOS, Linux worker Office validation | Unsupported for native Windows/Office acceptance | Report unavailable/unsupported; do not substitute a PDF export or CI Office fake. |
| Staging provider outage, alarm notification and recovery | Not-run here; monitoring guide retains live acceptance gap | Correlate safe IDs/outcomes, keep no-action behavior, demonstrate notification and recovery in an approved environment. |
| Continuous human speech, accents/noise, full live service chain | Not-run here | Follow both-format voice runbook with willing speaker/operator; do not equate Windows SAPI audio or requester acceptance with measured accuracy. |

## Data and deck provenance

- Frozen replay v6 partitions are Buddy-authored synthetic JSON, including expected
  targets, provider replies, timings and usage. The file named holdout is a second
  contract-smoke partition with minor wording differences. It is not a blinded benchmark.
- The [manual action fixtures](../../frontend/tests/fixtures/slide_actions/README.md)
  are original Buddy-authored text/shapes and real PowerPoint-exported PNGs, approved
  for redistribution with this repository. Their manifests pin raster digests. Use them
  for the credential-free demonstration.
- Native smoke scripts generate their own PDF/PPTX and write local ignored artifacts.
  The provider comparison uses authored synthetic sources/analyses; optional SAPI speech
  is machine-generated. None is a human microphone recording.
- [Extraction fixture provenance](../../tests/fixtures/slides/README.md) lists four
  requester-authorized Drive samples and their pinned local hashes. They are **not
  licensed here for redistribution**. They are optional, excluded from the demo bundle
  and never required by CI. The checked-in controlled geometry deck is Buddy-authored.
- Human corpora, permission records, private decks, diagnostics, audio and transcripts
  remain outside public artifacts. Follow [recording retention](../evaluation-recordings.md)
  and the replay permission/deletion requirements before any future capture.

## Finalization checklist

The evidence gaps with the greatest grading impact need new observations, not stronger
wording. Collect them in this order:

1. **Locked human evaluation and same-case baseline.** Before running Buddy, have a person
   who is not tuning the prompts write and label clear-intent navigation/action requests,
   narration/negation/no-action controls, and ambiguous cases against an authorized deck.
   Freeze the cases and labels. Run the shipped app and chosen baseline on the same cases;
   retain every attempt, expected action, proposal, final state, miss, false action and
   recovery. Report denominators and disagreement adjudication. Keep this separate from
   existing AI-authored and synthetic sets.
2. **End-to-end time and cost.** For repeated PDF and Windows PowerPoint sessions, log
   safe correlated timestamps from audio capture through visible completion, including
   timeouts and failures. Report n, p50/p95, false/missed actions and provider-billed usage
   per successful task using dated rates. Averages from provider-only experiments do not
   substitute for this measurement.
3. **Observed recovery and operational acceptance.** In an approved staging session,
   demonstrate a provider timeout/outage, user recovery, and configured alarm delivery;
   retain safe correlation IDs and outcomes. Do not infer delivery from Terraform or
   metric definitions.
4. **Independent reproduction.** Ask a teammate to use the guide from a clean checkout,
   record exact commit/environment/commands, and capture any deviations or failures.
5. **Final evidence freeze.** Resolve #44 review; pin the final merged code and report
   revisions; rerun current offline checks; preserve historical records and hashes; then
   cross-check the report, poster, and demo against this ledger.

Until these runs exist, retain the explicit unmeasured labels. Do not convert missing data,
authored fixture values, or design expectations into observed outcomes.

The [current rubric guide](agent-review.md) links the live team trial, matched
comparison and newer observations. The [archived crosswalk](rubric-crosswalk.md)
accompanies this offline verification run.
