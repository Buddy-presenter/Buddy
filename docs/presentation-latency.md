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

Measured time and Jev cost per successful action, per format, are in [operating cost](operating-cost.md).

## Continuous listening (#270)

Buddy decides while the presenter is still talking. It does not wait for a pause or a full stop.

- **When Buddy asks:** while a sentence is still being recognised, Buddy re-checks it every time a new word has stabilised (`PARTIAL_GROWTH_CHARS`, 4 characters; it was 10, about two words, until a live test showed answers queuing behind each other). It used to stop after three checks per sentence until the recogniser closed the sentence on a pause. `MAX_PARTIAL_CHECKS` (60) only bounds one very long, unbroken utterance.
- **What Jev sees:** unchanged. Each check sends the full recent context: finished speech up to about 4,000 characters, plus the stable part of the sentence in progress. Only *how often* Buddy asks changed.
- **Four checks in flight:** a new check can start while earlier ones are still waiting (`DECISION_CAPACITY` = 4, was 2), so a slow answer never blocks newer speech. The server admits four decisions per user at once (`MAX_DECISIONS_PER_USER`) and 32 per API replica.
- **Warm connections:** decision requests share one pool of open HTTPS connections. Before, each worker thread kept its own, so a check that landed on another thread paid a new handshake.
- **Expired answers:** an answer that arrives after the speech or the view moved on (often because Buddy's own last action changed the view) is dropped quietly. It used to count as a failure, which also cleared the next valid action waiting to run. In one 25-minute live test, 30 of 234 checks were dropped this way, 17 of them because of Buddy's own action.
  - The newest answer wins: once a newer answer has been delivered, an older one that arrives late is dropped.
  - An older "no action" answer is dropped while a newer check is still running.
  - Identical actions are still blocked by the policy, so more checks do not mean repeated actions.
- **Nothing is refused for being busy:** an answer that arrives while the previous action is still running (its animation included), or while state is saving to the server, waits and runs right after, if the speech it came from has not changed. A reset never waits for a save at all, like slide navigation.

- **No "speech is ongoing" note:** unfinished speech used to reach Jev with a note that the sentence was still being spoken. Jev then waited for the end, so commands followed by a comma or more words ("We go to the next slide, where…") were answered with *stay*. The note has been removed.
  - Real Jev, Team Update slide: "next slide" phrasings went from 3/8 to 7/8 acted on.
  - On 8 half-sentences whose unheard ending cancels the action, the note blocked 4 and its removal blocks 3. The extra case is the question "Should we go to the next slide…". The others ("We'll…", "In a moment…", "I was going to…") acted either way. Probe: [`probe_jev.py`](../evaluation/continuous-listening/probe_jev.py) (these results were not kept).

On a simulation of 20 run-on sentences with a command in the middle, at a normal speaking pace and with 0.8 s Jev answers, the old rules checked **0 of 20** commands before the sentence ended: their three checks were all spent before the command was spoken.

The new rules checked **20 of 20**, with a median delay of 0 s after the command's last word (maximum 0.42 s).

The cost is about 14 checks per long sentence instead of 3, so expect roughly 4 to 5 times more Jev calls while the presenter talks without pausing. The server's limit is 200 a minute.

Records: [evaluation/continuous-listening](../evaluation/continuous-listening/README.md).

### The live operator (#280)

Buddy now decides like the person running the slides, and the device-side safeguards from #270 (mid-sentence confirmation, the `speech_guards` word patterns and the one-move-per-sentence rule) are removed:

- **Whole deck:** Jev chooses from every slide and every saved zoom or highlight. Choosing an item on another slide makes Buddy go there first (`operator_step`).
- **Sentence memory:** each check tells Jev which slide the sentence began on, what Buddy already did for it, and the words it already acted on. "Next" counts from where the sentence began, so Jev doesn't repeat a step.
- **One step at a time:** after a step completes, Buddy asks again about the same words from the new view (at most 3 follow-ups per sentence). "Go to slide 4 and zoom into the chart" finishes on slide 4, and every step still passes the transition check.
- **Instructions:** lenient, human-operator style (`JEV_OPERATOR_INSTRUCTIONS`). Show what the presenter talks about, including values and topic changes, and follow self-corrections. Stay still for conditions, previews, recollections, quiz questions, negations and chit-chat.
- **Double-move protection:** an answer that was already in flight when the sentence moved the slide can't move it again, and the instant on-device "next slide" match acts once per sentence.

Older desktop clients don't send `operator` and keep the previous behaviour.

**Measured with the real Jev**, streaming word by word with pauses and fillers, one run each:

| Set | Today's system (#270) | Live operator |
|---|---|---|
| 427 operator cases (30 kinds) | 312 correct (73%), unwanted actions in 46 | **374 (88%), 12** |
| 165 held-out cases (45 kinds, written separately, never used for tuning) | 125 (76%), 10 | **143 (87%), 3** |

On the 427 cases the slowest 10% of correct actions land 0.6 s after the command words end (2.0 s before). Each check is about 2,900 tokens, against about 650 before.

Evidence: `build/evaluations/17-operator/` (local). It holds `cases3.json`, `holdout.json`, `run3.py` (`jev_step` is this design, `current` is #270), and `big_*_full_step.json` / `big_*_hold_step.json`.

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
