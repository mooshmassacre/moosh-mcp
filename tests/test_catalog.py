"""Run without Cinema 4D; verifies the portable registry and source syntax."""
import json, ast, re, subprocess, sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
text=lambda f:(root/f).read_text(encoding="utf-8")
before=(text("plugin/Moosh MCP/tools.json"),text("coverage.json"))
subprocess.run([sys.executable,str(root/"build_catalog.py")],check=True,stdout=subprocess.DEVNULL)
assert before==(text("plugin/Moosh MCP/tools.json"),text("coverage.json")),"tools.json is stale: run build_catalog.py"
catalog=json.loads(before[0]);coverage=json.loads(before[1])
names=[x["name"] for x in catalog]
assert len(names)==len(set(names))==84
assert set(coverage["original_inventory"]) <= set(names)
assert not coverage["pending"]
sources={f:text(f) for f in ["build_catalog.py","install.py","server.py","update.py","plugin/Moosh MCP/moosh_bridge.pyp"]}
trees={f:ast.parse(s,filename=f) for f,s in sources.items()}
plugin=sources["plugin/Moosh MCP/moosh_bridge.pyp"]
constants={n.targets[0].id:n.value for n in trees["plugin/Moosh MCP/moosh_bridge.pyp"].body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name)}
kinds=next(t for t in catalog if t["name"]=="create_entity")["inputSchema"]["properties"]["kind"]["enum"]
assert set(kinds)==set(ast.literal_eval(constants["KINDS"]))|{"material","tag","shader","video_post"},"create_entity kinds differ between catalog and plugin"
assert ast.literal_eval(constants["BATCH_EDITS"])<={t["name"] for t in catalog if t["write"]}
unhandled=[n for n in names if len(re.findall(f'"{n}"',plugin))==0]
assert not unhandled,f"No handler for {unhandled}"
versions=[re.search(r'^VERSION="(.+)"',sources[f],re.M).group(1) for f in ("server.py","plugin/Moosh MCP/moosh_bridge.pyp")]
assert versions[0]==versions[1],"Adapter and plugin versions differ"
print("Catalog and syntax OK:",len(names),"tools")
