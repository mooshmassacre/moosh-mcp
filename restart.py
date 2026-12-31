"""Opens Cinema 4D when it is closed and restarts it when it is frozen. This runs in the MCP adapter, because the plugin
lives and freezes with Cinema 4D. The person always decides about a restart, in a system dialog outside Cinema 4D."""
import json, os, re, signal, subprocess, sys, threading, time
from datetime import datetime, timedelta
from pathlib import Path

HANG_SECONDS=45     # silence needed before the question; one answer is enough to stop
ASK_SECONDS=120     # an unanswered question changes nothing
QUIT_SECONDS=10     # after the polite request, before the program is ended
OPEN_SECONDS=120    # time for the bridge to come back
ONE=threading.Lock()
START_SECONDS=50    # a call waits this long for Cinema 4D to start; some clients give up after 60
OPENING=threading.Lock()
PROGRAM="Cinema 4D.exe" if os.name=="nt" else "Cinema 4D.app/Contents/MacOS/Cinema 4D"

ASK_MAC='''on run argv
activate
try
set r to display dialog (item 1 of argv) with title "Moosh MCP" buttons {"Keep Waiting", "Force Restart"} default button "Keep Waiting" cancel button "Keep Waiting" with icon caution giving up after ((item 2 of argv) as integer)
if gave up of r then return "nobody"
return "restart"
on error number -128
return "wait"
end try
end run'''
ASK_WINDOWS="(New-Object -ComObject WScript.Shell).Popup($env:MOOSH_TEXT,[int]$env:MOOSH_SECONDS,'Moosh MCP',4404)"   # Yes/No, warning, No is the default, on top
LIST_WINDOWS="Get-Process -Name 'Cinema 4D' -ErrorAction SilentlyContinue | Where-Object Path | ForEach-Object {[pscustomobject]@{Id=$_.Id;Path=$_.Path;Started=[string]$_.StartTime.Ticks}} | ConvertTo-Json -Compress"

def output(command,timeout=20,**env):
    r=subprocess.run(command,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=timeout,stdin=subprocess.DEVNULL,env={**os.environ,**env})
    if r.returncode:raise RuntimeError((r.stderr or r.stdout).strip()[:300] or f"{command[0]} failed")
    return r.stdout.strip()
def powershell(code,timeout=30,**env):return output(["powershell","-NoProfile","-NonInteractive","-Command",code],timeout,**env)

def parse_ps(text):
    """Only the application itself: not Commandline, c4dpy or the helpers inside its bundle."""
    found=[]
    for line in text.splitlines():
        m=re.match(r"\s*(\d+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.+/Cinema 4D\.app/Contents/MacOS/Cinema 4D)\s*$",line)
        if m:found.append({"pid":int(m[1]),"started":m[2],"exe":m[3]})
    return found
def parse_windows(text):
    data=json.loads(text) if text.strip() else []
    return [{"pid":p["Id"],"exe":p["Path"],"started":p["Started"]} for p in (data if isinstance(data,list) else [data])]
def processes():
    """Cinema 4D programs of this user."""
    if sys.platform=="darwin":return parse_ps(output(["/bin/ps","-xo","pid=,lstart=,comm="],LC_ALL="C"))
    if os.name=="nt":return parse_windows(powershell(LIST_WINDOWS))
    raise RuntimeError("Cinema 4D can be opened and restarted on macOS and Windows only")

def now():return datetime.now()
def age(process):
    """Seconds since a program started: ps prints a date, Windows counts ticks of 100 ns since the year 1."""
    text=process["started"]
    started=datetime(1,1,1)+timedelta(microseconds=int(text)//10) if text.isdigit() else datetime.strptime(" ".join(text.split()),"%a %b %d %H:%M:%S %Y")
    return (now()-started).total_seconds()

def app_folders():
    if os.name=="nt":return [Path(os.environ.get("ProgramFiles",r"C:\Program Files"))]
    return [Path("/Applications"),Path.home()/"Applications"]
def preferences_root():
    if os.name=="nt":return Path(os.environ.get("APPDATA",Path.home()/"AppData/Roaming"))/"Maxon"
    return Path.home()/"Library/Preferences/Maxon"
def find_app():
    """The installed Cinema 4D that has the plugin, otherwise the newest supported one."""
    found={}
    for folder in app_folders():
        for app in folder.glob("Maxon Cinema 4D *"):
            year=re.search(r"Cinema 4D (\d{4})",app.name)
            if year and int(year[1])>=2027 and (app/PROGRAM).is_file():found.setdefault(app.name,(int(year[1]),str(app/PROGRAM)))
    prefs=preferences_root()
    ours={d.name.rsplit("_",1)[0] for d in prefs.iterdir() if (d/"plugins/Moosh MCP").is_dir()} if prefs.is_dir() else set()
    best=sorted(v for k,v in found.items() if k in ours) or sorted(found.values())
    return best[-1][1] if best else None

def open_closed(call,report=None):
    """Bring a closed Cinema 4D up and wait for its bridge. Calls that arrive together share one start."""
    with OPENING:
        def ready():
            try:call("ping",{},None,5);return True
            except Exception:return False
        if ready():return
        running=processes()
        if running and min(age(p) for p in running)>START_SECONDS:
            raise RuntimeError("Cinema 4D is open, but the bridge is off. The person must press Start in the Moosh MCP panel.")
        if not running:
            exe=find_app()
            if exe is None:raise RuntimeError("Cinema 4D is closed and could not be found. Open it, then try again.")
            reopen(exe)
        start=time.monotonic()
        while time.monotonic()-start<START_SECONDS:
            time.sleep(1)
            if ready():return
            if report:report(None,"Cinema 4D is starting")
        raise RuntimeError("Cinema 4D is still starting, so this call did not run. Try again in a moment. If it keeps failing, the person must press Start in the Moosh MCP panel or answer a question that Cinema 4D shows.")

def choose(found,pid):
    if pid is not None:found=[p for p in found if p["pid"]==pid]
    if not found:raise RuntimeError("Cinema 4D is not running. Open it; nothing was closed.")
    if len(found)>1:raise RuntimeError("More than one Cinema 4D is open and the bridge does not say which one it uses. Nothing was closed; the person must close the frozen one.")
    return found[0]

def ask(text,seconds=ASK_SECONDS):
    """True to restart, False to keep waiting, None when nobody answered."""
    if sys.platform=="darwin":
        answer=output(["/usr/bin/osascript","-e",ASK_MAC,text,str(seconds)],seconds+30)
        return {"restart":True,"wait":False}.get(answer)
    return {"6":True,"7":False}.get(powershell(ASK_WINDOWS,seconds+30,MOOSH_TEXT=text,MOOSH_SECONDS=str(seconds)))

def end(process):
    """Ask the program to quit, then end it. A process number that was given to another program is left alone."""
    def alive():return process in processes()
    for sig in (signal.SIGTERM,getattr(signal,"SIGKILL",signal.SIGTERM)):
        if not alive():return
        try:os.kill(process["pid"],sig)
        except ProcessLookupError:return
        deadline=time.monotonic()+QUIT_SECONDS
        while alive() and time.monotonic()<deadline:time.sleep(0.5)
    if alive():raise RuntimeError("Cinema 4D could not be closed. The person must force it to quit.")

def reopen(exe):
    if sys.platform=="darwin":output(["/usr/bin/open","-n",exe.split("/Contents/MacOS/")[0]],60)
    else:subprocess.Popen([exe],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,
        creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)

def work(call):
    """What the bridge still reports as running; it can answer this while the main thread is blocked."""
    try:jobs=call("list_jobs",{},None,5)
    except Exception:return ""
    names=[c.get("name") for c in jobs.get("active_calls",[])]+[r.get("mode") for r in jobs.get("renders",[]) if r.get("state") in ("submitted","progress")]
    return ", ".join(dict.fromkeys(n for n in names if n and n!="ping"))

def force_restart(call,silent,pid=None,report=None):
    """call sends one request to the bridge; silent are the errors that mean "no answer yet"."""
    if not ONE.acquire(blocking=False):raise RuntimeError("A forced restart is already being decided")
    try:
        before=processes();process=choose(before,pid);start=time.monotonic()
        def answers():
            try:call("ping",{});return True
            except silent:return False
        while True:
            try:alive=answers()
            except Exception as exc:raise RuntimeError(f"The bridge is off, so this tool cannot tell whether Cinema 4D is frozen ({exc}) Nothing was closed. The person can press Start in the Moosh MCP panel, or force Cinema 4D to quit.") from None
            waited=time.monotonic()-start
            if alive:raise RuntimeError("Cinema 4D is responding, so it was not closed.")
            if waited>=HANG_SECONDS:break
            if report:report(None,f"Cinema 4D has not answered for {waited:.0f} s")
            time.sleep(1)
        running=work(call)
        if report:report(None,"Waiting for the person to decide")
        choice=ask(f"Cinema 4D has not answered for {waited:.0f} seconds."+(f" It may still be working on: {running}." if running else "")+
            "\n\nForce it to quit and open it again? Unsaved changes will be lost.")
        if not choice:return {"restarted":False,"reason":"The person chose to keep waiting" if choice is False else "Nobody answered the question on the screen"}
        try:recovered=answers()
        except Exception:recovered=False   # it closed meanwhile
        if recovered:return {"restarted":False,"reason":"Cinema 4D answered again before it was closed"}
        if process in processes():end(process)
        if all(p in before for p in processes()):reopen(process["exe"])
        deadline=time.monotonic()+OPEN_SECONDS;connected=False
        while not connected and time.monotonic()<deadline:
            time.sleep(2)
            try:call("ping",{});connected=True
            except Exception:pass
        return {"restarted":True,"bridge_connected":connected,"instruction":"Unsaved changes are gone and old IDs are invalid. Check the open documents before you continue." if connected
            else "Cinema 4D was opened again, but the bridge is not on yet. The person must press Start in the Moosh MCP panel, or answer a question that Cinema 4D shows."}
    finally:ONE.release()
