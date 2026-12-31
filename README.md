# Moosh MCP 0.12.2

<img src="docs/images/moosh-mcp-banner.png" alt="Moosh MCP — independent local bridge for Cinema 4D" width="100%">

A local Model Context Protocol (MCP) bridge for **Cinema 4D 2027**, connecting Codex, Claude and other MCP clients to the Cinema 4D Python API.

<p align="center">
  <a href="https://github.com/mooshmassacre/moosh-mcp/tags"><img alt="Latest version" src="https://img.shields.io/github/v/tag/mooshmassacre/moosh-mcp?sort=semver&amp;label=version&amp;style=flat"></a>
  <a href="https://github.com/mooshmassacre/moosh-mcp/actions/workflows/tests.yml"><img alt="CI tests" src="https://github.com/mooshmassacre/moosh-mcp/actions/workflows/tests.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/github/license/mooshmassacre/moosh-mcp?style=flat"></a>
  <a href="#install"><img alt="Cinema 4D 2027" src="https://img.shields.io/badge/Cinema%204D-2027-1574BE?style=flat"></a>
  <a href="plugin/Moosh%20MCP/tools.json"><img alt="93 MCP tools" src="https://img.shields.io/badge/MCP-93%20tools-166D79?style=flat"></a>
  <a href="docs/REFERENCE.md"><img alt="Documentation" src="https://img.shields.io/badge/docs-reference-525252?style=flat"></a>
  <a href="docs/ROADMAP.md"><img alt="Roadmap" src="https://img.shields.io/badge/roadmap-planned-E3A54B?style=flat"></a>
  <a href="https://github.com/mooshmassacre/moosh-mcp/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/mooshmassacre/moosh-mcp?style=flat&amp;logo=github"></a>
</p>

## What it does

- Scene inspection, object creation and transforms, modeling and animation.
- Standard and Redshift materials, node graphs, XPresso and typed Octane parameters.
- Hex colors that match on screen, with a choice of ACES or neutral view.
- Cameras, takes, render settings, preview images and render jobs, with fast draft and clay renders.
- Asset Browser search, insertion and local publishing.
- Import/export, undoable batch edits of many objects and node materials at once, and an optional full Python console.
- Opens Cinema 4D when a tool is called while it is closed.
- A test bench: what makes a scene slow, and edits tried on a copy with pictures and numbers before and after.
- Help for plugin authors: notices a plugin that is newer than the loaded one, restarts and reopens your projects, and runs a plugin's commands once you allow it.
- Forced restart when Cinema 4D stops responding, only after you confirm it.
- Native panel with connection status, access controls, profiles, jobs and copyable activity logs.

Browse the [tool catalog](plugin/Moosh%20MCP/tools.json) or [technical reference](docs/REFERENCE.md).

## Why Moosh MCP?

Moosh MCP is an independent bridge that expands the native Maxon MCP tool surface with 23 additional tools in the reviewed Cinema 4D 2027 inventory, alongside production-focused controls for scene workflows, rendering, and job management.

| Workflow | Moosh MCP |
| --- | --- |
| Extended tool surface | 93 tools, including 25 additional tool names beyond the 68-name native inventory reviewed for this release |
| Production visibility | Live jobs, request IDs, progress, cancellation, render observation and copyable, color-coded logs |
| Scene workflow | Scene summaries, texture checks, material inspection, easing-based animation, undoable batches, fur, and a studio with backdrop, lights and camera |
| Pipeline controls | Renderer discovery, export, XPresso operator discovery and safe local asset publishing |
| Local management | Native panel, access profiles, session-scoped permissions, client setup and verified updates |

The comparison is based on the [reviewed original inventory](reference_inventory.json) and [implementation coverage](coverage.json), not a claim that these capabilities are absent from every Maxon version or that equivalent workflows cannot be scripted. Moosh MCP uses the public Cinema 4D SDK; it does not modify Maxon's adapter.

## Inside Cinema 4D

<p align="center">
  <img src="docs/images/moosh-mcp-panel.png" alt="Moosh MCP panel showing client connection, render jobs, color-coded activity, and update controls" width="560">
</p>

<sub>Actual Cinema 4D panel. Local process and filesystem details redacted.</sub>

## Install

**[Download the macOS installer (Apple Silicon)](https://github.com/mooshmassacre/moosh-mcp/releases/latest)**

The native installer includes its own Python runtime and dependencies; no Terminal or administrator privileges required. It discovers Cinema 4D 2027, supports a configured custom plugin search path, and preserves previous installations. Close Cinema 4D before installing. The current package is ad-hoc signed, not Apple-notarized. See the [installer guide](macos-installer/README.md) for details and standalone updates.

For manual installation, requires Cinema 4D 2027 and Python 3. Windows live validation is pending. Clone the repository, then run from its root:

**macOS**

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
.venv/bin/python install.py
```

**Windows**

```bat
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.venv\Scripts\python.exe install.py
```

The installer discovers Cinema 4D's preferences folder and backs up an existing installation. If necessary, pass `--prefs "<folder>"`. Find this folder in Cinema 4D under Preferences → Open Preferences Folder.

## Connect and use

1. Restart Cinema 4D and open **Extensions → Moosh MCP → Moosh MCP: Panel**.
2. The bridge starts together with Cinema 4D; choose **Install** for Codex, Claude Code or Claude Desktop from the panel. Restart the client or open a new session.
3. Scene edits are on by default. Select read only in the panel to prevent them; full Python requires local confirmation each session.

Manual MCP client setup:

```sh
codex mcp add moosh-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
claude mcp add --scope user moosh-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
```

On Windows, use `.venv\Scripts\python.exe` and absolute paths.

## Updates & safety

Use **Check for updates** in the panel. Updates validate the tagged version in an isolated environment and back up the previous plugin before installation. The panel then offers to restart Cinema 4D and to save your open projects. Reconnect the client afterwards.

The bridge binds to localhost and authenticates requests with a per-session token. Full Python is **not a sandbox** and can access the filesystem/network with Cinema 4D's permissions. Python-bearing scene nodes require a separate session approval and may execute later from saved scenes. Only enable those capabilities for trusted clients.

Read the [technical reference](docs/REFERENCE.md) for profiles, job progress, rollback, renderer caveats and API limits.

## Testing

```sh
.venv/bin/python tests/run_offline.py
.venv/bin/python tests/smoke.py
```

The 0.12.2 release passed all 20 offline suites on macOS, Windows and Linux. Opening a closed Cinema 4D, automatic start, undo, transform sampling, viewport capture, colors, draft and clay renders, saving, the larger batches, fur, studio and render size were checked live in Cinema 4D 2027 on Apple Silicon with 0.12.1 or earlier; the viewport details of 0.12.2 were compared with live measurements there. The restart questions, forcing a real frozen Cinema 4D to restart, the full live self-test, Windows and Octane rendering remain pending; see the [validation checklist](docs/VALIDATION.md). Exact viewport pixels and Picture Viewer history are not exposed by the public Python SDK. Register official plugin IDs before redistribution.

## Roadmap

- **Foundations:** modeling helpers. Reliable color, draft and clay renders, and edits to many objects at once are done.
- **Look and motion:** lights placed by the reflection you want, material recipes, seamless loops from a short description.
- **Production:** render time estimates, repair of broken frames, scene review, variations from a table, visual history.
- **Bigger ideas:** from a reference picture to a scene, style memory, a bridge to After Effects and Premiere Pro.
- **Alongside:** Windows and Octane validation, installers and standalone updates.

See the [roadmap](docs/ROADMAP.md) for the order, the open questions and the validation gates. Priorities may change with SDK support and testing.

## License

[MIT](LICENSE) © 2026 Gustavo Dezen (Moosh Massacre). Third-party dependencies retain their own licenses. Independent project, not affiliated with or endorsed by Maxon. No Maxon code is included.
