# Operating cost of live presenting (#273)

What one successful slide action costs in time and in Jev spend, measured through the real
local stack with a scripted presentation. The generated tables are in
[operating-cost/results.md](operating-cost/results.md); every number there regenerates
from the raw records in [operating-cost/runs/](operating-cost/runs/).

For the whole system (AWS, upload and analysis, visual QA, speech and web search as well as
live decisions) see [cost and latency](cost-and-latency.md).

At the setting shipped when these runs were made (Buddy checked unfinished speech about every
two words), measured on 2026-12-02:

| | PDF | PowerPoint |
|---|---|---|
| Commands that did what was asked | 37 of 39 | 11 of 30 (see the PowerPoint defect below) |
| Capture → visible action, p50 / p95 | **0.31 s / 0.67 s** | **1.14 s / 3.12 s** |
| Jev calls per successful action | 3.2 | 10.2 |
| Jev cost per successful action | **$0.00055** | **$0.0018** |
| Jev cost per hour of continuous speech | $0.49 | $0.54 |

Every Jev call carried the current slide image and Jev reported about **4,100 input
tokens per call** (p95 4,160). That is 3.4 times the ~1,200 tokens behind the earlier
estimate of about $0.18 per presenting hour.

## What a run does

`tests/integration/measure_operating_cost.py` presents one synthetic deck in one source
format, from start to finish:

- **Real:** the API on loopback with its own routes, an isolated schema in a local
  PostgreSQL, Jev `jev-1.14.0` over the internet, and the desktop app itself: the Present
  page, transcript context, agent loop, transition policy, and the PDF player or
  Windows PowerPoint. Buddy Mini is open, as when presenting: the PDF is fullscreen, or the
  PowerPoint slideshow is in front.
- **Replaced:** sign-in (a synthetic owner at the loopback boundary); the microphone and
  speech recognition (scripted words go in where recognised words normally arrive); the
  cloud visual check of saved actions (the owner approves each one through the real
  manual-approval route); and the cloud copy of the source (the desktop opens the local
  file). No other cloud service is used.
- **Deck:** the eight-slide synthetic deck from `tests/integration/jev_comparison_fixtures.py`.
  Each slide has four saved actions, zoom and highlight on two of its items (32 in all).
- **Script:** 47 lines, written with their expected action before any run: 7 topic moves
  ("Let's turn to security and privacy."), 8 zooms worded for Jev ("Okay, so let's zoom
  in on the south region."), 8 explicit highlights the desktop resolves itself
  ("Highlight north revenue."), 16 resets (half explicit, "Zoom out.", half for Jev, "Okay,
  let's go back to the whole slide.") and 8 narration lines that should do nothing. A reset
  is skipped when nothing is focused, because the action before it did not run.
- **Speech:** 0.4 s a word, with one interim hypothesis per word and the final 0.3 s after
  the last word (Buddy's endpointing setting); 1 s of silence after the previous line has
  settled. Recognition delay is zero, so the timings below start when Buddy has the words.
- **Corrections:** when the screen is not where the script expects (a missed move, a
  leftover focus), the run corrects it with the manual controls before the next line, and
  counts it. A manual correction resets the speech context, as it does for a presenter.

## What is measured

- **Successful action:** the action the line asked for became visible: the same tool and
  saved action, or for a topic move, the intended slide.
- **Capture → visible:** the desktop's own `action_finished capture_to_action_ms`, from the
  end of the speech the decision used to the moment the player shows the action. For PDF
  that is when the change starts on screen; the zoom (magnifier 320 ms, then 560 ms) and
  highlight (420 ms pen) animations finish after it. PowerPoint's native call returns only
  after its animation, so for PowerPoint it is the end of the animation.
- **Last word → visible:** from the end of the line's last word to that same moment. It is
  negative when Buddy acted before the sentence ended.
- **Cost per successful action:** the input tokens Jev reported for every decision request
  in the run, including requests that answered "no action", were superseded, dropped or
  failed, × the Jev price ÷ successful actions. A request that never reached Jev counts with
  zero tokens. A Jev call without reported usage would be charged at the run's mean.
- **Per hour of speech:** the run's cost ÷ its speaking time, at this script's density of
  commands.

Jev price: **$0.042 per million input tokens, output free**, Jev 1.14 (`jev-1.14.0`),
from the [provider's model table](https://docs.typesafe.ai/models), read 2026-12-02.

## Results (2026-12-02)

Full tables: [operating-cost/results.md](operating-cost/results.md).

- **PDF.** Explicit commands the desktop resolves itself ("Highlight north revenue.",
  "Zoom out.") appear 0.31 s after the last word. Nearly all of that is the 0.3 s wait for
  the final: with one interim hypothesis per word, a sentence's last word is only
  confirmed by the final. Jev-decided actions appear at p50 0.56 s / p95 0.67 s. Jev's
  round trip was p50 205 ms / p95 262 ms, and the API's whole decision p50 265 ms.
- **PowerPoint.** Moves appear at p50 0.72 s, explicit highlights at 1.14 s and zooms at
  2.1 s (p95 3.1 s). The native call includes bringing the slideshow forward and the
  magnifier and glide animations, and the measurement ends when it returns.
- **Both clocks agree.** Every action came from a decision on the complete sentence, so
  capture → visible equals last word → visible in these runs. The script's commands end
  their sentences; a command followed by more words can act before the sentence ends
  (see [continuous listening](presentation-latency.md#continuous-listening-270)).
- **What is billed.** Every decision request reached Jev. At the shipped setting 32 of the
  118 PDF answers proposed an action; the other 86 said stay or uncertain, and are billed
  the same. 16 of the 37 PDF successes were resolved on the desktop and cost no Jev call
  of their own, but Jev was still asked while those sentences were spoken.
- **Reliability.** No narration line triggered an action and no action hit the wrong
  target. The two PDF misses were the same in both conditions: topic moves with
  paraphrased titles ("how our customers performed", "how the system performed"), where
  Jev answered stay.

## How often Buddy checks unfinished speech

The one operating condition varied is `PARTIAL_GROWTH_CHARS`: how many new characters of
a sentence still being spoken trigger another check. These runs used 10 (about two words, then
shipped); the comparison is 30 (about six words). The desktop now checks every 4 characters
(about one word, #285), with up to 4 decisions in flight; that setting has not been re-measured. Everything else is identical, including the script.

| | PDF, ~2 words (shipped) | PDF, ~6 words | PowerPoint, ~2 words | PowerPoint, ~6 words |
|---|---|---|---|---|
| Jev calls | 118 | 73 | 112 | 70 |
| Jev calls per minute of speech | 47.5 | 29.4 | 52.6 | 32.9 |
| Cost per successful action | $0.00055 | $0.00034 | $0.0018 | $0.0011 |
| Cost per hour of continuous speech | $0.49 | $0.30 | $0.54 | $0.34 |
| Capture → visible, p50 / p95 | 0.31 s / 0.67 s | 0.56 s / 0.67 s | 1.14 s / 3.12 s | 1.20 s / 2.53 s |
| Jev-decided actions, p50 / p95 | 0.56 s / 0.67 s | 0.61 s / 0.67 s | 0.83 s / 3.12 s | 0.83 s / 2.53 s |
| Commands that did what was asked | 37 of 39 | 37 of 39 | 11 of 30 | 11 of 30 |

- **Cost:** checking about every six words cuts Jev calls, and so cost, by about 38% in
  both formats.
- **Latency:** for PDF it costs about 0.25 s at the median, not at p95. With frequent checks
  an answer for the almost-finished sentence is often already back when the final
  arrives; with sparse checks the deciding request starts only at the final. Moves went
  from p50 0.30 s to 0.58 s. In PowerPoint the native call dominates, so the check rate
  barely shows.
- **Reliability:** unchanged on this script.
- **Where the trade-off turns:** here every command ends its sentence. When a command is
  followed by more words, the frequent checks are what let Buddy act before the sentence
  ends: in the continuous-listening study the old, sparse rules checked 0 of 20 such
  commands before the sentence ended, against 20 of 20 now. So the shipped rate pays 38%
  more for acting mid-sentence and about 0.25 s at the median; for a presenter who ends
  sentences on the command, about every six words is the cheaper choice.

## Findings

- **PowerPoint drops the automatic action after an automatic action.** After a zoom,
  highlight or move runs in PowerPoint, the next automatic action waits as "action
  running" and is dropped 5 s later as stale. Only a manual action lets the one after it
  run. In the two PowerPoint runs this deferred proposals 68 and 49 times and dropped 23
  and 22. In each run, 17 of the 19 missed commands had been proposed, by Jev or by the
  desktop, and never ran; the other two were Jev answering stay (the topic move PDF also
  missed, and one zoom). Cause, in
  `frontend/src/buddy_desktop/present_widget.py`: for locally verified tools,
  `_consider_native_policy` sets `_policy_check` and calls `_native_policy_checked`
  directly. The PDF path goes through `_policy_checked`, which clears it. On the
  PowerPoint path nothing clears it until a manual action. This change does not fix it.
  Until it is fixed, PowerPoint's cost per successful action is about three times PDF's
  for this reason alone.
- **The slide image is most of the bill.** Measured calls are about 4,100 input tokens,
  not the ~1,200 the earlier $0.18-per-hour estimate assumed. At the shipped setting
  continuous speech costs about $0.49 an hour on this script.
- **A dollar buys about 1,800 successful PDF actions** at the shipped setting, or about
  2,900 checking every six words.

## Limits

- One machine (Windows 11, Intel Core Ultra 7 155U, PowerPoint 16.0 build 20625), one
  network, one day. Jev's round trip depends on the network; the API and database were local, so their
  share differs from staging.
- Scripted speech, not people: no recognition delay or errors, one interim hypothesis per
  word, and short, clear commands. Real interim results arrive less evenly.
- Each format ran once per condition (47 lines); p95 of a few dozen actions is a rough
  figure.
- Python 3.12's monotonic clock on Windows ticks every 15.6 ms; the desktop and API phase
  timings inherit that resolution.
- Saved actions were owner-approved, not visually checked in the cloud.

## Reproduce

Windows with desktop PowerPoint for the PowerPoint runs, the shared/backend/frontend
development installs, `reportlab` (`tests/integration/requirements-jev-comparison.txt`),
and a disposable PostgreSQL database whose name ends in `_test`. Close PowerPoint and leave
the desktop idle: the run opens Buddy Mini and a slideshow on the primary display. Each run
makes about 120 Jev calls (about half a million input tokens, roughly two cents).

```powershell
$env:BUDDY_TEST_DATABASE_URL = 'postgresql+asyncpg://buddy_test@127.0.0.1:5432/buddy_cost_test'
$env:TYPESAFE_API_KEY = '<your Jev key>'
python -m tests.integration.measure_operating_cost --live --format pdf --partial-growth-chars 10 --output docs/operating-cost/runs/pdf-every-2-words
python -m tests.integration.measure_operating_cost --live --format pptx --partial-growth-chars 10 --output docs/operating-cost/runs/pptx-every-2-words
python -m tests.integration.measure_operating_cost --live --format pdf --partial-growth-chars 30 --output docs/operating-cost/runs/pdf-every-6-words
python -m tests.integration.measure_operating_cost --live --format pptx --partial-growth-chars 30 --output docs/operating-cost/runs/pptx-every-6-words
python scripts/operating_cost_report.py
```

The key is read from the environment only (`BUDDY_JEV_API_KEY` also works) and never
written. Each run uses a new schema and drops it at the end. The report reads only the
records and makes no network calls; `python scripts/operating_cost_report.py --check`
(run by the repository tests) fails if `summary.json` or `results.md` no longer match them.

Each run folder holds `run.json` (conditions, code commit, machine), `lines.jsonl` (one
record per scripted line with its result and timings), `calls.jsonl` (one record per
decision request: the API's decision event and each Jev call's reported tokens and round
trip) and `desktop.log` (the desktop's content-free latency, policy and speech-scheduling
events). None of them contain keys or speech text; the script itself is in the harness.
