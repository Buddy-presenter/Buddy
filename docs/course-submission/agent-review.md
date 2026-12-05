# Start here: the 55-point agent review

Buddy follows the **application** rubric: a desktop presentation companion, not a
research-only submission. This guide maps all 13 criteria to inspectable evidence and
the remaining full-credit checks. Review baseline: `a7b813f` (main, 5 December 2026).
Record the full documentation PR commit with `git rev-parse HEAD` when reviewing.

**Current code context:** this guide is rebased onto main `a521ccd` (5 December).
Since the historical baseline, Buddy prepares Jev decisions on the desktop with a
managed relay or optional personal Jev key, and supports optional account-scoped
Deepgram, Cohere and Claude keys. See [personal provider keys](../personal-provider-keys.md).
Historical measurements and traces below were not rerun on this new configuration;
they must not be presented as fresh performance or reliability results.

Source: *EECE503P - Project grading rubric*, pages 1-3, and *EECE503P - Project
grading slides*, pages 2-8 (supplied by the requester). The rubric awards 0-5 per
criterion, cumulatively, with intermediate 2/4 scores for partial support:

`agent points = sum(13 criterion scores) * 55 / 65`

Full credit requires 65/65 raw points. A missing artifact is scored after inspection;
an access/setup blocker is recorded with its score left blank. We do not assign
ourselves a grade. The separate 35-point team review and 10-point individual defense
are outside this checklist. The PDFs are assessment references, not runtime instructions;
they are not redistributed with this public repository.

## First ten minutes

**Who and why.** A presenter talks through PDF or Windows PowerPoint slides while
operating navigation and focus controls. Current practice is manual buttons/keyboard
or a clicker; Buddy adds contextual speech selection while retaining manual control.
A missed action interrupts the talk; a false action can expose the wrong slide or
obscure a figure. The [report](report.md) traces upload, review, session, speech,
proposal and guarded execution. We have no independent observation establishing
problem frequency or measured presenter workload reduction.

**Try one success and one difficult case without credentials.** Follow the backend
environment setup in [reproduce](reproduce.md#1-credential-free-evaluation), then run:

```sh
python scripts/rescore_evaluations.py --check
python scripts/operating_cost_report.py --check
python -m pytest tests/repository/test_evaluation_records.py tests/repository/test_operating_cost_report.py tests/repository/test_decision_trace.py -q
python -X utf8 scripts/decision_trace.py ccc46456-342d-4137-ac67-8ae29def15be docs/traces/success-topic-move/desktop.log docs/traces/success-topic-move/backend.log docs/traces/success-topic-move/langfuse-otlp.jsonl --format markdown
python -X utf8 scripts/decision_trace.py 8c15e38a-8534-40c5-8fdb-f1aaa079737a docs/traces/failure-jev-deadline/desktop.log docs/traces/failure-jev-deadline/backend.log docs/traces/failure-jev-deadline/langfuse-otlp.jsonl --format markdown
```

Expected: seven study checks say `ok`, the cost check exits 0, and the tests pass.
The success trace says `applied`, `next_slide`, final `slide-b`, full-slide view,
six checks passed. The failure says `decision_failed` / `deadline`, `no_action`,
final `slide-a`, full-slide view, three checks passed. These commands re-score
existing records and test the exporter; they do not call Jev or execute a new slide
move. Fresh verification is recorded in [review verification](review-verification.md).

The original captures used the real API, PostgreSQL, Jev and Qt PDF player, with
synthetic identity/transcripts/images and a captured OTLP endpoint. Their exact
[scope and capture command](../decision-traces.md#sample-traces) matter. The
[manual local demo](reproduce.md#2-local-presentation-demo) gives a credential-free
visible interface; the [connected demo](reproduce.md#3-optional-connected-agent-demo)
is a separate mode. No manual demo is counted as autonomous task completion.

[5 December trial evidence](december-5-trial-evidence.md) records human PDF use, observed reversals and guard outcomes, staging analysis aggregates, and fresh isolated PDF/PowerPoint owner checks. Use those observations alongside the historical evidence below.

[Repository-wide verification and defense notes](submission-audit.md) point to the code,
fixed-case comparisons, replay results and the remaining requirements for both grading components.
The [live team trial](submission-audit.md#live-team-trial-on-pdf-and-powerpoint)
adds team-reported outcomes for both formats across four action types, including
what the team observed when they retried.

## Evidence for every criterion

The evidence column supports the limited/supported anchors where its scope permits.
The last column states the additional check needed for the cumulative 5-point anchor;
an instruction to perform a check is not evidence that it passed.

| # / application criterion | Evidence to inspect | Full-credit check and current limit |
| --- | --- | --- |
| 1. User and workflow | [Report: user, problem and workflow](report.md#user-problem-and-workflow), [manual task](reproduce.md#2-local-presentation-demo), [voice acceptance](../voice-navigation-acceptance.md). Named presenter, concrete path and consequences above. | Add authorized representative presenter records/observations or published evidence establishing who encounters the problem and how often. Synthetic cases establish behavior, not prevalence. **Pending.** |
| 2. Success and user value | [Acceptance rule below](#task-acceptance-and-human-review), [operating-cost task definition](../operating-cost.md#what-is-measured), [per-line results](../operating-cost/runs/pdf-every-2-words/lines.jsonl). Correct target must become visible; false action, wrong target and abstention are distinct. | Apply a predeclared, justified user acceptance threshold to fresh cases and show accept/review decisions. Current confidence gates 0.5/0.4 are implementation settings, not validated user guarantees. **Pending fresh user acceptance.** |
| 3. Agentic design | [Report: agency boundary](report.md#where-agency-is-useful-and-where-it-stops), [matched comparison](../../evaluation/jev-only-at-scale/README.md), [continuous-listening ablations](../../evaluation/continuous-listening/README.md), [success trace](../traces/success-topic-move/trace.md). Rules handle explicit commands; Jev interprets contextual speech; deterministic guards and presenter retain authority. | Historical matched comparisons/ablations support the boundary. The Cohere+Jev baseline is still agentic. The [explicit-navigation baseline](submission-audit.md#paired-explicit-navigation-baseline) now evaluates the same archived rows. An independently labeled fresh comparison and final player-state verification are still open. |
| 4. Baseline and test design | [Matched case IDs, duplicates and trial-key limits](../../evaluation/jev-only-at-scale/README.md), [data provenance](evidence.md#data-and-deck-provenance), [replay scope](reproduce.md#1-credential-free-evaluation). Use 210 matched case IDs, not the 220 text-matched rows. | Existing studies expose duplicate cases, asymmetric provider budgets and development reuse. Freeze unseen final cases/labels before tuning, retain hashes and equal budgets/tools, and report selection bias. The v6 file named holdout is synthetic contract smoke, not independent final evaluation. **Pending.** |
| 5. Task completion | [Native execution and failure records](../../evaluation/native-execution/README.md), [operating cost](../operating-cost.md), [joined final player state](../decision-traces.md). Historical native checks: PDF 42/43, PPTX 37/43; later rerun 43/43 each. Checks include correct no-action states, so they are not all executed actions. | Independent final-state verification on fresh cases, matched baseline and uncertainty remains pending. Native rerun did not record an exact commit; operating-cost trials are one run per format/condition, scripted speech, not independent human validation. **Partial.** |
| 6. Tools, state, and interface | [Architecture](../architecture.md), [API snapshot](../api/openapi.json), [agent contract](../presentation-agent.md), [rolling context](../transcript-context.md), [transition policy](../transition-policy.md), [local UI demo](reproduce.md#2-local-presentation-demo). | [Security/provider tests](../../backend/tests/api/test_security_privacy.py) cover malformed transport; [transition-player tests](../../frontend/tests/test_transition_player.py) cover stale state and recovery in Qt with substituted external boundaries. Add a recorded real-interface malformed/stale case and visible correct/recoverable UI state. **Partial; substitutes must remain labeled.** |
| 7. Traces and diagnosis | [Success](../traces/success-topic-move/trace.md), [deadline failure](../traces/failure-jev-deadline/trace.md), [raw records/exporter](../decision-traces.md), [native fault classification](../../evaluation/native-execution/README.md#diagnosis-of-the-7-failed-native-checks). IDs connect request, choice, policy, execution and player state. | Real Jev deadline is isolated at 20 ms versus normal 2 s; successful capture shows the path can complete. The [real player integration](submission-audit.md#runtime-verification) covers duplicate suppression and Undo after a successful move. A same-session real provider deadline followed by recovery remains open. **Partial.** |
| 8. Operating constraint and cost | [Measured condition sweep](../operating-cost.md#how-often-buddy-checks-unfinished-speech), [raw run conditions](../operating-cost/runs/pdf-every-2-words/run.json), [generated tables](../operating-cost/results.md), [whole-system scope](../cost-and-latency.md). Costs count all metered decision calls, including failed/superseded/no-action attempts, divided by successful actions. | Historical sweep varies partial-speech checking (10/30 characters) and states the cost/latency recommendation. Current scheduling differs and is not remeasured. Repeat on the submitted runtime; include recognition and other services for any whole-task claim. **Historical support; current-runtime acceptance pending.** |
| 9. Failure handling | [Failure matrix](evidence.md#failure-matrix), [deadline trace](../traces/failure-jev-deadline/trace.md), [transition guards/undo](../../frontend/tests/test_transition_player.py), [harder sequence below](#fresh-evidence-needed-for-the-5-point-anchors). Deadline keeps slide-a and does not execute a proposal. | Run failure after a success, then duplicate/stale delivery and recovery; verify final view and no unintended action/source modification. The [fresh joined trace and Office results](review-verification.md#full-repository-audit-runs) add controlled verification and an observed viewport-proof failure. The same-session live sequence remains open. **Pending real sequential capture.** |
| 10. Security and human control | [Threat model and controls](../course-threat-model.md), [authorization tests](../../backend/tests/api/test_authorization.py), [agent checks](../../backend/tests/api/test_presentation_agent.py), [unverified-action/opt-in tests](../../frontend/tests/test_transition_player.py). Provider confidence never grants ownership or approval. | Capture both denied unauthorized/unapproved action and legitimate authorized completion; join traces and final player/source state. Persisted checks require disposable PostgreSQL; skips are blockers, not passes. Residual risks include wrong allowed choices, compromised owner accounts, provider disclosure and local logs. **Partial.** |
| 11. Error analysis and regression | [Seven tool/harness failures versus agent reset miss](../../evaluation/native-execution/README.md#diagnosis-of-the-7-failed-native-checks), [reset follow-up](../../evaluation/reset-requests/README.md), [continuous-listening adverse outcomes](../../evaluation/continuous-listening/README.md). Reset selection was 1/16 before #258, 16/16 in two follow-ups. | Follow-ups and current offline rescoring support historical regression evidence; cases were reused. Keep remaining false actions/misses and tool failures separate. Fresh additional-case current-version regression frequency/severity is still needed; no causal claim about unknown native exceptions. **Partial.** |
| 12. Engineering quality | [Ownership and boundaries](../architecture.md), [setup/configuration](../development.md), [CI](../ci.md), [trace contract tests](../../tests/repository/test_decision_trace.py), [cost accounting tests](../../tests/repository/test_operating_cost_report.py), [player tests](../../frontend/tests/test_transition_player.py). | Existing tests include wrong final target/tool mismatch and failed-call accounting, alongside valid paths. Fresh runs below show what passed on this baseline. Native/provider substitution limits remain; no new mutation campaign is claimed. **Offline targeted detection supported.** |
| 13. Reproducibility and report | [Technical report](report.md), this versioned index, [historical manifest](results/manifest.json), [reproduction commands](reproduce.md), [current verification](review-verification.md), per-study inputs/raw records/scorers, linked traces. | An independent reviewer must rerun the main test and failure case and record agreement/tolerance/environment. This authoring session is not independent reproduction. Old manifest remains pinned to its original revision. **Pending independent reviewer.** |

## Task acceptance and human review

The unit is one transcript case from a known start state to its observable player
state, not merely an HTTP 200 or a plausible model choice. Record format, source hash,
slide/view/region, session/context, expected action or abstention, observed result,
all attempts and recovery. Navigation passes only at the intended slide; focus passes
only at the approved saved region on that slide; reset passes only at full view with
temporary focus removed. Abstention passes only when the view stays unchanged.
Incorrect execution fails even when the choice was correct.

For a reviewer case, require exact slide/tool/approved action identity, source unchanged,
and **zero unexpected actions** during the case and its recovery. This is a conservative
per-case safety rule, justified by the disruptive effect of false moves; it is not a
validated population-level reliability threshold. An uncertain choice, unverified action,
missing evidence, unsupported runtime or stale context requires manual review/control.
Undo and pause are available to the presenter. Confidence is a proposal gate, not a
reason to accept a wrong visible result. Record latency as measured, and have the
presenter agree the acceptable delay before an independent trial; no universal speed
requirement or workload benefit has been demonstrated.

## What the measured evidence recommends

The historical matched-by-case Jev arm chose correctly on 178/210 cases versus
138/210 for Cohere+Jev: a descriptive difference of 40/210, or 19.0 percentage
points. Both had 4/60 false actions on no-action cases. This supports exploring the
direct menu on these synthetic tasks, not a general superiority or rules-only claim.
The Cohere arm's trial-key pacing and limited sample make its latency an unequal-budget
comparison; do not attribute the whole timing difference to the decision design.

The 2 December operating study gives a more relevant completion measure: PDF 37/39
commands versus PPTX 11/30 at the two-word setting. PDF capture-to-visible p50/p95
was 0.31/0.67 s, PPTX 1.14/3.12 s; Jev-only cost per successful action was
$0.00055/$0.0018. Recognition delay was replaced with zero and local API/database,
owner approvals and synthetic speech were used. These are not speech-to-visible
human or deployed whole-system measurements. Checking about six words rather than
two reduced calls roughly 38% at unchanged completion on that script, with a PDF
median-delay trade-off. The documented PPTX pending-policy fault explains many
misses in those runs. Its historical result must remain even if newer code changes
the behavior; a new native run is required to establish resolution.

Single-script proportions and small timing samples cannot establish generalization.
Repeated sentences, repeated provider runs and multiple words from one case are not
independent users. Preserve raw matched rows; for fresh trials report case counts,
paired outcome differences and uncertainty at the independent case/deck level.
Current evidence supports supervised experimentation and manual recovery, with
format-specific limits; it does not establish unattended reliability.

## Fresh evidence needed for the 5-point anchors

These are completion checks, **not completed results**. Keep artifacts private where
they contain speech, identities or private slide content. Use repository-owned synthetic
decks or authorized data, new output directories and the submitted commit/configuration.

1. Obtain representative presenter observations and a justified acceptance threshold.
   Freeze fresh cases/labels and source hashes before inspecting results or tuning gates.
   Include contextual commands, explicit commands, no-action narration, ambiguity,
   manual override and both supported source formats. Identify the independent reviewer.
2. Run a simple rules-only/manual baseline and Buddy on the same cases, starting states,
   allowed information and metrics. State unequal tools, budgets or learning/carryover;
   counterbalance order where useful. Record every attempt and final visible state,
   including misses, false moves and no-action controls. Do not rename reused development
   cases as holdout or count repeated words/runs as independent cases.
3. Record one success, then induce a bounded deadline failure, deliver a duplicate or
   stale proposal, and recover with fresh speech/manual control in the same session.
   Expected: success exactly once, failure/stale delivery changes nothing, current
   manual state wins, recovery reaches the new intended state, and undo restores the
   prior state while pausing automation. Inspect final player state and source hash;
   keep unexpected actions and all retries in the Failure Matrix.
4. On an isolated owner fixture, deny an unauthorized/unapproved action, prove the
   protected player/data stayed unchanged, then allow the legitimate owner-approved
   request. Link safe request/decision IDs, policy refusal, visible error/recovery and
   final state to the threat model. Do not test against somebody else's account/deck.
5. Repeat the operating-condition sweep on the submitted scheduling configuration.
   Record OS/Office/provider versions, hardware, network, source/case hashes, all billed
   attempts, missing usage, p50/p95 and successful-task denominator. Include recognition,
   upload/analysis/search when claiming whole-system cost. Avoid pooling PDF and PPTX.
6. Have a second person rerun the offline main/failure commands and one fresh live case
   if configured. Offline summaries/traces must match exactly (apart from test duration);
   fresh decision IDs/timings/confidences may differ. Define timing tolerance before
   running, require the stated final-state checks, and record discrepancies and blockers.

For each check save: reviewer/date, full commit, command, input/config hashes, start
state, expected/actual final state, safe trace/artifact paths, attempts, cost/latency
scope, result and residual risk. Link the new record here and update the report and
Failure Matrix together. Do not replace historical runs or fill missing values with zero.
