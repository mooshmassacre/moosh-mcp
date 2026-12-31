# Moosh MCP 0.7.0
Independent MCP bridge for Cinema 4D 2027: a Python plugin inside Cinema 4D and a small stdio adapter built on the official MCP Python SDK. It does not modify the built-in Maxon MCP or licensing. The Maxon tool inventory served as a functional roadmap; no Maxon code is included.

## Install
macOS (tested with Cinema 4D 2027.1.1 on Apple Silicon):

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
Open **Extensions > Moosh MCP > Moosh MCP: Panel**. It starts and stops the bridge, sets the access level, and shows connected clients, jobs with progress, and recent activity with errors. The single menu commands remain available.

| Access level | Allows |
|---|---|
| Read only (default) | Inspecting scenes, materials, textures and jobs |
| Edit scene | Editing, saving copies and rendering; Cinema 4D asks for confirmation |
| Edit scene + full Python | Also running Python with the rights of Cinema 4D; a second confirmation |

Access falls back to read only whenever the bridge starts.

## Main tools
There are 80 tools; `plugin/Moosh MCP/tools.json` lists them all.

- **See the result:** `render_preview_image` and `capture_viewport` return the image. `get_render_image` shows a frame of any render started by the bridge. `capture_viewport` is a hardware-preview render, not a copy of the screen.
- **Create:** `create_entity` covers primitives, splines, text, generators, deformers, MoGraph cloners and effectors, volumes, lights, cameras and Redshift objects. `type_id` creates any other installed object type.
- **Edit parameters:** search with `get_entity_description`, write with `set_parameters` using names such as `PRIM_CUBE_LEN`. The result contains the values read back.
- **Materials:** `assign_material`, `apply_node_material_graph` (Standard and Redshift, with port values, textures and wires) and `inspect_material`.
- **Animate:** `animate_parameter` keys any numeric, switch, vector or color parameter, with named easings or cubic-bezier numbers and looping before and after the keys.
- **Model:** `send_modeling_command` subdivides, extrudes, insets, bevels, mirrors, splits, welds and cleans meshes, on everything or on a selection made with `set_mesh_selection`.
- **Import and export:** `merge_scene_file` and `export_scene` handle fbx, obj, abc, usda, usdc, usdz, gltf, glb and stl; import also reads c4d and usd. Export never overwrites a file.
- **Render:** `start_render` writes png, exr, tif or jpg; `start_queued_render` also writes mp4. `passes` adds depth, normals, cryptomatte (Redshift) and others as layered or separate 32-bit EXR files.
- **Several edits at once:** `apply_edits` runs up to 50 edits as one undo step. Later edits can use earlier results (`"$0.id"`). If one fails, all are rolled back. Node graph edits are not part of batches.
- **Large scenes:** start with `get_scene_summary`, then filter and page `list_entities`. `list_textures` finds missing files.

## Jobs
Every call has a request ID and never runs twice under the same one. After a timeout the adapter asks what happened instead of sending the call again; `get_request_status` and `list_jobs` do the same by hand. The record lasts for one bridge session and about 300 edits.

Inside scripts call `progress(0.5, "message")` in long loops. It reports progress and is where `cancel_python_job` or Esc can stop the script. A script that never calls it cannot be interrupted.

Renders use a snapshot of the scene and never touch queue entries they did not create. If the scene uses relative texture paths, the snapshot is stored beside the scene as `.moosh-mcp-*.c4d` and deleted when the render ends.

## Updates
The panel shows when a newer version tag (`v1.2.3`) exists in the git remote this clone came from, and lists what changed. It looks when the panel first opens and then once a day; clear **Check daily** to look only on demand. Nothing is installed without your click and confirmation.

An update first runs the offline tests of the new version in a temporary folder. Only if they pass does it move `main` forward and install the plugin, with a backup. Then restart Cinema 4D and reconnect the MCP client. The clone must be on `main` without uncommitted changes; otherwise the panel says so and changes nothing. Git uses the login already set up on your computer.

```sh
.venv/bin/python update.py check
.venv/bin/python update.py rollback   # return to the version before the last update
```

To publish a version, set `VERSION` in `server.py` and `moosh_bridge.pyp`, merge into `main` and push a matching tag. MCP clients have no tool to update the bridge.

## Limits
- Undoing a modeling command replaces the object, so look up its ID again afterwards.
- USD files are imported through a temporary scene, because Cinema 4D 2027.1.1 crashes when USD is imported again after an earlier USD import was removed.
- Octane materials are read through their parameters and shader tree. This was written without an Octane installation and is untested.
- Legacy XPresso-based Redshift materials are recognised, but their wires are not listed.
- Python generators, effectors, fields and tags cannot be created or edited by the typed tools.
- Plugin IDs are private development IDs; register official ones before redistribution.

## Security
The bridge listens only on 127.0.0.1:5577, uses a new token per session in a private file, and rejects unauthenticated or browser requests. Full Python is not a sandbox: enable it only for a client you trust. The bridge itself uses the network only to look for updates in your git remote and, when you confirm one, to download it and any changed Python packages; it sends no scene data. Your MCP client receives whatever the tools return, including preview images.

## Tests
```sh
.venv/bin/python tests/test_catalog.py   # catalog, versions and syntax
.venv/bin/python tests/test_bridge.py    # bridge, HTTP, adapter and updater with a simulated c4d module
.venv/bin/python tests/smoke.py          # live, with the bridge running; read-only
```

**Moosh MCP: Self Test (Temporary Scene)** runs inside Cinema 4D with the bridge stopped. It creates every object kind and checks edits, rollback, materials, animation, modeling, every file format and small renders in a temporary scene. It writes `self-test.json` and `self-test-render.json` to `~/.moosh-c4d-mcp`. Version 0.7.0 passed all 336 checks and 8 renders on macOS.

The workflow in `.github/workflows` runs the first two tests on Windows, macOS and Linux. They cover the portable code, not Cinema 4D itself.

## License
No public license has been selected. Private development source, not affiliated with or endorsed by Maxon. Code and icons are original.
