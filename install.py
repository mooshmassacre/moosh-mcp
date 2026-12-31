"""Install the standalone plugin into a Cinema 4D preferences directory (macOS and Windows)."""
from pathlib import Path
import argparse, json, os, shutil, sys, time
ROOT = Path(__file__).resolve().parent
def preferences_root():
    if os.name=="nt":return Path(os.environ.get("APPDATA",Path.home()/"AppData/Roaming"))/"Maxon"
    return Path.home()/"Library/Preferences/Maxon"
def find_preferences(root):
    """Cinema 4D 2027 preference folders. _p and _x belong to helper processes, not to the app."""
    if not root.is_dir():return []
    return sorted(d for d in root.iterdir() if "2027" in d.name and (d/"prefs").is_dir() and not d.name.endswith(("_p","_x","_w","_c")))
def install(prefs):
    dest=prefs/"plugins/Moosh MCP"
    legacy=prefs/"plugins/MooshMCPBridge"
    if dest.exists() or legacy.exists():
        backup_root=prefs/"Moosh MCP backups"
        backup_root.mkdir(exist_ok=True)
        stamp=time.strftime("%Y%m%d-%H%M%S")
        if dest.exists():
            backup=backup_root/(stamp+"-current")
            shutil.copytree(dest,backup)
            print("Backup:",backup)
        if legacy.exists():
            backup=backup_root/(stamp+"-legacy")
            shutil.move(str(legacy),str(backup))
            print("Previous plugin preserved:",backup)
    dest.mkdir(parents=True,exist_ok=True)
    src=ROOT/"plugin/Moosh MCP"
    for item in ("moosh_bridge.pyp","tools.json"):shutil.copy2(src/item,dest/item)
    shutil.copytree(src/"res",dest/"res",dirs_exist_ok=True)
    # Lets the panel find this clone for updates.
    python=ROOT/(".venv/Scripts/python.exe" if os.name=="nt" else ".venv/bin/python")
    (dest/"source.json").write_text(json.dumps({"root":str(ROOT),"python":str(python if python.exists() else sys.executable),"prefs":str(prefs)}),encoding="utf-8")
    return dest
def main():
    # A redirected Windows console may be unable to print some folder names.
    if hasattr(sys.stdout,"reconfigure"):sys.stdout.reconfigure(errors="replace")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefs",type=Path,help="Cinema 4D preferences folder; found automatically when there is only one")
    a=parser.parse_args()
    if a.prefs:prefs=a.prefs.expanduser().resolve()
    else:
        found=find_preferences(preferences_root())
        if len(found)!=1:parser.error("Pass --prefs. Found: "+(", ".join(map(str,found)) or "no Cinema 4D 2027 preferences folder"))
        prefs=found[0]
    if not prefs.is_dir() or not (prefs/"prefs").is_dir():
        parser.error("Select the actual C4D preferences folder, not the application folder")
    print("Installed:",install(prefs))
    print("Restart Cinema 4D, then open Extensions > Moosh MCP: Panel.")
if __name__=="__main__":main()
