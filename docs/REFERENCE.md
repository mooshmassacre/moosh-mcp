# Moosh MCP — technical reference

Return to the [README](../README.md) for installation and a quick overview.

## Use
Open **Extensions > Moosh MCP > Moosh MCP: Panel**. It starts and stops the bridge, sets the access level, and shows connected clients, jobs with progress, and recent activity with errors. The single menu commands remain available. Click **⧉ Copy log** beneath Activity to copy the complete retained activity log to the local clipboard. The button briefly confirms the copy. Job and activity status words use green for successful outcomes, red for errors/cancellations, and amber for active/pending work, matching the light or dark C4D theme.

| Access level | Allows |
|---|---|
| Read only | Inspecting scenes, materials, textures and jobs |
| Edit scene (default) | Editing, saving copies and rendering |
| Edit scene + full Python | Also running Python with the rights of Cinema 4D; Cinema 4D asks for confirmation |

The bridge starts together with Cinema 4D; clear **Start with Cinema 4D** in the panel to start it by hand. It starts with scene edits on and full Python off, so any connected client can change the open scene. To prevent that, set the access level to read only in the panel; turning edits back on asks for confirmation. A restart of the bridge returns to the default. The **Tool profile** narrows the advertised tools and is enforced by the bridge. Changing profiles revokes edit and console permission; reconnect MCP clients to refresh their tool list.

The panel can install, copy, or remove the Moosh MCP configuration for Codex, Claude Code and Claude Desktop. Installation/removal requires local approval and backs up the client's previous configuration. The copied configuration has no session token.

**Allow Python-bearing scene nodes** is a separate, session-only local approval available only with All tools, Edit scene and Full Python enabled. These Python tags/generators can persist in the saved C4D file and execute when the scene is evaluated or reopened. Disabling access does not delete code already saved. OSL/COFFEE and script-capable graph nodes remain excluded from typed graph operations.

## Main tools
There are 93 tools; `plugin/Moosh MCP/tools.json` lists them all.

- **See the result:** `render_preview_image` and `capture_viewport` return an image. `capture_viewport(view="editor")` uses a detached snapshot of the active editor camera and provides viewport metadata, but cannot capture raw UI overlays. `get_render_image` returns a frame of a bridge-owned job.
- **Create:** `create_entity` covers primitives, splines, text, generators, deformers, MoGraph, volumes, lights and cameras; use type IDs or symbols for installed object, material, tag, shader or video-post plugins. Read and write local/global transforms and sample keyed transforms; select objects, tags and materials and reorder hierarchy.
- **Edit parameters:** search with `get_entity_description`, write with `set_parameters` using names such as `PRIM_CUBE_LEN`. The result contains the values read back.
- **Materials:** `assign_material`, `inspect_material`, `apply_node_material_graph` (create or edit existing Standard/Redshift graphs, connect/disconnect/modify/remove nodes), renderer-neutral `set_material_surface` (reports unsupported or connected properties), and XPresso graph creation and editing with `apply_xpresso_graph` and `list_xpresso_operators`. Octane is inspected/edited through verified typed parameters, not guessed node IDs.
- **Animate:** `animate_parameter` keys any numeric, switch, vector or color parameter, with named easings or cubic-bezier numbers and looping before and after the keys.
- **Model:** `send_modeling_command` subdivides, extrudes, insets, bevels, mirrors, splits and welds meshes, exposes optimize options and copies spline segments. `get_mesh` reads spline geometry and unique edges; `set_mesh` supports explicitly confirmed topology edits (refuses indexed tags to protect their data).
- **Smooth and select by shape:** `send_modeling_command` with `relax` evens out bumps without shrinking the form. `set_mesh_selection` takes `where` instead of indices: `inside` a closed object, `sphere`, `box` or `facing` a direction, combined and optionally inverted, in world space.
- **Aim:** `set_transform` and `create_entity` accept `look_at`, a world point or an object, to turn a camera or light.
- **Fur:** `create_fur` puts Redshift fur on an object in proportion to its size, in the styles `short`, `plush` and `long`. No fur grows under the objects in `exclude`, such as eyes and muzzle. `color` makes a plush material with slight variation between strands. With `exclude`, `selected_only` or a source that is not an editable mesh, the fur grows on a hidden copy of the surface; run it again after changing the shape.
- **Studio:** `create_studio` adds a seamless backdrop, four area lights and a framed camera around the subject. It needs Redshift. The exposure is the same for a ring and for a building; `exposure` changes it in stops.
- **Argument mistakes:** the answer lists every unknown and missing field and names the one that was probably meant.
- **Import and export:** `merge_scene_file` and `export_scene` handle fbx, obj, abc, usda, usdc, usdz, gltf, glb and stl; import also reads c4d and usd. Export never overwrites a file.
- **Render:** `get_renderer_capabilities` reports actual installed renderer registrations and IDs. `start_render` writes png, exr, tif or jpg; `start_queued_render` also writes mp4. `passes` supports Standard/Redshift passes. `get_render_status` now observes manual queue entries without stopping or modifying them; optional bounded output-file inspection estimates what has appeared on disk. `to_picture_viewer=true` can display a completed bridge-owned still when rendering is idle.
- **Assets:** `search_assets` filters by type, categories and keywords with lexical metadata ranking; semantic requests report when semantic search is unavailable. `insert_asset` returns inserted handles. `publish_asset` writes a fresh user-created asset only to the local user-preferences repository after an explicit local confirmation, with no overwrite.
- **Takes and settings:** select cameras, bind render-data presets, update uniquely named takes, override described parameters, and choose a validated installed renderer ID.
- **Render size:** changing width or height also updates the film aspect, so the viewport frame matches the render. A size written directly with `set_parameters` leaves `RDATA_FILMASPECT` as it is. For a scene made before this, set its width and height once more.
- **Several edits at once:** `apply_edits` runs up to 50 edits as one undo step. Later edits can use earlier results (`"$0.id"`). If one fails, all are rolled back, node materials included. Document timeline/settings, editor activation and file writes are not part of batches. RenderData activation must be disabled inside a batch.
- **Many entities in one edit:** `for_each` runs an edit on every match and fills in its ID: `{"name":"set_parameters","for_each":{"name":"Card *"},"arguments":{"values":{...}}}`. `name` is the whole name and `*` stands for any text; `kind` is `objects` (default), `tags`, `materials` or `layers`; `type_id` and `ids` narrow it further. No match is an error, so a typo is noticed.
- **A picture with the edits:** `apply_edits` with `preview` set to `viewport`, `draft`, `clay` or `render` returns the image in the same answer. If the picture fails, the answer says that the edits were applied.
- **Texture color space and UV channel:** `tex0/colorspace` takes `raw`, `srgb`, `auto` or the name of a color space, `tspace_id` the name of a UVW tag. An unknown name is not reported by Redshift.
- **Short port names:** node ports are listed and accepted without the asset ID in front, such as `base_color` or `tex0/path`. Full IDs still work, and `space` also accepts `redshift` and `standard`.
- **Large scenes:** start with `get_scene_summary`, then filter and page `list_entities`. `list_textures` finds missing files.

## Saving
`save_document` works like Save in Cinema 4D: without `path` it saves to the project's own `.c4d` file; with `path` the project is saved to that new file and stays open as that file. `copy=true` only writes a copy. No other existing file is ever overwritten. If the project moves to another folder, `relative_textures` lists textures that stay behind. A saved project can then be closed with `close_document`.

## Colors
Cinema 4D stores colors in the render space of the project (ACEScg by default), so the numbers of a web color are not the numbers to write. Every color input accepts:
- `"#RRGGBB"`: an sRGB color, converted for you. Use it for surfaces and lights. ACES still softens it on screen; `set_document_settings(view_transform="neutral")` shows it unchanged.
- `"screen:#RRGGBB"`: for emission only. The value is chosen so that the color appears exactly like this after the view transform.
- `[r,g,b]`: raw render-space numbers, as before.

`get_document_settings` reports the render space, the display and the available view transforms. Changing the view transform is not covered by undo. Checked with Redshift and Standard: `#FF5A1F` renders as 255, 90, 31 with the neutral view, and with `screen:` under ACES.

## Draft and clay
`render_preview_image`, `start_render`, `start_queued_render` and `render_to_file_blocking` accept:
- `quality="draft"`: Redshift only. Fewer samples plus denoising; automatic sampling is off, because it ignores the limits. On a scene of metal cards a frame took 4.5 instead of 20 seconds with nearly the same picture; fine texture gets softer.
- `clay=true`: one gray material and a neutral light from the camera side, to judge form. It always uses Redshift and replaces the scene's lights.

Both change only the snapshot that is rendered, never the scene, and can be combined.

## Test bench
`measure_scene` and `test_on_copy` work on a snapshot in a second Cinema 4D without a window (`c4dpy`, part of the installation). The open project is never changed, and unsaved work is included. The snapshot is private and deleted afterwards. Expect some 10 to 40 seconds, most of it for starting; one runs at a time, so they do not spoil each other's times.

- **`measure_scene`** reports the time per frame, points and polygons, and how many frames each object was recalculated in. `saves_ms_when_off` is how much faster a frame gets without the object, including whatever depends on it, so the values do not add up. `unchanged_frame_ms` is the cost when nothing moves.
- **`measure_scene(graph=<object ID>)`** measures a Scene Nodes object: each geometry stage with its time (`ms`, including the stages below it), its own share (`own_ms`) and whether it follows the time. Nodes that compute numbers are counted in the stage that uses them. Small differences are noise.
- **`test_on_copy`** runs edits as in `apply_edits`, or opens another trusted scene with `against`, and returns numbers and two pictures, before and after. `look="shape"` (default) shows gray forms without materials, because the fast preview without a window draws Redshift materials black; use `draft` or `render` for materials.

Times do not include drawing the viewport, so playback in the open Cinema 4D is somewhat slower. Simulations that need every frame from the start are only right when the range begins there. Installed plugins are loaded in the second Cinema 4D too, the versions that are on disk. If the copy does not show the geometry that the open project shows, the call stops instead of reporting wrong times.

## Working on plugins
- **`list_documents`** tells which projects have unsaved changes and where they are stored.
- **`get_plugin_status`** compares the code files of installed plugins with those present when Cinema 4D started. The same file copied again is not a change. After *Reload Python Plugins* it still reports the change, because modules imported by a plugin may be the old ones.
- **`restart_cinema4d`** asks you first, then about each project with unsaved changes. Cinema 4D closes, opens again and loads the saved projects; the note for that is used once and expires after ten minutes. Restarting after a Moosh MCP update does the same. Projects that were never saved cannot be reopened and are named in the answer.
- **`run_plugin_command`** runs a menu command of an installed plugin without full Python. You are asked once per plugin; the permission ends when Cinema 4D closes or the bridge stops. Commands of Cinema 4D itself and of Moosh MCP are refused. `list_plugins(type="command")` lists what is available.

## Jobs
Every call has a request ID and never runs twice under the same one. After a timeout the adapter asks what happened instead of sending the call again; `get_request_status` and `list_jobs` do the same by hand. The record lasts for one bridge session and about 300 edits.

Inside scripts call `progress(0.5, "message")` in long loops. It reports progress and is where `cancel_python_job` or Esc can stop the script. A script that never calls it cannot be interrupted.

Renders use a snapshot of the scene and never touch queue entries they did not create. If the scene uses relative texture paths, the snapshot is stored beside the scene as `.moosh-mcp-*.c4d` and deleted when the render ends.

## If Cinema 4D is closed
A tool call opens it and waits up to 50 seconds for the bridge, then runs once. It picks the installed Cinema 4D that has the plugin. If Cinema 4D needs longer, the call reports that it did not run. Questions about a render, script or request of the last session do not open it, and neither does an idle client. If Cinema 4D is open but the bridge is off, the person must press Start. It works on macOS and Windows; Windows has not been tried live.

## If a question holds Cinema 4D
While Cinema 4D shows a question, such as "Save changes before quitting?", it answers nothing else. `list_dialogs` reads the question and its buttons, and `answer_dialog` presses one. Both run in the MCP adapter, so they also work when the bridge is silent. A call that gets stuck behind a question says so after about five seconds instead of waiting, and `force_restart_cinema4d` refuses, because Cinema 4D is not frozen.

- Cancel, or the only button of a message, can be pressed at once. For every other button the client must ask you first and say that you chose it.
- A button is pressed only if the question is still the one that was read.
- Questions of Moosh MCP itself (edit access, Full Python, restart, update) can only be answered by you, on the screen.
- Questions of the system, such as access to the Desktop folder, belong to the system and are not listed. You answer them on the screen.

On macOS the program that runs your MCP client needs **System Settings > Privacy & Security > Accessibility**; without it the tools say so. Windows uses UI Automation and has not been tried live. Windows that Cinema 4D or a plugin draws itself may show no buttons; then only you can answer.

## If Cinema 4D stops responding
`force_restart_cinema4d` runs in the MCP adapter, so it works while Cinema 4D and the plugin are frozen. It waits about 45 seconds and refuses if Cinema 4D answers in that time. Then a system dialog outside Cinema 4D asks you to keep waiting or force the restart. **Unsaved changes are lost**; without an answer, nothing is closed. Afterwards it opens Cinema 4D again and waits for the bridge. If the bridge was stopped, the tool cannot tell whether Cinema 4D is frozen and closes nothing. It works on macOS and Windows; Windows has not been tried live.

**Frozen renders (Octane, Redshift or any other engine).** While a render of the bridge runs, every project with unsaved changes is copied about once a minute into the private folder of the bridge, and the adapter of each connected client looks every ten seconds whether Cinema 4D still answers. If it does not, writes no new frame and the system confirms that it hangs, the adapter closes it and opens the projects again from those copies, without a question. That happens after five minutes, or after fifteen while the program still uses the processor, because a heavy scene can need minutes before its render starts. A render that still runs a minute after `stop_render` counts as frozen too. The projects keep their name and folder and count as unsaved; the render is not repeated. If Cinema 4D only waits for an answer, or its state cannot be read (on macOS the client needs the Accessibility permission for that), nothing is closed. At least one MCP client must be open. Switch it off in the panel with **Restart by itself when a render freezes**. Copies are kept for a week. Tried live on macOS with a suspended Cinema 4D during a Physical render; not yet on Windows or with Octane.

**Maxon's own MCP server.** When the bridge starts it switches off the native server of Cinema 4D (Preferences > MCP > Allow MCP Server) and removes the native entry from Codex, Claude Code and Claude Desktop where Moosh MCP is registered, with a backup of each file. No file of Maxon is changed. To use the native server again, switch it on after Moosh MCP has started. It is not loaded at all while the AI features of Cinema 4D are off. Only tested offline so far.

## Updates
The panel shows when a newer version tag (`v1.2.3`) exists in the git remote this clone came from, and lists what changed. It looks when the panel first opens and then once a day; clear **Check daily** to look only on demand. Nothing is installed without your click and confirmation.

An update first checks out the exact version and runs all offline tests using a separate candidate Python environment, leaving the current environment unchanged. Only if they pass does it move `main` forward and atomically install the plugin, with backups and a rollback record. New client sessions use the tested runtime. The existing environment is preserved; the first migration from 0.7.0 uses the old updater unless installed manually. The panel then asks whether to restart Cinema 4D now. If you say yes, it asks for each project with unsaved changes whether to save it; cancelling any of these questions, or a save that fails, stops the restart. If you say no, the new version is used the next time you open Cinema 4D. Reconnect the MCP client afterwards. The clone must be on `main` without uncommitted changes; otherwise the panel says so and changes nothing. Git uses the login already set up on your computer.

```sh
.venv/bin/python update.py check
.venv/bin/python update.py rollback   # return to the version before the last update
```

To publish a version, set `VERSION` in `server.py` and `moosh_bridge.pyp`, merge into `main` and push a matching tag. MCP clients have no tool to update the bridge.

## Limits
- IDs stay valid after an undo or a refused edit. If one is reported as gone or changed, list the entities again.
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
.venv/bin/python tests/smoke.py          # live, with the bridge running; reads only
```

**Moosh MCP: Self Test (Temporary Scene)** runs inside Cinema 4D with the bridge stopped. It creates every object kind and checks edits, rollback, materials, animation, modeling, every file format and small renders in a temporary scene. It writes `self-test.json` and `self-test-render.json` to `~/.moosh-c4d-mcp`. Version 0.7.0 passed all 336 checks and 8 renders on macOS. Version 0.8.0 passed all 10 offline suites and was connected to Cinema 4D 2027.1.1 on Apple Silicon for read-only smoke checks. Version 0.12.2 passed all 20 offline suites; the full live self-test remains pending. See [production validation checklist](VALIDATION.md).

The workflow in `.github/workflows` runs all offline suites on Windows, macOS and Linux. They cover the portable code, not Cinema 4D itself.
