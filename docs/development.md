# Development

Ordered live updates and reconnect contracts are documented in [session events](session-events.md).

Buddy has three installable projects: the PySide6 desktop client, the API/backend, and the
small shared identity package. Use Python 3.12, 3.13, or 3.14. Create one virtual
environment at the repository root; install only the component(s) you are working on.

## Desktop

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .\shared
.\.venv\Scripts\python.exe -m pip install -e ".\frontend[dev]"
.\.venv\Scripts\python.exe -m buddy_desktop
```

macOS:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ./shared
.venv/bin/python -m pip install -e './frontend[dev]'
.venv/bin/python -m buddy_desktop
```

The installed GUI command is `buddy`. Normal application startup loads the public
HTTPS staging defaults bundled with the preview; environment variables override them.
For local API development, explicitly set `BUDDY_API_URL=http://127.0.0.1:8000`.
Browser sign-in with the bundled HTTPS callback uses the encrypted server handoff,
without an OS app link or localhost listener. Explicit native callback configurations
still use the installed Windows/macOS handler. Windows source-only account testing can use
`python frontend/scripts/run_local_accounts.py` with the matching local API launcher;
see [local account development](accounts.md#local-account-development-windows).
No account or demo data is fabricated.

Windows desktop PowerPoint control uses the local Office installation and needs no Buddy
account or backend. See [PowerPoint presentations](powerpoint-presentations.md) for manual
navigation/annotation steps, coordinate and Office limitations, and the opt-in real-Office
smoke command (`python frontend/scripts/smoke_powerpoint.py`).

Uploaded PPTX analysis and saved action review are documented in
[PowerPoint analysis](powerpoint-analysis.md), including the separate Office validator
runtime, migration, catalog boundaries and real six-action acceptance command.

See [saved actions in Present](present-actions.md) for supported native action types,
recovery and the generated-deck Windows/Office acceptance command for #153.

## API and database

Install the API separately in the same environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".\backend[api,dev]"
$env:BUDDY_ENVIRONMENT = 'development'
.\.venv\Scripts\python.exe -m buddy_api
```

The API listens on `127.0.0.1:8000` by default. `/health` verifies liveness; `/api/v1/ready`
requires a reachable database with current migrations. Configure PostgreSQL using
`BUDDY_DATABASE_URL`, then apply migrations with `python -m buddy_api.persistence.migrate
upgrade`. See the [API guide](api/README.md) and [database guide](database.md) for all
configuration and recovery details. PostgreSQL may be native, already available, or run in
the optional local container described by the database guide.

## Checks

Run repository-wide checks from the root using the active virtual environment:

```sh
python scripts/quality.py all check
python scripts/test.py desktop
python scripts/test.py api
python scripts/test.py all
python -m build frontend
python -m build backend
```

`python scripts/test.py database` requires `BUDDY_TEST_DATABASE_URL` to point to a
disposable PostgreSQL database whose name ends in `_test`. `python scripts/test.py
integration` runs the cross-component desktop/API/database flow and needs that same test
database. It creates and removes only isolated test schemas. The desktop startup smoke is
`python frontend/scripts/smoke_desktop.py`; API smoke checks are
`python backend/scripts/smoke_api.py` and `python backend/scripts/smoke_api.py --database`.
Tests do not call paid providers or require production credentials.

For feature-specific contracts, read the linked guide before editing. Keep tests with
their owning component unless a test intentionally crosses a component boundary; those
belong in `tests/integration/`.

Live-decision evaluation records and the offline re-score command
(`python scripts/rescore_evaluations.py --check`) are described in
[evaluation](../evaluation/README.md).

The offline agent replay commands, frozen contract gates, captured policy trace schema,
release evidence requirements and recording retention are documented in
[presentation replay evaluation](presentation-replay.md).

Authenticated original-PPTX ingestion, storage limits, retry contracts and recovery are
documented in [private uploads](uploads.md). Library includes PDF/PPTX upload controls.
See [PDF presentations](pdf-presentations.md) for the built-in PDF viewer and page validation.

The standalone backend PPTX extraction stage and local inspection command are documented
in [extraction](extraction.md); it requires no upload, worker, renderer or paid provider.

The reusable Qt slide surface, six-action executor, standalone input schemas and real
slide-image test/evidence commands are documented in [slide actions](slide-actions.md).
For launching Buddy and trying every command in Present, follow the
[manual test guide](slide-actions-manual.md). These local controls need no backend.

The isolated PDF action validation API, private evidence, runtime setup and test commands
are documented in [action validation](action-validation.md). It uses predefined actions;
no model generation or document text extraction is required.

Bounded native desktop test-session tools and separate PDF/Office capture requirements
are documented in [isolated preflight](preflight-runner.md). Publishing preflight results,
the owner validation report and the gate on live actions are documented in
[preflight publication](preflight-publication.md).

Durable PDF metadata scheduling, SQS workers, owner job controls and opt-in staging
verification are documented in [PDF workers](pdf-workers.md).

Desktop navigation and account placement are described in the [usability revision](ui-usability.md).

Microphone setup, session gating, privacy, and real-device checks are documented in
[microphone capture](microphone.md). Qt Multimedia is installed with the desktop dependencies.
Provider setup, authenticated streaming, transcript timing, privacy, recovery, and live
acceptance are documented in [speech recognition](speech-recognition.md).
The separate [voice-to-slide acceptance runbook](voice-navigation-acceptance.md) covers
real spoken commands, safe abstention, cleanup and independent PDF/PowerPoint evidence.

Voice-triggered information searches, image searches, correction phrases and provider data
handling are documented in [voice web search](voice-web-search.md).

The ephemeral decision-input window and its capture-time invalidation rules are
documented in [rolling speech context](transcript-context.md).

The versioned, owner-scoped candidate resolver is documented in
[presentation candidates](presentation-candidates.md).

The opt-in decision loop, constrained tools, provider setup and manual suggestion check
are documented in [presentation agent](presentation-agent.md). How speech selects and
runs verified saved zoom/highlight actions is in [speech-triggered actions](speech-actions.md).
What a successful slide action costs in time and Jev spend is measured in
[operating cost](operating-cost.md).

To see one live decision end to end (desktop, API, Langfuse and the final player state), use
[decision traces](decision-traces.md).

Presenter-owned opt-in execution, measured calibration, undo and the remaining PowerPoint
dependency are documented in [transition policy](transition-policy.md).

See [Personal provider keys](personal-provider-keys.md) for optional account credentials
for Deepgram, Cohere and Anthropic Claude, including PDF/PowerPoint test steps.
