# Presentation latency diagnostics (#29)

Buddy records privacy-safe timings for the speech-to-action path. Desktop events are
written to `%LOCALAPPDATA%\Buddy\logs\desktop.log` on Windows (or
`$XDG_STATE_HOME/Buddy/logs/desktop.log` on Linux, falling back to
`~/.local/state/Buddy/logs/desktop.log`). The log rotates at 1 MB and keeps two
backups. These events contain decision IDs, tool names, outcome codes, and durations;
they do not include transcripts, access tokens, or presentation text.

## Reading the stages

Desktop records use the `presentation_latency` prefix:

- `proposal_received`: time from the last transcript capture end to request submission,
  request submission to response, and total capture-to-proposal time; includes the
  backend's total `elapsed_ms` for comparison.
- `action_finished`: total capture-to-execution completion, proposal-to-completion,
  server preflight time, local executor time, source format, action tool, and outcome.
- `local_navigation`: explicit next/previous/numbered commands resolved from the locally
  loaded presentation, including capture-to-proposal time. These commands bypass Cohere
  and the network request used for contextual suggestions.
- `preflight_skipped`: the proposal already represents validated slide navigation, so the
  additional transition-check request was skipped. Its `action_finished preflight_ms`
  value is zero; freshness, source, and execution guards still run locally.
- `pdf_prefetch`: whether a selected PDF destination was rendered in the background,
  discarded as stale, unavailable, or reused from cache; includes render time and the
  bounded cache size. Prefetch only renders the already selected target and never
  changes the active slide.
- `proposal_failed`: capture-to-failure and submission-to-failure durations.
- `player_state`: what the player shows once a decision has finished (completed, failed,
  rejected or dropped): slide, view and region. Join it with the other records of one
  decision using [decision traces](decision-traces.md).

The backend writes `presentation_agent_decision` JSON events to stdout. `elapsed_ms`
is the complete API decision time; `phase_timings_ms` separates session reads, admission,
quota reservation, deterministic navigation or semantic retrieval, model selection,
and final freshness validation. The event deliberately excludes transcript content.

Compare like-for-like PDF and saved PowerPoint runs. For each source, capture the
desktop `capture_to_action_ms` values and report sample count, p50, and p95; pair those
with backend `elapsed_ms` and phase timings using `decision_id`. Also report action
outcomes and prefetch hit rate. A zero-sample p95 is not evidence: collect repeated
real presentation trials under the same network and machine conditions. Local PDF
prefetch can reduce rendering after an accepted action; PowerPoint uses the native
Office path and is measured without PDF prefetch. If an action is rejected or its
context becomes stale, Buddy keeps the existing freshness and execution guards intact.

Summarize desktop and backend log files without printing their raw contents:

```powershell
python scripts/presentation_latency_report.py `
  "$env:LOCALAPPDATA\Buddy\logs\desktop.log" `
  "$env:LOCALAPPDATA\Buddy\logs\desktop.log.1" `
  path\to\backend.log
```

The report groups completed actions by PDF/PowerPoint source and reports sample count,
p50, and p95. Failed action outcomes are counted separately and excluded from completed
action percentiles. It reports proposal/backend percentiles and each backend phase too.

## Continuous listening (#270)

Buddy decides while the presenter is still talking. It does not wait for a pause or a full stop.

- **When Buddy asks:** while a sentence is still being recognised, Buddy re-checks it every time about two new words have stabilised (`PARTIAL_GROWTH_CHARS`, 10 characters). It used to stop after three checks per sentence until the recogniser closed the sentence on a pause. `MAX_PARTIAL_CHECKS` (60) only bounds one very long, unbroken utterance.
- **What Jev sees:** unchanged. Each check sends the full recent context: finished speech up to about 4,000 characters, plus the stable part of the sentence in progress. Only *how often* Buddy asks changed.
- **Two checks in flight:** a new check can start while an earlier one is still waiting (`DECISION_CAPACITY` = 2), so a slow answer never blocks newer speech. The server admits two decisions per user at once (`MAX_DECISIONS_PER_USER`) and 32 per API replica. Before this it admitted one per user and refused the second as `busy`.
  - The newest answer wins: once a newer answer has been delivered, an older one that arrives late is dropped.
  - An older "no action" answer is dropped while a newer check is still running.
  - Identical actions are still blocked by the policy, so more checks do not mean repeated actions.
- **Nothing is refused for being busy:** an answer that arrives while the previous action is still running (its animation included), or while state is saving to the server, waits and runs right after, if the speech it came from has not changed. A reset never waits for a save at all, like slide navigation.

- **No "speech is ongoing" note:** unfinished speech used to reach Jev with a note that the sentence was still being spoken. Jev then waited for the end, so commands followed by a comma or more words ("We go to the next slide, where…") were answered with *stay*. The note has been removed.
  - Real Jev, Team Update slide: "next slide" phrasings went from 3/8 to 7/8 acted on.
  - On 8 half-sentences whose unheard ending cancels the action, the note blocked 4 and its removal blocks 3. The extra case is the question "Should we go to the next slide…". The others ("We'll…", "In a moment…", "I was going to…") acted either way. Evidence: `build/evaluations/16-continuous-listening/probe_jev.py` (local).

On a simulation of 20 run-on sentences with a command in the middle, at a normal speaking pace and with 0.8 s Jev answers, the old rules checked **0 of 20** commands before the sentence ended: their three checks were all spent before the command was spoken.

The new rules checked **20 of 20**, with a median delay of 0 s after the command's last word (maximum 0.42 s).

The cost is about 14 checks per long sentence instead of 3, so expect roughly 4 to 5 times more Jev calls while the presenter talks without pausing. The server's limit is 200 a minute.

Evidence: `build/evaluations/16-continuous-listening/` (local).

### Acting safely mid-sentence: confirmation and guards (#270)

Acting on every mid-sentence answer is fast but not reliable. Two safeguards in `agent_loop.py` fix that:

- **Fast confirmation** (`CONFIRM_MID_SENTENCE`, `CONFIRM_UNLESS_CONFIDENCE` = 0.85): an action Jev picks mid-sentence runs only when the next answer for the same sentence agrees, unless Jev is at least 85% sure.
- **Guards** (`speech_guards.wait_for_end`): a sentence that so far looks like a question, a preview of a later part, a hedge or negation, or a recollection is only acted on once finished, because its end can flip the meaning. A guard never blocks an action: the finished sentence is decided normally.
  - On the labelled sets it catches every negation, question and recall case (45/45), and every hand-written question, preview, hedge and recall (39/39).
  - It delays 4 of 227 commands, to the end of their sentence.

An answer for a finished sentence is never delayed by either safeguard.

**Measured with the real Jev:** 276 labelled run-on sentences that the earlier tests did not use (165 should act, 111 should not), spoken at 0.4 s a word. Two runs each:

| Version | Commands correct | Wrong action (of 111) | Wrong item (of 165) | Timing vs end of command, median | Slowest 10% |
|---|---|---|---|---|---|
| main (old) | 94.5% / 93.9% | 14 / 9 | 1 / 2 | 5.1 s after | 5.5 s after |
| every ~2 words, no safeguard | 81.8% / 82.4% | 33 / 34 | 25 / 25 | 1.1 s before | 0.25 s after |
| + guards only | 84.2% / 81.2% | 27 / 28 | 24 / 29 | 1.1 s before | 0.25 s after |
| + confirmation only | 93.9% / 94.5% | 21 / 21 | 4 / 3 | 0.15 s before | 1.4 s after |
| + confirmation + guards | 95.2% / 93.3% | 15 / 17 | 4 / 4 | 0.0 s | 1.4 s after |
| **+ fast confirmation + guards (shipped)** | **93.3% / 92.7%** | **17 / 18** | **6 / 5** | **0.6 s before** | **0.3–0.6 s after** |

The shipped version is about 1 point less accurate than main, with a few more wrong actions, and acts about 5.5 seconds sooner.

Of its remaining wrong actions:
- 8 are genuinely ambiguous commands ("Zoom in", "Show it"). The labels count acting on these as wrong; main also acts on 6 of them.
- The rest are Jev's own judgment on finished sentences.

Cost: 9.6 Jev calls per sentence, about $0.18 per presenting hour at $0.042 per million input tokens (about 1,200 tokens per call). Evidence: `build/evaluations/16-continuous-listening/big_eval.py`, `BIG_RESULTS.json` (local).

### Database round trips per decision (#270)

On staging, the server spent a median of 96 ms (90th percentile 300 ms) before Jev, against Jev's own 178 ms.

It was not load: the API ran at about 4% CPU and the database at about 7%. The time was **22 sequential database queries per decision**, each a network round trip to the database (about 4.4 ms each on staging).

It is now **12 queries**:
- The verified subject's user id is remembered for 10 minutes. The token is still verified on every request.
- The validation history is counted once, in a single query.
- The post-decision recheck is one query that compares every value the input depends on, and falls back to the full re-read on any change.

What remains is the read before Jev and the Jev budget's four queries. A test keeps a decision at 12 queries or fewer.

The same test, `test_a_live_decision_makes_few_database_round_trips`, counts **22** queries
on the code before the change (`5e39586`) and **12** after it (`5ffbda6`), on local
PostgreSQL 18. It prints the count; to repeat both runs from the repository root with
`BUDDY_TEST_DATABASE_URL` set to a disposable `_test` database:

```powershell
git worktree add --detach ..\buddy-before-270 5e39586
$env:PYTHONPATH = "..\buddy-before-270\backend\src;..\buddy-before-270\shared\src"
python -m pytest -p no:pytest-qt -rA backend/tests/api/test_presentation_agent.py -k few_database_round_trips
Remove-Item Env:PYTHONPATH
python -m pytest -p no:pytest-qt -rA backend/tests/api/test_presentation_agent.py -k few_database_round_trips
git worktree remove ..\buddy-before-270
```

The first run fails its `<= 12` assertion and prints `database queries per decision: 22`;
the second passes with `12`.
