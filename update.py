"""Find, test and install tagged versions of Moosh MCP from this clone's own git remote.

update.py check                      only looks, changes no files of the clone
update.py apply VERSION --commit ID  installs exactly the version that was shown by check
update.py rollback                   returns to the version before the last update
"""
from pathlib import Path
import argparse, json, os, re, shutil, subprocess, sys, tempfile
ROOT=Path(__file__).resolve().parent
STATE=Path.home()/".moosh-c4d-mcp"/"update.json"
BRANCH="main"
REFS="refs/moosh-update/"   # own namespace: the user's tags are never moved
TAG=re.compile(r"v(\d+)\.(\d+)\.(\d+)")
FILES=("server.py","plugin/Moosh MCP/moosh_bridge.pyp")
class Refused(RuntimeError):
    """Nothing was updated; the message says why."""

def run(command,cwd,timeout):
    # Cinema 4D's own Python settings must not leak into git or the adapter's Python.
    env={k:v for k,v in os.environ.items() if k not in ("PYTHONHOME","PYTHONPATH","GIT_DIR","GIT_WORK_TREE","GIT_INDEX_FILE")}
    env.update(GIT_TERMINAL_PROMPT="0",GCM_INTERACTIVE="never",PYTHONIOENCODING="utf-8")
    try:return subprocess.run([str(c) for c in command],cwd=str(cwd),env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=timeout,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    except subprocess.TimeoutExpired:raise Refused(f"{Path(str(command[0])).name} did not answer within {timeout} s") from None
    except FileNotFoundError:raise Refused(f"{command[0]} was not found") from None
def git(*args,cwd=None,timeout=60):
    r=run([shutil.which("git") or "git",*args],cwd or ROOT,timeout)
    if r.returncode:raise Refused(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip()
def number(text):
    m=TAG.fullmatch(text if text.startswith("v") else "v"+text)
    return tuple(map(int,m.groups())) if m else None
def version(root):
    found={re.search(r'^VERSION="(.+)"',(root/f).read_text(encoding="utf-8"),re.M).group(1) for f in FILES}
    if len(found)!=1:raise Refused("Adapter and plugin versions differ")
    return found.pop()
def is_ancestor(old,new):return run([shutil.which("git") or "git","merge-base","--is-ancestor",old,new],ROOT,30).returncode==0
def blocked(target=None):
    """Why this clone must not be changed, or None."""
    branch=git("rev-parse","--abbrev-ref","HEAD")
    if branch!=BRANCH:return f"The clone is on branch {branch}, not {BRANCH}"
    if git("status","--porcelain","--untracked-files=no"):return "The clone has changes that are not committed"
    if target and not is_ancestor("HEAD",target):return f"Local {BRANCH} has commits that are not part of this version"

def check():
    if not (ROOT/".git").exists():raise Refused("Updates need a git clone of the project")
    git("fetch","--quiet","--no-tags","--prune","origin",f"+refs/tags/v*:{REFS}v*")
    now=version(ROOT)
    names=[n for n in git("for-each-ref","--format=%(refname)",REFS).splitlines() if number(n[len(REFS):])]
    newest=max(names,key=lambda n:number(n[len(REFS):]),default=None)
    if newest is None or number(newest[len(REFS):])<=number(now):return {"current":now,"latest":now,"available":False}
    commit=git("rev-parse",newest+"^{commit}")
    notes=git("log","--no-merges","--format=%s","-n","20",f"HEAD..{commit}").splitlines()
    return {"current":now,"latest":newest[len(REFS)+1:],"available":True,"commit":commit,"notes":notes,"blocked":blocked(commit)}

def requirements(root):
    r=run([sys.executable,"-m","pip","install","--quiet","--disable-pip-version-check","-r",root/"requirements.lock.txt"],root,300)
    if r.returncode:raise Refused("Installing the required packages failed: "+r.stderr.strip()[-400:])
def same_requirements(a,b):return (a/"requirements.lock.txt").read_bytes()==(b/"requirements.lock.txt").read_bytes()
def install(prefs):
    r=run([sys.executable,ROOT/"install.py",*(["--prefs",prefs] if prefs else [])],ROOT,120)
    if r.returncode:raise Refused("Installing the plugin failed: "+(r.stderr or r.stdout).strip()[-400:])
def tested(root):
    for test in ("tests/test_catalog.py","tests/test_bridge.py"):
        r=run([sys.executable,root/test],root,240)
        if r.returncode:raise Refused(f"The new version failed {test}; nothing was updated. "+(r.stderr or r.stdout).strip()[-400:])

def apply(wanted,commit,prefs=None):
    found=check()
    if not found["available"]:raise Refused("Already up to date")
    if (found["latest"],found["commit"])!=(wanted,commit):raise Refused("The available version changed since it was shown; check again")
    if found["blocked"]:raise Refused(found["blocked"])
    old=git("rev-parse","HEAD");packages=False
    with tempfile.TemporaryDirectory(prefix="moosh-mcp-update-") as folder:
        trial=Path(folder).resolve()/"trial"
        git("worktree","add","--quiet","--detach",str(trial),commit)
        try:
            if version(trial)!=wanted:raise Refused(f"Tag v{wanted} contains version {version(trial)}")
            if not same_requirements(ROOT,trial):packages=True;requirements(trial)
            tested(trial)
        except BaseException:
            if packages:requirements(ROOT)
            raise
        finally:git("worktree","remove","--force",str(trial))
    git("merge","--quiet","--ff-only",commit)
    try:install(prefs)
    except BaseException:
        git("reset","--quiet","--keep",old)
        if packages:requirements(ROOT)
        raise
    STATE.parent.mkdir(mode=0o700,exist_ok=True)
    STATE.write_text(json.dumps({"root":str(ROOT),"previous":old,"previous_version":found["current"],"updated":commit}),encoding="utf-8")
    return {"updated":True,"from":found["current"],"to":wanted}

def rollback(prefs=None):
    try:last=json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError,ValueError):raise Refused("There is no update to undo") from None
    if last.get("root")!=str(ROOT) or git("rev-parse","HEAD")!=last["updated"]:raise Refused("The clone changed since the last update; undo it with git")
    if blocked():raise Refused(blocked())
    lock=(ROOT/"requirements.lock.txt").read_bytes()
    git("reset","--quiet","--keep",last["previous"])
    if lock!=(ROOT/"requirements.lock.txt").read_bytes():requirements(ROOT)
    install(prefs);STATE.unlink()
    return {"updated":True,"from":None,"to":version(ROOT)}

def main():
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action",choices=("check","apply","rollback"));parser.add_argument("version",nargs="?")
    parser.add_argument("--commit");parser.add_argument("--prefs")
    a=parser.parse_args()
    if a.action=="apply" and not (a.version and a.commit):parser.error("apply needs VERSION and --commit as shown by check")
    try:result=check() if a.action=="check" else rollback(a.prefs) if a.action=="rollback" else apply(a.version,a.commit,a.prefs)
    except Refused as e:print(json.dumps({"error":str(e)}));return 1
    print(json.dumps(result));return 0
if __name__=="__main__":sys.exit(main())
