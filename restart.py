"""Opens Cinema 4D when it is closed, restarts it when it is frozen and answers the questions that hold it. This runs in
the MCP adapter, because the plugin lives and freezes with Cinema 4D. The person decides about a restart, in a system
dialog outside Cinema 4D. A render that froze is the exception: if the plugin kept copies of the projects and the system
confirms that the program hangs, it is restarted without a question. The person can switch this off in the panel."""
import ctypes, hashlib, json, os, re, signal, subprocess, sys, threading, time
from datetime import datetime, timedelta
from pathlib import Path

HANG_SECONDS=45     # silence needed before the question; one answer is enough to stop
ALONE_SECONDS=300   # silence needed to restart without a question; a heavy scene can need minutes before its render starts
BUSY_SECONDS=900    # the same while the program still uses the processor, as it does when it prepares a scene
WATCH_SECONDS=10    # how often the adapter looks after a render
STOP_SECONDS=60     # a render that was told to stop and still runs after this is stuck
ASK_SECONDS=120     # an unanswered question changes nothing
QUIT_SECONDS=10     # after the polite request, before the program is ended
OPEN_SECONDS=120    # time for the bridge to come back
ONE=threading.Lock()
START_SECONDS=50    # a call waits this long for Cinema 4D to start; some clients give up after 60
OPENING=threading.Lock()
STATE=Path.home()/".moosh-c4d-mcp"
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

def restarting():
    """Cinema 4D is closing to open itself again: it left a note with its projects less than a minute ago."""
    try:return 0<=time.time()-(STATE/"reopen.json").stat().st_mtime<60
    except OSError:return False
def wait_new_session(call,before,report=None):
    """After a normal restart: True when a bridge with another session answers."""
    with OPENING:   # other calls of this client wait, instead of opening a second Cinema 4D
        start=time.monotonic()
        while time.monotonic()-start<OPEN_SECONDS:
            time.sleep(1)
            try:
                if call("ping",{},None,5).get("session_id")!=before:return True
            except Exception:pass
            if report:report(None,"Cinema 4D is restarting")
    return False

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
        if not running and not restarting():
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

# ---- questions that hold Cinema 4D

CLOSE_SECONDS=5     # for a question to go away after its button was pressed
HARMLESS={"cancel","cancelar","abbrechen","annuler","annulla","キャンセル","취소","取消"}   # leaves everything as it is
TRUST="The program that runs the MCP client may not read the windows of Cinema 4D. The person can allow it in System Settings > Privacy & Security > Accessibility, or answer on the screen."
READ_DIALOGS='''Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$A=[System.Windows.Automation.AutomationElement];$S=[System.Windows.Automation.TreeScope];$C=[System.Windows.Automation.ControlType]
function Is($p,$v){New-Object System.Windows.Automation.PropertyCondition($p,$v)}
$top=@($A::RootElement.FindAll($S::Children,(Is $A::ProcessIdProperty ([int]$env:MOOSH_PID))))
$found=@($top | Where-Object {$_.Current.ClassName -eq '#32770'})+@($top | ForEach-Object {$_.FindAll($S::Children,(Is $A::ClassNameProperty '#32770'))})
$all=@($found | ForEach-Object {$w=$_
 $b=@($w.FindAll($S::Descendants,(Is $A::ControlTypeProperty $C::Button)) | Where-Object {$_.Current.Name -and $_.Current.AutomationId -ne 'Close'})
 $t=@($w.FindAll($S::Descendants,(Is $A::ControlTypeProperty $C::Text)) | ForEach-Object {$_.Current.Name})
 [pscustomobject]@{Title=$w.Current.Name;Text=$t;Buttons=@($b | ForEach-Object {[pscustomobject]@{Name=$_.Current.Name;Enabled=$_.Current.IsEnabled}});Found=$b}})
'''
LIST_DIALOGS=READ_DIALOGS+"ConvertTo-Json -Compress -Depth 4 @($all | Select-Object Title,Text,Buttons)"
PRESS_DIALOG=READ_DIALOGS+"""$d=@($all | Where-Object {($_.Text -join "`n") -eq $env:MOOSH_TEXT});if($d.Count -ne 1){throw 'The question changed'}
$b=@($d[0].Found | Where-Object {$_.Current.Name -eq $env:MOOSH_BUTTON})[0];$b.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()"""

def parse_dialogs(text):
    data=json.loads(text) if text.strip() else []
    return [{"title":d["Title"] or "","text":[t for t in d["Text"] or [] if t],"buttons":[{"name":b["Name"],"enabled":b["Enabled"]} for b in d["Buttons"] or []]} for d in (data if isinstance(data,list) else [data])]

class Frozen(RuntimeError):pass
class Mac:
    """The part of the macOS Accessibility interface that is needed here. It answers while a question is open, and gives
    up after two seconds when the program is really frozen."""
    FROZEN=-25204
    def __init__(self):
        frameworks="/System/Library/Frameworks/"
        self.ax=ctypes.CDLL(frameworks+"ApplicationServices.framework/ApplicationServices");self.cf=ctypes.CDLL(frameworks+"CoreFoundation.framework/CoreFoundation")
        ref=ctypes.c_void_p;index=ctypes.c_long
        for lib,name,result,args in ((self.ax,"AXIsProcessTrusted",ctypes.c_bool,[]),(self.ax,"AXUIElementCreateApplication",ref,[ctypes.c_int]),
            (self.ax,"AXUIElementSetMessagingTimeout",ctypes.c_int,[ref,ctypes.c_float]),(self.ax,"AXUIElementCopyAttributeValue",ctypes.c_int,[ref,ref,ctypes.POINTER(ref)]),
            (self.ax,"AXUIElementPerformAction",ctypes.c_int,[ref,ref]),(self.cf,"CFStringCreateWithCString",ref,[ref,ctypes.c_char_p,ctypes.c_uint32]),
            (self.cf,"CFStringGetCString",ctypes.c_bool,[ref,ctypes.c_char_p,index,ctypes.c_uint32]),(self.cf,"CFStringGetLength",index,[ref]),
            (self.cf,"CFGetTypeID",ctypes.c_ulong,[ref]),(self.cf,"CFStringGetTypeID",ctypes.c_ulong,[]),(self.cf,"CFArrayGetTypeID",ctypes.c_ulong,[]),(self.cf,"CFBooleanGetTypeID",ctypes.c_ulong,[]),
            (self.cf,"CFBooleanGetValue",ctypes.c_bool,[ref]),(self.cf,"CFArrayGetCount",index,[ref]),(self.cf,"CFArrayGetValueAtIndex",ref,[ref,index])):
            f=getattr(lib,name);f.restype=result;f.argtypes=args
        if not self.ax.AXIsProcessTrusted():raise RuntimeError(TRUST)
        self.names={}
    def name(self,text):
        if text not in self.names:self.names[text]=self.cf.CFStringCreateWithCString(None,text.encode(),0x08000100)
        return self.names[text]
    def get(self,element,attribute):
        """A text, a truth value, a list of elements, or None. Lists are few and small, so they are kept until the end."""
        value=ctypes.c_void_p();error=self.ax.AXUIElementCopyAttributeValue(element,self.name(attribute),ctypes.byref(value))
        if error==self.FROZEN:raise Frozen("Cinema 4D does not show its windows; it is busy or frozen")
        if error or not value.value:return None
        kind=self.cf.CFGetTypeID(value)
        if kind==self.cf.CFStringGetTypeID():
            buffer=ctypes.create_string_buffer(self.cf.CFStringGetLength(value)*4+1)
            return buffer.value.decode() if self.cf.CFStringGetCString(value,buffer,len(buffer),0x08000100) else None
        if kind==self.cf.CFBooleanGetTypeID():return self.cf.CFBooleanGetValue(value)
        if kind==self.cf.CFArrayGetTypeID():return [self.cf.CFArrayGetValueAtIndex(value,i) for i in range(self.cf.CFArrayGetCount(value))]
        return None
    def inside(self,element,depth=0):
        for child in (self.get(element,"AXChildren") or [])[:200]:
            yield child,self.get(child,"AXRole")
            if depth<4:yield from self.inside(child,depth+1)
    def dialogs(self,pid):
        app=self.ax.AXUIElementCreateApplication(pid);self.ax.AXUIElementSetMessagingTimeout(app,2.0);found=[]
        for window in self.get(app,"AXWindows") or []:
            sheets=[c for c in self.get(window,"AXChildren") or [] if self.get(c,"AXRole")=="AXSheet"]
            for w in sheets+([window] if self.get(window,"AXModal") else []):
                parts=list(self.inside(w));buttons=[(self.get(e,"AXTitle"),e) for e,role in parts if role=="AXButton"]
                buttons=[(name,e) for name,e in buttons if name]
                def press(name,buttons=buttons):
                    error=self.ax.AXUIElementPerformAction(dict(buttons)[name],self.name("AXPress"))
                    if error and error!=self.FROZEN:raise RuntimeError(f"The button could not be pressed (error {error})")   # a button that opens the next question answers late
                found.append({"title":self.get(w,"AXTitle") or "","text":[t for t in (self.get(e,"AXValue") for e,role in parts if role=="AXStaticText") if t],
                    "buttons":[{"name":name,"enabled":self.get(e,"AXEnabled") is not False} for name,e in buttons],"press":press})
        return found

def frozen(pid):
    """True when the system says that the program hangs, False when it only waits for somebody, None when that cannot be seen."""
    try:
        if os.name=="nt":return {"False":True,"True":False}.get(powershell("(Get-Process -Id ([int]$env:MOOSH_PID)).Responding",MOOSH_PID=str(pid)))
        Mac().dialogs(pid);return False
    except Frozen:return True
    except Exception:return None
def cpu(pid):
    """Seconds of processor time that the program has used, or None."""
    try:
        if os.name=="nt":return int(powershell("(Get-Process -Id ([int]$env:MOOSH_PID)).TotalProcessorTime.Ticks",MOOSH_PID=str(pid)))/1e7
        return seconds(output(["/bin/ps","-o","time=","-p",str(pid)],LC_ALL="C"))
    except Exception:return None
def seconds(text):
    """ps writes [[days-]hours:]minutes:seconds."""
    days,_,clock=text.strip().rpartition("-");total=0.0
    for part in clock.split(":"):total=total*60+float(part)
    return total+int(days or 0)*86400

def windows(pid):
    """Windows of that Cinema 4D that hold it until somebody answers."""
    if sys.platform=="darwin":return Mac().dialogs(pid)
    if os.name!="nt":raise RuntimeError("Questions can be read on macOS and Windows only")
    found=parse_dialogs(powershell(LIST_DIALOGS,MOOSH_PID=str(pid)))
    for d in found:d["press"]=lambda name,d=d:powershell(PRESS_DIALOG,MOOSH_PID=str(pid),MOOSH_TEXT="\n".join(d["text"]),MOOSH_BUTTON=name)
    return found

def open_dialogs(pid=None):
    found=processes();process=choose(found,pid if any(p["pid"]==pid for p in found) else None);result=[]
    for d in windows(process["pid"]):
        text="\n".join(d["text"]) or d["title"];names=[b["name"].strip() for b in d["buttons"]]   # Cinema 4D writes " Cancel "
        result.append({**d,"all":text,"names":names,"id":hashlib.sha256(json.dumps([process["pid"],d["title"],text,names]).encode()).hexdigest()[:12]})
    return result
def own(d):
    """Permissions for the client, a restart or an update: every such question of the plugin names MCP."""
    return "MCP" in d["all"] and len(d["names"])!=1
def shown(d):
    return {"dialog":d["id"],"title":d["title"],"text":d["all"],"buttons":d["names"],**({"only_the_person_answers":True} if own(d) or not d["names"] else {})}

def list_dialogs(pid=None):
    found=[shown(d) for d in open_dialogs(pid)]
    return {"dialogs":found,"instruction":"Tell the person what is asked and press what they choose with answer_dialog." if found else
        "Cinema 4D shows no question that holds it. A question of the system itself, such as access to a folder, is not listed; the person answers it on the screen."}
def waiting_question(pid=None):
    """One sentence about the question that holds Cinema 4D, or nothing."""
    try:found=open_dialogs(pid)
    except Exception:return ""
    if not found:return ""
    d=found[0];text=" ".join(d["all"].split())
    return f'Cinema 4D waits for an answer: "{text[:400]}" [{", ".join(d["names"])}]. '+("Only the person can answer this, on the screen." if own(d) or not d["names"] else "Ask the person, then use answer_dialog.")

def answer_dialog(dialog,button,person_chose=False,pid=None):
    """Press one button of exactly the question that was read before."""
    found=open_dialogs(pid);d=next((d for d in found if d["id"]==dialog),None)
    if d is None:raise RuntimeError("The question changed. Nothing was pressed; read it again with list_dialogs." if found else "That question is no longer open. Nothing was pressed.")
    if own(d):raise RuntimeError("This question gives rights to MCP clients, so only the person can answer it, on the screen.")
    plain=lambda name:name.strip().casefold()
    b=next((b for b in d["buttons"] if plain(b["name"])==plain(button)),None)
    if b is None:raise RuntimeError(f"There is no such button. Available: {', '.join(d['names']) or 'none that can be pressed from here; the person must answer on the screen'}")
    if not b["enabled"]:raise RuntimeError(f"{b['name'].strip()} is disabled")
    if not person_chose and len(d["names"])>1 and plain(b["name"]) not in HARMLESS:
        raise RuntimeError(f'The person decides this: "{d["all"]}" [{", ".join(d["names"])}]. Ask them, then send person_chose=true with the button they named.')
    d["press"](b["name"]);start=time.monotonic();left=found
    while time.monotonic()-start<CLOSE_SECONDS:
        time.sleep(0.25)
        try:left=open_dialogs(pid)
        except RuntimeError:left=[]   # it is working on the answer, or it closed
        if all(x["id"]!=dialog for x in left):break
    return {"pressed":b["name"].strip(),"closed":all(x["id"]!=dialog for x in left),"dialogs":[shown(x) for x in left]}

def work(call):
    """What the bridge still reports as running; it can answer this while the main thread is blocked."""
    try:jobs=call("list_jobs",{},None,5)
    except Exception:return ""
    names=[c.get("name") for c in jobs.get("active_calls",[])]+[r.get("mode") for r in jobs.get("renders",[]) if r.get("state") in ("submitted","progress")]
    return ", ".join(dict.fromkeys(n for n in names if n and n!="ping"))

SILENT={"since":None}
def heard():
    """Cinema 4D answered something, so a silence starts again from zero."""
    SILENT["since"]=None
def kept_note():
    """What the plugin wrote down while a render of the bridge runs, or None."""
    try:note=json.loads((STATE/"recovery.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):return None
    return note if isinstance(note,dict) and isinstance(note.get("projects"),list) else None
def copies(pid):
    """Projects that were kept for this very program, or None."""
    note=kept_note();return note["projects"] if note and note.get("pid")==pid else None
def write_reopen(projects):
    (STATE/"reopen.json").write_text(json.dumps({"written":time.time(),"projects":projects}),encoding="utf-8")
def newest(folders):
    """Changes whenever a render writes a file there."""
    found=[]
    for folder in folders:
        try:found+=[(f.stat().st_mtime,f.stat().st_size) for f in os.scandir(folder) if f.is_file()]
        except OSError:pass
    return len(found),max(found,default=None)
def stuck_render(call):
    """A render of the bridge that goes on long after it was told to stop."""
    try:jobs=call("list_jobs",{},None,5).get("renders",[])
    except Exception:return None
    return next((r for r in jobs if r.get("state") in ("submitted","progress","progress_with_warning") and (r.get("stop_ignored_seconds") or 0)>=STOP_SECONDS),None)

def force_restart(call,silent,pid=None,report=None,unattended=False):
    """call sends one request to the bridge; silent are the errors that mean "no answer yet"."""
    if not ONE.acquire(blocking=False):raise RuntimeError("A forced restart is already being decided")
    try:
        before=processes();process=choose(before,pid);start=time.monotonic();stuck=None
        if SILENT["since"] is None:SILENT["since"]=start
        def answers():
            try:call("ping",{});heard();return True
            except silent:return False
        while True:
            try:alive=answers()
            except Exception as exc:raise RuntimeError(f"The bridge is off, so this tool cannot tell whether Cinema 4D is frozen ({exc}) Nothing was closed. The person can press Start in the Moosh MCP panel, or force Cinema 4D to quit.") from None
            waited=time.monotonic()-start
            if alive:
                stuck=stuck_render(call)
                if stuck:break
                raise RuntimeError("Cinema 4D is responding, so it was not closed. If only a render hangs, call stop_render and wait a minute first.")
            question=waiting_question(process["pid"])
            if question:raise RuntimeError("Cinema 4D is not frozen, so it was not closed. "+question)
            if waited>=HANG_SECONDS:break
            if report:report(None,f"Cinema 4D has not answered for {waited:.0f} s")
            time.sleep(1)
        running=work(call)
        if report:report(None,"Waiting for the person to decide")
        kept=copies(process["pid"])
        if kept is not None and not stuck and frozen(process["pid"]) is not True:kept=None   # perhaps it only waits for somebody
        if unattended and kept is None:return {"restarted":False,"reason":"Not clear enough to restart without the person"}
        since=SILENT["since"];quiet=time.monotonic()-(start if since is None else since)
        if kept is not None and not stuck and quiet<ALONE_SECONDS:
            return {"restarted":False,"waiting":True,"silent_seconds":round(quiet),"instruction":f"It may still be preparing a heavy render. Call this tool again; after {ALONE_SECONDS} s of silence it restarts by itself and opens the projects again."}
        what=f"A render was told to stop {stuck['stop_ignored_seconds']:.0f} seconds ago and still runs." if stuck else f"Cinema 4D has not answered for {waited:.0f} seconds."
        choice=True if kept is not None else ask(what+(f" It may still be working on: {running}." if running else "")+
            "\n\nForce it to quit and open it again? Unsaved changes will be lost.")
        if not choice:return {"restarted":False,"reason":"The person chose to keep waiting" if choice is False else "Nobody answered the question on the screen"}
        try:recovered=answers()
        except Exception:recovered=False   # it closed meanwhile
        if recovered and not (stuck and stuck_render(call)):return {"restarted":False,"reason":"Cinema 4D answered again before it was closed"}
        if kept is not None:write_reopen(kept)
        if process in processes():end(process)
        if all(p in before for p in processes()):reopen(process["exe"])
        deadline=time.monotonic()+OPEN_SECONDS;connected=False
        while not connected and time.monotonic()<deadline:
            time.sleep(2)
            try:call("ping",{});connected=True
            except Exception:pass
        heard()
        if kept is not None and connected:return {"restarted":True,"bridge_connected":True,"projects_kept":len(kept),"instruction":"The projects were opened again from copies at most a minute older than the freeze; changed ones are not saved yet. Old IDs are invalid. Before rendering again, lower what froze it or tell the person."}
        return {"restarted":True,"bridge_connected":connected,"instruction":"Unsaved changes are gone and old IDs are invalid. Check the open documents before you continue." if connected
            else "Cinema 4D was opened again, but the bridge is not on yet. The person must press Start in the Moosh MCP panel, or answer a question that Cinema 4D shows."}
    finally:ONE.release()

class Watch:
    """Looks after a render without being asked. It runs in the adapter of each client, so it ends with the last client."""
    def __init__(self,call,silent):self.call,self.silent,self.since=call,silent,None
    def look(self):
        note=kept_note();now=time.monotonic()
        if note is None:self.since=None;return None
        pid=note.get("pid")
        try:
            self.call("ping",{},None,5);self.since=None
            return self.recover(pid) if stuck_render(self.call) else None
        except self.silent:pass
        except Exception:pass   # nobody listens any more: closed or crashed
        try:running=any(p["pid"]==pid for p in processes())
        except Exception:return None
        if not running:
            if kept_note()==note:write_reopen(note["projects"]);(STATE/"recovery.json").unlink(missing_ok=True)
            self.since=None;return None
        folders=note.get("directories") or []
        if self.since is None or newest(folders)!=self.files:self.since,self.used,self.files=now,cpu(pid),newest(folders);return None
        quiet=now-self.since
        if quiet<ALONE_SECONDS:return None
        used=cpu(pid);idle=None not in (used,self.used) and used-self.used<quiet*0.1
        if not idle and quiet<BUSY_SECONDS:return None
        SILENT["since"]=self.since;self.since=None
        return self.recover(pid)
    def recover(self,pid):
        """Only one adapter acts; the others find the lock."""
        lock=STATE/"recovering"
        try:
            if time.time()-lock.stat().st_mtime>600:lock.unlink()
        except OSError:pass
        try:os.close(os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600))
        except OSError:return None
        try:result=force_restart(self.call,self.silent,pid,unattended=True);return result if result["restarted"] else None
        except RuntimeError:return None
        finally:lock.unlink(missing_ok=True)
    def run(self):
        while True:
            time.sleep(WATCH_SECONDS)
            try:self.look()
            except Exception:self.since=None
