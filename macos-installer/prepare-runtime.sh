#!/bin/bash
# Build-time network downloads only. End-user installation never downloads dependencies.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[[ "$(uname -m)" == arm64 ]] || { echo "Apple Silicon only"; exit 1; }
BUILD="$ROOT/.build"
[[ ! -e "$BUILD/runtime/python" ]] || { echo "Runtime already exists; preserve it or move it first."; exit 1; }
mkdir -p "$BUILD/download" "$BUILD/runtime"
url='https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-aarch64-apple-darwin-install_only_stripped.tar.gz'
sha='d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8'
curl --fail --location --retry 2 -o "$BUILD/download/python.tar.gz" "$url"
echo "$sha  $BUILD/download/python.tar.gz" | shasum -a 256 -c
tar xzf "$BUILD/download/python.tar.gz" -C "$BUILD/runtime"
RT="$BUILD/runtime/python"
"$RT/bin/python3" -m pip install --no-input --no-compile --disable-pip-version-check -r requirements.lock.txt
mkdir -p "$RT/LICENSES/python-build-standalone"
# Fetch upstream notices from the exact pinned release, not the mutable main branch.
"$RT/bin/python3" -B - "$RT/LICENSES/python-build-standalone" <<'PY'
from pathlib import Path
import json,sys,urllib.request
dest=Path(sys.argv[1])
url="https://api.github.com/repos/astral-sh/python-build-standalone/contents?ref=20261215"
req=urllib.request.Request(url,headers={"Accept":"application/vnd.github+json"})
with urllib.request.urlopen(req,timeout=30) as r:entries=json.load(r)
for item in entries:
    name=item["name"]
    if name=="LICENSE" or name.startswith(("LICENSE.","NOTICE")):
        with urllib.request.urlopen(item["download_url"],timeout=30) as r:(dest/name).write_bytes(r.read())
assert (dest/"LICENSE").is_file()
PY
"$RT/bin/python3" -I -B -c 'from mcp.server import Server; import importlib.metadata as m; assert m.version("mcp")=="1.30.0"'
