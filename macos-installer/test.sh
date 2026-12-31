#!/bin/bash
set -euo pipefail
APP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
PAYLOAD="$APP/Contents/Resources/Payload"
PY="$PAYLOAD/python/bin/python3"
BACKEND="$PAYLOAD/installer_backend.py"
# The fixture reads the packaged release version instead of assuming a specific tag.
VERSION="$("$PY" -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["moosh_version"])' "$PAYLOAD/runtime-info.json")"
FIX="$(mktemp -d /tmp/moosh-installer-test.XXXXXX)"
echo "Fixture: $FIX"
touch "$FIX/.moosh-fixture"
P="$FIX/Preferences/Maxon Cinema 4D 2027_TEST"
P2="$FIX/Preferences/Maxon Cinema 4D 2027_CUSTOM"
Q="$FIX/Custom Plugins"
mkdir -p "$FIX/Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents" "$P/prefs" "$P/plugins/Moosh MCP" "$P2/prefs" "$FIX/Preferences/Maxon Cinema 4D 2027_TEST_m/prefs" "$FIX/Preferences/Maxon Cinema 4D 2026_OLD/prefs" "$Q/Moosh MCP"
printf 'VERSION="0.7.0"\n' > "$P/plugins/Moosh MCP/moosh_bridge.pyp"
printf 'VERSION="0.6.0"\n' > "$Q/Moosh MCP/moosh_bridge.pyp"
"$PY" -I -B - "$FIX" <<'PY'
import plistlib, pathlib, sys
path=pathlib.Path(sys.argv[1])/"Applications/Maxon Cinema 4D 2027/Cinema 4D.app/Contents/Info.plist"
path.write_bytes(plistlib.dumps({"CFBundleIdentifier":"net.maxon.cinema4d","CFBundleShortVersionString":"2027.1.1"}))
PY
"$PY" -I -B "$BACKEND" discover --fixture-root "$FIX" > "$FIX/discover.json"
"$PY" -I -B "$BACKEND" plan --fixture-root "$FIX" --prefs "$P" > "$FIX/plan.json"
test ! -e "$FIX/Support"
test ! -e "$P/Moosh MCP backups"
"$PY" -I -B "$BACKEND" install --fixture-root "$FIX" --prefs "$P" > "$FIX/install.json"
if "$PY" -I -B "$BACKEND" plan --fixture-root "$FIX" --prefs "$P" --plugins "$Q" --manual; then
  echo "Duplicate installation erroneously allowed"; exit 1
fi
"$PY" -I -B "$BACKEND" install --fixture-root "$FIX" --prefs "$P2" --plugins "$Q" --manual > "$FIX/custom.json"
"$PY" -I -B - "$FIX" <<'PY'
import pathlib,sys,json,subprocess,asyncio
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
r=pathlib.Path(sys.argv[1]).resolve()
d=json.loads((r/'discover.json').read_text());assert len(d['targets'])==3
assert sum(x['supported'] for x in d['targets'])==2
assert not any(x['prefs'].endswith('_m') for x in d['targets'])
for name,old in [('install.json','0.7.0'),('custom.json','0.6.0')]:
 j=json.loads((r/name).read_text());dest=pathlib.Path(j['destination'])
 source=json.loads((dest/'source.json').read_text());root=pathlib.Path(j['root'])
 assert pathlib.Path(source['python']).is_file() and root.is_relative_to(r)
 assert (dest/'LICENSE').is_file() and (root/'python/lib/python3.13/LICENSE.txt').is_file()
 assert (root/'python/LICENSES/python-build-standalone/LICENSE').is_file()
 info=json.loads((root/'runtime-info.json').read_text());assert ('VERSION='+json.dumps(info['moosh_version'])) in (dest/'moosh_bridge.pyp').read_text();assert (root/'restart.py').is_file();assert j['starts_in_edit_mode'] and not j['full_python_default'] and not j['persistent_python_default'];assert j['opens_closed_on_tool_call']
 assert f'VERSION="{old}"' in j['backup_messages'] or any(f'VERSION="{old}"' in p.read_text() for p in r.rglob('moosh_bridge.pyp') if 'Moosh MCP backups' in p.parts)
 p=subprocess.run([source['python'],'-I','-B','-c',"from mcp.server import Server; import importlib.metadata as m; print(m.version('mcp'))"],capture_output=True,text=True,check=True)
 assert p.stdout.strip()==info['mcp_version']
 if name=='custom.json':
  assert pathlib.Path(source['plugins']) == dest.parent
  assert not (pathlib.Path(source['prefs'])/'plugins'/'Moosh MCP').exists()
 if name=="install.json":
  home=r/"isolated-home";home.mkdir()
  async def handshake():
   params=StdioServerParameters(command=source["python"],args=[str(root/"server.py")],env={"HOME":str(home),"PYTHONDONTWRITEBYTECODE":"1","PYTHONNOUSERSITE":"1"})
   async with stdio_client(params) as (reader,writer):
    async with ClientSession(reader,writer) as session:
     initialized=await session.initialize(); tools=await session.list_tools()
     assert initialized.serverInfo.version==info["moosh_version"]
     assert len(tools.tools)==info["tool_count"]
     assert {"force_restart_cinema4d","create_fur","create_studio"} <= {tool.name for tool in tools.tools}
     # No tool calls here: ordinary calls can open C4D.
     print(f"Installed fixture MCP handshake {initialized.serverInfo.version}: {len(tools.tools)} tools; no calls made")
  asyncio.run(handshake())
 print(name,"OK")
 print("Standalone dependency/runtime and upgrade backup OK")
PY
if [[ "${2:-}" == "--ui" ]]; then
  UI_FIX="$(mktemp -d /tmp/moosh-installer-ui-test.XXXXXX)"
  touch "$UI_FIX/.moosh-fixture"
  ditto "$FIX/Applications" "$UI_FIX/Applications"
  mkdir -p "$UI_FIX/Preferences/Maxon Cinema 4D 2027_TEST/prefs"
  "$APP/Contents/MacOS/Moosh MCP Installer" --smoke-ui "$UI_FIX"
  echo "UI fixture: $UI_FIX"
fi
echo "All fixture tests passed (no real installation)."
