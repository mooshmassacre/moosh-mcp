"""Install the standalone plugin into a Cinema 4D preferences directory (macOS and Windows)."""
from pathlib import Path
import argparse, json, os, shutil, sys, time, uuid, tempfile
ROOT = Path(__file__).resolve().parent
def preferences_root():
    if os.name=="nt":return Path(os.environ.get("APPDATA",Path.home()/"AppData/Roaming"))/"Maxon"
    return Path.home()/"Library/Preferences/Maxon"
def find_preferences(root):
    """Cinema 4D 2027 preference folders. _p and _x belong to helper processes, not to the app."""
    if not root.is_dir():return []
    return sorted(d for d in root.iterdir() if "2027" in d.name and (d/"prefs").is_dir() and not d.name.endswith(("_p","_x","_w","_c","_m")))
def install(prefs):
    prefs=Path(prefs)
    plugins=prefs/"plugins";dest=plugins/"Moosh MCP";legacy=plugins/"MooshMCPBridge"
    if any(p.is_symlink() or (p.exists() and not p.is_dir()) for p in (plugins,dest,legacy)):raise RuntimeError("Unexpected plugin directory; nothing changed")
    src=ROOT/"plugin/Moosh MCP"
    # Stage everything outside the plugin search path. A failed copy leaves the installed plugin untouched.
    with tempfile.TemporaryDirectory(prefix="Moosh MCP install-",dir=prefs) as temp:
        temp=Path(temp);staged=temp/"candidate";staged.mkdir()
        for item in ("moosh_bridge.pyp","tools.json"):shutil.copy2(src/item,staged/item)
        shutil.copytree(src/"res",staged/"res")
        python=ROOT/(".venv/Scripts/python.exe" if os.name=="nt" else ".venv/bin/python")
        (staged/"source.json").write_text(json.dumps({"root":str(ROOT),"python":str(python if python.exists() else sys.executable),"prefs":str(prefs)}),encoding="utf-8")
        plugins.mkdir(exist_ok=True)
        # Backups are deliberately kept outside plugins and never overwritten.
        backup_root=prefs/"Moosh MCP backups";previous={}
        stamp=time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:8]
        try:
            for old,suffix in ((dest,"current"),(legacy,"legacy")):
                if old.exists():
                    backup_root.mkdir(exist_ok=True)
                    backup=backup_root/(stamp+"-"+suffix)
                    os.replace(old,backup);previous[old]=backup
                    print("Backup:",backup)
            os.replace(staged,dest)
        except BaseException:
            for old,backup in previous.items():
                if not old.exists():os.replace(backup,old)
            raise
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
