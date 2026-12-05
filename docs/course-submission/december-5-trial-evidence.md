# 5 December evidence from presenter trials and analysis jobs

## PDF presentation trials

The presenter reported speaking commands and checking the outcomes on 5 December
2026. The retained Windows desktop logs cover 00:02–13:43 in Beirut local time.
The totals below cover the whole retained window, which can include multiple
sessions and repeat attempts. The installation revision and independent intent
labels are unavailable for individual utterances.

- **Execution.** 436 distinct decisions reached a logged `completed` PDF player
  state and emitted `action_drawn`. All 436 reported the proposal's target slide
  as the resulting slide. The actions included 153 next, 28 previous, 44 jump to
  slide, 79 zoom, 43 highlight and 89 reset. This measures completion against
  the application's chosen target. The logs cannot establish whether every
  chosen slide or region matched the presenter's intent.
- **Timing.** Joining by decision ID, the 330 completions with a local navigation
  event had 201 ms median and 736 ms p95 capture-to-draw time. The 106 joined to a
  model proposal had 2,124 ms median and 3,332 ms p95. This uses the application's
  capture timestamp, includes only drawn actions and uses the nearest-rank p95.
  The two paths handled different inputs, so this is descriptive.
- **Misses and guards.** There were 71 unresolved local matches (69 ambiguous,
  two with no matching words) and 48 proposal failure events. In the player state
  log, 55 duplicates and three stale proposals were rejected and seven stale
  captures were dropped. Another 229 player records were model abstentions.
  Speech updates can produce multiple checks for one utterance, and silence or
  missed recognition may produce no event. An utterance-level accuracy or miss
  rate cannot be recovered from these totals.
- **Reversal.** At 00:34:19 the player was on slide A. At 00:34:30 `next_slide`
  completed on slide B. At 00:34:50 `previous_slide` completed on slide A in full
  view. The forward and return moves reported capture-to-draw times of 2,095 ms
  and 241 ms. This confirms a return by reverse navigation. A separate fresh
  automated run verified the Undo button restores state in the Qt PDF player,
  and exercised PowerPoint undo with the native Office boundary substituted.
  The desktop trial logs did not identify a live Undo button action.

For reproduction with authorized access to the same private files, select 5 December
records from `desktop.log` and its rotation, join `player_state`, `action_drawn`,
`local_navigation` and `proposal_received` on `decision_id`, and use the `tool`,
`outcome`, `view` and target/result slide equality fields. Keep transcripts and
actual identifiers private. No raw logs or presentation contents are distributed here.

## Deck analysis

The staging CloudWatch API and worker logs were queried for 5 December local time.
No upload, job outcome or stage outcome metrics appeared in that window. The separate
historical window of 2 December 00:00 UTC through 5 December 00:00 Beirut showed
27 successful upload requests and one rejected upload request. Upload requests can
include more than one step per deck.

Within that historical window, 11 distinct worker jobs emitted outcomes. Nine had
at least one recorded success, two had a dead-letter event and three had retries
(six retry events). These categories overlap. One job recorded retries and success,
one retries and dead letter, and one both success and dead letter. These are observed
outcomes within a time window. The latest saved deck status and the reason for the
mixed outcome require additional evidence. The aggregate query groups by `job_id`
first and then counts jobs by the presence of each `Outcome` for `JobOutcome` events.
It cannot establish how many different accounts submitted the decks, since the
metric contains no account identifier. There was no PPTX processing stage evidence
in that sample. The API separately recorded 313 successful and 183 rejected visual
judgement stage events, which count judge calls and can include retries per action.

Fresh isolated checks on the submitted code base passed **8/8** with disposable
PostgreSQL and synthetic accounts. The PDF pipeline persisted results and handled
repeat delivery and restart. The PPTX pipeline published its two-slide analysis,
served it to the owner, denied another account, and persisted provider failure
without inventing summaries. Denied cross-account changes left stored rows unchanged.
Storage, queue and model calls use controlled fixtures in these tests. This provides
coverage across both formats and verifies owner isolation. The staging aggregates
provide separate evidence of real processing activity.

From the configured development test environment, run:

```sh
python -m pytest -q backend/tests/processing/test_worker.py::test_real_pdf_worker_pinned_source_duplicate_and_restart backend/tests/processing/test_powerpoint.py::test_powerpoint_durable_pipeline_restart_owner_reads_and_format_routes backend/tests/processing/test_powerpoint.py::test_powerpoint_provider_failure_is_durable_without_fake_summaries backend/tests/api/test_authorization.py::test_denied_cross_account_changes_leave_the_stored_row_unchanged
python -m pytest -q frontend/tests/test_transition_player.py
```

The second command passed **59/59** on Windows with Qt offscreen. Independent
reproduction and labeled end-to-end presenter cases remain open. See the
[application rubric and evidence map](agent-review.md) for the remaining checks.
