# <img src="docs/assets/buddy-readme-mascot.png" width="48" height="48" align="absmiddle" alt=""> Buddy

<p align="center"><img src="docs/assets/buddy-demo.gif" width="422" alt="Animation of voice-controlled zoom, highlight, and slide navigation"></p>

**Just talk. Buddy helps run your slides.** Buddy is a desktop presentation companion that listens while you present, navigates slides, and focuses attention with actions such as zoom and highlight. You remain in control of the presentation.

Upload a PDF or PowerPoint, review the suggested actions, then present with the microphone enabled. Buddy Mini provides floating controls while you present. PowerPoint slideshow control requires Microsoft PowerPoint on Windows; PDF presentation is available on Windows and macOS.

## Install and run

Use Python 3.12–3.14 and clone this repository. The application uses Buddy’s hosted staging backend by default; no AWS sign-in is needed to start the desktop app. Sign in to Buddy to upload and use saved presentations and live features.

**Windows (PowerShell):**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .\shared
.\.venv\Scripts\python.exe -m pip install -e .\frontend
.\.venv\Scripts\python.exe -m buddy_desktop
```

**macOS:**

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ./shared
.venv/bin/python -m pip install -e ./frontend
.venv/bin/python -m buddy_desktop
```

Alternatively, download a preview build from the latest successful [Native desktop packages workflow](https://github.com/Buddy-presenter/Buddy/actions/workflows/package-desktop.yml). See [installation and development](docs/development.md) and [PowerPoint setup](docs/powerpoint-presentations.md) for requirements and troubleshooting.

## Personal API keys

Keys are optional: Buddy uses managed access by default. Sign in, open **Settings → Personal provider keys**, and save your own Deepgram, Cohere, or Anthropic Claude key. Replace a key by saving a new one, or remove it to return to managed access. Restart the microphone after changing Deepgram. Set a personal Jev key separately under **Settings → Presentation decisions**. See [provider key setup](docs/personal-provider-keys.md) for details.

## Monitoring

Open [Buddy’s staging dashboard](https://buddypresenter.grafana.net/d/buddy-home?var-environment=staging) and sign in with your invited Grafana account or the team viewer account `buddygrafana@gmail.com`. Grafana sign-in is separate from Buddy sign-in.

**Password:** `BuddyIsTheBest2026`.

## Project evidence

For the course review, start with the [reviewer guide](docs/course-submission/agent-review.md). It links the architecture, report, tests, recorded results, traces, failure analysis, security evidence, and reproduction steps, with limitations and remaining checks clearly stated.
