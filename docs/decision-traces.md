# Decision traces (#274)

When Buddy moves to the wrong slide, zooms on the wrong item, or does nothing after a clear
sentence, the explanation is spread over four records that share one `decision_id`.
`scripts/decision_trace.py` joins them into one trace (JSON plus a short markdown
rendering) so you can see which layer made the call and what the presenter ended up seeing.

| Record | Where it lives | What it adds |
| --- | --- | --- |
| Desktop `presentation_latency` / `presentation_policy` lines | `desktop.log` ([latency diagnostics](presentation-latency.md)) | When the proposal arrived, what the desktop policy did with it (`preflight_skipped`, `proposal_rejected reason=…`, `proposal_dropped reason=…`, `execution_check_rejected reason=…`), the executed action (`action_finished`) and the final `player_state` |
| Backend `presentation_agent_decision` | API stdout: CloudWatch `/buddy/staging/api` on staging | The tool, reason, `decision_source` (`model`, `navigation` or `fallback`), model, failure detail and time per server phase |
| Langfuse span from `buddy_api.decision_tracing` | Langfuse (trace id = the decision id without hyphens), or captured OTLP bodies | The decider's confidence, which the other two records do not carry |
| `player_state` | `desktop.log` | What the player actually shows once the decision has finished: slide, view (`slide`, `zoom_region`, `highlight_region`) and region |

All four are content-free: no speech, slide text, action purposes or tokens. Slide and saved
action identifiers are opaque IDs.

## The `player_state` line

The desktop writes one line when a decision finishes, read from the player itself rather
than from the proposal:

```text
presentation_latency event=player_state decision_id=… source_format=pdf outcome=completed reason=- target_slide=slide-b slide=slide-b view=slide region=-
```

`outcome` is `completed` or `failed` after an execution, `rejected` when the desktop policy or
the execution check refused it (with `reason`), and `dropped` when the proposal could not be
considered at all. `region` is `x,y,width,height` in slide coordinates for a zoom or highlight.

## Making a trace

Decision lines also carry the words they were about (`said='…'`), so a wrong or missed
action can be matched to what was said. This is on by default (#300); start Buddy with
`BUDDY_LOG_SPEECH=0` to leave the words out. The words stay on the presenter's computer
(the terminal and `desktop.log`); error reports keep no log lines.

1. Note the time of the wrong action. The desktop log is
   `%LOCALAPPDATA%\Buddy\logs\desktop.log` (plus `desktop.log.1`, `.2`). Find the decision:

   ```powershell
   Select-String -Path "$env:LOCALAPPDATA\Buddy\logs\desktop.log*" -Pattern 'event=(player_state|action_finished)'
   ```

2. Fetch the backend event for that `decision_id` (staging keeps API logs for 7 days):

   ```powershell
   $id = '<decision_id>'
   (aws logs filter-log-events --log-group-name /buddy/staging/api `
     --filter-pattern "`"$id`"" --profile buddy-dev --region eu-central-1 `
     --output json | ConvertFrom-Json).events.message | Set-Content backend.log
   ```

3. Join them. `--langfuse` reads the span from Langfuse with `BUDDY_LANGFUSE_PUBLIC_KEY`,
   `BUDDY_LANGFUSE_SECRET_KEY` and optional `BUDDY_LANGFUSE_HOST` from the environment; keys
   are never taken from arguments. Without it, any file holding OTLP bodies as
   `DecisionTracer` posts them can be passed alongside the logs.

   ```powershell
   python scripts/decision_trace.py $id "$env:LOCALAPPDATA\Buddy\logs\desktop.log" backend.log --langfuse --format markdown
   ```

   Leave out `--format markdown` for the full JSON (`buddy-decision-trace.v1`): the joined
   `decision`, `executed`, `player_state`, desktop `policy` events, `timings`, `checks`,
   `missing` sources, every raw record and the `file:line` it came from. The command exits
   with 1 when no file mentions the decision.

## Debugging a wrong action with a trace

Start with the **verdict**, then follow the branch:

- **`applied`, but the wrong target.** The decision layer chose it. `decision_source` says
  which one: `navigation` is the deterministic "next/previous/slide N" resolver, `model` is
  Jev. For Jev, read `reason` (`explicit`, `topic`, `correction`) and `confidence`: a
  `topic` move just above the threshold points at ambiguous speech or slide summaries,
  while an `explicit` reason with high confidence points at what was said. The trace has no
  speech, so ask the presenter for the sentence and try it against the same deck with the
  [quality canary](operations-monitoring.md#live-presenting-monitoring-263) sentence sets or
  the capture below.
- **`applied`, and a check failed.** The layers disagree. `executed_decided_tool` or
  `desktop_received_backend_tool` means the desktop ran something other than what the
  server decided; `player_reached_target_slide` or `player_view_matches_tool` means the
  player ended somewhere other than the target. These are desktop bugs, not model errors.
- **`not_applied`.** The decision was right or wrong, but the desktop refused it. The
  `policy` events give the reason: `stale` (the slide or session changed while Jev was
  deciding), `current_focus` (already shown), `cooldown`, `duplicate`, or an
  `execution_check_rejected` reason. `player_state` shows where the presenter was instead.
- **`no_action`.** Jev decided to stay (`decision_source` `model`, `reason` `stay` or
  `uncertain`, with its confidence). If the presenter expected a move, this is a missed
  action: treat it like a wrong target above.
- **`decision_failed`.** The server could not decide and answered with its fallback.
  `reason` and `failure_detail` name the cause (`deadline`, `provider_unavailable`,
  `rate_limited`, `paced`, `candidates_unavailable`, …) and `server_phases_ms` shows where
  the time went.
- **`unknown` with `missing`.** Some records were not found. A backend event with no
  desktop lines usually means the desktop discarded the answer because the speech had
  moved on (`presentation_speech event=decision_discarded`); that line does not carry the
  decision id yet.

Timings come from both sides: `capture_to_proposal_ms` (desktop, speech captured to answer
received), `server_elapsed_ms` and its phases (API), and `capture_to_action_ms` (speech
captured to the player finishing).

## Sample traces

`docs/traces/` holds three decisions recorded through the real path: the desktop window
(speech handler, agent loop, transition policy and Qt PDF player) over HTTP to the real API,
PostgreSQL, real Jev and the decision tracer. The deck is the synthetic two-slide contract
fixture (`docs/fixtures/analysis-v1.json`: a quarterly-results title slide, then a revenue
slide). Only the identity provider, the speech recognizer (a final transcript is fed to the
handler recognizer results reach), the rendered slide images and the Langfuse endpoint
(its OTLP bodies are kept in `langfuse-otlp.jsonl`) are substituted.

| Folder | Spoken on the title slide | Verdict |
| --- | --- | --- |
| [`success-topic-move`](traces/success-topic-move/trace.md) | "Our revenue this quarter came in well above plan." | `applied`: Jev chose `next_slide` (`topic`), the player moved to the revenue slide |
| [`failure-jev-deadline`](traces/failure-jev-deadline/trace.md) | The same sentence, with Jev given 20 ms instead of 2 s | `decision_failed`: the real Jev call hit its deadline, the server answered `no_action`/`deadline` and the player stayed |
| [`preview-sentence`](traces/preview-sentence/trace.md) | "Before we get to the revenue numbers, let me finish with this title." | `no_action`: Jev chose to stay |

Each folder has the raw `desktop.log`, `backend.log` and `langfuse-otlp.jsonl`, plus
`trace.json` and `trace.md` exactly as the exporter produces them from those files, for
example:

```powershell
python scripts/decision_trace.py ccc46456-342d-4137-ac67-8ae29def15be docs/traces/success-topic-move/desktop.log docs/traces/success-topic-move/backend.log docs/traces/success-topic-move/langfuse-otlp.jsonl --format markdown
```

A repository test rebuilds every committed trace from its raw files and fails on any
difference.

To record them again (new decision ids; Jev's answers and confidences can differ between
runs), start a disposable PostgreSQL database as in [development](development.md), set the
Jev key in the environment and run:

```powershell
$env:BUDDY_TEST_DATABASE_URL = 'postgresql+asyncpg://<user>@127.0.0.1:<port>/<name>_test'
$env:TYPESAFE_API_KEY = '<Jev key>'
$env:BUDDY_DECISION_TRACE_OUTPUT = 'docs/traces'
python -m pytest tests/integration/test_decision_trace_capture.py -k real_jev
```

Without those variables, CI runs the same capture with a scripted stand-in for Jev and
checks that all four records join, every check passes and nothing is missing.

## Limits

- An answer the desktop discards before its policy sees it (newer speech arrived, or the
  presenter moved manually) is logged without its decision id, so such a decision shows the
  backend and Langfuse records only.
- A server fallback (for example a Jev deadline) reports the default model name
  (`command-a-03-2025`) in `model`, even when Jev was asked. Use `decision_source` and
  `reason` for fallbacks.
- A few rare refusals after the execution check (a saved action that changed after the
  server check, an unavailable PowerPoint view) end without a `player_state` line.
- The samples cover PDF slide moves. Zoom and highlight decisions record the same fields,
  with `view` and `region` set; PowerPoint writes the same lines with `source_format=pptx`.
- The samples use the captured OTLP bodies. `--langfuse` reads Langfuse's public trace API,
  whose metadata values are decoded the same way.
