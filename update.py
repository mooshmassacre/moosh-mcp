"""Find, test and install tagged versions of Moosh MCP from this clone's own git remote.

update.py check                      only looks, changes no files of the clone
update.py apply VERSION --commit ID  installs exactly the version that was shown by check
update.py rollback                   returns to the version before the last update
"""
from pathlib import Path
import argparse, contextlib, hashlib, json, os, re, shutil, subprocess, sys, tempfile, uuid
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
    env={k:v for k,v in os.environ.items() if k not in ("PYTHONHOME","PYTHONPATH","GIT_DIR","GIT_WORK_TREE","GIT_INDEX_FILE","PIP_TARGET","PIP_PREFIX","PIP_ROOT","PIP_USER","VIRTUAL_ENV")}
    env.update(GIT_TERMINAL_PROMPT="0",GCM_INTERACTIVE="never",PYTHONIOENCODING="utf-8",PIP_CONFIG_FILE=os.devnull,PYTHONNOUSERSITE="1")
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
    git("fetch","--quiet","--no-tags","--prune","origin",f"+refs/tags/v*:{REFS}v*",f"+refs/heads/main:{REFS}main")
    now=version(ROOT)
    names=[n for n in git("for-each-ref","--format=%(refname)",REFS).splitlines() if number(n[len(REFS):])]
    newest=max(names,key=lambda n:number(n[len(REFS):]),default=None)
    if newest is None or number(newest[len(REFS):])<=number(now):return {"current":now,"latest":now,"available":False}
    commit=git("rev-parse",newest+"^{commit}")
    notes=git("log","--no-merges","--format=%s","-n","20",f"HEAD..{commit}").splitlines()
    reason=blocked(commit) or (None if is_ancestor(commit,REFS+"main") else "The tagged version is not on remote main")
    return {"current":now,"latest":newest[len(REFS)+1:],"available":True,"commit":commit,"notes":notes,"blocked":reason}

def runtime_root():
    key=hashlib.sha256(os.fsencode(str(ROOT.resolve()))).hexdigest()[:24]
    return STATE.parent/"runtimes"/key

def runtime_pointer():return runtime_root()/"active.json"
def python_in(folder):return folder/("Scripts/python.exe" if os.name=="nt" else "bin/python")
def runtime_state():
    p=runtime_pointer()
    return p.read_bytes() if p.exists() else None

def write_atomic(path,data):
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if data is None:
        path.unlink(missing_ok=True)
        return
    fd,tmp=tempfile.mkstemp(prefix=".moosh-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as f:f.write(data);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)

@contextlib.contextmanager
def update_lock():
    folder=runtime_root();folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock=folder/"updating.lock"
    try:fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    except FileExistsError:raise Refused("An updater is already active (or an interrupted update left updating.lock). Inspect the previous update before retrying.") from None
    try:
        with os.fdopen(fd,"w") as f:f.write(str(os.getpid()))
        yield
    finally:lock.unlink(missing_ok=True)

def isolated_runtime(trial,commit):
    """Create a stable, separate venv. It is never visible to active clients before success."""
    folder=runtime_root()/("env-"+commit[:12]+"-"+uuid.uuid4().hex[:8])
    try:
        r=run([sys.executable,"-m","venv",folder],trial,240)
        if r.returncode:raise Refused("Creating the isolated update runtime failed: "+r.stderr.strip()[-400:])
        python=python_in(folder)
        r=run([python,"-m","pip","install","--quiet","--disable-pip-version-check","-r",trial/"requirements.lock.txt"],trial,600)
        if r.returncode:raise Refused("Installing candidate packages in isolated runtime failed: "+r.stderr.strip()[-400:])
        return folder
    except BaseException:
        shutil.rmtree(folder,ignore_errors=True)
        raise

def tested(root,python):
    runner=root/"tests/run_offline.py"
    tests=("tests/run_offline.py",) if runner.is_file() else ("tests/test_catalog.py","tests/test_bridge.py")
    for test in tests:
        r=run([python,root/test],root,300)
        if r.returncode:raise Refused(f"The new version failed {test}; nothing was updated. "+(r.stderr or r.stdout).strip()[-400:])

def install(prefs):
    r=run([sys.executable,ROOT/"install.py",*(["--prefs",str(prefs)] if prefs else [])],ROOT,120)
    if r.returncode:raise Refused("Installing the plugin failed: "+(r.stderr or r.stdout).strip()[-400:])

def prefs_path(prefs):
    from install import find_preferences,preferences_root
    if prefs is None:
        found=find_preferences(preferences_root())
        if len(found)!=1:raise Refused("Select the exact Cinema 4D preferences folder with --prefs")
        prefs=found[0]
    path=Path(prefs).expanduser().resolve()
    if not (path/"prefs").is_dir():raise Refused("Select an actual Cinema 4D preferences folder")
    return path

PLUGIN_NAMES=("Moosh MCP","MooshMCPBridge")
def snapshot_plugin(prefs,folder):
    originals={}
    for name in PLUGIN_NAMES:
        src=prefs/"plugins"/name
        if not src.exists():continue
        if src.is_symlink() or not src.is_dir():raise Refused("Unexpected plugin path; nothing was changed")
        dst=folder/name;shutil.copytree(src,dst,symlinks=True);originals[name]=dst
    return originals
def restore_plugin(prefs,originals):
    """Restore exact installed bytes, not a guessed prior checkout."""
    for name in PLUGIN_NAMES:
        dest=prefs/"plugins"/name
        if dest.exists():
            if dest.is_symlink() or not dest.is_dir():raise Refused("Cannot restore unexpected plugin path")
            shutil.rmtree(dest)
        if name in originals:shutil.copytree(originals[name],dest,symlinks=True)

def restore_after_failure(old,prefs,originals,old_runtime,old_state,installation_attempted):
    errors=[]
    for label,fn in [
        ("git checkout",lambda:git("reset","--quiet","--keep",old)),
        ("installed plugin",lambda:restore_plugin(prefs,originals) if installation_attempted else None),
        ("runtime pointer",lambda:write_atomic(runtime_pointer(),old_runtime)),
        ("update record",lambda:write_atomic(STATE,old_state))]:
        try:fn()
        except Exception as exc:errors.append(f"{label}: {exc}")
    if errors:raise Refused("Automatic recovery was incomplete; inspect the preserved backups. "+"; ".join(errors))

def apply(wanted,commit,prefs=None):
    with update_lock():
        found=check()
        if not found["available"]:raise Refused("Already up to date")
        if (found["latest"],found["commit"])!=(wanted,commit):raise Refused("The available version changed since it was shown; check again")
        if found["blocked"]:raise Refused(found["blocked"])
        old=git("rev-parse","HEAD");folder=None
        prefs=prefs_path(prefs)
        old_runtime=runtime_state();old_state=STATE.read_bytes() if STATE.exists() else None
        # Preserve the exact installed plugin even if it did not match the checkout.
        with tempfile.TemporaryDirectory(prefix="moosh-mcp-update-") as temp:
            temporary=Path(temp).resolve();trial=temporary/"trial"
            git("worktree","add","--quiet","--detach",str(trial),commit)
            try:
                if version(trial)!=wanted:raise Refused(f"Tag v{wanted} contains version {version(trial)}")
                folder=isolated_runtime(trial,commit)
                tested(trial,python_in(folder))
            except BaseException:
                if folder:shutil.rmtree(folder,ignore_errors=True)
                raise
            finally:git("worktree","remove","--force",str(trial))
            if git("rev-parse","HEAD")!=old or blocked(commit):
                shutil.rmtree(folder,ignore_errors=True);raise Refused("The clone changed during testing; nothing was updated")
            try:originals=snapshot_plugin(prefs,temporary/"installed")
            except BaseException:
                shutil.rmtree(folder,ignore_errors=True);raise
            # Keep a previous generation on disk for offline rollback. No pip modifies the original venv.
            pending=json.dumps({"root":str(ROOT),"previous":old,"previous_version":found["current"],"updated":commit,
                                "previous_runtime":old_runtime.decode("utf-8") if old_runtime else None,
                                "runtime":folder.name,"prefs":str(prefs)},ensure_ascii=False).encode("utf-8")
            installed=False
            try:
                git("merge","--quiet","--ff-only",commit)
                installed=True;install(prefs)
                write_atomic(runtime_pointer(),json.dumps({"environment":folder.name}).encode("utf-8"))
                write_atomic(STATE,pending)
            except BaseException:
                try:restore_after_failure(old,prefs,originals,old_runtime,old_state,installed)
                finally:
                    if runtime_state()!=json.dumps({"environment":folder.name}).encode("utf-8"):shutil.rmtree(folder,ignore_errors=True)
                raise
        return {"updated":True,"from":found["current"],"to":wanted}

def rollback(prefs=None):
    with update_lock():
        try:old_state=STATE.read_bytes();last=json.loads(old_state.decode("utf-8"))
        except (OSError,ValueError):raise Refused("There is no update to undo") from None
        old=git("rev-parse","HEAD")
        if last.get("root")!=str(ROOT) or old!=last["updated"]:raise Refused("The clone changed since the last update; undo it with git")
        if blocked():raise Refused(blocked())
        prefs=prefs_path(prefs or last.get("prefs"))
        if last.get("prefs") and str(prefs)!=last["prefs"]:raise Refused("Rollback must target the same preferences folder")
        current_runtime=runtime_state();previous=last.get("previous_runtime")
        previous_runtime=previous.encode("utf-8") if previous is not None else None
        if previous_runtime:
            name=json.loads(previous_runtime)["environment"]
            if not python_in(runtime_root()/name).is_file():raise Refused("The prior isolated runtime is missing; no change made")
        with tempfile.TemporaryDirectory(prefix="moosh-mcp-rollback-") as temp:
            originals=snapshot_plugin(prefs,Path(temp))
            installed=False
            try:
                git("reset","--quiet","--keep",last["previous"])
                installed=True;install(prefs)
                write_atomic(runtime_pointer(),previous_runtime)
                write_atomic(STATE,None)
            except BaseException:
                restore_after_failure(old,prefs,originals,current_runtime,old_state,installed)
                raise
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
