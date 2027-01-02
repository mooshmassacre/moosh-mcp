# Roadmap

Moosh MCP should let you direct a scene, not only edit its parameters: describe a look, a light or a movement, see the result, and correct it. It stays local, undoable and built on the public Cinema 4D SDK.

This is a direction, not a promise of dates. Much of it comes from real work: modeling product shots, building the DropletForge plugin, and rendering with Redshift and Octane on macOS and Windows.

- **[x]** is published.
- **Next version** is built and tested, but not published yet.
- **Prototype first** depends on something that has not been proven; it is built only if a small test works.

## 1. Next up

What can make you trust a wrong result, or lose hours of rendering, comes first.

- [ ] **Know which code is running:** `ping` names the build of the adapter and of the bridge, and an adapter older than its files on disk asks you to reconnect.
- [ ] **No silent size limit:** `render_preview_image` accepts up to 8192 pixels but returns at most 1024 without saying so.
- [ ] **Long renders you can leave alone:** measure one frame and estimate the total time, skip finished frames after a stop, and keep the computer awake.
- [ ] **Check every frame:** find a wrong size, an all-black picture or an object that came out empty, and render only those frames again.
- [ ] **Octane that stops drawing:** when it starts to return black pictures, restart Cinema 4D with the project kept and go on with the missing frames.
- [ ] **Projects back after a forced restart:** open the saved projects again, as the normal restart does.

## 2. Foundations for creative work

Small tools that most of the ideas below need.

- [x] **Color you can trust:** accept hex and sRGB colors, convert them for the renderer, and read or set the view transform (ACES or neutral).
- [x] **Draft and clay renders:** one quality setting for Redshift (samples, denoise, global illumination), and a gray mode that shows only the form.
- [x] **Edit many at once:** change several materials, lights or parameters by name in one undo step.
- [x] **Fur and studio:** plush fur with excluded areas, a balanced studio, smoothing, selection by shape and aiming.
- [ ] **Test bench** (next version): what makes a scene or a Scene Nodes graph slow, and edits tried on a copy, compared with pictures and numbers.
- [ ] **Plugin cycle** (next version): notice outdated plugins, restart with the projects reopened, run a plugin's commands after permission.
- [ ] **Questions on the screen** (next version): read and answer the dialogs that hold Cinema 4D; risky answers stay with the person.
- [ ] **Building helpers:** a plate with holes, a tube along a path, a lathe profile, SVG import with holes, text on a curved surface, child order and local position on creation, smooth shading on new primitives, and name suggestions for unknown parameters.

## 3. Scene Nodes

Found while building the DropletForge plugin.

- [ ] **Read and edit graphs:** nodes, ports, values and wires, as already possible for node materials and XPresso.
- [ ] **Find nodes:** search the assets with their ports, types and defaults, and see how a ready-made one is wired inside.
- [ ] **Controls in one call:** expose a port with its folder, unit, limits and help.
- [ ] **Templates:** keep a finished graph and copy it, which is far faster than connecting nodes one by one.
- [ ] **Clear errors:** check a graph before it runs, and name the node that failed or returned nothing.
- [ ] **Data for a graph:** hand over a table of numbers without a hidden helper object.
- [ ] **Small test scenes without a window,** away from the open project.
- [ ] **Particles at a glance:** groups, modifiers, conditions and counts per frame in one readable summary.

## 4. Look and light

- [ ] **Light director:** place softboxes and strips by intent ("a highlight along the left edge") by calculating where the surface reflects them.
- [ ] **Material recipes:** brushed metal, glass, neon, plastic and image textures, ready to use; save your own beside them.
- [ ] **The same look in Octane:** set up a project in one call (render settings, a kernel that shows caustics, a view that does not change the colors twice), with materials checked against Redshift.

## 5. Motion

- [ ] **Motion by intent:** loops with a seamless cycle, a delay per object and named moods, checked for jumps and collisions.
- [ ] **Fast motion preview:** a short viewport video to judge timing before a final render.

## 6. Production

- [ ] **Final quality steps:** the same frame with two settings, with time and difference side by side.
- [ ] **Project for another computer:** scene, textures, caches and plugins in one folder, with paths that work on macOS and Windows and a list of what is missing.
- [ ] **Render on another computer** (prototype first): send a project, watch it and bring the result back.
- [ ] **Comparison videos:** frames become videos with a name on each version, alone and side by side.
- [ ] **Scene review:** find missing textures, intersecting objects, lights without effect and heavy geometry, and offer each fix as an undoable edit.
- [ ] **Variations at scale:** one scene and a table of colors, texts and formats (16:9, 9:16, 1:1) become named versions, ready to render.
- [ ] **Visual history:** a thumbnail for each step, with a way back to it from the panel. Stored copies stay local and have a size limit.

## 7. Bigger ideas

- [ ] **From reference to scene** (prototype first): estimate the camera from a picture, block out the volumes, render, compare and refine for a set number of rounds. Needs the light, material and preview tools above.
- [ ] **Style memory** (prototype first): keep your lighting, palette, layer names and render settings as a local style that can be read, edited and applied to new scenes.
- [ ] **Bridge to other programs** (prototype first): hand a scene to After Effects or Premiere Pro with its camera, passes and markers.

## Alongside: reliability and installation

### Frozen programs and questions

- [ ] **Recovery of a frozen render** (next version): the adapter restarts Cinema 4D by itself and keeps unsaved changes. Tried live with the Physical renderer on macOS and with Octane on Windows.
- [ ] Say in the answer that a permission window is waiting on the screen.
- [ ] Show that the recovery is counting down, and when a renderer without progress gave its last sign of life.
- [ ] Force a really frozen Cinema 4D to restart on macOS (tried live on Windows).
- [ ] Answer a real question with `answer_dialog` on Windows (reading one works there; on macOS both work), and one on another macOS desktop.
- [ ] Try the takeover of the native Maxon MCP live, with the AI features on (offline tests pass).

### Renderers

- [ ] **Octane on Windows** (next version): pictures checked with an RTX 4090, with a warning for washed-out colors.
- [ ] Find out why Octane returns black pictures after several renders in one session.
- [ ] Try the Live Viewer of Octane and its PMC kernel.
- [ ] Compare Redshift and Standard on Windows, with materials and asset previews.
- [ ] Expand renderer-aware material editing and graph inspection using verified SDK IDs.

### Installation and updates

- [ ] One command that updates an installation with a backup, checks the files and says what to restart.
- [ ] Ship the macOS installer after end-to-end testing, including standard and custom plugin paths. Add a signed/notarized distribution build when signing infrastructure is available.
- [ ] One-step Windows installation that also registers the clients; investigate Intel macOS support where necessary.
- [ ] Investigate a signed standalone update channel that does not require a Git checkout.

### Tests and large scenes

- [ ] Complete the temporary-scene self-tests inside Cinema 4D 2027 on Apple Silicon.
- [ ] Run the whole test suite side by side on every system, with results in a file: Cinema 4D's Python on Windows returns no useful exit code.
- [ ] Test cancellation, timeouts, recovery, rollback and client reconnect under real workload and large scenes.
- [ ] Improve large-scene responses, paging and batch edits without weakening undo/rollback guarantees.
- [ ] Improve job diagnostics, render progress, log export and safe recovery without disrupting manual renders.
- [ ] Improve material/asset preview creation, dependency checks, duplicate detection and local catalog publishing.
- [ ] Add focused integration examples for animation, motion design, CGI and studio pipelines.

## Research — SDK-dependent

- [ ] Investigate a native SDK companion for exact editor framebuffer capture, overlays and Picture Viewer history. Public Python SDK approximation remains clearly labeled.
- [ ] Explore semantic asset search and additional graph spaces only when supported by documented APIs.
- [ ] Validate custom plugin-path discovery from the active Cinema 4D runtime, including multiple configured search directories.
- [ ] Register official plugin IDs ahead of public redistribution.

## Release gates

Every released change should have offline regression coverage, clearly stated native validation status, stable user data and rollback behavior, and an owner-controlled release. Keep full Python and persistent Python-bearing nodes behind explicit local authorization; never broaden access silently.
