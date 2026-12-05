# Desktop-prepared live decisions (#318)

Both saved PDF and PowerPoint presentations use the same desktop choice preparation.
Explicit local navigation and deterministic action commands keep their existing fast paths.
For contextual speech, the desktop builds the current Jev state and the executable action,
navigation, reset, search/panel and do-nothing choices from an authorized saved snapshot.
The live operator retains its whole-deck menu and sentence memory. Choice limits and
confidence gates are unchanged. No new model, prompt tuning or execution permission is
introduced by this transport change.

## Managed access (default)

Users sign in to Buddy normally. They need neither AWS CLI credentials nor a provider key.
`POST /api/v1/sessions/{id}/decision-context` exports the owner-authorized canonical
analysis and separate extraction-derived captions. Original definitions and evidence hashes
are verified before captions supplement prompts. The desktop does not download the PPTX
again to recover shape captions.

`POST /api/v1/sessions/{id}/desktop-agent` receives the completed speech context and
desktop-prepared Jev request. This is a constrained relay, not an arbitrary provider proxy:
the server compares model, instructions, state and menu with the authorized saved content.
Mismatches return a non-executable stale result without calling Jev. The server keeps the
shared key, quota reservations, admission limits, provider timeouts, bounded responses,
post-provider source checks and existing decision/usage/Langfuse metrics. It cannot execute
an action; the existing desktop policy and executor still decide whether it can run.

The server caches parsed inputs for at most 64 owner/session pairs, evicting inactive
entries after 60 seconds. **Every decision still checks authorization and freshness**
before reuse, including source, runtime, current analysis, validation, approval and voice-name
histories. A hit checks these values in one database query rather than rebuilding the full
analysis. Each replica can reload on a miss; no sticky session or new database migration is
required. This is deliberately not a backend-free path.

The current slide image retains the existing once-per-slide upload instead of duplicating
image bytes in every desktop-to-server request. The relay uses the same image attachment
and billing instrumentation as the legacy path.

## Optional personal key

In **Settings → Presentation decisions**, select **Direct access with my Jev key**,
enter the key and click **Save access**. The key is stored in Windows Credential Manager
or macOS Keychain, scoped to the configured backend. Only the access-mode preference enters
QSettings; no plaintext fallback exists. **Remove personal key** deletes it and restores
managed access. Access changes invalidate prepared/in-flight work and refresh the image.

Personal mode sends Jev requests directly to the pinned HTTPS TypeSafe endpoint using
that user's key. It still uses Buddy authentication to obtain saved context and retains
local stale-speech, correction, runtime and execution safeguards. Snapshots refresh in a
background thread every ten seconds while live suggestions are enabled; a personal snapshot
older than thirty seconds fails closed. Remote changes are therefore not instant in this
optional mode. Changing or closing the presentation/account clears its context and blocks
an older refresh from reinstalling it. A provider answer arriving after a snapshot or
runtime change is rejected. The personal provider's usage is billed to its key and does
not appear as managed-server provider usage in Grafana; desktop latency/failure logs and
normal execution telemetry remain available.

## Compatibility and verification

Backends without the context endpoint (404/405) use the legacy preparation and `/agent`
route in managed mode. Authentication failures never trigger this fallback. Personal mode
requires the matching backend and never silently switches to a shared credential.
`shared/src/buddy_decisions/provider.py` owns the common wire contract; desktop code imports
no backend package. `tests/integration/test_desktop_decisions.py` exercises real persisted
PDF/PPTX definitions, menu parity, managed service routing, source/session/context guards,
image binding and rejection of altered prompts. Native-vault/default-mode tests live in
`frontend/tests/test_direct_jev.py`.

To try the feature:

1. Start the matching desktop and deployed backend; sign in to Buddy normally.
2. Open an analyzed saved PDF, enable Live suggestions and start the microphone. Try a
   relevant explanation, navigation, reset, negation, correction and web-search request.
3. Repeat with a saved PowerPoint, including manual slide changes and Buddy Mini.
4. Change a saved action's approval or voice name. Managed mode must refresh stale choices
   instead of running a mismatched action. End the session and ensure no old choice runs.
5. Optionally save a personal key, repeat the cases, then remove it and confirm managed
   access resumes. Keep secrets out of logs and chat.

Prior prototype direct-provider timings are not managed-relay timings. Compare the two
managed endpoints against the same deck, image, transcript and deployed revision before
claiming an end-to-end speed improvement. Microphone recognition and native execution
latency must be measured separately from decision-request time.
