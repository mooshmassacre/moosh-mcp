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
    dest=prefs/"plugins/MooshMCPBridge"
    if dest.exists():
        backup=prefs/"MooshMCPBridge-backups"/time.strftime("%Y%m%d-%H%M%S")
        backup.parent.mkdir(exist_ok=True)
        shutil.copytree(dest,backup)
        print("Backup:",backup)
    dest.mkdir(parents=True,exist_ok=True)
    src=ROOT/"plugin/MooshMCPBridge"
    for item in ("moosh_bridge.pyp","tools.json"):shutil.copy2(src/item,dest/item)
    shutil.copytree(src/"res",dest/"res",dirs_exist_ok=True)
    print("Installed:",dest)
    print("Restart Cinema 4D, then Extensions → MooshMCPBridge → Start (Read Only).")
if __name__=="__main__":main()
