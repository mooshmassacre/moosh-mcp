# Roadmap

Moosh MCP should let you direct a scene, not only edit its parameters: describe a look, a light or a movement, see the result, and correct it. It stays local, undoable and built on the public Cinema 4D SDK.

This is a direction, not a promise of dates. Items marked **prototype first** depend on something that has not been proven yet; they are built only if a small test works.

## 1. Foundations for creative work

Small tools that most of the ideas below need.

- [x] **Color you can trust:** accept hex and sRGB colors, convert them for the renderer, and read or set the view transform (ACES or neutral).
- [x] **Draft and clay renders:** one quality setting for Redshift (samples, denoise, global illumination), and a gray mode that shows only the form.
- [x] **Edit many at once:** change several materials, lights or parameters by name in one undo step.
- [x] **Fur and studio:** plush fur with excluded areas, a balanced studio, smoothing, selection by shape and aiming.
- [x] **Test bench:** what makes a scene or a Scene Nodes graph slow, and edits tried on a copy, compared with pictures and numbers.
- [x] **Plugin cycle:** notice outdated plugins, restart with the projects reopened, run a plugin's commands after permission.
- [ ] **Building helpers:** a plate with holes, a tube along a path, a lathe profile, SVG import with holes, text on a curved surface, child order and local position on creation, and name suggestions for unknown parameters.

## 2. Look and light

- [ ] **Light director:** place softboxes and strips by intent ("a highlight along the left edge") by calculating where the surface reflects them.
- [ ] **Material recipes:** brushed metal, glass, neon, plastic and image textures, ready to use; save your own beside them.

## 3. Motion

- [ ] **Motion by intent:** loops with a seamless cycle, a delay per object and named moods, checked for jumps and collisions.
- [ ] **Fast motion preview:** a short viewport video to judge timing before a final render.

## 4. Production

- [ ] **Smart rendering:** estimate the time before a sequence starts, suggest faster settings with a visual comparison, find broken frames and render only those again.
- [ ] **Scene review:** find missing textures, intersecting objects, lights without effect and heavy geometry, and offer each fix as an undoable edit.
- [ ] **Variations at scale:** one scene and a table of colors, texts and formats (16:9, 9:16, 1:1) become named versions, ready to render.
- [ ] **Visual history:** a thumbnail for each step, with a way back to it from the panel. Stored copies stay local and have a size limit.

## 5. Bigger ideas

- [ ] **From reference to scene** (prototype first): estimate the camera from a picture, block out the volumes, render, compare and refine for a set number of rounds. Needs the light, material and preview tools above.
- [ ] **Style memory** (prototype first): keep your lighting, palette, layer names and render settings as a local style that can be read, edited and applied to new scenes.
- [ ] **Bridge to other programs** (prototype first): hand a scene to After Effects or Premiere Pro with its camera, passes and markers.

## Alongside: reliability and installation

- [ ] Complete the temporary-scene self-tests inside Cinema 4D 2027 on Apple Silicon.
- [ ] Validate Windows with NVIDIA GPU and Octane; compare Redshift and Standard render behavior, materials, and asset previews.
- [ ] Test cancellation, timeouts, recovery, rollback and client reconnect under real workload and large scenes.
- [ ] Ship the macOS installer after end-to-end testing, including standard and custom plugin paths. Add a signed/notarized distribution build when signing infrastructure is available.
- [ ] Build and test Windows packaging; investigate Intel macOS support where necessary.
- [ ] Investigate a signed standalone update channel that does not require a Git checkout.
- [ ] Answer a real question of Cinema 4D with `answer_dialog` on Windows (works on macOS with the question before quitting).
- [ ] Try the recovery of a frozen render with Octane on Windows (works live on macOS).
- [ ] Try the takeover of the native Maxon MCP live, with the AI features on (offline tests pass).
- [ ] Force a really frozen Cinema 4D to restart on macOS and Windows; try opening a closed one on Windows (macOS works).
- [ ] Expand renderer-aware material editing and graph inspection using verified SDK IDs.
- [ ] Improve material/asset preview creation, dependency checks, duplicate detection and local catalog publishing.
- [ ] Improve job diagnostics, render progress, log export and safe recovery without disrupting manual renders.
- [ ] Improve large-scene responses, paging and batch edits without weakening undo/rollback guarantees.
- [ ] Add focused integration examples for animation, motion design, CGI and studio pipelines.

## Research — SDK-dependent

- [ ] Investigate a native SDK companion for exact editor framebuffer capture, overlays and Picture Viewer history. Public Python SDK approximation remains clearly labeled.
- [ ] Explore semantic asset search and additional graph spaces only when supported by documented APIs.
- [ ] Validate custom plugin-path discovery from the active Cinema 4D runtime, including multiple configured search directories.
- [ ] Register official plugin IDs ahead of public redistribution.

## Release gates

Every released change should have offline regression coverage, clearly stated native validation status, stable user data and rollback behavior, and an owner-controlled release. Keep full Python and persistent Python-bearing nodes behind explicit local authorization; never broaden access silently.
