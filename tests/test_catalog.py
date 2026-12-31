"""Run without Cinema 4D; verifies the portable registry and source syntax."""
import json, ast
from pathlib import Path
root=Path(__file__).resolve().parents[1]
catalog=json.loads((root/"plugin/MooshMCPBridge/tools.json").read_text())
coverage=json.loads((root/"coverage.json").read_text())
names=[x["name"] for x in catalog]
assert len(names)==len(set(names))==69
assert set(coverage["original_inventory"]) <= set(names)
assert not coverage["pending"]
for file in ["build_catalog.py","install.py","server.py","plugin/MooshMCPBridge/moosh_bridge.pyp"]:
    ast.parse((root/file).read_text(),filename=file)
print("Catalog and syntax OK: 68 reference tools plus status")
