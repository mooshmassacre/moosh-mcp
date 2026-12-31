# Production validation checklist

Offline and live tests are separate gates. Registration of a renderer alone is not proof of a valid render license, GPU compatibility, or correct pixels.

## Version and distribution
- [ ] All portable tests pass using `tests/run_offline.py`.
- [ ] GitHub Actions succeeds on macOS, Windows and Linux after the approved push.
- [ ] Install the tested copy with the owner's approval and preserve the previous plugin.
- [ ] Reload the Python plugins only after work is saved and the owner approves the reload.
- [ ] Run temporary-scene self-test while the bridge is stopped; inspect every result and render report. Do not run while another render is active.
- [ ] Start the bridge, check that the panel shows edits on and full Python off, set it to read only, reconnect a client and run `tests/smoke.py`.
- [ ] With the owner's manual approval in C4D, test scene editing and console separately. Confirm both reset when the app closes.

## Feature cases
- Materials: create a Standard and Redshift node material; update an existing graph without replacing the material; preserve unedited nodes; read values back; undo; render small preview. Test unsupported/absent ports explicitly.
- XPresso: build a graph driving a test object's transform, inspect connections, update a node and undo; reject unsupported or Python-bearing nodes.
- Viewport: compare camera and viewport metadata against the visible editor; if exact screenshot capture is unavailable, return a clear approximation label rather than claiming a UI image. Check that a capture larger than 1024 keeps its proportions and shows no labels, grid or light outlines.
- Rendering: start a small owned render and check progress, output and ETA; monitor a manual queue without modifying it. Ensure unrelated renders are never stopped or removed.
- Assets: search by type/name/category/keyword, inspect identifiers, insert only trusted assets; publication only to the agreed local database and with explicit local approval.
- Scene: create tags, shaders, objects; choose and sample transforms; edit topology, spline segments and selection; bind Take to RenderData and camera, switch Take, validate override and undo.
- Updater: trial dependencies installed only in isolated environment, bad release refused; preserve previous installation on failure; client configuration changes back up originals and require owner approval.
- Automatic start: open Cinema 4D and run a read without clicking Start; clear the checkbox, reopen and confirm that the bridge stays off.
- Restart after an update: answer No and keep working; answer Yes with a saved, a changed and a never-saved project open; cancel one save question. No unsaved project may be lost.
- Batches: change several node materials and objects in one `apply_edits` whose last edit fails; everything must be as before. Then without the failure; one Undo must restore everything.
- Fur and studio: `create_fur` on a mesh with `exclude`, then `create_studio`; one Undo each must restore the scene. Render a gray sphere of size 10 and 1000 in the studio; the pixels must be equal.
- Render size: set 960 x 960 on a new scene; the viewport frame must be square and show what the render shows, also with a vertical camera fit. One Undo must restore size and film aspect.
- Viewport details: change the render size or move the active camera and call `capture_viewport` with `view=editor` at once; `safe_frame` and `editor_camera_matrix` must already show the new state, and be the same a second later.
- Saving: save a new project, edit it, save again without a path and close it; Cinema 4D must not ask about unsaved changes, and the file must hold the last edit. Undo after a save must count as unsaved.
- Color: give a plane an emission of `screen:#FF5A1F`; the rendered pixel must be 255, 90, 31 under ACES, and the same for `#FF5A1F` with the neutral view.
- Draft and clay: render the same frame with `quality=draft` and with `clay=true`; the scene's lights and render settings must be unchanged.
- Opening: close Cinema 4D and call a tool; it must open once and answer. Repeat with two clients at the same time. Test on macOS and Windows.
- Forced restart: with a throwaway project, freeze Cinema 4D (a long script without `progress`), choose Keep Waiting, then Force Restart. A responding Cinema 4D must be refused. Test on macOS and Windows.
- Renderer: run on the Mac and a supported Windows machine with Standard, Redshift and Octane where actually installed. Verify real output files and engine attribution. Absent or ambiguous engine registration is NOT TESTED, not PASS.

## Automated test evidence
Record app version, operating system, renderer registration, pass/fail/skip counts, and reproduction details in the release notes. Never copy session tokens, user-specific paths or private scene data into the repository.
