"""Unprivileged macOS Installer backend. Discovery is read-only; installation is explicit."""
import argparse, contextlib, hashlib, io, json, os, plistlib, re, shutil, subprocess, sys, tempfile
from pathlib import Path
from xml.parsers.expat import ExpatError
from urllib.request import Request, ProxyHandler, build_opener

C4D_ID = "net.maxon.cinema4d"
PAYLOAD = Path(__file__).resolve().parent
if not (PAYLOAD/"server.py").is_file():PAYLOAD=PAYLOAD.parent
RELEASE_INFO=json.loads((PAYLOAD/"runtime-info.json").read_text(encoding="utf-8"))
VERSION=RELEASE_INFO["moosh_version"]
RELEASE_COMMIT=RELEASE_INFO["moosh_commit"]
MCP_VERSION=RELEASE_INFO["mcp_version"]
TOOL_COUNT=RELEASE_INFO["tool_count"]
SUPPORT = Path.home()/"Library/Application Support/Moosh MCP"
PREFERENCES = Path.home()/"Library/Preferences/Maxon"
DEFAULT_APPS = (Path("/Applications"), Path.home()/"Applications")
CORE_FILES = ("server.py", "client_config.py", "update.py", "restart.py", "requirements.lock.txt",
              "plugin/Moosh MCP/moosh_bridge.pyp", "plugin/Moosh MCP/tools.json")
ENV = {**{k:v for k,v in os.environ.items() if not k.startswith("PYTHON")},"PYTHONDONTWRITEBYTECODE":"1"}

class Refused(RuntimeError):pass

def load_plist(path):
    try:
        with path.open("rb") as f:return plistlib.load(f)
    except (OSError,ValueError,plistlib.InvalidFileException,ExpatError):return {}

def applications(roots):
    """Use official main application bundle identifier, not helper executable names."""
    result=[]
    for root in roots:
        candidates=[]
        if root.name.endswith(".app"):candidates=[root]
        elif root.is_dir():
            for item in sorted(root.iterdir()):
                if item.name.endswith(".app"):candidates.append(item)
                elif item.is_dir() and "cinema 4d" in item.name.lower():
                    candidates.extend(p for p in item.iterdir() if p.name.endswith(".app"))
        for app in candidates:
            metadata=load_plist(app/"Contents/Info.plist")
            if metadata.get("CFBundleIdentifier")!=C4D_ID:continue
            version=str(metadata.get("CFBundleShortVersionString") or "Unknown")
            result.append({"path":str(app.resolve()),"version":version,"supported":version.startswith("2027.") or version=="2027"})
    return list({a["path"]:a for a in result}.values())

def year_for(prefs):
    """Match C4D preference folder year, including user-custom folders with a known selected version."""
    m=re.search(r"(?:Cinema\s*4D\s*)?(20\d{2})",prefs.name,re.I)
    return m.group(1) if m else None

def preference_candidates(root):
    if not root.is_dir():return []
    return [p for p in sorted(root.iterdir()) if p.is_dir() and (p/"prefs").is_dir()
            and "cinema 4d" in p.name.lower() and not p.name.endswith(("_p","_x","_w","_c","_m"))]

def running_apps():
    # Native installer provides a read-only LaunchServices check, including a final recheck.
    binary=PAYLOAD.parent.parent/"MacOS/Moosh MCP Installer"
    if binary.is_file():
        try:
            r=subprocess.run([str(binary),"--check-running"],check=True,capture_output=True,text=True,timeout=8)
            values=json.loads(r.stdout)
            if isinstance(values,list) and all(isinstance(v,str) for v in values):return values
        except (OSError,ValueError,subprocess.SubprocessError):pass
    try:
        output=subprocess.run(["/bin/ps","-axww","-o","comm="],check=True,capture_output=True,text=True,timeout=5).stdout
    except (OSError,subprocess.SubprocessError):return ["unknown"]
    return [line.strip() for line in output.splitlines() if re.search(r"/Cinema 4D\.app/Contents/MacOS/Cinema 4D$",line.strip())]

def live_probe(connection=Path.home()/".moosh-c4d-mcp/connection.json"):
    """Only ping an authenticated local bridge. Never return, log or copy its token."""
    try:
        if connection.is_symlink() or connection.stat().st_uid!=os.getuid():return {}
        with connection.open("r",encoding="utf-8") as f:c=json.load(f)
        if c.get("host")!="127.0.0.1" or c.get("port")!=5577 or not isinstance(c.get("token"),str):return {}
        body=json.dumps({"name":"ping","arguments":{}}).encode()
        req=Request("http://127.0.0.1:5577/rpc",data=body,headers={"Authorization":"Bearer "+c["token"],"Content-Type":"application/json"})
        with build_opener(ProxyHandler({})).open(req,timeout=2) as response:
            result=json.loads(response.read(65536))
        r=result.get("result",{}) if result.get("ok") else {}
        # The current published ping proves an active version, not the active preference path.
        return {k:r[k] for k in ("cinema_version","bridge_version","preferences_path","plugins_path") if k in r}
    except (OSError,ValueError,TypeError,KeyError):return {}

def file_hash(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda:f.read(1<<20),b""):h.update(block)
    return h.hexdigest()

def installed_version(plugins):
    try:
        p=plugins/"Moosh MCP/moosh_bridge.pyp"
        if not p.is_file():return None
        with p.open(encoding="utf-8") as f:head=f.read(8192)
        m=re.search(r'^VERSION\s*=\s*"([^"]+)"',head,re.M)
        return m.group(1) if m else "Unknown"
    except OSError:return "Unknown"

def exact_checkout(prefs,plugins):
    """Reuse only an existing local checkout whose released bridge files match this payload."""
    if plugins!=prefs/"plugins":return None
    try:
        source=json.loads((plugins/"Moosh MCP/source.json").read_text(encoding="utf-8"))
        root=Path(source["root"]).resolve()
        # Retain a venv symlink path instead of resolving to the system interpreter.
        python=Path(source["python"]).absolute()
        if not (root/".git").exists() or not python.is_file() or not root.is_relative_to(Path.home().resolve()):return None
        files=(*CORE_FILES,*[str(p.relative_to(PAYLOAD)) for p in (PAYLOAD/"plugin/Moosh MCP/res").iterdir() if p.is_file()])
        if any(file_hash(root/f)!=file_hash(PAYLOAD/f) for f in files):return None
        # Existing Git clone must have a real worktree and a named origin. Only read names,
        # never Git credentials/remote URLs. Any unavailable Git falls back to offline payload.
        git=shutil.which("git")
        if not git:return None
        def git_check(*args):
            r=subprocess.run([git,"-C",str(root),*args],capture_output=True,text=True,timeout=5,env={**ENV,"GIT_TERMINAL_PROMPT":"0"})
            if r.returncode:raise ValueError("Not an available Git checkout")
            return r.stdout
        if git_check("rev-parse","--is-inside-work-tree").strip()!="true" or "origin" not in git_check("remote").splitlines():return None
        return {"root":str(root),"python":str(python)}
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):return None

def discovery(app_roots=DEFAULT_APPS,prefs_root=PREFERENCES,run_check=running_apps,probe=live_probe):
    apps=applications(app_roots);active=probe();running=run_check()
    candidates=[]
    live_year=str(active.get("cinema_version",""))[:4]
    live_prefs=active.get("preferences_path")
    live_plugins=active.get("plugins_path")
    for p in preference_candidates(prefs_root):
        prefs=p.resolve();year=year_for(prefs);plugins=prefs/"plugins"
        matching=[a for a in apps if year and a["version"].startswith(year)]
        verified=bool(live_prefs and isinstance(live_prefs,str) and Path(live_prefs).resolve()==prefs)
        supported=year=="2027" and bool(matching or verified)
        if verified and isinstance(live_plugins,str):plugins=Path(live_plugins).resolve()
        checkout=exact_checkout(prefs,plugins) if supported else None
        candidates.append({"prefs":str(prefs),"plugins":str(plugins),"year":year,"supported":supported,
            "version":matching[0]["version"] if len(matching)==1 else year,"active_verified":verified,
            "installed":installed_version(plugins),"checkout":bool(checkout),
            "label":f"Cinema 4D {year or '?'} — {prefs.name}"})
    # A future live bridge can return the exact custom preference path; older ones cannot.
    if live_prefs and isinstance(live_prefs,str):
        p=Path(live_prefs).resolve()
        if p.is_dir() and (p/"prefs").is_dir() and not any(c["prefs"]==str(p) for c in candidates):
            plugins=Path(live_plugins).resolve() if isinstance(live_plugins,str) else p/"plugins"
            candidates.append({"prefs":str(p),"plugins":str(plugins),"year":live_year,"version":live_year,
                "supported":live_year=="2027","active_verified":True,"installed":installed_version(plugins),
                "checkout":bool(exact_checkout(p,plugins)),"label":f"Cinema 4D {live_year} — verified active custom preferences"})
    return {"apps":apps,"targets":candidates,"cinema_running":bool(running or active),"live_version":active.get("cinema_version"),
            "verified_active_path":bool(any(c["active_verified"] for c in candidates)),"running_check_unknown":"unknown" in running}

def plan(prefs,plugins=None,*,app_roots=DEFAULT_APPS,prefs_root=PREFERENCES,run_check=running_apps,probe=live_probe,manual=False):
    p=Path(prefs).expanduser().resolve()
    if p.name=="plugins" and (p.parent/"prefs").is_dir():p=p.parent
    if not p.is_dir() or not (p/"prefs").is_dir():raise Refused("Choose Cinema 4D's actual preferences folder (Preferences → Open Preferences Folder), not the application.")
    year=year_for(p)
    if year and year!="2027":raise Refused(f"Moosh MCP {VERSION} is validated only for Cinema 4D 2027.")
    d=discovery(app_roots,prefs_root,run_check,probe)
    known=any(c["prefs"]==str(p) and c["supported"] for c in d["targets"])
    if not known and (not manual or not any(a["supported"] for a in d["apps"])):
        raise Refused("Select a detected 2027 preferences folder, or confirm the actual custom preferences path for an installed Cinema 4D 2027.")
    target=Path(plugins).expanduser().resolve() if plugins else p/"plugins"
    if target!=p/"plugins" and (not manual or not target.is_dir()):
        raise Refused("Select an existing additional plugin search path already configured in Cinema 4D.")
    if target!=p/"plugins" and any((p/"plugins"/name).exists() for name in ("Moosh MCP","MooshMCPBridge")):
        raise Refused("Moosh MCP already exists in the default plugin directory. Select that folder or manually remove the prior installation before using a custom search path; Cinema 4D must not load duplicate plugin IDs.")
    if target==p or target in p.parents or target==Path.home() or target==Path("/"):
        raise Refused("Select the plugin search directory itself, not the home/profile folder.")
    for q in (target,target/"Moosh MCP",target/"MooshMCPBridge"):
        if q.is_symlink() or (q.exists() and not q.is_dir()):raise Refused("Unexpected plugin path; no changes made.")
    if not os.access(target if target.exists() else target.parent,os.W_OK):raise Refused("The target is not writable without administrator access.")
    checkout=exact_checkout(p,target)
    existing=installed_version(target)
    return {"version":VERSION,"published_commit":RELEASE_COMMIT,"tool_count":TOOL_COUNT,"prefs":str(p),"plugins":str(target),
            "destination":str(target/"Moosh MCP"),"existing":existing,"cinema_running":d["cinema_running"],
            "client_migration_may_be_needed":bool(existing and not checkout),
            "starts_in_edit_mode":True,"full_python_default":False,"persistent_python_default":False,"opens_closed_on_tool_call":True,
            "checkout":bool(checkout),"git_updates":bool(checkout),
            "manual":manual,"external_plugins":target!=p/"plugins","running_check_unknown":d["running_check_unknown"],
            "method":"matching Git checkout" if checkout else "offline bundled runtime"}

RELEASE_COPY_FILES=(*CORE_FILES[:5],"install.py","README.md","LICENSE","runtime-info.json","THIRD_PARTY.md","coverage.json","reference_inventory.json")
def release_files(payload):
    return sorted(set(RELEASE_COPY_FILES)|{str(p.relative_to(payload)) for folder in ("plugin","docs") for p in (payload/folder).rglob("*") if p.is_file()})
def release_id(payload):
    h=hashlib.sha256()
    for f in release_files(payload):
        h.update(f.encode("utf-8"));h.update(file_hash(payload/f).encode())
    return VERSION+"-"+h.hexdigest()[:12]

def ensure_release(support,payload=PAYLOAD):
    # Immutable versioned adapter folders, no overwrite or dependency alteration of existing releases.
    support.mkdir(mode=0o700,parents=True,exist_ok=True)
    if support.is_symlink():raise Refused("Unexpected support path")
    releases=support/"releases";releases.mkdir(mode=0o700,exist_ok=True)
    if releases.is_symlink():raise Refused("Unexpected releases path")
    dest=releases/release_id(payload)
    wanted={f:file_hash(payload/f) for f in release_files(payload)}
    if dest.exists():
        if dest.is_symlink() or any(file_hash(dest/f)!=digest for f,digest in wanted.items()):
            raise Refused("The existing immutable adapter differs from this package; nothing overwritten.")
        if not (dest/"python/bin/python3").is_file():raise Refused("Existing adapter runtime is incomplete.")
        check_runtime(dest/"python/bin/python3",dest)
        return dest,False
    temporary=Path(tempfile.mkdtemp(prefix=".moosh-stage-",dir=releases))
    try:
        # No .git, credentials, user projects or user settings are present in this explicit source bundle.
        for name in RELEASE_COPY_FILES:
            shutil.copy2(payload/name,temporary/name)
        for name in ("python","plugin","docs"):
            shutil.copytree(payload/name,temporary/name,symlinks=True)
        check_runtime(temporary/"python/bin/python3",temporary)
        os.rename(temporary,dest)
    except BaseException:
        shutil.rmtree(temporary,ignore_errors=True);raise
    return dest,True

def check_runtime(python,root):
    code="import sys,importlib.metadata as m; sys.path.insert(0,sys.argv[1]); from mcp.server import Server; import restart; assert callable(restart.force_restart); assert m.version('mcp')==sys.argv[2]"
    p=subprocess.run([str(python),"-I","-B","-c",code,str(root),MCP_VERSION],env=ENV,capture_output=True,text=True,timeout=25)
    if p.returncode:raise Refused("The bundled MCP runtime did not pass its import test; installation stopped.")

def perform(prefs,plugins=None,*,app_roots=DEFAULT_APPS,prefs_root=PREFERENCES,run_check=running_apps,probe=live_probe,manual=False,support=SUPPORT):
    info=plan(prefs,plugins,app_roots=app_roots,prefs_root=prefs_root,run_check=run_check,probe=probe,manual=manual)
    if info["cinema_running"]:raise Refused("Cinema 4D is open. Save and close it yourself, then return to the installer. Nothing was changed.")
    p=Path(info["prefs"]);target=Path(info["plugins"]);checkout=exact_checkout(p,target)
    new=False;release=None
    try:
        if checkout:
            root=Path(checkout["root"]);python=Path(checkout["python"]);check_runtime(python,root)
        else:
            release,new=ensure_release(support);root=release;python=release/"python/bin/python3"
        # Check again after copying the runtime: do not install while C4D is running.
        if run_check() or probe():raise Refused("Cinema 4D opened during preparation. Nothing was installed into it.")
        sys.path.insert(0,str(PAYLOAD))
        from install import install
        with contextlib.redirect_stdout(io.StringIO()) as messages:
            dest=install(p,source_root=root,python_path=python,plugins_path=target if target!=p/"plugins" else None,license_path=PAYLOAD/"LICENSE")
        return {**info,"installed":True,"destination":str(dest),"root":str(root),"git_updates":bool(checkout),"backup_messages":messages.getvalue().strip()}
    except BaseException:
        if new and release and release.exists():shutil.rmtree(release,ignore_errors=True)
        raise

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("discover","plan","install"))
    parser.add_argument("--prefs")
    parser.add_argument("--plugins")
    parser.add_argument("--manual",action="store_true")
    parser.add_argument("--fixture-root",type=Path,help=argparse.SUPPRESS)
    a=parser.parse_args();kw={}
    # Fixture is explicitly sandboxed to a marked temporary directory. Never bypass running-check for real paths.
    if a.fixture_root:
        r=a.fixture_root.resolve()
        if not r.is_relative_to(Path("/tmp").resolve()) or not (r/".moosh-fixture").is_file():parser.error("Invalid test fixture")
        kw={"app_roots":(r/"Applications",),"prefs_root":r/"Preferences", "run_check":lambda:[], "probe":lambda:{}}
        if a.action=="install":kw["support"]=r/"Support"
        if a.prefs and not Path(a.prefs).resolve().is_relative_to(r):parser.error("Fixture path outside sandbox")
        if a.plugins and not Path(a.plugins).resolve().is_relative_to(r):parser.error("Fixture path outside sandbox")
    try:
        if a.action=="discover":result=discovery(**kw)
        elif not a.prefs:raise Refused("Choose a preference folder")
        elif a.action=="plan":result=plan(a.prefs,a.plugins,manual=a.manual,**kw)
        else:result=perform(a.prefs,a.plugins,manual=a.manual,**kw)
        print(json.dumps(result,ensure_ascii=True));return 0
    except (Refused,OSError,ValueError,subprocess.SubprocessError) as e:
        print(json.dumps({"error":str(e)},ensure_ascii=True));return 1

if __name__=="__main__":raise SystemExit(main())
