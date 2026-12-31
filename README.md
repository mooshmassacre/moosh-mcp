# Moosh MCP 0.8.0
Independent MCP bridge for Cinema 4D 2027: a Python plugin inside Cinema 4D and a small stdio adapter built on the official MCP Python SDK. It does not modify the built-in Maxon MCP or licensing. The Maxon tool inventory served as a functional roadmap; no Maxon code is included.

## Install
macOS (0.7.0 tested with Cinema 4D 2027.1.1 on Apple Silicon; 0.8.0 live validation pending):

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.lock.txt
python3 install.py
```

Windows (not yet tested inside Cinema 4D, see Tests):

```bat
py -3 -m venv .venv
.venv\Scripts\pip install -r requirements.lock.txt
py -3 install.py
```

The installer finds the Cinema 4D 2027 preferences folder and backs up an installed version first. If it finds several, pass `--prefs "<folder>"` (Cinema 4D: Preferences > Open Preferences Folder). Restart Cinema 4D afterwards.

## Connect an MCP client
Claude Code:

```sh
claude mcp add --scope user moosh-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
```

Codex:

```sh
codex mcp add moosh-mcp -- "$(pwd)/.venv/bin/python" "$(pwd)/server.py"
```

On Windows use `.venv\Scripts\python.exe`. Open a new client session after adding the server.

## Use
Open **Extensions > Moosh MCP > Moosh MCP: Panel**. It starts and stops the bridge, sets the access level, and shows connected clients, jobs with progress, and recent activity with errors. The single menu commands remain available. Click **⧉ Copy log** beneath Activity to copy the complete retained activity log to the local clipboard. The button briefly confirms the copy. Job and activity status words use green for successful outcomes, red for errors/cancellations, and amber for active/pending work, matching the light or dark C4D theme.

| Access level | Allows |
|---|---|
| Read only (default) | Inspecting scenes, materials, textures and jobs |
| Edit scene | Editing, saving copies and rendering; Cinema 4D asks for confirmation |
| Edit scene + full Python | Also running Python with the rights of Cinema 4D; a second confirmation |

Access falls back to read only whenever the bridge starts. The **Tool profile** narrows the advertised tools and is enforced by the bridge. Changing profiles revokes edit and console permission; reconnect MCP clients to refresh their tool list.

The panel can install, copy, or remove the Moosh MCP configuration for Codex, Claude Code and Claude Desktop. Installation/removal requires local approval and backs up the client's previous configuration. The copied configuration has no session token.

**Allow Python-bearing scene nodes** is a separate, session-only local approval available only with All tools, Edit scene and Full Python enabled. These Python tags/generators can persist in the saved C4D file and execute when the scene is evaluated or reopened. Disabling access does not delete code already saved. OSL/COFFEE and script-capable graph nodes remain excluded from typed graph operations.

## Main tools
There are 83 tools; `plugin/Moosh MCP/tools.json` lists them all.

- **See the result:** `render_preview_image` and `capture_viewport` return an image. `capture_viewport(view="editor")` uses a detached snapshot of the active editor camera and provides viewport metadata, but cannot capture raw UI overlays. `get_render_image` returns a frame of a bridge-owned job.
- **Create:** `create_entity` covers primitives, splines, text, generators, deformers, MoGraph, volumes, lights and cameras; use type IDs or symbols for installed object, material, tag, shader or video-post plugins. Read and write local/global transforms and sample keyed transforms; select objects, tags and materials and reorder hierarchy.
- **Edit parameters:** search with `get_entity_description`, write with `set_parameters` using names such as `PRIM_CUBE_LEN`. The result contains the values read back.
- **Materials:** `assign_material`, `inspect_material`, `apply_node_material_graph` (create or edit existing Standard/Redshift graphs, connect/disconnect/modify/remove nodes), renderer-neutral `set_material_surface` (reports unsupported or connected properties), and XPresso graph creation and editing with `apply_xpresso_graph` and `list_xpresso_operators`. Octane is inspected/edited through verified typed parameters, not guessed node IDs.
- **Animate:** `animate_parameter` keys any numeric, switch, vector or color parameter, with named easings or cubic-bezier numbers and looping before and after the keys.
- **Model:** `send_modeling_command` subdivides, extrudes, insets, bevels, mirrors, splits and welds meshes, exposes optimize options and copies spline segments. `get_mesh` reads spline geometry and unique edges; `set_mesh` supports explicitly confirmed topology edits (refuses indexed tags to protect their data).
- **Import and export:** `merge_scene_file` and `export_scene` handle fbx, obj, abc, usda, usdc, usdz, gltf, glb and stl; import also reads c4d and usd. Export never overwrites a file.
- **Render:** `get_renderer_capabilities` reports actual installed renderer registrations and IDs. `start_render` writes png, exr, tif or jpg; `start_queued_render` also writes mp4. `passes` supports Standard/Redshift passes. `get_render_status` now observes manual queue entries without stopping or modifying them; optional bounded output-file inspection estimates what has appeared on disk. `to_picture_viewer=true` can display a completed bridge-owned still when rendering is idle.
- **Assets:** `search_assets` filters by type, categories and keywords with lexical metadata ranking; semantic requests report when semantic search is unavailable. `insert_asset` returns inserted handles. `publish_asset` writes a fresh user-created asset only to the local user-preferences repository after an explicit local confirmation, with no overwrite.
- **Takes and settings:** select cameras, bind render-data presets, update uniquely named takes, override described parameters, and choose a validated installed renderer ID.
- **Several edits at once:** `apply_edits` runs up to 50 edits as one undo step. Later edits can use earlier results (`"$0.id"`). If one fails, undoable edits are rolled back. Document timeline/settings, editor activation and file writes are not part of batches. RenderData activation must be disabled inside a batch. Node-material graph transactions are not part of batches.
- **Large scenes:** start with `get_scene_summary`, then filter and page `list_entities`. `list_textures` finds missing files.

## Jobs
Every call has a request ID and never runs twice under the same one. After a timeout the adapter asks what happened instead of sending the call again; `get_request_status` and `list_jobs` do the same by hand. The record lasts for one bridge session and about 300 edits.

Inside scripts call `progress(0.5, "message")` in long loops. It reports progress and is where `cancel_python_job` or Esc can stop the script. A script that never calls it cannot be interrupted.

Renders use a snapshot of the scene and never touch queue entries they did not create. If the scene uses relative texture paths, the snapshot is stored beside the scene as `.moosh-mcp-*.c4d` and deleted when the render ends.

## Updates
The panel shows when a newer version tag (`v1.2.3`) exists in the git remote this clone came from, and lists what changed. It looks when the panel first opens and then once a day; clear **Check daily** to look only on demand. Nothing is installed without your click and confirmation.

An update first checks out the exact version and runs all offline tests using a separate candidate Python environment, leaving the current environment unchanged. Only if they pass does it move `main` forward and atomically install the plugin, with backups and a rollback record. New client sessions use the tested runtime. The existing environment is preserved; the first migration from 0.7.0 uses the old updater unless installed manually. Then restart Cinema 4D and reconnect the MCP client. The clone must be on `main` without uncommitted changes; otherwise the panel says so and changes nothing. Git uses the login already set up on your computer.

```sh
.venv/bin/python update.py check
.venv/bin/python update.py rollback   # return to the version before the last update
```

To publish a version, set `VERSION` in `server.py` and `moosh_bridge.pyp`, merge into `main` and push a matching tag. MCP clients have no tool to update the bridge.

## Limits
- Undoing a modeling command replaces the object, so look up its ID again afterwards.
- USD files are imported through a temporary scene, because Cinema 4D 2027.1.1 crashes when USD is imported again after an earlier USD import was removed.
- Octane registration is discovered dynamically; its materials can be inspected and edited through verified typed parameters. Native Octane rendering and mapping have not yet been validated. The live self-test attempts a small Octane still only if a renderer registration is unambiguous.
- Legacy XPresso-based Redshift materials are recognised, but their wires are not listed.
- Exact editor framebuffer pixels (grid, gizmos, HUD) and Picture Viewer history/frame progress are not exposed by the documented public Python SDK. The bridge labels approximation and file observations honestly. A separately built native SDK companion would be needed for exact editor framebuffer access.
- Semantic Asset Browser ranking is not exposed by the supported SDK; lexical metadata ranking is provided instead.
- Transform sampling uses an isolated copy without expression/simulation evaluation; global signed or sheared scale cannot always be round-tripped.
- Python-bearing scene entities are off by default and need an additional local permission. Typed OSL/COFFEE and code-bearing node-graph operations remain refused.
- Plugin IDs are private development IDs; register official ones before redistribution.

## Security
The bridge listens only on 127.0.0.1:5577, uses a new token per session in a private file, and rejects unauthenticated or browser requests. Full Python is not a sandbox: enable it only for a client you trust. The bridge itself uses the network only to look for updates in your git remote and, when you confirm one, to download it and any changed Python packages; it sends no scene data. Your MCP client receives whatever the tools return, including preview images.

## Tests
```sh
.venv/bin/python tests/run_offline.py    # all offline suites, including catalog and regression tests
.venv/bin/python tests/smoke.py          # live, with the bridge running; read-only
```

**Moosh MCP: Self Test (Temporary Scene)** runs inside Cinema 4D with the bridge stopped. It creates every object kind and checks edits, rollback, materials, animation, modeling, every file format and small renders in a temporary scene. It writes `self-test.json` and `self-test-render.json` to `~/.moosh-c4d-mcp`. Version 0.7.0 passed all 336 checks and 8 renders on macOS. Version 0.8.0 is under development; new temporary-scene checks are present but live approval and execution are pending. See [production validation checklist](docs/VALIDATION.md).

The workflow in `.github/workflows` runs all offline suites on Windows, macOS and Linux. They cover the portable code, not Cinema 4D itself.

## License
No public license has been selected. Private development source, not affiliated with or endorsed by Maxon. Code and icons are original.
