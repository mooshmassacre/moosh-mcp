"""Install the standalone plugin into a selected Cinema 4D preferences directory."""
from pathlib import Path
import argparse, shutil, time
ROOT = Path(__file__).resolve().parent
def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefs",required=True,type=Path,help="Cinema 4D Open Preferences Folder path")
    a=parser.parse_args()
    prefs=a.prefs.expanduser().resolve()
    if not prefs.is_dir() or not (prefs/"prefs").is_dir():
        parser.error("Select the actual C4D preferences folder, not the application folder")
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
    print("Installed:",dest)
    print("Restart Cinema 4D, then Extensions → Moosh MCP → Start (Read Only).")
if __name__=="__main__":main()
