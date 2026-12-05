# Submission audit and reviewer walkthrough

The application rubric in the supplied EECE 503P/798S grading PDFs applies to
Buddy. The review agent scores 13 criteria and scales the total to 55 points.
The professor's team review and individual defense account for the other 35 and
10 points. The repository supplies inspectable evidence for those reviews. The
[criterion map](agent-review.md#evidence-for-every-criterion) describes the
level of verification available for each item.

## Runtime verification

The submitted runtime baseline is `a521ccddfe2024aa43b04719e01201990f610658`.
Start with the [architecture](../architecture.md), [API contract](../api/openapi.json)
and the following implementation and evidence paths.

- **Analysis and saved actions.** The [worker](../../backend/src/buddy_api/processing/service.py)
  reads the pinned source and branches by format. The
  [PDF provider](../../backend/src/buddy_api/analysis/provider.py) and
  [PowerPoint provider](../../backend/src/buddy_api/analysis/powerpoint.py) build
  separate model inputs. [Visual QA](../../backend/src/buddy_api/validation/visual_qa.py)
  and [preflight](../../backend/src/buddy_api/preflight/service.py) bind evidence
  to saved actions. The [5 December evidence](december-5-trial-evidence.md#deck-analysis)
  links fresh persisted pipeline tests, cross-account denials and staging aggregates.
- **Speech, decision, execution.** The [speech relay](../../backend/src/buddy_api/speech.py)
  feeds [rolling context](../transcript-context.md). The
  [local parser](../../frontend/src/buddy_desktop/navigation.py) handles explicit
  moves. The [desktop Jev path](../../frontend/src/buddy_desktop/direct_jev.py)
  prepares contextual choices and the [transition policy](../transition-policy.md)
  checks the result against the current presentation before execution. The
  [transition integration](../../tests/integration/test_transition_execution.py)
  checks one visible move, rejects duplicate delivery, and verifies that Undo
  restores the slide and persists manual mode. It runs the real Qt player,
  policy, API and PostgreSQL with controlled identity, audio and provider inputs.
- **Failure and authorization.** Follow the [joined success and deadline traces](../decision-traces.md#sample-traces)
  for model and tool events linked to final player state. The
  [desktop decision integration](../../tests/integration/test_desktop_decisions.py)
  covers stale context, malformed choices and owner/session fencing. The
  [authorization tests](../../backend/tests/api/test_authorization.py) check
  persisted state after a denied request, then exercise permitted owner operations.
  The [threat model](../course-threat-model.md) and [Failure Matrix](evidence.md#failure-matrix)
  document remaining exposure. The [monitoring workflow](../operations-monitoring.md)
  gives operators the live signals to investigate a repeat failure.

Both frozen replay partitions passed all 21 frames on 5 December. Run the
[reproduction commands](reproduce.md#1-credential-free-evaluation) and compare
against the committed aggregate reports. These are synthetic contract checks.
The [live PDF trial evidence](december-5-trial-evidence.md#pdf-presentation-trials)
reports observed completions, a reversal, stale decisions and timing separately.
The [native execution records](../../evaluation/native-execution/README.md) give
PDF and PowerPoint results with their failure categories and runtime limits.
The [fresh verification record](review-verification.md#full-repository-audit-runs)
adds a current joined trace and Windows/Office results, including a zoom case
whose viewport verification failed.

For an engineering quality example, [PR #322](https://github.com/Buddy-presenter/Buddy/pull/322)
documents the encrypted, owner-scoped provider-key rollout, including the live
providers checked and the Anthropic key path that still needs a live run. Compare
the [blocked release](https://github.com/Buddy-presenter/Buddy/actions/runs/47551039053)
and the [successful rollout after the compatibility bridge](https://github.com/Buddy-presenter/Buddy/actions/runs/47552659001)
for a concrete deployment and recovery record.

## Live team trial on PDF and PowerPoint

Hadi Elham reported a live trial in which he, Hussein Moukalled and Yasmina Hanna
presented a PDF and a PowerPoint using Buddy. Across both formats, the team
reported **8 zoom requests, 18 slide-navigation requests, 12 highlight requests
and 3 web searches**, for **41 requests**.

Hadi reported that the team retried the six requests that failed on the first
attempt. From those counts, **35/41 succeeded on the first try (85.4%)**.
**Four of the six failed requests succeeded on retry**, bringing eventual
success to **39/41 (95.1%)**. Two requests remained unsuccessful after retry.

**Live failure and recovery.** Hadi reported that the spoken request “Go to
Market Opportunity” failed on the first attempt because backend execution took
too long. On retry, Buddy reached the intended Market Opportunity slide within
**1.2 seconds**, according to the presenter. The first-attempt duration and
backend trace were not provided, so the cause and retry timing are based on
the presenter’s report.

**Correlated desktop and backend records.** On 5 December at 00:51:44
(Beirut time), the desktop submitted the same spoken command. A decision ID
joined the desktop submission, proposal and draw to CloudWatch. The backend
returned a model-selected `go_to_slide` in **1,142 ms**, including 720 ms
in session handling and 308 ms in model selection. The HTTP request succeeded
with status 200 in **1,401 ms**. The desktop showed the proposal after
**1,484 ms** from submission and drew the chosen slide after **1,699 ms**
from capture. The desktop recorded the target and visible slide as equal.
The source deck and identifiers are omitted.

The desktop also logged the same phrase at 00:07:13 and 00:08:11 and
discarded the corresponding proposals as stale. The stale records lack a
shared decision ID for a backend join. The logs establish a separate
observed failure mode and a successful command with a measured timing
breakdown. They do not establish which logged attempts made up the reported
retry pair or verify a 1.2-second capture-to-draw time.

The [team-reported case record](results/team-matched-cases.csv) identifies
**32 requests tried by both systems**, with 15 PDF, 16 PowerPoint and one
unrecorded format. Buddy succeeded on **28/32 (87.5%)** on the first attempt
and **31/32 (96.9%)** after retries. The baseline succeeded on **25/32
(78.1%)** on the first attempt and **27/32 (84.4%)** after retries. On the
first attempt, both succeeded on 21 cases, Buddy alone on seven, and the
baseline alone on four. After retries, both succeeded on 26, Buddy alone on
five, and the baseline alone on one. The 32 matched cases are a subset of
the 41 Buddy requests above. The team did not supply the baseline
configuration, exact runtime revision, or full timing data. The recorded
outcomes have not been independently reproduced.

Two archived comparisons are reproducible on common inputs. The
[paired provider study](../../evaluation/jev-only-at-scale/README.md#paired-sample-220-vs-210)
compares Jev-only and Cohere-plus-Jev on 210 matched case IDs (178/210 and
138/210 correct). The rules comparison below covers 1,020 paired rows.
Both regenerated from the archived records. Neither study measures the live
team baseline.

In a separate verification on PR revision `4c56430`, both frozen replay
partitions passed 21 cases each, all 59 Qt transition-player tests passed,
and the archived baseline regenerated exactly. The player tests cover recovery
and undo with controlled inputs, including a substituted Office boundary.
These runs did not replay the team's spoken requests or verify its 93% figure.

## Paired explicit navigation baseline

Run from the repository root with Python 3.12 or newer:

```sh
python evaluation/jev-only-at-scale/rules_baseline.py
```

The scorer runs the submitted runtime's deterministic navigation parser on the
latest sentence and starting slide of each of the 1,020 archived direct-arm rows.
It bounds moves to the same deck and returns no action otherwise. The archived
Jev arm had earlier speech, semantic slide descriptions and saved actions, so
this comparison measures the extra coverage of the richer path. It does not
isolate the model from the extra information it received. Both arms are scored
against the same archived labels. Results by deck and paired outcomes are in the
[generated summary](../../evaluation/jev-only-at-scale/rules-baseline-summary.json).

The rules matched 288/1,020 labels. The archived Jev arm matched 892/1,020.
Jev was correct on 615 rows the rules missed, while the rules were correct on
11 rows Jev missed. The rules missed 732 requested actions and produced zero
false actions on no-action cases. The archived Jev arm produced seven false
moves on no-action cases, 108 missed actions and 13 wrong actions. The per-deck
improvement ranged from 57.7 to 62.2 percentage points. Rows include repeated
and generated cases, and Northwind provenance does not establish an independent
holdout. These are selection results with no new provider or player execution.

For example, the first Deck 10 row asks to turn to Office expansion results
from `s1`. The rules abstain while the archived Jev arm correctly selects `s3`.
A literal navigation rule is appropriate when a speaker says “next slide”.
A contextual model can add value for the Office example, with eligibility and
human controls still needed for a wrong but executable choice.

## Team review and individual defense

Use the [comparison decks](../../evaluation/native-execution/inputs) and
[known cases](../../evaluation/native-execution/inputs/cases.json) to rehearse.
For the professor's fresh challenge, record one new input and its intended
final slide, region or abstention before running it. Show the starting state,
first attempt, resulting state, and any recovery. A useful two-hour review path
is to install, run one PDF success and one failure, replay both committed traces,
then challenge a contextual statement and compare the visible behavior with the
simple rules. If Office is available, repeat the same procedure with PowerPoint.
Provide the reviewed commit, fixture and command with any number shown on the
poster. Use the [poster plan](demo-poster.md) to assemble the visual presentation.

Each member should be prepared to show their own contribution with a commit or
artifact, explain the design choice and rejected alternative, interpret one
observed result or failure, and state what evidence would change their mind.
The repository documents the work and supports questioning. Attendance, the
live demo, personal contributions and the independent review must be established
by the people involved. The highest remaining evidence gaps are professionally
representative user observations, labeled fresh cases in both formats, a joined
live failure–recovery sequence, current-runtime cost and latency under more than
one condition, and an independent rerun. See the
[fresh-evidence checklist](agent-review.md#fresh-evidence-needed-for-the-5-point-anchors).
