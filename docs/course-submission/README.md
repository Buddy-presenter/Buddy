# Buddy course submission package (#229)

Start with the [application rubric and evidence map](agent-review.md) and
the [submission audit](submission-audit.md). They include the clean install,
live team trial, matched results, and correlated logs.

The [archived verification manifest](results/manifest.json) records the
5 December offline replay and regression run against revision
`a7b813f5cc09e00154d6ed2c78ba7d8468826a74`. The frozen replay exercises the
legacy Cohere adapter contract. The [review verification](review-verification.md)
records separate checks on the later submission baseline.

Read these in order:

1. [Application rubric](agent-review.md): current evidence and remaining gaps for each criterion.
   The [earlier crosswalk](rubric-crosswalk.md) accompanies the archived verification run.
2. [Technical report](report.md): problem, agentic workflow, architecture and boundaries.
3. [Evidence and failure matrix](evidence.md): results, provenance, limitations and gaps.
4. [Reproduce and run](reproduce.md): credential-free evaluation and local demo, followed
   by separately opt-in service/native checks.
5. [Demo and poster plan](demo-poster.md): a timed demonstration and evidence-led poster.
6. [Evidence manifest](results/manifest.json): exact baseline, input/report digests,
   environment and verification commands. The adjacent JSON reports are aggregate-only.

The fresh offline runs pass both 21-frame contract partitions. This is a reproducible
code-contract result, **not a current Jev accuracy, microphone latency or deployment
acceptance result**. Historical real-provider and native-player results are identified
separately, with their original source and limits. Missing measurements remain missing.

## Dependency snapshot

The [organization Project](https://github.com/orgs/Buddy-presenter/projects/2) was read
on 28 November 2026. Status differs from issue open/closed state:

| Evidence owner | Sprint / Wave | Project status at capture | Package treatment |
| --- | --- | --- | --- |
| [#26 security](https://github.com/Buddy-presenter/Buddy/issues/26) | 5 / 1 | Done; issue closed | Reference the merged threat model and regressions. |
| [#39 observability](https://github.com/Buddy-presenter/Buddy/issues/39) | 5 / 1 | Done; issue open | Describe implemented metrics; preserve the guide's pending live alarm-delivery acceptance. |
| [#44 evaluation](https://github.com/Buddy-presenter/Buddy/issues/44) | 5 / 1 | Waiting for review; issue open | Use only evidence already on the baseline; final shared evaluation remains pending review. |
| [#29 latency](https://github.com/Buddy-presenter/Buddy/issues/29) | 5 / 2 | Done; issue open | Reference timing tools and historical results; no repeated end-to-end p50/p95 is supplied here. |
| [#229 submission](https://github.com/Buddy-presenter/Buddy/issues/229) | 5 / 3 | Backlog before this work | Requester authorized provisional packaging before all evidence is final. |

These are dated observations, not live status indicators. No prerequisite ownership or
status is changed by this package. Review the finalization checklist in the
[evidence ledger](evidence.md#finalization-checklist) before calling this a final submission.
