# Roadmap

Moosh MCP prioritizes production reliability, a transparent local bridge and the public Cinema 4D SDK. This is a direction of travel rather than a promise of release dates.

## Near term — reliability and installation

- [ ] Complete 0.8.x temporary-scene self-tests inside Cinema 4D 2027 on Apple Silicon.
- [ ] Validate Windows with NVIDIA GPU and Octane; compare Redshift and Standard render behavior, materials, and asset previews.
- [ ] Test cancellation, timeouts, recovery, rollback and client reconnect under real workload and large scenes.
- [ ] Ship the macOS installer after end-to-end testing, including standard and custom plugin paths. Add a signed/notarized distribution build when signing infrastructure is available.
- [ ] Build and test Windows packaging; investigate Intel macOS support where necessary.
- [ ] Investigate a signed standalone update channel that does not require a Git checkout.

## Next — production tooling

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
