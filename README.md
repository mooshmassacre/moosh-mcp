# Moosh C4D MCP Bridge 0.5.1
Independent Cinema 4D 2027 Python plugin and official MCP Python SDK stdio adapter. No modification of the built-in Maxon MCP or licensing. The installed Maxon tool inventory is used as a functional roadmap, not imported executable code.

## Start (Mac)
1. Installed user plugin: Cinema 4D preferences folder → plugins/MooshMCPBridge.
2. In Cinema 4D, Extensions → MooshMCPBridge → **Moosh MCP: Start (Read Only)**.
3. Codex global MCP server is named `moosh-c4d`. Open a new Codex session after configuration changes, then ask it to call ping and list_entities.
4. For scene edits, independently approve **Moosh MCP: Toggle Write Access** in Cinema 4D. Disable when finished. The server stays local (127.0.0.1:5577), uses a per-session bearer token in a private file, and rejects unauthenticated / browser-origin requests.
5. **Moosh MCP: Stop** shuts down the connection. Restart Cinema 4D to reload updated plugin code. Native MCP can remain off.
6. To rerun tests, stop the bridge and execute **Moosh MCP: Self Test (Temporary Scene)**. A temporary document is created and closed. It does not modify saved projects.

## Development
Python 3.13 venv with the official MCP SDK is isolated in this project. No dependency installed into Cinema 4D itself. The user plugin uses Python's standard library and the C4D API. Scene operations run via the C4D main-thread timer, not on network worker threads.
`coverage.json` enumerates all 68 original catalog names, all 68 original tool names covered by independent implementations, plus get_python_status (69 total). Only implemented entries are advertised. Schemas are independent, not drop-in identical to Maxon's private implementation. Plugin IDs are private-development IDs; register official IDs prior to redistribution.
The temporary-scene self-test performed 51 successful calls, including internal Python execution, material graph, XPresso, animation, file save/open/merge, mesh editing and render preview submission. The standard 64x64 PNG render completed, and the owned test queue entry was removed. End-to-end stdio handshake, 69-tool registry, live scene read calls, denied write and denied Python when disabled were tested. This is initial development coverage, not exhaustive parity or production acceptance of every tool. The application starts read-only.
## Full console
Use **Moosh MCP: Toggle Full Python Console** to explicitly grant a trusted local MCP client full Python execution until Cinema 4D closes. This is not an OS sandbox: Python may access files and system APIs as the Cinema 4D process. The execution namespace exposes c4d, maxon, doc, and op, persists within the session, captures stdout/stderr, and returns the result variable. Long jobs have status polling; never retry blindly. The mode is not persisted: closing Cinema 4D, stopping the bridge, or toggling the mode disables new execution. Already executing Python cannot be safely interrupted. Use ordinary typed tools for normal scene operations without granting this capability. No code, tokens, or scenes are transmitted by the bridge itself. The icon artwork is original. This is an independent project, not affiliated with or endorsed by Maxon.

## Install from this repository (macOS, tested with C4D 2027.1.1)
Create a Python environment for the out-of-process MCP adapter:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
python3 install.py --prefs "/path/from/Cinema 4D/Open Preferences Folder"
codex mcp add moosh-c4d -- "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
```

Restart Cinema 4D to load the installed plugin automatically; the server itself starts when requested from Extensions. The first session is read-only. The project is currently tested on macOS ARM64; other operating systems require validation. Use registered Maxon plugin IDs before distributing to others.

The standalone check is `python3 tests/test_catalog.py`; the live connection smoke test is `.venv/bin/python tests/smoke.py` after starting the bridge. The test command inside the app creates and then closes a temporary scene and runs a small standard render only if no existing queue entry is present. A development self-test on macOS passed 51 calls and verified the PNG. Production scenes and every variation of every tool still require testing.

**License:** no public license has been selected. Private development source. This is an independent compatibility project, not an official Maxon product. It includes only independently written code and original icon artwork, not Maxon's code or binaries.
