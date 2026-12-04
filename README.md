# Buddy

**Just talk. Buddy runs the slides.** Buddy is a desktop presentation companion for Windows
and macOS. It listens while you present and moves to the next slide, zooms into the chart
you mention, or highlights the figure you're talking about, the moment you mean it.

It works in three steps, the same path the app follows:

1. **Upload** a PDF or PowerPoint deck. Buddy's backend reads every slide and prepares
   summaries and the regions it can zoom into or highlight.
2. **Review** what Buddy will do on each slide, and approve or adjust it.
3. **Present.** Start the microphone, turn on Buddy, and talk. Clear commands ("next
   slide", "go to the last slide", "zoom into the chart") run instantly on your laptop;
   everything else ("so, what does this cost us?") is decided by Buddy's model, Jev.
   **Buddy Mini** keeps a small floating control on screen while you present full screen.

A local PDF can be presented without an account; uploads, review, saved actions and live
decisions need a Buddy account.

**Contents:** [Install](#install-buddy) · [Run from source](#run-from-source) ·
[Run the API locally](#run-the-api-locally) · [Repository layout](#repository-layout) ·
[Tests and checks](#tests-and-checks) · [Monitoring](#monitoring) ·
[Deployment and releases](#deployment-and-releases) · [Working on Buddy](#working-on-buddy) ·
[Documentation](#documentation)

## Install Buddy

Every merge to `main` builds an installer for Windows (x64) and an app for macOS in the
**Native desktop packages** workflow. Preview packages are unsigned and kept for 7 days.

1. Open GitHub → **Actions → Native desktop packages**, pick the latest successful run on
   `main`, and download `desktop-preview-Windows-<sha>` or `desktop-preview-macOS-<sha>`.
   Or, with the GitHub CLI:

   ```powershell
   gh run download --repo Buddy-presenter/Buddy --name desktop-preview-Windows-<sha>
   ```

2. **Windows:** run the `.exe` installer (a per-user install, no admin rights). Because
   previews are unsigned, SmartScreen may warn; choose **More info → Run anyway**.
   **macOS:** unzip and move `Buddy.app` to Applications; the first time, right-click →
   **Open** to get past Gatekeeper.
3. Start **Buddy** and choose **Sign in** (top right). Sign-in and account creation happen
   in your browser; Buddy never sees your password.

Check a download against its `manifest.json` hashes, and its build provenance with
`gh attestation verify <file> -R Buddy-presenter/Buddy`. Signed production releases are
described in [releases](docs/releases.md).

## Run from source

Use Python 3.12, 3.13 or 3.14 and one virtual environment at the repository root.

**Windows (PowerShell):**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .\shared
.\.venv\Scripts\python.exe -m pip install -e ".\frontend[dev]"
.\.venv\Scripts\python.exe -m buddy_desktop
```

**macOS:**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ./shared
.venv/bin/python -m pip install -e './frontend[dev]'
.venv/bin/python -m buddy_desktop
```

The installed command is also available as `buddy`. Out of the box the app talks to the
**staging** backend (the public settings in `frontend/src/buddy_desktop/deployment.json`),
so sign-in, the library and live decisions work without running a server. To use another
backend, change it in **Settings**, or set `BUDDY_API_URL` before starting:

```powershell
$env:BUDDY_API_URL = 'http://127.0.0.1:8000'
.\.venv\Scripts\python.exe -m buddy_desktop
```

The desktop log (the terminal and `%LOCALAPPDATA%\Buddy\logs\desktop.log`) records each
decision with its timing and the words it was about, so a missed action can be matched to
what was said. The words stay on your computer; start Buddy with `BUDDY_LOG_SPEECH=0` to
leave them out. See [decision traces](docs/decision-traces.md).

Desktop PowerPoint control (open a `.pptx`, or connect to a running slideshow) needs
desktop Microsoft PowerPoint on Windows; see [PowerPoint presentations](docs/powerpoint-presentations.md).

## Run the API locally

Only needed when you work on the backend. In the same environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".\backend[api,dev]"
$env:BUDDY_ENVIRONMENT = 'development'
.\.venv\Scripts\python.exe -m buddy_api
```

The API listens on `http://127.0.0.1:8000`. `/health` checks that it is up;
`/api/v1/ready` also needs a PostgreSQL database (`BUDDY_DATABASE_URL`) with current
migrations (`python -m buddy_api.persistence.migrate upgrade`). Sign-in needs Cognito
settings, and live decisions, speech and web search need provider keys in the API's
environment. See [development](docs/development.md), the [API guide](docs/api/README.md),
the [database guide](docs/database.md) and [account setup](docs/accounts.md). Docker is
optional, for a local PostgreSQL.

## Repository layout

| Path | What lives there |
| --- | --- |
| `frontend/` | The PySide6 desktop app (`buddy_desktop`): Home, Library, Review, Present, Buddy Mini, speech capture, the PDF and PowerPoint players, and packaging scripts. |
| `backend/` | The API and workers (`buddy_api`): accounts, uploads, deck analysis (Bedrock), action validation, presentation sessions, live decisions (Jev), speech relay (Deepgram), web search, metrics. Database migrations live in `backend/migrations/`. |
| `shared/` | `buddy_identity`: the sign-in rules both sides share. |
| `infra/` | Terraform for AWS (network, ECS, database, Cognito with its branding, CloudFront), CloudFormation monitoring stacks, the container image and the Grafana dashboard. |
| `tests/` | Cross-component integration tests and repository tooling tests. |
| `evaluation/` | Live-decision evaluation sets, per-case records and offline scoring. |
| `scripts/` | Repository-wide test and quality runners, reports, and automation. |
| `docs/` | Architecture, setup, feature, security and operations guides, including the API contract (`docs/api/openapi.json`). |
| `.github/workflows/` | CI, security, packaging, releases, monitoring sync and project automation. |

The desktop and backend are separate installable projects that talk only over the
versioned HTTP API; see [architecture](docs/architecture.md).

## Tests and checks

From the repository root, with the virtual environment active:

```sh
python scripts/quality.py all check   # formatting, lint and types
python scripts/test.py desktop        # desktop and Qt tests
python scripts/test.py api            # backend tests (database tests need PostgreSQL)
python scripts/test.py all            # everything, as CI runs it
python -m buddy_api.schema --check --compare-ref origin/main   # API contract compatibility
```

Database tests run when `BUDDY_TEST_DATABASE_URL` points at a disposable PostgreSQL
database whose name ends in `_test`. More in [testing](docs/testing.md) and
[CI and security checks](docs/ci.md).

## Monitoring

One Grafana dashboard, **"Buddy — home"**, shows everything:

**[Open the team's monitoring dashboard](https://buddypresenter.grafana.net/d/buddy-home?var-environment=staging)**
and sign in with an authorized Grafana account. See the [team sign-in instructions](docs/operations-monitoring.md#team-access).

- live decisions: outcomes, server time and where it goes, and nightly quality;
- the time presenters feel, from their words to the slide changing, including Buddy Mini;
- estimated cost per provider, per presentation and per slide action;
- speech, web search and API health;
- errors (Sentry), AI decision traces (Langfuse), and API and worker logs.

It is published from `infra/grafana/buddy-home.json` when the dashboard publishing files
change on main, or when the publishing workflow is run manually. Alarms email the team
through CloudWatch, and the AWS console has the `buddy-staging-live` dashboard.

**How to open it, and how teammates get access:**
[docs/operations-monitoring.md → Team access](docs/operations-monitoring.md#team-access).

## Deployment and releases

- **Backend:** every merge to `main` that passes CI builds the API and worker image and
  promotes it to **staging** after an approval in the `staging` environment. Production is
  an explicit, reviewed release. See [deployment](docs/deployment.md) and
  [releases](docs/releases.md).
- **Infrastructure:** Terraform in `infra/terraform/` is applied by an operator from a
  reviewed plan; see [infrastructure](docs/infrastructure.md).
- **Desktop:** preview packages come from every CI run (see [Install](#install-buddy));
  signed packages are published by the release workflow.

## Working on Buddy

Start with [AGENTS.md](AGENTS.md) and [CONTRIBUTING.md](CONTRIBUTING.md). In short:

- work from an issue assigned to you, on one branch per issue named after its title;
- open one PR linked to the issue, assigned to `Lahhamix` and `yasminahanna`, with the
  other collaborators as reviewers; never push to `main`;
- wait for teammate approval and green CI on the current head before merging;
- before any UI change, read the [visual guidelines](frontend/BUDDY_VISUAL_GUIDELINES.md):
  white, Buddy orange and black only.

The GitHub Project's **Waves** view is the execution order; see
[project status automation](docs/project-status-automation.md).

## Documentation

**Start here:** [architecture](docs/architecture.md) · [development](docs/development.md) ·
[testing](docs/testing.md) · [CI](docs/ci.md) ·
[course report and demo package](docs/course-submission/README.md)

**Using Buddy:** [desktop shell](docs/desktop-shell.md) ·
[library](docs/library.md) · [uploads](docs/uploads.md) ·
[reviewing a deck](docs/presentation-review.md) · [PDF presentations](docs/pdf-presentations.md) ·
[PowerPoint presentations](docs/powerpoint-presentations.md) ·
[saved actions in Present](docs/present-actions.md) · [microphone](docs/microphone.md) ·
[voice web search](docs/voice-web-search.md) · [usability](docs/ui-usability.md)

**How Buddy decides:** [presentation agent](docs/presentation-agent.md) ·
[speech actions](docs/speech-actions.md) · [speech recognition](docs/speech-recognition.md) ·
[transition policy](docs/transition-policy.md) · [transcript context](docs/transcript-context.md) ·
[candidates](docs/presentation-candidates.md) · [latency](docs/presentation-latency.md) ·
[operating cost](docs/operating-cost.md) · [decision traces](docs/decision-traces.md) ·
[replay](docs/presentation-replay.md) · [evaluations](evaluation/README.md)

**Analysis and validation:** [analysis](docs/analysis.md) ·
[PowerPoint analysis](docs/powerpoint-analysis.md) · [extraction](docs/extraction.md) ·
[action validation](docs/action-validation.md) · [visual QA](docs/visual-qa.md) ·
[preflight](docs/preflight-runner.md) · [publication](docs/preflight-publication.md) ·
[PDF workers](docs/pdf-workers.md)

**Backend:** [API](docs/api/README.md) · [database](docs/database.md) ·
[sessions](docs/presentation-sessions.md) · [session events](docs/session-events.md) ·
[accounts](docs/accounts.md) · [authorization](docs/authorization.md)

**Operations and security:** [monitoring](docs/operations-monitoring.md) ·
[infrastructure](docs/infrastructure.md) · [deployment](docs/deployment.md) ·
[releases](docs/releases.md) · [security baseline](docs/security-baseline.md) ·
[threat model](docs/course-threat-model.md) · [staging acceptance](docs/staging-acceptance.md)
