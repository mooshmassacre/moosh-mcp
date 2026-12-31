# macOS native installer

**Moosh MCP 0.12.2 — Apple Silicon (arm64), macOS 13 or newer.** The bridge payload is pinned to published tag v0.12.2, commit `90377ea449ddc2865c7a933589fcf4a0d1725544`. Cinema 4D 2027 is the validated application version; older preferences are listed for information only. This build is not universal/Intel.

The 86-tool payload includes Create Fur and Create Studio, and viewport captures report the current frame and camera immediately after edits.

## Install

1. Extract the ZIP and open **Moosh MCP Installer.app**.
2. Select one Cinema 4D 2027 preferences folder. If needed, find the actual folder in Cinema 4D via Preferences → Open Preferences Folder, then choose it. For an additional search path, configure it in Cinema 4D Preferences → Plugins first, then choose **Custom plugins…**. Do not install Moosh MCP into multiple search directories for the same profile.
3. Save and close Cinema 4D yourself; press Refresh. Installation checks that Cinema 4D is closed again immediately before copying anything into its plugin search directory.
4. Click Install and confirm the destination. The installer stages the new files, preserves the existing plugin in a unique backup directory outside plugin search paths, and installs just Moosh MCP. It requires no administrator rights and downloads nothing.
5. Open Cinema 4D yourself. Open Extensions → Moosh MCP → Panel to configure Codex or Claude, if desired. The installer does not change any client configuration, start or restart Cinema 4D. The published 0.12.2 plugin automatically starts Moosh MCP in scene-edit mode when Cinema 4D next opens; Full Python and persistent Python remain disabled until approved locally. After a compatible client is connected, an ordinary tool call can also open Cinema 4D if it is closed; status/history-only calls do not open it. The forced-restart tool requires a separate on-screen decision. The installer itself never invokes these tools.

If an existing matching Git checkout is discovered from installed plugin metadata, the installer can preserve its source and Python launcher; the private updater continues to use the user's existing Git credentials. It never reads or includes those credentials. A changed/dirty checkout may still have updates blocked until the user resolves its Git state. A new standalone installation keeps its independent runtime in `~/Library/Application Support/Moosh MCP/releases/`. It has no Git clone, so use a new installer ZIP for future versions. The plugin's Git updater refuses safely in that standalone case. Do not add random credentials or copy a private checkout into a distributable installer.

### Recovery

For standalone installations with no git checkout, the previous plugin is preserved in the `Moosh MCP backups` directory next to the selected plugin search path (or in the Cinema 4D preferences folder for the default plugins path). To restore a previous plugin, first close Cinema 4D. Keep the new plugin as a backup outside all plugin search paths, then restore the chosen prior folder into the original search path with its original plugin folder name. The installer does not automatically delete or restore any backup. Matching Git checkouts retain their existing transactional updater/rollback commands.

### Detection

The installer reads the actual main app bundle metadata, finds per-user preferences, excludes helper-process profiles, and uses authenticated local Moosh MCP ping plus native macOS LaunchServices/NSWorkspace application detection. Older bridge responses identify the active Cinema 4D version but not its exact preferences path; no false claim of verified active path is made. If several destinations exist, choose the appropriate one rather than automatically installing everywhere. An official read-only Script Manager diagnostic to display the active preference path is:
```python
import c4d
print(c4d.storage.GeGetC4DPath(c4d.C4D_PATH_PREFS))
```
This does not modify preferences. The complete list of arbitrary additional module paths is not inferred or guessed. See Maxon's [2027 preferences documentation](https://help.maxon.net/c4d/2027/en-us/Content/html/5244.html), [plugin paths](https://help.maxon.net/c4d/2026/en-us/Content/html/PREFSPLUGINS-PREFSPLUGINS.html), and [Python storage API](https://developers.maxon.net/docs/py/2027_0_0/modules/c4d.storage/index.html).

### Upgrade from an earlier installer version

The installer preserves each standalone adapter release and backs up the old plugin. It does not edit Codex/Claude settings. If a client was pointed at an earlier standalone folder (such as 0.8 or 0.9), reconnect it to the new 0.12.2 adapter: remove only the old Moosh MCP entry using that client's own configuration UI or the old release's client configuration helper, then choose **Install** or **Copy config** in the new Cinema 4D panel. Back up the previous client configuration first. The panel intentionally refuses to overwrite a same-named entry belonging to another path. Do not remove the previous release until any clients that need it have been migrated. Exact matching Git checkouts can retain their existing stable client path.

## Build

This installer uses Swift/AppKit, a relocatable CPython 3.13.18 runtime, and pinned MCP Python SDK dependencies. Build on an Apple Silicon Mac with Xcode Command Line Tools available:

```sh
./macos-installer/prepare-runtime.sh   # build-time download of Python and dependencies, verifies upstream SHA-256
./macos-installer/build.sh            # produces .build/Moosh MCP Installer.app
```

The metadata in `runtime-info.json` is the single build version/commit/tool-count/lock-checksum source. To build later releases, populate the source payload from that published tag, update the metadata fields, and run `MOOSH_VERSION=X.Y.Z MOOSH_COMMIT=<full-commit> ./macos-installer/build.sh` (the optional arguments assert the chosen release). The build verifies bridge versions, catalog size, lock checksum and every installed package pin. The prepare step is only for a build workstation; installations use bundled offline dependencies. Preserve all upstream licenses and notices in the runtime and original wheel metadata. The local build has an ad-hoc signature; a public release should be signed with a legitimate Developer ID certificate and notarized. No signature or notarization credentials are included.

Package with the native archive utility:
```sh
ditto -c -k --sequesterRsrc --keepParent ".build/Moosh MCP Installer.app" ".build/Moosh-MCP-Installer-0.12.2-macOS-arm64.zip"
```

## Verification

```sh
./macos-installer/test.sh ".build/Moosh MCP Installer.app"
```

The fixture test creates only a marked disposable temporary directory below /tmp, checks supported/unsupported profiles, dry-runs, installs and upgrades only in the fixture, confirms backups and independent runtime relocation, and refuses duplicate plugin search paths. Add `--ui` to exercise native window initialization and the discovery-to-plan path in the fixture, without clicking Install or modifying real preferences. It requires access to the macOS window server. No actual C4D restart/install is part of these tests.
