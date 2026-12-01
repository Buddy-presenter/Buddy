# Live-decision evaluations

Per-case records, inputs and harnesses behind the live-decision numbers in the docs, so the
summaries can be regenerated and checked from a clean checkout.

| Study | Question | Quoted in |
|---|---|---|
| [jev-only-at-scale](jev-only-at-scale/README.md) | Jev only vs Cohere shortlist + Jev on 1,020 sentences, decks of 8–120 slides | [Jev-only decisions](../docs/jev-direct-current-prototype.md), [presentation agent](../docs/presentation-agent.md) |
| [native-execution](native-execution/README.md) | Do chosen actions run in the native PDF and PowerPoint players, and why did 7 checks fail? | [Jev-only decisions](../docs/jev-direct-current-prototype.md) |
| [future-plans](future-plans/README.md) | Do decided future plans go to Next Steps? | [Presentation agent](../docs/presentation-agent.md) |
| [reset-requests](reset-requests/README.md) | Do spoken reset requests leave a zoomed or highlighted view? | [Presentation agent](../docs/presentation-agent.md) |
| [slide-image](slide-image/README.md) | Does the current slide image help Jev choose? | [Presentation agent](../docs/presentation-agent.md) |
| [threshold-sweep](threshold-sweep/README.md) | Which action and presenting-now gates score best? | [Presentation agent](../docs/presentation-agent.md) (gates) |
| [continuous-listening](continuous-listening/README.md) | Deciding mid-sentence: accuracy, wrong actions, timing and cost | [Presentation latency](../docs/presentation-latency.md) |

## Re-score

```sh
python scripts/rescore_evaluations.py           # rewrite every summary.json and README results table
python scripts/rescore_evaluations.py --check   # fail if any is out of date
```

Re-scoring is offline: no keys, network or provider calls. CI runs the check through
`tests/repository/test_evaluation_records.py`. Change a record or a `score.py` together with
its regenerated summary.

## Layout

Each study folder holds:

- `README.md`: question, command, inputs, model, code and date, the generated results table,
  and which quoted numbers regenerate and which do not;
- `inputs/`: synthetic case sets and deck fixtures (shared fixtures stay in
  `tests/fixtures/` and are linked);
- `records/`: per-case outputs exactly as the harness wrote them (the native records drop
  bulky diagnostics only);
- `score.py`: `summarize(folder)` and `render(summary)`, offline;
- `summary.json`: generated;
- the harness scripts that produced the records, cleaned to run from this repository.

Harnesses that call Jev need `TYPESAFE_API_KEY` and make paid calls. They are never run in
CI. They write `*-rerun` files by default, so a rerun never silently replaces a published
record. Records come from synthetic decks and scripted sentences only: no customer decks, no
microphone recordings, no keys or tokens.

## Rules

- Never edit a record by hand. Add a new run as a new file and say in the README which one the
  docs quote.
- If a quoted number cannot be regenerated from the records, say so in the study README.
  Do not change the number to match.
