"""Independent Cinema 4D Python SDK bridge. Local, opt-in, no native modifications."""
import c4d
import collections, difflib, hashlib, json, os, re, shutil, sys, time, uuid, queue, threading, secrets, hmac, math
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION="0.12.2"
PORT=5577
# Private development IDs; obtain registered Plugin IDs before public distribution.
TIMER_ID=1069781
START_ID=1069782
STOP_ID=1069783
WRITE_ID=1069784
TEST_ID=1069785
PYTHON_ID=1069786
PANEL_ID=1069787
STATE_DIR=Path.home()/".moosh-c4d-mcp"
STATE_FILE=STATE_DIR/"connection.json"
CATALOG=json.loads((Path(__file__).parent/"tools.json").read_text(encoding="utf-8"))
TOOLS={t["name"]:t for t in CATALOG}
PROFILE="all"
PROFILES={"all":None,"inspect":frozenset(),"model":frozenset(("entities","modeling","hierarchy","transforms","selection","animation","mograph","layers","user_data","node_graphs","assets","document","shot_setup","system")),"render":frozenset(("rendering","document","shot_setup","system","entities","selection","transforms","layers","node_graphs","assets"))}
PROFILE_LABELS=("All tools","Inspect only","Scene authoring","Render production")
PROFILE_NAMES=tuple(PROFILES)
ALWAYS_TOOLS={"ping","get_request_status","list_jobs"}
PYTHON_TOOLS={"exec_python","get_python_status","cancel_python_job"}
# Restrict higher-risk operations explicitly: a toolset never grants Python or write access.
PROFILE_EXCLUDE={"call_command","open_document","close_document","reset_scene","new_document","set_active_document","save_document","merge_scene_file","export_scene","remove_queued_render","publish_asset","run_plugin_command"}
def permitted_tools(profile=None):
    profile=PROFILE if profile is None else profile
    if profile not in PROFILES:raise ValueError("Unknown tool profile")
    if profile=="all":return set(TOOLS)
    names=set(ALWAYS_TOOLS)
    for name,tool in TOOLS.items():
        if name in PYTHON_TOOLS or name in PROFILE_EXCLUDE:continue
        group=tool.get("group","bridge")
        if not tool["write"]:names.add(name);continue
        if group in PROFILES[profile] and (name not in ("run_batch","apply_edits") or profile!="inspect"):names.add(name)
    return names
def require_profile(name,args):
    if name not in permitted_tools():raise PermissionError(f"Tool {name} is disabled by the {PROFILE} profile. Change profiles locally in Cinema 4D.")
    # In addition to checking each dispatched call, deny a batch before any scene edits.
    if name in ("apply_edits","run_batch","test_on_copy"):
        for call in args.get("calls",[]):
            if not isinstance(call,dict) or call.get("name") not in permitted_tools():
                raise PermissionError("A batch contains a tool disabled by the active profile")
def profile_settings(value=None):
    global PROFILE
    path=STATE_DIR/"profile.json"
    if value is None:
        try:found=json.loads(path.read_text(encoding="utf-8")).get("profile")
        except (OSError,ValueError,AttributeError):found=None
        PROFILE=found if isinstance(found,str) and found in PROFILES else "all"
    else:
        if value not in PROFILES:raise ValueError("Unknown tool profile")
        ensure_state_dir()
        # Atomic so adapters never see a half-written selection.
        tmp=path.with_name("profile."+uuid.uuid4().hex+".tmp")
        try:
            with os.fdopen(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w",encoding="utf-8") as f:
                json.dump({"profile":value,"tools":sorted(permitted_tools(value))},f)
            os.replace(tmp,path)
        finally:
            if tmp.exists():tmp.unlink()
        changed=PROFILE!=value
        PROFILE=value
        if HTTP:
            if changed:
                set_write(False);set_python(False)
            connection_file()
        activity("tool profile","selected",detail=value)
    return PROFILE
JOBS=queue.Queue(maxsize=64)
INSTANCE=uuid.uuid4().hex
STARTED=time.monotonic()
HANDLE_MAP={}
HANDLE_INDEX={}
HANDLE_DOC={}
HTTP=None
TOKEN=None
WRITE=False
LAST_UNDO=None
RENDER_JOBS={}
TEST_RENDER=None
PYTHON_ENABLED=False
PERSISTENT_PYTHON=False
PYTHON_UNTIL=0.0
PYTHON_JOBS={}
PYTHON_QUEUE=queue.Queue(maxsize=1)
PYTHON_LOCK=threading.Lock()
PYTHON_NAMESPACE={}

MAIN_BUDGET=0.05      # seconds of queued work handled per main-thread wake-up
WAIT_SECONDS=8        # how long an HTTP request waits before reporting "running"
OUTPUT_LIMIT=65536
CLIENT_TTL=30
CLIENTS={}
CLIENTS_LOCK=threading.Lock()
ACTIVITY=collections.deque(maxlen=200)
LEDGER=collections.OrderedDict()
LEDGER_LOCK=threading.Lock()
LEDGER_MAX=300
BATCHING=False
DRAINING=False
PANEL=None
UPDATE={"state":"idle","text":"","info":None,"checked":None,"restart_asked":False}

class JobCancelled(BaseException):
    """Raised inside a console script after a cancel request. Not an Exception, so
    a script's own `except Exception` cannot swallow it."""

# Progress polls would bury everything else in the log and the client counters.
POLLS={"get_render_status","get_python_status","get_request_status"}
def activity(name,state,seconds=0.0,detail=""):
    ACTIVITY.append({"time":time.strftime("%H:%M:%S"),"name":name,"state":state,"seconds":round(seconds,2),"detail":detail[:200]})

# ---- Request ledger: one request ID never executes twice ----
def request_digest(name,args):
    return hashlib.sha256(json.dumps([name,args],sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def submit(name,args,rid):
    """Register a call before queueing it. Returns the entry for this request ID,
    which is the original one when the ID was already used for the same call."""
    if not isinstance(rid,str) or not 8<=len(rid)<=128:raise ValueError("request_id must be 8-128 characters")
    if RESTART_AT is not None:raise RuntimeError("Cinema 4D is restarting; this call was not executed")
    key=request_digest(name,args)
    with LEDGER_LOCK:
        old=LEDGER.get(rid)
        if old is not None:
            if old["digest"]!=key:raise ValueError("request_id was already used for a different call; use a new one")
            if old["state"]!="expired":return old
        entry={"request_id":rid,"name":name,"args":args,"digest":key,"state":"queued","queued":time.monotonic(),
               "started":None,"finished":None,"result":None,"error":None,"done":threading.Event()}
        try:JOBS.put_nowait(entry)
        except queue.Full:raise RuntimeError("Bridge queue is full; this call was not executed")
        LEDGER[rid]=entry
        LEDGER.move_to_end(rid)
        for k in [k for k,e in LEDGER.items() if e["state"] not in ("queued","running")][:max(0,len(LEDGER)-LEDGER_MAX)]:del LEDGER[k]
    c4d.SpecialEventAdd(TIMER_ID)
    return entry

def expire(entry):
    """Withdraw a call that has not started. False when it already runs or ended."""
    with LEDGER_LOCK:
        if entry["state"]!="queued":return False
        entry.update(state="expired",finished=time.monotonic(),args=None)
    entry["done"].set()
    return True

def run_entry(entry):
    with LEDGER_LOCK:
        if entry["state"]!="queued":return
        entry.update(state="running",started=time.monotonic())
        args=entry["args"]
    update={}
    try:
        require_profile(entry["name"],args)
        result=dispatch(entry["name"],args)
        json.dumps(result,allow_nan=False)
        update={"state":"finished","result":result}
    except Exception as e:update={"state":"error","error":f"{type(e).__name__}: {e}"}
    with LEDGER_LOCK:entry.update(update,finished=time.monotonic(),args=None)
    entry["done"].set()
    if entry["name"] not in POLLS or entry["error"]:activity(entry["name"],entry["state"],entry["finished"]-entry["started"],entry["error"] or "")

def request_view(entry):
    end=entry["finished"] or time.monotonic()
    out={"request_id":entry["request_id"],"name":entry["name"],"state":entry["state"],"elapsed_seconds":round(end-(entry["started"] or entry["queued"]),2)}
    if entry["state"]=="finished":out["result"]=entry["result"]
    if entry["state"]=="error":out["error"]=entry["error"]
    if entry["state"]=="expired":out["instruction"]="This call never started; it is safe to send again"
    if entry["state"] in ("queued","running"):out["instruction"]="Still active; poll again and do not send the call again"
    return out

def request_status(rid):
    with LEDGER_LOCK:entry=LEDGER.get(rid)
    if entry is None:
        return {"request_id":rid,"state":"unknown","session_id":INSTANCE,"instruction":"Not received in this bridge session, or too old to be remembered. Inspect the scene before repeating an edit."}
    return request_view(entry)

# ---- Connected clients ----
def touch_client(info,tool=None):
    if not isinstance(info,dict):return
    cid=str(info.get("id",""))[:64]
    if not cid:return
    with CLIENTS_LOCK:
        c=CLIENTS.setdefault(cid,{"name":"MCP client","version":"","pid":None,"calls":0,"last_tool":"","since":time.time()})
        if info.get("name"):c["name"]=re.sub(r"[^\w .()/-]","",str(info["name"]))[:64] or "MCP client"
        if info.get("version"):c["version"]=str(info["version"])[:32]
        if isinstance(info.get("pid"),int):c["pid"]=info["pid"]
        c["seen"]=time.monotonic()
        if tool:c["calls"]+=1;c["last_tool"]=tool
        for k in [k for k,v in CLIENTS.items() if time.monotonic()-v["seen"]>CLIENT_TTL]:del CLIENTS[k]

def connected_clients():
    now=time.monotonic()
    with CLIENTS_LOCK:return [{k:v for k,v in c.items() if k!="seen"} for c in CLIENTS.values() if now-c["seen"]<=CLIENT_TTL]

# ---- Python console jobs ----
def python_enabled():
    return PYTHON_ENABLED

def persistent_python_enabled():
    return bool(PERSISTENT_PYTHON and WRITE and python_enabled() and PROFILE=="all")

def may_edit_script_entity(obj):
    # This explicit permission is for Python-bearing entities, not OSL/COFFEE.
    name=obj.GetTypeName().casefold()
    return persistent_python_enabled() and ("python" in name or obj.GetType() in {getattr(c4d,n,None) for n in ("Opython","Omgpython","Tpython","Fpython","Opythonfield")}) and not any(x in name for x in ("osl","coffee","c.o.f.f.e.e."))


def python_view(j):
    out={k:v for k,v in j.items() if not k.startswith("_")}
    if j.get("_started"):out["elapsed_seconds"]=round((j.get("_finished") or time.monotonic())-j["_started"],2)
    return out

def python_status(job_id):
    with PYTHON_LOCK:
        j=PYTHON_JOBS.get(job_id)
        if j is None:raise ValueError("Unknown Python job")
        return python_view(j)

def cancel_python(job_id):
    with PYTHON_LOCK:
        j=PYTHON_JOBS.get(job_id)
        if j is None:raise ValueError("Unknown Python job")
        if j["state"]=="pending":j["state"]="cancelled"
        elif j["state"]=="running":j["cancel_requested"]=True
        out=python_view(j)
    if out["state"]=="running":out["instruction"]="The script stops at its next progress() call. Code that never calls progress() cannot be interrupted safely."
    return out

def enqueue_python(code):
    if not python_enabled():raise PermissionError("Full Python Console is disabled. Enable explicitly in Cinema 4D.")
    if not isinstance(code,str) or not 0<len(code)<=100000:raise ValueError("Code must be 1–100000 characters")
    compile(code,"<Moosh MCP Console>","exec")
    with PYTHON_LOCK:
        if any(j["state"] in ("pending","running") for j in PYTHON_JOBS.values()):raise RuntimeError("A Python console job is already active")
        while len(PYTHON_JOBS)>=20:PYTHON_JOBS.pop(next(iter(PYTHON_JOBS)))
        while True:
            try:PYTHON_QUEUE.get_nowait()   # only cancelled jobs can still be queued here
            except queue.Empty:break
        jid=uuid.uuid4().hex
        PYTHON_JOBS[jid]={"job_id":jid,"state":"pending","progress":None,"message":"","stdout":"","stderr":"","truncated":False,"cancel_requested":False}
    PYTHON_QUEUE.put_nowait((jid,code))
    c4d.SpecialEventAdd(TIMER_ID)
    return {"job_id":jid,"state":"pending","instruction":"Poll get_python_status; do not submit a duplicate"}

def run_python_job(jid,code):
    import contextlib, io, traceback, maxon
    with PYTHON_LOCK:
        job=PYTHON_JOBS.get(jid)
        if job is None or job["state"]!="pending":return
        if not python_enabled() or "exec_python" not in permitted_tools():job.update(state="cancelled",error="Full console or Python tool profile disabled before execution");return
        job.update(state="running",_started=time.monotonic())
    class Live(io.TextIOBase):
        """Publishes output as it is written, so status polls can show it."""
        def __init__(self,key):self.key=key
        def writable(self):return True
        def write(self,text):
            with PYTHON_LOCK:
                left=max(0,OUTPUT_LIMIT-len(job[self.key]))
                job[self.key]+=text[:left]
                if len(text)>left:job["truncated"]=True
            return len(text)
    def progress(value=None,message=""):
        """progress(0.5, "halfway"): report progress and honour cancel requests or Esc."""
        key=c4d.BaseContainer()
        if c4d.gui.GetInputState(c4d.BFM_INPUT_KEYBOARD,c4d.KEY_ESC,key) and key[c4d.BFM_INPUT_VALUE]:job["cancel_requested"]=True
        c4d.gui.StatusSetText("Moosh MCP script (Esc cancels): "+str(message or "running")[:200])
        with PYTHON_LOCK:
            if value is not None:job["progress"]=min(1.0,max(0.0,float(value)))
            if message:job["message"]=str(message)[:200]
            stop=job["cancel_requested"];done=job["progress"]
        if done is not None:c4d.gui.StatusSetBar(100*done)
        if stop:raise JobCancelled()
    ns=PYTHON_NAMESPACE
    ns.update({"__name__":"__moosh_c4d_console__","c4d":c4d,"maxon":maxon,"doc":active(),"op":active().GetActiveObject(),"progress":progress})
    ns.pop("result",None)
    payload={}
    try:
        with contextlib.redirect_stdout(Live("stdout")),contextlib.redirect_stderr(Live("stderr")):
            exec(compile(code,"<Moosh MCP Console>","exec"),ns,ns)
        value=ns.get("result")
        try:
            v=json_value(value);serialized=json.dumps(v,ensure_ascii=False,allow_nan=False)
            payload["result"]=v if len(serialized)<OUTPUT_LIMIT else {"truncated":True,"representation":serialized[:OUTPUT_LIMIT]}
        except Exception:payload["result"]=str(value)[:OUTPUT_LIMIT]
        payload.update(state="finished",progress=1.0)
    except JobCancelled:payload.update(state="cancelled",error="Cancelled at a progress() call; earlier changes were kept")
    except BaseException:payload.update(state="error",error=traceback.format_exc()[-OUTPUT_LIMIT:])
    c4d.gui.StatusClear()
    with PYTHON_LOCK:
        job.update(payload,_finished=time.monotonic())
        seconds=job["_finished"]-job["_started"]
    activity("exec_python",payload["state"],seconds,(payload.get("error") or "").strip().split("\n")[-1])
    c4d.EventAdd()

def list_jobs(limit=20):
    """Snapshot that never touches the C4D API, so it answers while a script runs."""
    with PYTHON_LOCK:py=[{k:v for k,v in python_view(j).items() if k not in ("stdout","stderr","result")} for j in PYTHON_JOBS.values()]
    with LEDGER_LOCK:active_calls=[request_view(e) for e in LEDGER.values() if e["state"] in ("queued","running")]
    return {"python":py[-limit:][::-1],"renders":[render_view(k) for k in list(RENDER_JOBS)[-limit:]][::-1],"active_calls":active_calls,"recent_activity":list(ACTIVITY)[-limit:][::-1],"clients":connected_clients()}

def ensure_state_dir():
    STATE_DIR.mkdir(mode=0o700,exist_ok=True)
    # Windows has no uid: the user profile's own ACL keeps this folder private there.
    if STATE_DIR.is_symlink() or (hasattr(os,"getuid") and STATE_DIR.stat().st_uid != os.getuid()):
        raise RuntimeError("Connection directory is not a private user directory")
    os.chmod(STATE_DIR,0o700)

def connection_file():
    ensure_state_dir()
    temp=STATE_DIR/(f"connection.{uuid.uuid4().hex}.tmp")
    fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w",encoding="utf-8") as f:
        json.dump({"host":"127.0.0.1","port":PORT,"token":TOKEN,"session":INSTANCE,"pid":os.getpid(),"profile":PROFILE,"tools":sorted(permitted_tools())},f)
    os.replace(temp,STATE_FILE)
def keep_connection():
    """Without this file no client can reach a running bridge, so it is written again if something deleted it."""
    if HTTP and not STATE_FILE.exists():connection_file()

def json_value(v):
    if isinstance(v,c4d.Vector): return [json_value(v.x),json_value(v.y),json_value(v.z)]
    if isinstance(v,c4d.Matrix): return {"off":json_value(v.off),"v1":json_value(v.v1),"v2":json_value(v.v2),"v3":json_value(v.v3)}
    if isinstance(v,c4d.BaseTime): return {"seconds":v.Get()}
    if isinstance(v,c4d.InExcludeData):
        items=[v.ObjectFromIndex(active(),i) for i in range(v.GetObjectCount())]
        return {"objects":[{"id":handle(o),"name":o.GetName(),"flags":v.GetFlags(i)} for i,o in enumerate(items) if o is not None]}
    if isinstance(v,c4d.BaseList2D): return {"id":handle(v),"name":v.GetName(),"type":v.GetType()}
    font_type=getattr(c4d,"FontData",None)
    if isinstance(font_type,type) and isinstance(v,font_type):
        bc=v.GetFont()
        if bc is None:return None
        return {"display":c4d.bitmaps.GeClipMap.GetFontName(bc,c4d.GE_FONT_NAME_DISPLAY),"postscript":c4d.bitmaps.GeClipMap.GetFontName(bc,c4d.GE_FONT_NAME_POSTSCRIPT)}
    if isinstance(v,float) and not math.isfinite(v): return None
    if isinstance(v,(str,int,float,bool)) or v is None: return v
    if isinstance(v,dict):return {str(k):json_value(x) for k,x in v.items()}
    if isinstance(v,(list,tuple)):return [json_value(x) for x in v]
    return {"unsupported_type":type(v).__name__}

def vector(v):
    if not isinstance(v,list) or len(v)!=3 or not all(isinstance(x,(int,float)) and not isinstance(x,bool) and math.isfinite(x) for x in v): raise ValueError("Expected three finite vector values")
    return c4d.Vector(*v)

# Color values are stored in the render space of the document (ACEScg by default), so a hex color must be converted.
HEX=re.compile(r"(screen:)?#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})")
def is_hex(v):return isinstance(v,str) and HEX.fullmatch(v.strip()) is not None
def color(v):
    """A color as three render-space numbers, "#RRGGBB" (sRGB), or "screen:#RRGGBB" to end up as that exact color after the view transform."""
    if not isinstance(v,str):return vector(v)
    m=HEX.fullmatch(v.strip())
    if m is None:raise ValueError('Expected a color such as "#RRGGBB", "screen:#RRGGBB" or three numbers')
    digits=m[2] if len(m[2])==6 else "".join(x*2 for x in m[2])
    rgb=c4d.Vector(*(int(digits[i:i+2],16)/255 for i in (0,2,4)))
    conv=active().GetColorConverter()
    if not conv.IsOcioConverter():
        if m[1]:raise ValueError("A screen color needs OpenColorIO color management in the project settings")
        return rgb
    out=conv.TransformColor(rgb,c4d.COLORSPACETRANSFORMATION_OCIO_VIEW_TO_RENDERING if m[1] else c4d.COLORSPACETRANSFORMATION_OCIO_SRGB_TO_RENDERING)
    return c4d.Vector(*(max(0.0,x) for x in (out.x,out.y,out.z)))

def color_view(doc):
    if not doc.GetColorConverter().IsOcioConverter():return {"management":"basic"}
    space,display,view=doc.GetActiveOcioColorSpacesNames()[:3]
    return {"management":"ocio","render_space":space,"display":display,"view_transform":view,"view_transforms":list(doc.GetOcioViewTransformNames())}
def view_index(doc,text):
    if not doc.GetColorConverter().IsOcioConverter():raise ValueError("The view transform needs OpenColorIO color management in the project settings")
    names=list(doc.GetOcioViewTransformNames());key=text.strip().casefold()
    for i,name in enumerate(names):
        low=name.casefold()
        if low==key or (key=="neutral" and low=="un-tone-mapped") or (key=="aces" and low.startswith("aces")):return i
    raise ValueError("Unknown view transform; choose neutral, aces or one of: "+", ".join(names))

def siblings(node):
    while node:
        yield node
        node=node.GetNext()

def hierarchy(node, parent=None, depth=0):
    """Pre-order walk without recursion: production scenes can be very deep."""
    stack=[(node,parent,depth)]
    while stack:
        obj,par,dep=stack.pop()
        if obj is None:continue
        following,down=obj.GetNext(),obj.GetDown()
        yield obj,par,dep
        stack.append((following,par,dep))
        stack.append((down,obj,dep+1))

def docs(): return list(siblings(c4d.documents.GetFirstDocument()))
def active():
    doc=c4d.documents.GetActiveDocument()
    if doc is None: raise RuntimeError("No active document")
    return doc

def unique_key(obj):
    try:
        mem=obj.FindUniqueID(c4d.MAXON_CREATOR_ID)
        if mem is not None:return bytes(mem)
    except Exception:pass
    return (obj.GetType(),obj.GetName())

def alive(obj):
    try:return bool(obj.IsAlive())
    except ReferenceError:return False

def owner(obj):
    """Document that holds an entity. None when it was removed or replaced by an undo."""
    try:return obj.GetDocument()
    except (AttributeError,ReferenceError):return None

def scene_entities(doc):
    """Everything in a document that can have a handle."""
    take=doc.GetTakeData()
    roots=[obj for obj,_,_ in hierarchy(doc.GetFirstObject())]
    for obj in [*roots,*(tag for obj in roots for tag in obj.GetTags()),*doc.GetMaterials()]:
        yield obj
        for shader,_,_ in hierarchy(obj.GetFirstShader()):yield shader
    for first in (doc.GetLayerObjectRoot().GetDown(),doc.GetFirstRenderData(),take.GetMainTake() if take else None):
        for obj,_,_ in hierarchy(first):yield obj

def undo_twin(doc,old):
    """An undo swaps an entity for a twin with the same internal ID. Only a single exact match is accepted."""
    uid=unique_key(old);kind=old.GetType()
    found=[x for x in scene_entities(doc) if x.GetType()==kind and unique_key(x)==uid] if isinstance(uid,bytes) else []
    if not found:raise ValueError("Entity no longer exists")
    if len(found)>1:raise ValueError("Entity changed after an undo; list entities again")
    return found[0]

def handle(obj):
    if obj is None:return None
    uid=unique_key(obj);keys=HANDLE_INDEX.setdefault(uid,[])
    for key in list(keys):
        old=HANDLE_MAP.get(key)
        try:
            if old is not None and old==obj:return key
        except ReferenceError:old=None
        if old is None:keys.remove(key);HANDLE_MAP.pop(key,None);HANDLE_DOC.pop(key,None)
    if len(HANDLE_MAP)>=200000:
        for key in [k for k,o in HANDLE_MAP.items() if not alive(o)]:del HANDLE_MAP[key];HANDLE_DOC.pop(key,None)
        if len(HANDLE_MAP)>=200000:raise RuntimeError("Handle limit reached; restart bridge")
    key=uuid.uuid4().hex
    HANDLE_MAP[key]=obj;keys.append(key)
    HANDLE_DOC[key]=owner(obj)
    return key

def resolve(key,document=False):
    if key not in HANDLE_MAP:raise ValueError("Unknown or stale handle; list entities/documents again")
    obj=HANDLE_MAP[key]
    if document:
        if not any(obj==x for x in docs()):raise ValueError("Document closed")
    else:
        doc=active();home=owner(obj)
        try:
            if home is None and HANDLE_DOC.get(key)==doc:HANDLE_MAP[key]=obj=undo_twin(doc,obj)
            elif home!=doc:raise ValueError("Entity is not in the active document")
        except ReferenceError:raise ValueError("Entity no longer exists")
        HANDLE_DOC[key]=doc
    return obj

def meta(obj,parent=None,depth=0,kind=None):
    return {"id":handle(obj),"name":obj.GetName(),"type_id":obj.GetType(),"type":obj.GetTypeName(),"kind":kind,"parent":handle(parent),"depth":depth}
def obj_only(key):
    obj=resolve(key)
    if not isinstance(obj,c4d.BaseObject):raise ValueError("Expected object")
    return obj

def layers(doc):
    return list(hierarchy(doc.GetLayerObjectRoot().GetDown()))
ID_LEVELS=32   # Scene Nodes controls spell their names in the ID: 4 to 13 levels, and one more for a component
def descid(value):
    if isinstance(value,int):value=[value]
    if not isinstance(value,list) or not value or len(value)>ID_LEVELS or not all(isinstance(x,int) for x in value):raise ValueError("Invalid DescID")
    return c4d.DescID(*(c4d.DescLevel(x) for x in value))
def desc_parts(d):return [d[i].id for i in range(d.GetDepth())]
def world_matrix_values(m):
    scale=c4d.Vector(m.v1.GetLength(),m.v2.GetLength(),m.v3.GetLength())
    return {"position":json_value(m.off),"rotation":json_value(c4d.utils.MatrixToHPB(m)),"scale":json_value(scale)}

def xform(obj,space="local"):
    if space=="global":return world_matrix_values(obj.GetMg())
    return {"position":json_value(obj.GetRelPos()),"rotation":json_value(obj.GetRelRot()),"scale":json_value(obj.GetRelScale())}

def look_rotation(origin,target):
    """HPB rotation whose Z axis points from origin to target; cameras and lights look along Z."""
    x,y,z=(b-a for a,b in zip(origin,target))
    if x*x+y*y+z*z<1e-12:raise ValueError("look_at is at the same place as the object")
    flat=math.hypot(x,z)
    return (-math.atan2(x,z) if flat>1e-9 else 0.0,math.atan2(y,flat),0.0)
def aim(obj,target):
    """Turn an object that is already in the scene towards a world point or another object."""
    if isinstance(target,str):
        other=obj_only(target);point=other.GetMg()*other.GetMp()
    else:point=vector(target)
    m=obj.GetMg();lengths=[v.GetLength() for v in (m.v1,m.v2,m.v3)];off=m.off
    m=c4d.utils.HPBToMatrix(c4d.Vector(*look_rotation((off.x,off.y,off.z),(point.x,point.y,point.z))))
    m.v1*=lengths[0];m.v2*=lengths[1];m.v3*=lengths[2];m.off=off;obj.SetMg(m)

def set_xform(obj,p):
    if "look_at" in p and "rotation" in p:raise ValueError("Give either look_at or rotation")
    vals={k:vector(p[k]) for k in ("position","rotation","scale") if k in p}
    if p.get("space","local")=="global":
        m=obj.GetMg()
        if "rotation" in vals or "scale" in vals:
            old=world_matrix_values(m)
            # World-space PSR is decomposed. Keep a full matrix for position-only edits.
            scale=vals.get("scale",vector(old["scale"]))
            if any(abs(v)<1e-9 for v in (scale.x,scale.y,scale.z)):raise ValueError("World scale must be nonzero")
            pos=vals.get("position",m.off)
            m=c4d.utils.HPBToMatrix(vals.get("rotation",vector(old["rotation"])))
            m.v1*=scale.x;m.v2*=scale.y;m.v3*=scale.z;m.off=pos
        elif "position" in vals:m.off=vals["position"]
        obj.SetMg(m)
        return
    if "position" in vals:obj.SetRelPos(vals["position"])
    if "rotation" in vals:obj.SetRelRot(vals["rotation"])
    if "scale" in vals:obj.SetRelScale(vals["scale"])

def object_path(obj):
    """Ordinal path identifies a node even when names are duplicated."""
    indices=[]
    while obj is not None:
        index=0;prev=obj.GetPred()
        while prev is not None:index+=1;prev=prev.GetPred()
        indices.append(index);obj=obj.GetUp()
    return list(reversed(indices))

def lookup_object_path(doc,path):
    first=doc.GetFirstObject()
    for index in path:
        obj=first
        for _ in range(index):
            if obj is None:raise ValueError("Object missing from scene copy")
            obj=obj.GetNext()
        if obj is None:raise ValueError("Object missing from scene copy")
        first=obj.GetDown()
    return obj

def sample_transforms(doc,obj,frames,space):
    # Never scrub the user's scene or evaluate arbitrary scene expressions/generators.
    require_idle("no sample was taken")
    if not 1<=len(frames)<=100:raise ValueError("Sample 1–100 frames at a time")
    clone=doc.GetClone()
    if not clone:raise RuntimeError("Could not clone document")
    target=lookup_object_path(clone,object_path(obj));fps=clone.GetFps();out=[]
    for frame in frames:
        clone.SetTime(c4d.BaseTime(frame,fps))
        # Animation only; expressions and caches intentionally disabled.
        if clone.ExecutePasses(None,True,False,False,c4d.BUILDFLAGS_NONE) is False:raise RuntimeError(f"Animation evaluation failed at frame {frame}")
        out.append({"frame":frame,**xform(target,space)})
    return {"space":space,"samples":out,"note":"Keyframed transforms only; expressions, simulations and generator caches were not evaluated."}

def require_idle(outcome):
    running=render_running_flags()
    for name,what in (("external","a Picture Viewer render is running"),("editor","a viewport render is running")):
        if running[name]:raise RuntimeError(f"Cinema 4D is busy: {what}; {outcome}. Try again when it ends.")

def check_write():
    if not WRITE:raise PermissionError("Write operations disabled. Enable explicitly from Extensions > Moosh MCP: Toggle Write Access.")
    require_idle("no edit was made")
UNDO_MARK=1069799   # container ID of the marker, inside the render data that every bridge undo step contains
def mark_undo(doc):
    """Sign the open undo step. Counters cannot tell an edit by the person from a redraw, but the marker
    disappears only when this very step is undone."""
    rd=doc.GetActiveRenderData();token=uuid.uuid4().hex
    rd.GetDataInstance().SetString(UNDO_MARK,token)
    return doc,rd,token
def undo_marked():
    doc,rd,token=LAST_UNDO
    return owner(rd)==doc and rd.GetDataInstance().GetString(UNDO_MARK)==token
def undo_last(doc):
    global LAST_UNDO
    if not LAST_UNDO or LAST_UNDO[0]!=doc or not undo_marked():raise RuntimeError("No verified current bridge undo; use Cinema 4D Undo manually")
    c4d.StopAllThreads();doc.DoUndo()
    if undo_marked():   # that was a step by the person: put it back
        doc.DoRedo();c4d.EventAdd()
        raise RuntimeError("Something else changed after the last bridge edit, so nothing was undone; use Cinema 4D Undo manually")
    # Undoing an edit that was already saved leaves Cinema 4D's own mark cleared.
    doc.SetChanged();LAST_UNDO=None;c4d.EventAdd();return {"undone":True}

def change(doc,obj,fn):
    global LAST_UNDO
    check_write()
    if BATCHING:   # apply_edits owns the undo step and the refresh
        if obj is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,obj)
        return fn()
    c4d.StopAllThreads()
    doc.StartUndo()
    # A successful sentinel guarantees a failed operation rolls back only its
    # own undo block, never a pre-existing user action.
    try:
        if doc.AddUndo(c4d.UNDOTYPE_CHANGE_SMALL,doc.GetActiveRenderData()) is False:
            raise RuntimeError("Could not start a safe undo block")
        mark=mark_undo(doc)
    except BaseException:
        doc.EndUndo();raise
    try:
        if obj is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,obj)
        r=fn()
    except BaseException:
        doc.EndUndo();doc.DoUndo();LAST_UNDO=None;c4d.EventAdd();raise
    doc.EndUndo()
    c4d.EventAdd()
    LAST_UNDO=mark
    return r

# ---- Argument validation (nested batch calls never pass through the MCP SDK's own check) ----
TYPES={"string":str,"object":dict,"array":list,"boolean":bool,"null":type(None)}
def field_problem(schema,value):
    """Unknown and missing fields in one message that names the field that was probably meant, or None."""
    props=schema.get("properties",{});missing=[k for k in schema.get("required",[]) if k not in value]
    unknown=[k for k in value if k not in props] if schema.get("additionalProperties") is False else []
    if not missing and not unknown:return None
    problem="; ".join(([f"unknown field {', '.join(unknown)}"] if unknown else [])+([f"missing {', '.join(missing)}"] if missing else []))
    if not unknown:return problem
    free=[k for k in props if k not in value and k!="request_id"];meant=[]
    for k in unknown:
        close=[f for f in free if f in k.split("_") or k in f.split("_")] or difflib.get_close_matches(k,free,1,0.7) or (missing if len(missing)==1 and len(unknown)==1 else [])
        if close and close[0] not in meant:meant.append(close[0])
    return problem+(f". Did you mean {', '.join(meant)}?" if meant else f". Accepted: {', '.join(sorted(k for k in props if k!='request_id'))}")
def validate(schema,value,path="arguments"):
    if "anyOf" in schema:
        for option in schema["anyOf"]:
            try:return validate(option,value,path)
            except ValueError:pass
        raise ValueError(f"{path}: no accepted form matches")
    t=schema.get("type")
    if t in ("integer","number"):
        if isinstance(value,bool) or not isinstance(value,int if t=="integer" else (int,float)):raise ValueError(f"{path}: expected {t}")
        if isinstance(value,float) and not math.isfinite(value):raise ValueError(f"{path}: expected a finite number")
        if value<schema.get("minimum",value) or value>schema.get("maximum",value) or value<=schema.get("exclusiveMinimum",value-1):raise ValueError(f"{path}: out of range")
    elif t and not isinstance(value,TYPES[t]):raise ValueError(f"{path}: expected {t}")
    if "enum" in schema and value not in schema["enum"]:raise ValueError(f"{path}: expected one of {', '.join(map(str,schema['enum']))}")
    if "const" in schema and value is not schema["const"]:raise ValueError(f"{path}: must be {schema['const']}")
    if t=="string" and not schema.get("minLength",0)<=len(value)<=schema.get("maxLength",len(value)):raise ValueError(f"{path}: invalid length")
    if t=="array":
        if not schema.get("minItems",0)<=len(value)<=schema.get("maxItems",len(value)):raise ValueError(f"{path}: invalid number of items")
        if "items" in schema:
            for i,x in enumerate(value):validate(schema["items"],x,f"{path}[{i}]")
    if t=="object" and "properties" in schema:
        props=schema["properties"]
        problem=field_problem(schema,value)
        if problem:raise ValueError(f"{path}: {problem}")
        for k,x in value.items():
            if k in props:validate(props[k],x,f"{path}.{k}")

# ---- Atomic edit batches ----
# Only edits that go through change(), so every one of them can be rolled back.
BATCH_EDITS={"create_entity","set_transform","set_parameters","clone_entity","move_in_hierarchy","create_layer","set_entity_layer","set_layer_flags","set_keyframe","animate_parameter","remove_keyframe","remove_animation_track","add_user_data","remove_user_data","set_mesh","set_mesh_selection","set_material_surface","assign_material","create_render_data","apply_xpresso_graph","remove_entity","send_modeling_command","apply_node_material_graph","set_graph_port","remove_graph_node","create_fur","create_studio"}
REFERENCE=re.compile(r"\$(\d+)((?:\.\w+)+)")
def resolve_refs(value,results):
    """Replace "$0.id" with field id of the first call's result."""
    if isinstance(value,dict):return {k:resolve_refs(v,results) for k,v in value.items()}
    if isinstance(value,list):return [resolve_refs(v,results) for v in value]
    m=REFERENCE.fullmatch(value) if isinstance(value,str) else None
    if not m:return value
    i=int(m.group(1))
    if i>=len(results):raise ValueError(f"{value}: only earlier calls can be referenced")
    out=results[i]
    try:
        for part in m.group(2)[1:].split("."):out=out[int(part)] if isinstance(out,list) else out[part]
    except (KeyError,IndexError,ValueError,TypeError):raise ValueError(f"{value}: no such field in that result")
    return out

MATCH_LIMIT=1000
def batch_candidates(doc,kind):
    if kind=="materials":return list(doc.GetMaterials())
    if kind=="layers":return [l for l,_,_ in layers(doc)]
    found=[o for o,_,_ in hierarchy(doc.GetFirstObject())]
    return [t for o in found for t in o.GetTags()] if kind=="tags" else found
def batch_matches(doc,select):
    """Entities for one for_each. The name is the whole name; * stands for any text."""
    if not {"name","type_id","ids"}&set(select):raise ValueError("for_each needs name, type_id or ids")
    found=[obj_only(key) for key in select["ids"]] if "ids" in select else batch_candidates(doc,select.get("kind","objects"))
    if "name" in select:
        pattern=re.compile(".*".join(re.escape(part) for part in select["name"].casefold().split("*")),re.S)
        found=[o for o in found if pattern.fullmatch(o.GetName().casefold())]
    if "type_id" in select:found=[o for o in found if o.GetType()==select["type_id"]]
    if not found:raise ValueError("for_each matched nothing: "+json.dumps(select,ensure_ascii=False))
    if len(found)>MATCH_LIMIT:raise ValueError(f"for_each matched {len(found)} entities; the limit is {MATCH_LIMIT}")
    return found
def edit_each(doc,name,select,args):
    """Run one edit for every match. The target handle is filled in here."""
    schema=TOOLS[name]["inputSchema"];target=next((k for k in ("ids","id") if k in schema["properties"]),None)
    if target is None:raise ValueError(f"{name} has no target for for_each")
    if target in args:raise ValueError(f"for_each fills in {target}; leave it out")
    found=batch_matches(doc,select)
    if name=="remove_entity" and select.get("kind","objects")=="objects":   # children go with their parent
        def inside(o):
            up=o.GetUp()
            while up is not None:
                if any(up==x for x in found):return True
                up=up.GetUp()
            return False
        found=[o for o in found if not inside(o)]
    names=[o.GetName() for o in found];keys=[handle(o) for o in found]
    for more in ([{"ids":keys}] if target=="ids" else [{"id":key} for key in keys]):
        one={**args,**more};validate(schema,one);dispatch(name,one)
    return {"matched":len(keys),"names":names[:20]}

def apply_edits(calls):
    global BATCHING,LAST_UNDO
    bad=[c["name"] for c in calls if c["name"] not in BATCH_EDITS]
    if bad:raise ValueError("Not allowed in an edit batch: "+", ".join(sorted(set(bad))))
    doc=active();results=[];failure=None
    c4d.StopAllThreads()
    doc.StartUndo()
    # Guarantees this undo step is never empty, so a rollback cannot reach the user's own last action.
    doc.AddUndo(c4d.UNDOTYPE_CHANGE_SMALL,doc.GetActiveRenderData());mark=mark_undo(doc)
    BATCHING=True
    try:
        for i,call in enumerate(calls):
            try:
                args=resolve_refs(call["arguments"],results)
                args.pop("request_id",None)
                each=resolve_refs(call.get("for_each"),results)
                if each is None:validate(TOOLS[call["name"]]["inputSchema"],args)
                if call["name"]=="create_render_data" and args.get("activate",True):
                    raise ValueError("Use activate=false for render-data presets in an atomic batch")
                if call["name"]=="set_mesh_selection" and args.get("activate"):
                    raise ValueError("Editor component activation is not part of atomic batches")
                results.append(dispatch(call["name"],args) if each is None else edit_each(doc,call["name"],each,args))
            except Exception as e:
                failure=f"Edit {i} ({call['name']}) failed: {type(e).__name__}: {e}"
                break
    finally:
        BATCHING=False
        doc.EndUndo()
        if failure:doc.DoUndo()
        c4d.EventAdd()
    if failure:
        LAST_UNDO=None
        raise RuntimeError(failure+". All edits of this batch were rolled back.")
    LAST_UNDO=mark
    return {"applied":len(results),"undo_steps":1,"results":results}

# ---- Measuring and trying edits on a copy, in a Cinema 4D without a window ----
# The open Cinema 4D only writes a snapshot. The adapter starts c4dpy, which loads this file and calls run_copy().
ON_COPY=("measure_scene","test_on_copy")
COPY_FRAMES=100
OBJECT_SECONDS=60    # for switching objects off one after the other
COPY_WORKER='''import importlib.machinery,importlib.util,json,os,sys
from pathlib import Path
here=Path(__file__).resolve().parent;sys.dont_write_bytecode=True
try:
    loader=importlib.machinery.SourceFileLoader("moosh_bridge",json.loads((here/"job.json").read_text(encoding="utf-8"))["bridge"])
    bridge=importlib.util.module_from_spec(importlib.util.spec_from_loader("moosh_bridge",loader));loader.exec_module(bridge)
    answer={"ok":True,**bridge.run_copy(here)}
except BaseException as e:answer={"ok":False,"error":f"{type(e).__name__}: {e}"}
(here/"result.tmp").write_text(json.dumps(answer),encoding="utf-8");os.replace(here/"result.tmp",here/"result.json")
os._exit(0)   # a normal exit of c4dpy can hang
'''
def bench_python():
    path=Path(c4d.storage.GeGetStartupPath())/("c4dpy.exe" if os.name=="nt" else "c4dpy.app/Contents/MacOS/c4dpy")
    if not path.is_file():raise RuntimeError("c4dpy was not found beside Cinema 4D; it is needed to work on a copy")
    return path
def copy_range(doc,p):
    now=doc.GetTime().GetFrame(doc.GetFps());start=p.get("start",now);end=p.get("end",start+9)
    if not 0<end-start<COPY_FRAMES:raise ValueError(f"The frame range needs 2 to {COPY_FRAMES} frames")
    return start,end
def strings_in(value):
    if isinstance(value,str):yield value
    elif isinstance(value,(list,tuple,dict)):
        for v in value.values() if isinstance(value,dict) else value:yield from strings_in(v)
def prepare_copy(doc,name,p):
    """Check the request, then write a private snapshot for the adapter."""
    copy_range(doc,p)
    if name=="test_on_copy":
        if not p.get("calls") and "against" not in p:raise ValueError("Give calls or against")
        bad=sorted({c["name"] for c in p.get("calls",[]) if c["name"] not in BATCH_EDITS})
        if bad:raise ValueError("Not allowed in an edit batch: "+", ".join(bad))
        for i,c in enumerate(p.get("calls",[])):
            if c.get("for_each") or any(REFERENCE.search(x) for x in strings_in(c["arguments"])):continue   # only known in the copy
            try:validate(TOOLS[c["name"]]["inputSchema"],c["arguments"])
            except ValueError as e:raise ValueError(f"Edit {i} ({c['name']}): {e}") from None
        if "against" in p:
            if p.get("trusted") is not True:raise ValueError("against needs trusted=true: only scenes the person approved")
            scene_path(p["against"],True)
    if "graph" in p:obj_only(p["graph"])
    used={x for x in strings_in(p) if x in HANDLE_MAP}
    for key in used:resolve(key)
    python=bench_python();ensure_state_dir();root=STATE_DIR/"bench";root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink():raise RuntimeError("The folder for copies must not be a link")
    for old in root.glob("job-*"):   # left behind when an adapter was ended
        if old.is_dir() and not old.is_symlink() and time.time()-old.stat().st_mtime>24*3600:shutil.rmtree(old,ignore_errors=True)
    folder=root/("job-"+uuid.uuid4().hex[:12]);folder.mkdir(mode=0o700)
    try:
        # Unique IDs change when a scene is saved as a copy, so entities are found again by their place.
        places={};objects=0;filled=[]
        for i,e in enumerate(scene_entities(doc)):
            if isinstance(e,c4d.BaseObject) and objects<2000:
                objects+=1;places[handle(e)]=[i,e.GetType(),e.GetName()]
                if any(shown_size(e)):filled.append(handle(e))
            for key in HANDLE_INDEX.get(unique_key(e),[]):
                if key in used and HANDLE_MAP.get(key)==e:places[key]=[i,e.GetType(),e.GetName()]
        save_copy(doc,folder/"scene.c4d")
        (folder/"job.json").write_text(json.dumps({"tool":name,"args":p,"handles":places,"filled":filled,"frame":doc.GetTime().GetFrame(doc.GetFps()),"project":doc.GetDocumentPath(),"bridge":str(Path(__file__).resolve())}),encoding="utf-8")
        (folder/"worker.py").write_text(COPY_WORKER,encoding="utf-8")
    except Exception:shutil.rmtree(folder,ignore_errors=True);raise
    own=Path(__file__).resolve().parent.parent
    return {"folder":str(folder),"python":str(python),"modules":str(own) if own in plugin_roots() else ""}
def adopt_handles(doc,places):
    """Give entities of the copy the IDs the client knows from the open project."""
    found=list(scene_entities(doc))
    for key,(i,kind,name) in places.items():
        if i>=len(found) or found[i].GetType()!=kind or found[i].GetName()!=name:raise RuntimeError("The copy does not match the open project; try again")
        HANDLE_MAP[key]=found[i];HANDLE_DOC[key]=doc;HANDLE_INDEX.setdefault(unique_key(found[i]),[]).insert(0,key)
def open_copy(path,project,frame):
    doc=c4d.documents.LoadDocument(str(path),c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS,None)
    if doc is None:raise RuntimeError("Could not read the scene")
    if project:doc.SetDocumentPath(project)   # relative textures
    c4d.documents.InsertBaseDocument(doc);c4d.documents.SetActiveDocument(doc);doc.SetTime(c4d.BaseTime(frame,doc.GetFps()))
    return doc
def settle_copy(doc,frame,filled):
    """Build the copy once and make sure that it shows what the open project shows. Seen once in many runs: generators
    stayed empty, and every time measured after that would have been wrong."""
    evaluate(doc,frame);empty=[o for o in map(HANDLE_MAP.get,filled) if not any(shown_size(o))]
    if empty:
        print("[Moosh MCP] built again:",[o.GetName() for o in empty])
        for o in empty:o.SetDirty(c4d.DIRTYFLAGS_DATA)
        evaluate(doc,frame);empty=[o for o in empty if not any(shown_size(o))]
    if empty:raise RuntimeError("The copy does not show the same geometry as the open project; try again. Empty: "+", ".join(o.GetName() for o in empty[:8]))
def run_copy(folder):
    """Runs in c4dpy only: nothing here touches the open project."""
    global WRITE,STATE_DIR
    import maxon
    maxon.AssetDataBasesInterface.WaitForDatabaseLoading()   # Scene Nodes come from it
    job=json.loads((folder/"job.json").read_text(encoding="utf-8"));p=job["args"];WRITE=True;STATE_DIR=folder
    doc=open_copy(folder/"scene.c4d",job["project"],job["frame"]);adopt_handles(doc,job["handles"]);settle_copy(doc,job["frame"],job["filled"]);start,end=copy_range(doc,p)
    if job["tool"]=="measure_scene":return {"result":measure_graph(doc,obj_only(p["graph"]),start,end) if "graph" in p else measure_scene(doc,start,end,p.get("limit",20))}
    look=p.get("look","shape");frame=job["frame"]
    def state(d,name):
        found={**quick_measure(d,start,end)}
        if look!="none":copy_picture(d,frame,look,p,folder,name)
        return found
    before=state(doc,"before")
    if "against" in p:
        path=Path(p["against"]);doc=open_copy(path,str(path.parent),frame);start,end=copy_range(doc,{"start":start,"end":end})
        if p.get("calls"):HANDLE_MAP.clear();HANDLE_INDEX.clear();HANDLE_DOC.clear()
    done=apply_edits(p["calls"])["applied"] if p.get("calls") else 0
    after=state(doc,"after");out={"frames":[start,end],"before":before,"after":after,"edits_applied":done}
    if look=="none":return {"result":out}
    pictures=[]
    for name in ("before","after"):
        b=c4d.bitmaps.BaseBitmap()
        if b.InitWith(str(folder/(name+".png")))[0]!=c4d.IMAGERESULT_OK:raise RuntimeError("Could not read the picture")
        pictures.append(b)
    out["picture"]={"frame":frame,"size":[pictures[0].GetBw(),pictures[0].GetBh()],**picture_difference(*pictures)}
    return {"result":out,"images":["before.png","after.png"]}
def evaluate(doc,frame,*passes):
    """Milliseconds to bring the scene to a frame."""
    doc.SetTime(c4d.BaseTime(frame,doc.GetFps()));began=time.perf_counter()
    doc.ExecutePasses(None,*(passes or (True,True,True)),c4d.BUILDFLAGS_NONE);return (time.perf_counter()-began)*1000
def middle(values):return sorted(values)[len(values)//2]
def frame_times(values):return {"median":round(middle(values),2),"fastest":round(min(values),2),"slowest":round(max(values),2)}
def shown_size(obj):
    """Points and polygons an object shows itself, after generators and deformers, without its children.
    What a parent uses as its input is marked with the control bit and not shown."""
    points=polygons=0;stack=[(obj,True)]
    while stack:
        node,top=stack.pop();cache=node.GetDeformCache() or node.GetCache()
        if cache is not None:stack.append((cache,False))
        elif isinstance(node,c4d.PolygonObject) and not node.GetBit(c4d.BIT_CONTROLOBJECT):points+=node.GetPointCount();polygons+=node.GetPolygonCount()
        if not top:stack+=[(child,False) for child in siblings(node.GetDown())]
    return points,polygons
def total_size(doc):
    sizes=[shown_size(o) for o,_,_ in hierarchy(doc.GetFirstObject())]
    return sum(a for a,_ in sizes),sum(b for _,b in sizes)
def quick_measure(doc,start,end):
    evaluate(doc,start);evaluate(doc,start);times=[evaluate(doc,f) for f in range(start+1,end+1)];points,polygons=total_size(doc)
    return {"frame_ms":frame_times(times),"points":points,"polygons":polygons}
def measure_scene(doc,start,end,limit):
    evaluate(doc,start);evaluate(doc,start);objects=[(o,parent) for o,parent,_ in hierarchy(doc.GetFirstObject())]
    count=lambda o:o.GetDirty(c4d.DIRTYFLAGS_CACHE);seen=[count(o) for o,_ in objects]
    times=[evaluate(doc,f) for f in range(start+1,end+1)];steps=len(times)
    rebuilt=[count(o)-n for (o,_),n in zip(objects,seen)];still=evaluate(doc,end);whole=middle(times)
    sample=list(range(start+1,end+1,max(1,steps//5)))[:5];expressions=[]
    for f in sample:expressions.append(evaluate(doc,f,True,True,False));evaluate(doc,f,False,False,True)
    evaluate(doc,end);sizes=[shown_size(o) for o,_ in objects];points,polygons=total_size(doc)
    def active_part(i):
        o,parent=objects[i];flags=o.GetInfo()
        if flags&c4d.OBJECT_MODIFIER:return parent is not None and any(x==parent and rebuilt[j] for j,(x,_) in enumerate(objects))
        return bool(rebuilt[i] and flags&c4d.OBJECT_GENERATOR)
    todo=sorted((i for i in range(len(objects)) if active_part(i)),key=lambda i:-sizes[i][1]);saves={};began=time.monotonic();skipped=0
    for i in todo:
        if time.monotonic()-began>OBJECT_SECONDS:skipped+=1;continue
        o=objects[i][0];was=o.GetDeformMode()
        try:
            o.SetDeformMode(False);evaluate(doc,start);saves[i]=max(0.0,whole-middle([evaluate(doc,f) for f in sample]))
        finally:o.SetDeformMode(was);evaluate(doc,start)
    order=sorted((i for i in range(len(objects)) if i in saves or rebuilt[i] or sizes[i][1]),key=lambda i:(-round(saves.get(i,0.0),1),-sizes[i][1]))
    rows=[]
    for i in order[:limit]:
        o=objects[i][0];row={"id":handle(o),"name":o.GetName(),"type":o.GetTypeName(),"points":sizes[i][0],"polygons":sizes[i][1],"recalculated":f"{min(rebuilt[i],steps)}/{steps} frames"}
        if i in saves:row["saves_ms_when_off"]=round(saves[i],2)
        rows.append(row)
    return {"frames":[start,end],"frame_ms":frame_times(times),"fps_possible":round(1000/max(whole,0.01),1),"project_fps":doc.GetFps(),"unchanged_frame_ms":round(still,2),
            "animation_and_expressions_ms":round(middle(expressions),2),"points":points,"polygons":polygons,"objects":rows,"objects_listed":f"{len(rows)} of {len(order)}",**({"not_switched_off":skipped} if skipped else {})}
def own_costs(rows):
    """rows are (level, ms) in tree order; a part's ms includes the parts below it."""
    out=[]
    for i,(level,ms) in enumerate(rows):
        below=0.0
        for deeper,cost in rows[i+1:]:
            if deeper<=level:break
            if deeper==level+1:below+=cost
        out.append(round(max(0.0,ms-below),2))
    return out
def all_ports(port):
    for child in port.GetChildren():yield child;yield from all_ports(child)
def wired(port,way):return [x[0] if isinstance(x,tuple) else x for x in port.GetConnections(way)]
def measure_graph(doc,obj,start,end):
    """Time of every geometry stage of a Scene Nodes object: its output is connected to one stage after the other."""
    import maxon
    global BATCHING
    ref=obj.GetNimbusRef("net.maxon.neutron.nodespace")
    graph=ref.GetGraph() if ref else None
    if graph is None or graph.IsNullValue():raise ValueError("This object has no Scene Nodes graph")
    root=graph.GetViewRoot();inward,outward=maxon.PORT_DIR.INPUT,maxon.PORT_DIR.OUTPUT
    node_of=lambda port:port.GetAncestor(maxon.NODE_KIND.NODE);geometry=lambda port:"geometry" in str(port.GetId()).casefold()
    target=next((x for x in root.GetOutputs().GetChildren() if geometry(x) and wired(x,inward)),None)
    if target is None:raise ValueError("The graph has no connected geometry output")
    moving=set();open_ports=[x for x in root.GetInputs().GetChildren() if str(x.GetId()) in ("time","frame")]
    while open_ports:
        for port in wired(open_ports.pop(),outward):
            node=node_of(port);path=str(node.GetPath())
            if node!=root and path not in moving:moving.add(path);open_ports+=all_ports(node.GetOutputs())
    source=wired(target,inward)[0];stages=[];seen=set()
    def walk(port,level):
        node=node_of(port);path=str(node.GetPath())
        if node==root or path in seen or len(stages)>=80:return
        seen.add(path);stages.append((level,port,node))
        for inner in all_ports(node.GetInputs()):
            for before in wired(inner,inward):
                if geometry(before):walk(before,level+1)
    walk(source,0)
    def connect(port):
        def edit():graph_disconnect_input(target);port.Connect(target)
        graph_transaction(graph,edit)
    sample=list(range(start+1,end+1,max(1,(end-start)//3)))[:3]
    def cost():evaluate(doc,start);return middle([evaluate(doc,f) for f in sample])
    evaluate(doc,start);whole=cost();was=obj.GetDeformMode();obj.SetDeformMode(False);rest=cost();obj.SetDeformMode(was);times=[];began=time.monotonic();BATCHING=True
    try:
        for _,port,_ in stages:
            if time.monotonic()-began>OBJECT_SECONDS:break
            connect(port);times.append(max(0.0,cost()-rest))
    finally:connect(source);BATCHING=False
    own=own_costs([(level,ms) for (level,_,_),ms in zip(stages,times)]);rows=[]
    for (level,_,node),ms,mine in zip(stages,times,own):
        name=graph_label(node);rows.append({"level":level,"name":name.split("@")[0],"node":str(node.GetPath()),"ms":round(ms,2),"own_ms":mine,"follows_time":str(node.GetPath()) in moving})
    return {"object":obj.GetName(),"frames":[start,end],"object_ms":round(max(0.0,whole-rest),2),"rest_of_scene_ms":round(rest,2),"stages":rows,"stages_measured":f"{len(rows)} of {len(stages)}",
            "nodes":len(root.GetChildren()),"nodes_that_follow_time":len(moving)}
def copy_picture(doc,frame,look,p,folder,name):
    snap=doc.GetClone()
    if snap is None:raise RuntimeError("Snapshot clone failed")
    snap.SetDocumentPath(doc.GetDocumentPath());snap.SetTime(c4d.BaseTime(frame,snap.GetFps()));rd=snap.GetActiveRenderData()
    rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_CURRENTFRAME
    if look=="shape":
        # Without a window the hardware preview draws Redshift materials black, so it shows gray shapes only.
        rd[c4d.RDATA_RENDERENGINE]=c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE;hide_editor_drawings(rd)
        for obj,_,_ in list(hierarchy(snap.GetFirstObject())):
            for tag in obj.GetTags():
                if tag.GetType()==c4d.Ttexture:tag.Remove()
    set_output_size(rd,p,True)
    if look=="clay":rd[c4d.RDATA_RENDERENGINE]=c4d.RDATA_RENDERENGINE_REDSHIFT;set_clay(snap,rd)
    if look in ("draft","clay"):set_draft(rd)
    target=folder/("picture-"+name);target.mkdir(mode=0o700);set_passes(rd,[],target,False)
    rd[c4d.RDATA_SAVEIMAGE]=True;rd[c4d.RDATA_FORMAT]=c4d.FILTER_PNG;rd[c4d.RDATA_FORMATDEPTH]=c4d.RDATA_FORMATDEPTH_8;rd[c4d.RDATA_ALPHACHANNEL]=False;rd[c4d.RDATA_PATH]=str(target/"frame")
    bitmap=c4d.bitmaps.BaseBitmap();bitmap.Init(int(rd[c4d.RDATA_XRES]),int(rd[c4d.RDATA_YRES]),24)
    code=c4d.documents.RenderDocument(snap,rd.GetDataInstance(),bitmap,c4d.RENDERFLAGS_EXTERNAL);files=list(target.glob("*.png"))
    if code!=c4d.RENDERRESULT_OK or len(files)!=1:raise RuntimeError(f"The picture could not be rendered (code {code})")
    os.replace(files[0],folder/(name+".png"))
def picture_difference(a,b):
    """Share of pixels that visibly differ, and the average difference in percent."""
    if (a.GetBw(),a.GetBh())!=(b.GetBw(),b.GetBh()):return {"comparable":False}
    step=max(1,a.GetBw()//400);count=changed=total=0
    for y in range(0,a.GetBh(),step):
        for x in range(0,a.GetBw(),step):
            d=max(abs(u-v) for u,v in zip(a.GetPixel(x,y),b.GetPixel(x,y)));count+=1;changed+=d>5;total+=d
    return {"changed_percent":round(100*changed/count,2),"average_difference":round(100*total/count/255,2)}

# ---- Entity kinds: names of c4d constants, resolved when used ----
KINDS={
 "null":"Onull","cube":"Ocube","sphere":"Osphere","plane":"Oplane","cylinder":"Ocylinder","cone":"Ocone","torus":"Otorus","capsule":"Ocapsule","pyramid":"Opyramid","disc":"Odisc","tube":"Otube","platonic":"Oplatonic","landscape":"Ofractal",
 "spline":"Ospline","spline_circle":"Osplinecircle","spline_rectangle":"Osplinerectangle","spline_text":"Osplinetext","spline_helix":"Osplinehelix","spline_star":"Osplinestar","spline_nside":"Osplinenside","spline_arc":"Osplinearc","spline_flower":"Osplineflower","spline_formula":"Osplineformula",
 "text":"Omgtext","extrude":"Oextrude","lathe":"Olathe","sweep":"Osweep","loft":"Oloft","subdivision_surface":"Osds","symmetry":"Osymmetry","boolean":"Obooleangenerator","boole_legacy":"Oboole","instance":"Oinstance","connect":"Oconnector","array":"Oarray","volume_builder":"Ovolumebuilder","volume_mesher":"Ovolumemesher",
 "bend":"Obend","twist":"Otwist","bulge":"Obulge","taper":"Otaper","shear":"Oshear","ffd":"Offd","spherify":"Ospherify","smoothing":"Ocasmooth","displacer":"Odisplacer","spline_wrap":"Omgsplinewrap","shrink_wrap":"Oshrinkwrap",
 "cloner":"Omgcloner","matrix":"Omgmatrix","fracture":"Omgfracture","voronoi_fracture":"Omgvoronoifracture","tracer":"Omgtracer",
 "effector_plain":"Omgplain","effector_random":"Omgrandom","effector_step":"Omgstep","effector_shader":"Omgshader","effector_delay":"Omgdelay","effector_target":"Omgeffectortarget","effector_time":"Omgtime","effector_sound":"Omgsound","effector_formula":"Omgformula","effector_spline":"Omgspline",
 "camera":"Ocamera","light":"Olight","floor":"Ofloor","sky":"Osky","background":"Obackground","environment":"Oenvironment",
 "redshift_light":"Orslight","redshift_camera":"Orscamera","redshift_sun_sky":"Orssky","redshift_environment":"Orsenvironment","redshift_proxy":"Orsproxy","redshift_volume":"Orsvolume","redshift_fur":"Orsfur",
}
KIND_IDS={"redshift_fur":1070146}   # no constant in the SDK
SPLINE_TYPES={"linear":"SPLINETYPE_LINEAR","cubic":"SPLINETYPE_CUBIC","akima":"SPLINETYPE_AKIMA","bspline":"SPLINETYPE_BSPLINE","bezier":"SPLINETYPE_BEZIER"}
SCRIPT_TYPES={getattr(c4d,n,None) for n in ("Opython","Omgpython","Omgcoffee","Tpython","Fpython","Opythonfield","Xpython","ID_OPERATOR_PYTHON")}|{440000277,440000051}
def is_scripted(obj):
    """Entities that carry source code. Editing those is exec_python by another name."""
    return obj.GetType() in SCRIPT_TYPES or any(x in obj.GetTypeName().casefold() for x in ("python","coffee","c.o.f.f.e.e.","osl"))

def new_object(p):
    kind=p.get("kind")
    if "type_symbol" in p:
        if "type_id" in p:raise ValueError("Give either type_symbol or type_id")
        symbol=p["type_symbol"]
        pid=getattr(c4d,symbol,None) if re.fullmatch(r"[A-Z][A-Za-z0-9_]+",symbol) else None
        if not isinstance(pid,int) or isinstance(pid,bool):raise ValueError("Unknown entity type symbol")
        p={**p,"type_id":pid}
    if kind in ("tag","shader","video_post","material"):
        if kind=="material" and "type_id" not in p:return c4d.BaseMaterial(c4d.Mmaterial)
        if "type_id" not in p:raise ValueError(f"{kind} needs a type_id or type_symbol")
        pid=p["type_id"]
        if pid in SCRIPT_TYPES and not persistent_python_enabled():raise PermissionError("Python-bearing entities require explicit persistent Python permission in the panel")
        plugin_kind={"tag":"TAG","shader":"SHADER","video_post":"VIDEOPOST","material":"MATERIAL"}[kind]
        # Built-in tags such as Phong are only found without a plugin type.
        if c4d.plugins.FindPlugin(pid,getattr(c4d,"PLUGINTYPE_"+plugin_kind)) is None and (kind!="tag" or c4d.plugins.FindPlugin(pid) is None):raise ValueError(f"{kind} plugin {pid} is unavailable")
        ctor={"tag":c4d.BaseTag,"shader":c4d.BaseShader,"video_post":c4d.documents.BaseVideoPost,"material":c4d.BaseMaterial}[kind]
        try:entity=ctor(pid)
        except BaseException as e:raise ValueError(f"{pid} is not a {kind} type: {e}")
        if entity is None or (is_scripted(entity) and not may_edit_script_entity(entity)):raise PermissionError("Unsupported or Python-bearing entity; persistent Python requires local approval")
        return entity
    if (kind is None)==("type_id" not in p):raise ValueError("Give either named kind or type_id")
    if kind=="spline" or "points" in p:
        if kind!="spline":raise ValueError("points only applies to kind spline")
        pts=[vector(v) for v in p.get("points",[])]
        if len(pts)<2:raise ValueError("A spline needs at least two points")
        spline_type=p.get("spline_type","linear")
        sp=c4d.SplineObject(len(pts),getattr(c4d,SPLINE_TYPES[spline_type]))
        segments=p.get("segments")
        if segments:
            if sum(segment["count"] for segment in segments)!=len(pts):raise ValueError("Segment point counts must equal total vertices")
            if not sp.ResizeObject(len(pts),len(segments)):raise RuntimeError("Spline segment allocation failed")
            for i,segment in enumerate(segments):sp.SetSegment(i,segment["count"],segment.get("closed",False))
        sp.SetAllPoints(pts)
        sp[c4d.SPLINEOBJECT_CLOSED]=bool(p.get("closed",False))
        if "tangents" in p:
            if spline_type!="bezier" or len(p["tangents"])!=len(pts):raise ValueError("Bezier tangents require one left/right pair per point")
            for i,tangent in enumerate(p["tangents"]):sp.SetTangent(i,vector(tangent["left"]),vector(tangent["right"]))
        sp.Message(c4d.MSG_UPDATE)
        return sp
    type_id=p["type_id"] if kind is None else KIND_IDS.get(kind) or getattr(c4d,KINDS[kind],None)
    if type_id is None:raise ValueError(f"{kind} does not exist in this Cinema 4D version")
    if type_id in SCRIPT_TYPES and not persistent_python_enabled():raise PermissionError("Python-bearing objects require explicit persistent Python permission in the panel")
    if c4d.plugins.FindPlugin(type_id,c4d.PLUGINTYPE_OBJECT) is None:raise ValueError(f"{kind or type_id} is not available; its plugin may not be installed")
    try:obj=c4d.BaseObject(type_id)
    except BaseException as e:raise ValueError(f"Could not create {kind or type_id}: {e}")
    if is_scripted(obj) and not may_edit_script_entity(obj):raise PermissionError("Python-bearing objects require explicit persistent Python permission in the panel")
    return obj

# ---- Parameters by numeric ID or symbol ----
UNITS={"DESC_UNIT_DEGREE":"radians","DESC_UNIT_PERCENT":"fraction (1 = 100%)","DESC_UNIT_METER":"scene units"}
DATA_NAMES={"DTYPE_BOOL":"boolean","DTYPE_LONG":"integer","DTYPE_REAL":"number","DTYPE_VECTOR":"vector","DTYPE_COLOR":"color","DTYPE_NORMAL":"vector","DTYPE_STRING":"text","DTYPE_FILENAME":"file","DTYPE_TEXTURE":"file","DTYPE_TIME":"time","DTYPE_BASELISTLINK":"link","CUSTOMDATATYPE_INEXCLUDE_LIST":"object_list","FONTCHOOSER_DATA":"font"}
SKIPPED={"DTYPE_GROUP","DTYPE_SEPARATOR","DTYPE_BUTTON","DTYPE_STATICTEXT","DTYPE_CHILDREN","DTYPE_POPUP"}
def dtype_name(dtype):
    for n in (*DATA_NAMES,*SKIPPED):
        if getattr(c4d,n,None)==dtype:return DATA_NAMES.get(n) if n in DATA_NAMES else "skip"
    return "unsupported"

def param_ids(key):
    """Accept 1117, "1117", "PRIM_CUBE_LEN", "903,1000" or [903,1000]."""
    if isinstance(key,int) and not isinstance(key,bool):return [key]
    parts=key if isinstance(key,list) else str(key).split(",")
    out=[]
    for part in parts:
        if isinstance(part,int):out.append(part);continue
        part=part.strip()
        if re.fullmatch(r"-?\d+",part):out.append(int(part));continue
        v=getattr(c4d,part,None) if re.fullmatch(r"[A-Z][A-Za-z0-9_]+",part) else None
        if not isinstance(v,int) or isinstance(v,bool):raise ValueError(f"Unknown parameter symbol {part}")
        out.append(v)
    if not 1<=len(out)<=ID_LEVELS:raise ValueError("Invalid parameter ID")
    return out

def find_param(obj,ids):
    """Full DescID and description of a parameter; a bare DescID when it is not described."""
    for bc,did,_ in obj.GetDescription(c4d.DESCFLAGS_DESC_0):
        if desc_parts(did)==ids:return did,bc
        if len(ids)>1 and ids[-1] in (c4d.VECTOR_X,c4d.VECTOR_Y,c4d.VECTOR_Z) and desc_parts(did)==ids[:-1]:
            return c4d.DescID(*(did[i] for i in range(did.GetDepth())),c4d.DescLevel(ids[-1],c4d.DTYPE_REAL,0)),None
    return descid(ids),None

def convert(obj,did,bc,value):
    old=obj.GetParameter(did,c4d.DESCFLAGS_GET_0)
    kind=dtype_name(did[did.GetDepth()-1].dtype) if bc is not None else None
    if kind is None:   # e.g. one component of a vector
        kind=next((n for t,n in ((bool,"boolean"),(int,"integer"),(float,"number"),(c4d.Vector,"vector"),(str,"text"),(c4d.BaseTime,"time")) if isinstance(old,t)),"unsupported")
    number=isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)
    if kind=="boolean" and isinstance(value,(bool,int)):return bool(value)
    if kind=="integer":
        if isinstance(value,str):
            if bc is not None:
                cycle=bc.GetContainerInstance(c4d.DESC_CYCLE)
                if cycle is not None:
                    matches=[k for k,v in cycle if str(v).casefold()==value.casefold()]
                    if len(matches)==1:return matches[0]
            return param_ids(value)[0]
        if isinstance(value,bool) or number and int(value)==value:return int(value)
    if kind=="number" and number:return float(value)
    if kind=="color":return color(value)
    if kind=="vector":return vector(value)
    if kind in ("text","file") and isinstance(value,str) and len(value)<=10000:return value
    if kind=="font" and isinstance(value,str):
        # GetFontDescription returns its own BaseContainer, not a borrowed
        # reference into an EnumerateFonts container.
        clip=c4d.bitmaps.GeClipMap
        for mode in (c4d.GE_FONT_NAME_DISPLAY,c4d.GE_FONT_NAME_POSTSCRIPT):
            bc_font=clip.GetFontDescription(value.strip(),mode)
            if bc_font is None:continue
            actual=clip.GetFontName(bc_font,mode)
            if actual.casefold()!=value.strip().casefold():continue
            font=c4d.FontData();font.SetFont(bc_font);return font
        raise ValueError("Use an exact installed font display name or PostScript name")
    if kind=="time":
        if isinstance(value,dict) and isinstance(value.get("frame"),int):return c4d.BaseTime(value["frame"],active().GetFps())
        if number:return c4d.BaseTime(float(value))
    if kind=="link":return None if value is None else resolve(value)
    if kind=="object_list" and isinstance(value,list):
        data=c4d.InExcludeData()
        for x in value:data.InsertObject(resolve(x),1)
        return data
    raise ValueError(f"Value does not fit a parameter of type {kind}")

def set_values(obj,values):
    if values and is_scripted(obj) and not may_edit_script_entity(obj):raise PermissionError("Python-bearing parameters require explicit persistent Python permission in the panel")
    entries=[]
    for key,value in values.items():
        did,bc=find_param(obj,param_ids(key))
        try:entries.append((key,did,convert(obj,did,bc,value)))
        except (ValueError,TypeError) as e:raise ValueError(f"{key}: {e}")
    for key,did,value in entries:
        if value is None:obj[did]=None
        elif not obj.SetParameter(did,value,c4d.DESCFLAGS_SET_0):raise ValueError(f"Parameter {key} rejected")
    if entries:obj.Message(c4d.MSG_UPDATE)
    return {key:json_value(obj.GetParameter(did,c4d.DESCFLAGS_GET_0)) for key,did,_ in entries}

def describe(obj,limit=250,offset=0,query="",values=False):
    """Editable parameters with type, unit, range, options and optionally values."""
    out=[];matched=0;query=query.casefold()
    for bc,did,_ in obj.GetDescription(c4d.DESCFLAGS_DESC_0):
        kind=dtype_name(did[did.GetDepth()-1].dtype)
        if kind=="skip":continue
        name=bc.GetString(c4d.DESC_NAME);ident=bc.GetString(c4d.DESC_IDENT)
        if query and query not in name.casefold() and query not in ident.casefold():continue
        matched+=1
        if matched<=offset or len(out)>=limit:continue
        entry={"id":desc_parts(did),"name":name,"type":kind}
        if ident:entry["symbol"]=ident
        unit=next((label for n,label in UNITS.items() if bc.GetInt32(c4d.DESC_UNIT)==getattr(c4d,n,None)),None)
        if unit:entry["unit"]=unit
        if kind=="integer":
            cycle=bc.GetContainerInstance(c4d.DESC_CYCLE)
            if cycle is not None:entry["options"]={str(k):str(v) for k,v in list(cycle)[:60] if v}
        if values:
            try:entry["value"]=json_value(obj.GetParameter(did,c4d.DESCFLAGS_GET_0))
            except Exception:entry["value"]=None
        out.append(entry)
    return out,matched

# ---- Scene inspection ----
# ---- Animation ----
EASINGS={"linear":(1/3,1/3,2/3,2/3),"ease_in":(.42,0,1,1),"ease_out":(0,0,.58,1),"ease_in_out":(.42,0,.58,1),"overshoot":(.34,1.56,.64,1),"anticipate":(.36,0,.66,-.56)}
LOOPS={"off":"CLOOP_OFF","constant":"CLOOP_CONSTANT","continue":"CLOOP_CONTINUE","repeat":"CLOOP_REPEAT","offset_repeat":"CLOOP_OFFSETREPEAT","oscillate":"CLOOP_OSCILLATE"}
CHANNEL_IDS={"position":"ID_BASEOBJECT_REL_POSITION","rotation":"ID_BASEOBJECT_REL_ROTATION","scale":"ID_BASEOBJECT_REL_SCALE"}
def channel_ids(channel):
    """DescID parts of "position" or "position.x"."""
    group,_,axis=channel.partition(".")
    return [getattr(c4d,CHANNEL_IDS[group])]+([getattr(c4d,"VECTOR_"+axis.upper())] if axis else [])
def easing_curve(value):
    """None (Cinema 4D default), "step", or four cubic-bezier numbers."""
    if value is None or value=="step":return value
    curve=EASINGS[value] if isinstance(value,str) else tuple(value)
    if len(curve)!=4 or not all(math.isfinite(x) for x in curve) or not (0<=curve[0]<=1 and 0<=curve[2]<=1):raise ValueError("easing needs four numbers x1,y1,x2,y2 with x between 0 and 1")
    return curve
def ease_segment(curve,left,right,shape):
    """Shape the segment between two keys only; the far tangents of both keys stay as they are."""
    if shape=="step":left.SetInterpolation(curve,c4d.CINTERPOLATION_STEP);return
    x1,y1,x2,y2=shape
    seconds=right.GetTime().Get()-left.GetTime().Get();rise=right.GetValue()-left.GetValue()
    left.SetInterpolation(curve,c4d.CINTERPOLATION_SPLINE)
    for key in (left,right):
        for bit in (c4d.NBIT_CKEY_AUTO,c4d.NBIT_CKEY_CLAMP):key.ChangeNBit(bit,c4d.NBITCONTROL_CLEAR)
        key.ChangeNBit(c4d.NBIT_CKEY_BREAK,c4d.NBITCONTROL_SET)
    left.SetTimeRight(curve,c4d.BaseTime(seconds*x1));left.SetValueRight(curve,rise*y1)
    right.SetTimeLeft(curve,c4d.BaseTime(-seconds*(1-x2)));right.SetValueLeft(curve,-rise*(1-y2))

def animate(doc,obj,ids,keys,easing=None,before=None,after=None,replace=False):
    """Key one parameter of any entity. A vector or color is keyed on its three components."""
    if is_scripted(obj):raise PermissionError("Parameters of Python-bearing entities are not editable here")
    did,bc=find_param(obj,ids)
    if bc is not None and bc.GetInt32(c4d.DESC_ANIMATE,c4d.DESC_ANIMATE_ON)==c4d.DESC_ANIMATE_OFF:raise ValueError("This parameter cannot be animated")
    fps=doc.GetFps();keys=sorted(keys,key=lambda k:k["frame"])
    if len({k["frame"] for k in keys})!=len(keys):raise ValueError("Two keys share a frame")
    default=easing_curve(easing);shapes=[easing_curve(k["easing"]) if "easing" in k else default for k in keys]
    values=[convert(obj,did,bc,k["value"]) for k in keys]
    if isinstance(values[0],c4d.Vector):
        parts=[(c4d.DescID(did[0],c4d.DescLevel(axis,c4d.DTYPE_REAL,0)),[getattr(v,name) for v in values]) for axis,name in ((c4d.VECTOR_X,"x"),(c4d.VECTOR_Y,"y"),(c4d.VECTOR_Z,"z"))]
    elif isinstance(values[0],(bool,int,float)):parts=[(did,values)]
    else:raise ValueError("Only numbers, switches, vectors and colors can be keyed")
    def write():
        held=False
        for part,series in parts:
            track=obj.FindCTrack(part)
            if track is None:
                track=c4d.CTrack(obj,part);obj.InsertTrackSorted(track);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,track)
            else:doc.AddUndo(c4d.UNDOTYPE_CHANGE,track)
            curve=track.GetCurve();held=track.GetTrackCategory()!=c4d.CTRACK_CATEGORY_VALUE
            if replace:curve.FlushKeys()
            for k,value in zip(keys,series):
                tm=c4d.BaseTime(k["frame"],fps);found=curve.FindKey(tm)
                if found:key=found["key"]
                else:
                    made=curve.AddKey(tm)
                    if not made:raise RuntimeError("Cinema 4D refused the key")
                    key=made["key"];curve.SetKeyDefault(doc,made["nidx"])
                if held:key.SetGeData(curve,int(value))
                else:key.SetValue(curve,float(value))
            if not held:
                for k,shape in zip(keys,shapes):   # shape each segment that starts at a given key
                    at=curve.FindKey(c4d.BaseTime(k["frame"],fps))["idx"]
                    if shape is not None and at+1<curve.GetKeyCount():ease_segment(curve,curve.GetKey(at),curve.GetKey(at+1),shape)
            if before:track.SetBefore(getattr(c4d,LOOPS[before]))
            if after:track.SetAfter(getattr(c4d,LOOPS[after]))
        obj.Message(c4d.MSG_UPDATE)
        out={"id":handle(obj),"parameter":ids,"tracks":len(parts),"keys":len(keys)}
        if held:out["note"]="This parameter has no curve: values are held until the next key"
        return out
    return change(doc,obj,write)

def key_view(curve,i,fps,category):
    key=curve.GetKey(i);names={c4d.CINTERPOLATION_LINEAR:"linear",c4d.CINTERPOLATION_SPLINE:"spline",c4d.CINTERPOLATION_STEP:"step"}
    if category!=c4d.CTRACK_CATEGORY_VALUE:return {"frame":key.GetTime().GetFrame(fps),"value":json_value(key.GetGeData()),"interpolation":"step"}
    return {"frame":key.GetTime().GetFrame(fps),"value":key.GetValue(),"interpolation":names.get(key.GetInterpolation(),"unknown")}

# ---- Modeling ----
COPY_COMMANDS=("make_editable","current_state","connect")
SELECTION_MODES={"points":"MODELINGCOMMANDMODE_POINTSELECTION","edges":"MODELINGCOMMANDMODE_EDGESELECTION","polygons":"MODELINGCOMMANDMODE_POLYGONSELECTION"}
SELECTIONS={"points":"GetPointS","edges":"GetEdgeS","polygons":"GetPolygonS"}
INSET_TOOL,BEVEL_TOOL=450000004,431000015
def mesh_faces(raw,point_count):
    faces=[]
    if len(raw)>100000:raise ValueError("Too many faces")
    for face in raw:
        if len(face) not in (3,4) or any(isinstance(i,bool) or not isinstance(i,int) or not 0<=i<point_count for i in face):raise ValueError("Each face needs 3 or 4 valid vertex indices")
        if len(face)==4 and face[2]==face[3]:face=face[:3]
        if len(set(face))!=len(face):raise ValueError("Degenerate face")
        faces.append(tuple(face if len(face)==4 else [*face,face[-1]]))
    return faces

def mesh_edge_map(polygons):
    # Stable unique edge indices in first encounter order, and all polygon
    # occurrences of each edge. Avoid Neighbor's manifold-only restriction.
    edges=[];lookup={}
    for i,f in enumerate(polygons):
        corners=(f.a,f.b,f.c,f.d)
        for side in range(4):
            a,b=corners[side],corners[(side+1)%4]
            if a==b:continue
            key=tuple(sorted((a,b)))
            idx=lookup.get(key)
            if idx is None:
                idx=len(edges);lookup[key]=idx;edges.append({"vertices":list(key),"indices":[]})
            edges[idx]["indices"].append(i*4+side)
    return edges

def relax(points,faces,passes,chosen=None):
    """Even out bumps without shrinking (Taubin smoothing). Open borders stay in place. Points are (x,y,z)."""
    near=[set() for _ in points];uses=collections.Counter()
    for f in faces:
        ring=f[:3] if len(f)==4 and f[2]==f[3] else f
        for a,b in zip(ring,(*ring[1:],ring[0])):near[a].add(b);near[b].add(a);uses[(a,b) if a<b else (b,a)]+=1
    border={i for edge,n in uses.items() if n==1 for i in edge}
    move=[(i,tuple(near[i]),1.0/len(near[i])) for i in (range(len(points)) if chosen is None else sorted(chosen)) if near[i] and i not in border]
    pts=[tuple(p) for p in points]
    for _ in range(passes):
        for k in (0.55,-0.57):
            new=list(pts)
            for i,ring,w in move:
                x=y=z=0.0
                for j in ring:q=pts[j];x+=q[0];y+=q[1];z+=q[2]
                p=pts[i];new[i]=(p[0]+k*(x*w-p[0]),p[1]+k*(y*w-p[1]),p[2]+k*(z*w-p[2]))
            pts=new
    return pts
def mesh_pieces(faces):
    """Face indices of each separate part of a mesh."""
    up={}
    def root(a):
        while up.setdefault(a,a)!=a:up[a]=up[up[a]];a=up[a]
        return a
    for f in faces:
        first=root(f[0])
        for i in f[1:]:up[root(i)]=first
    out={}
    for n,f in enumerate(faces):out.setdefault(root(f[0]),[]).append(n)
    return list(out.values())

def shape_test(where,inside=None):
    """Test for a point and its normal in world space; all given conditions must hold."""
    if not {"inside","sphere","box","facing"}&set(where):raise ValueError("where needs inside, sphere, box or facing")
    sphere,box,facing=where.get("sphere"),where.get("box"),where.get("facing")
    if facing:
        size=math.sqrt(sum(v*v for v in facing["direction"]))
        if not size:raise ValueError("facing needs a direction that is not zero")
        way=[v/size for v in facing["direction"]];limit=math.cos(facing.get("angle",math.pi/4))
    def test(point,normal):
        if facing and normal is None:raise ValueError("facing works on polygons only")
        ok=(not sphere or sum((a-b)**2 for a,b in zip(point,sphere["center"]))<=sphere["radius"]**2) and \
           (not box or all(a<=v<=b for a,v,b in zip(box["min"],point,box["max"]))) and \
           (not facing or sum(a*b for a,b in zip(normal,way))>=limit) and (inside is None or inside(point))
        return ok!=bool(where.get("invert"))
    return test

RAYS=((0.31,0.9,0.3),(-0.8,0.21,0.56),(0.12,-0.37,-0.92))
def solid_test(doc,ids,margin=0.0):
    """Test whether a world point is inside any of these closed objects, each part grown by margin."""
    parts=[]
    for key in ids:
        mesh=joined_mesh(doc,obj_only(key));m=mesh.GetMg();pts=[m*q for q in mesh.GetAllPoints()];polys=mesh.GetAllPolygons()
        for piece in mesh_pieces([(f.a,f.b,f.c,f.d) for f in polys]):
            index={};faces=[]
            for n in piece:faces.append([index.setdefault(i,len(index)) for i in (polys[n].a,polys[n].b,polys[n].c,polys[n].d)])
            part=c4d.PolygonObject(len(index),len(faces));part.SetAllPoints([pts[i] for i in index])
            for n,f in enumerate(faces):part.SetPolygon(n,c4d.CPolygon(*f))
            part.Message(c4d.MSG_UPDATE);ray=c4d.utils.GeRayCollider()
            if not ray.Init(part,True):raise RuntimeError("Cinema 4D could not test the inside of "+obj_only(key).GetName())
            c,r=part.GetMp(),part.GetRad();parts.append((ray,part,(c.x,c.y,c.z),(r.x,r.y,r.z)))
    rays=[c4d.Vector(*d).GetNormalized() for d in RAYS]
    def inside(point):
        for ray,_,c,r in parts:
            if any(abs(v-a)>b+margin for v,a,b in zip(point,c,r)):continue
            q=c4d.Vector(*(a+(v-a)*(b/(b+margin) if margin else 1.0) for v,a,b in zip(point,c,r)));votes=0
            for d in rays:
                ray.Intersect(q,d,4*sum(r)+1);votes+=ray.GetIntersectionCount()%2
            if votes>1:return True
        return False
    return inside
def joined_mesh(doc,obj):
    """A temporary mesh of an object, with its children unless it is a mesh itself. Not part of the scene."""
    if isinstance(obj,c4d.PolygonObject):
        mesh=obj.GetClone(c4d.COPYFLAGS_NO_HIERARCHY);mesh.SetMg(obj.GetMg());return mesh
    result=c4d.utils.SendModelingCommand(command=c4d.MCOMMAND_JOIN,list=[obj],mode=c4d.MODELINGCOMMANDMODE_ALL,bc=c4d.BaseContainer(),doc=doc)
    mesh=result[0] if isinstance(result,list) and result else None
    for item in result if isinstance(result,list) else []:
        if item.GetDocument() is not None:
            m=item.GetMg();item.Remove();item.SetMg(m)
    if not isinstance(mesh,c4d.PolygonObject) or not mesh.GetPolygonCount():raise ValueError(obj.GetName()+" has no surface")
    return mesh
def world_faces(obj):
    """Center and normal of each polygon, and the points, in world space."""
    m=obj.GetMg();pts=[m*q for q in obj.GetAllPoints()];out=[]
    for f in obj.GetAllPolygons():
        a,b,c,d=(pts[i] for i in (f.a,f.b,f.c,f.d));n=(c-a).Cross(d-b if f.c!=f.d else c-b).GetNormalized()
        q=(a+b+c+d)*0.25 if f.c!=f.d else (a+b+c)*(1/3);out.append(((q.x,q.y,q.z),(n.x,n.y,n.z)))
    return out,[(q.x,q.y,q.z) for q in pts]
def shape_indices(doc,obj,kind,where):
    test=shape_test(where,solid_test(doc,[where["inside"]]) if "inside" in where else None);faces,pts=world_faces(obj)
    if kind=="polygons":return [i for i,(q,n) in enumerate(faces) if test(q,n)]
    hit=[test(q,None) for q in pts]
    if kind=="points":return [i for i,ok in enumerate(hit) if ok]
    return [i for i,edge in enumerate(mesh_edge_map(obj.GetAllPolygons())) if all(hit[v] for v in edge["vertices"])]

def neutral_tags():
    # UVs, weights, vertex maps and selection tags would need a geometric remap.
    # Tpoint and Tpolygon are the mesh itself; Cinema 4D 2027 lists them as tags.
    return {getattr(c4d,n,None) for n in ("Tpoint","Tpolygon","Tphong","Ttexture","Tdisplay","Tcompositing","Tprotection")}
def topology_tags(obj):
    """Names of the tags that depend on the point and polygon order."""
    return [t.GetName() or t.GetTypeName() for t in obj.GetTags() if t.GetType() not in neutral_tags()]
def topology_safe(obj):return not topology_tags(obj)

def model_settings(command,p):
    """Command ID, settings and the component kind the command insists on, if any."""
    bc=c4d.BaseContainer()
    def put(**values):
        for key,value in values.items():bc[getattr(c4d,"MDATA_"+key)]=value
    if command=="subdivide":put(SUBDIVIDE_HYPER=bool(p.get("smooth",False)),SUBDIVIDE_SUB=p.get("levels",1));return c4d.MCOMMAND_SUBDIVIDE,bc,None
    if command=="optimize":
        put(OPTIMIZE_TOLERANCE=float(p.get("tolerance",0.01)),OPTIMIZE_POINTS=p.get("optimize_points",True),OPTIMIZE_POLYGONS=p.get("optimize_polygons",True),OPTIMIZE_UNUSEDPOINTS=p.get("optimize_unused_points",True));return c4d.MCOMMAND_OPTIMIZE,bc,None
    if command=="mirror":
        axis={"x":0,"y":1,"z":2}[p.get("axis","x")];normal=[0.0,0.0,0.0];normal[axis]=1.0
        put(MIRROR_POINT=c4d.Vector(*(n*p.get("offset",0.0) for n in normal)),MIRROR_VECTOR=c4d.Vector(*normal),MIRROR_DUPLICATE=True,MIRROR_WELD=True,MIRROR_TOLERANCE=float(p.get("tolerance",0.01)));return c4d.MCOMMAND_MIRROR,bc,None
    if command=="extrude":
        put(EXTRUDE_OFFSET=float(p.get("offset",0.0)),EXTRUDE_PRESERVEGROUPS=p.get("group",True),EXTRUDE_ANGLE=math.pi);return c4d.ID_MODELING_EXTRUDE_TOOL,bc,"polygons"
    if command=="inset":
        put(EXTRUDEINNER_OFFSET=float(p.get("offset",0.0)),EXTRUDEINNER_PRESERVEGROUPS=p.get("group",True));return INSET_TOOL,bc,"polygons"
    if command=="bevel":
        put(BEVEL_MASTER_MODE=c4d.MDATA_BEVEL_MASTER_MODE_CHAMFER,BEVEL_OFFSET_MODE=c4d.MDATA_BEVEL_OFFSET_MODE_FIXED,BEVEL_RADIUS=float(p.get("offset",0.0)),BEVEL_SUB=p.get("levels",0),BEVEL_LIMIT=True);return BEVEL_TOOL,bc,None
    return getattr(c4d,{"triangulate":"MCOMMAND_TRIANGULATE","untriangulate":"MCOMMAND_UNTRIANGULATE","reverse_normals":"MCOMMAND_REVERSENORMALS","align_normals":"MCOMMAND_ALIGNNORMALS","split":"MCOMMAND_SPLIT","disconnect":"MCOMMAND_DISCONNECT","delete":"MCOMMAND_DELETE","melt":"MCOMMAND_MELT"}[command]),bc,None

def explode_spline(doc,obj,name):
    if not isinstance(obj,c4d.SplineObject):raise ValueError("Expected editable multi-segment spline")
    count=obj.GetSegmentCount()
    if count<2:raise ValueError("Spline has fewer than two segments")
    pts=obj.GetAllPoints();matrix=obj.GetMg();offset=0;pieces=[]
    for index in range(count):
        segment=obj.GetSegment(index);n=segment["cnt"]
        if n<2 or offset+n>len(pts):raise ValueError("Invalid spline segment geometry")
        # Independent new spline geometry; preserve interpolation and tangents.
        piece=c4d.SplineObject(n,obj.GetInterpolationType())
        piece.SetAllPoints(pts[offset:offset+n])
        piece[c4d.SPLINEOBJECT_CLOSED]=segment["closed"]
        if obj.GetTangentCount()>=offset+n and piece.GetTangentCount()>=n:
            for j in range(n):
                tangent=obj.GetTangent(offset+j);piece.SetTangent(j,tangent["vl"],tangent["vr"])
        piece.SetName((name or obj.GetName()+" Segment")+" "+str(index+1))
        piece.Message(c4d.MSG_UPDATE);pieces.append(piece);offset+=n
    if offset!=len(pts):raise ValueError("Spline segments do not cover all vertices")
    def insert():
        parent=obj.GetUp();pred=obj
        for piece in pieces:
            doc.InsertObject(piece,parent,pred);piece.SetMg(matrix);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,piece);pred=piece
        return {"source":handle(obj),"created":[meta(piece,parent,kind="object") for piece in pieces],"note":"Geometry and Bezier tangents only; original is untouched, tags and animation are not copied"}
    return change(doc,None,insert)

def model_copy(doc,obj,command,name):
    """Editable result as a new object. It is computed in the scene itself: an auxiliary document would drop material links."""
    def make():
        source=obj
        if command=="make_editable":source=obj.GetClone();doc.InsertObject(source,None,obj)
        try:
            cmd={"make_editable":c4d.MCOMMAND_MAKEEDITABLE,"current_state":c4d.MCOMMAND_CURRENTSTATETOOBJECT,"connect":c4d.MCOMMAND_JOIN}[command]
            result=c4d.utils.SendModelingCommand(command=cmd,list=[source],mode=c4d.MODELINGCOMMANDMODE_ALL,bc=c4d.BaseContainer(),doc=doc)
        finally:
            if source is not obj and alive(source) and source.GetDocument() is not None:source.Remove()
        if not isinstance(result,list) or not result:raise RuntimeError("No editable result")
        for item in result:
            if item.GetDocument() is None:doc.InsertObject(item,None,obj)
            if name:item.SetName(name[:128])
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,item)
        return [meta(item,kind="object") for item in result]
    return change(doc,None,make)

def model_edit(doc,obj,command,p):
    if not isinstance(obj,c4d.PolygonObject):raise ValueError(f"{command} needs an editable polygon object; run make_editable first and use the ID it returns")
    if command in ("extrude","inset","bevel") and not p.get("offset"):raise ValueError(f"{command} needs a nonzero offset")
    scope=p.get("selection","all")
    if command in ("split","disconnect","delete","melt") and scope=="all":raise ValueError(f"{command} works on a component selection; use set_mesh_selection and pass selection")
    if command=="melt" and scope=="polygons" or command in ("split","disconnect") and scope!="polygons":raise ValueError(f"{command} does not support selection {scope}")
    if command=="relax":
        if scope not in ("all","points"):raise ValueError("relax works on all or on selected points")
        if obj.GetPointCount()*p.get("passes",10)>1500000:raise ValueError("Too many points for that many passes; use fewer passes")
        cid=bc=needs=None
    else:cid,bc,needs=model_settings(command,p)
    if command=="bevel" and scope=="all":needs="edges"
    if needs and scope not in ("all",needs) :raise ValueError(f"{command} works on {needs}")
    if scope!="all" and getattr(obj,SELECTIONS[scope])().GetCount()==0:raise ValueError(f"No {scope} are selected; use set_mesh_selection first")
    if command=="relax":
        def smooth():
            chosen=[i for i,on in enumerate(obj.GetPointS().GetAll(obj.GetPointCount())) if on] if scope=="points" else None
            pts=relax([(q.x,q.y,q.z) for q in obj.GetAllPoints()],[(f.a,f.b,f.c,f.d) for f in obj.GetAllPolygons()],p.get("passes",10),chosen)
            obj.SetAllPoints([c4d.Vector(*q) for q in pts]);obj.Message(c4d.MSG_UPDATE)
            return {**meta(obj,kind="object"),"points":len(pts),"passes":p.get("passes",10)}
        return change(doc,obj,smooth)
    def run():
        kept=None;before=(obj.GetPointCount(),obj.GetPolygonCount())
        if scope=="all" and needs:   # these tools only see selected components
            chosen=getattr(obj,SELECTIONS[needs])();kept=chosen.GetClone();chosen.DeselectAll()
            if needs=="polygons":chosen.SelectAll(obj.GetPolygonCount()-1)
            else:
                for i,poly in enumerate(obj.GetAllPolygons()):
                    for side in range(4):
                        if side!=2 or poly.c!=poly.d:chosen.Select(i*4+side)
        mode=getattr(c4d,SELECTION_MODES[needs or scope]) if (needs or scope!="all") else c4d.MODELINGCOMMANDMODE_ALL
        result=c4d.utils.SendModelingCommand(command=cid,list=[obj],mode=mode,bc=bc,doc=doc)
        if not result:raise RuntimeError(f"Cinema 4D could not apply {command} to this mesh")
        if kept is not None:getattr(obj,SELECTIONS[needs])().DeselectAll()
        obj.Message(c4d.MSG_UPDATE)
        out={**meta(obj,kind="object"),"points":obj.GetPointCount(),"polygons":obj.GetPolygonCount(),"points_before":before[0],"polygons_before":before[1]}
        if isinstance(result,list):
            for item in result:
                if item.GetDocument() is None:doc.InsertObject(item,None,obj)
                if p.get("name"):item.SetName(p["name"][:128])
                doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,item)
            out["created"]=[meta(item,kind="object") for item in result]
        return out
    return change(doc,obj,run)

# ---- Fur and studio: ready setups, in proportion to the subject ----
# Lengths and thickness are fractions of the size; density is strands per unit of area at size 1.
FUR_STYLES={"short":(0.02,0.00045,400000.0,0.3),"plush":(0.05,0.00058,177000.0,0.8),"long":(0.13,0.0006,140000.0,1.0)}
def fur_settings(size,p):
    length,thickness,density,bend=FUR_STYLES[p.get("style","plush")]
    return {"length":p.get("length",length*size),"thickness":p.get("thickness",thickness*size),"density":density/size**2*p.get("density",1.0),"bend":bend,"curl":p.get("curl",0.25)}
def setup_color(v):
    if isinstance(v,str) and not is_hex(v):raise ValueError(f"color {v} is not a color; use #RRGGBB")
    return v
def skin_levels(polygons,size,length):
    """Subdivisions that make the polygons smaller than the fur is long, so that the edge around excluded parts is clean."""
    levels=0
    while polygons*4<=60000 and 1.7*size/math.sqrt(polygons)>0.4*length:polygons*=4;levels+=1
    return levels
def create_fur(doc,p):
    """Runs inside a batch, so that it is one undo step and leaves nothing behind when it fails."""
    if "color" in p:setup_color(p["color"])
    source=obj_only(p["id"]);mesh=isinstance(source,c4d.PolygonObject);name=p.get("name","Fur");exclude=p.get("exclude",[])
    if p.get("selected_only") and not mesh:raise ValueError("selected_only needs an editable polygon object")
    skin=joined_mesh(doc,source);r=skin.GetRad();m=skin.GetMg();size=2*max(r.x*m.v1.GetLength(),r.y*m.v2.GetLength(),r.z*m.v3.GetLength())
    if size<=0:raise ValueError(source.GetName()+" has no size")
    look=fur_settings(size,p);surface=source;bare=0
    if not mesh or exclude or p.get("selected_only"):
        drop=set()
        if p.get("selected_only"):drop={i for i,on in enumerate(source.GetPolygonS().GetAll(source.GetPolygonCount())) if not on}
        elif exclude:
            levels=skin_levels(skin.GetPolygonCount(),size,look["length"])
            if levels:
                bc=c4d.BaseContainer();bc[c4d.MDATA_SUBDIVIDE_SUB]=levels;place=skin.GetMg();doc.InsertObject(skin);skin.SetMg(place)
                done=c4d.utils.SendModelingCommand(command=c4d.MCOMMAND_SUBDIVIDE,list=[skin],mode=c4d.MODELINGCOMMANDMODE_ALL,bc=bc,doc=doc);skin.Remove();skin.SetMg(place)
                if not done:raise RuntimeError("Could not refine the skin")
        if exclude:
            inside=solid_test(doc,exclude,p.get("margin",0.15*look["length"]));drop|={i for i,(q,_) in enumerate(world_faces(skin)[0]) if inside(q)}
        bare=len(drop)
        if bare>=skin.GetPolygonCount():raise ValueError("No surface is left for the fur")
        skin.SetName(name+" skin");matrix=skin.GetMg()
        # Below a mesh it follows its movement; below a generator it would become an input of it.
        doc.InsertObject(skin,source if mesh else source.GetUp(),None if mesh else source);skin.SetMg(matrix)
        if drop:
            chosen=skin.GetPolygonS();chosen.DeselectAll()
            for i in drop:chosen.Select(i)
            if not c4d.utils.SendModelingCommand(command=c4d.MCOMMAND_DELETE,list=[skin],mode=c4d.MODELINGCOMMANDMODE_POLYGONSELECTION,bc=c4d.BaseContainer(),doc=doc):raise RuntimeError("Could not cut the skin")
        skin.SetEditorMode(c4d.MODE_OFF);skin.SetRenderMode(c4d.MODE_OFF);skin.Message(c4d.MSG_UPDATE);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,skin);surface=skin
    F="REDSHIFT_PROCFUR_"
    fur=dispatch("create_entity",{"kind":"redshift_fur","name":name,"values":{F+"BASE_MESH":handle(surface),F+"LENGTH":look["length"],F+"RADIUS":look["thickness"],F+"DENSITY":look["density"],F+"BEND":look["bend"],F+"CURL":look["curl"],F+"TAPER":0.75,F+"LENGTH_VARIATION":0.35,F+"DIRECTION_VARIATION":0.35}})
    out={"id":fur["id"],"name":fur["name"],"size":size,**look,"skin":handle(surface) if surface is not source else None,"polygons_without_fur":bare}
    material=p.get("material")
    if "color" in p:
        if material:raise ValueError("Give either color or material")
        v=p.get("color_variation",0.5)
        plush=lambda n,**more:dispatch("apply_node_material_graph",{"engine":"redshift","name":n,**more})["id"]
        material=plush(name+" plush",nodes=[{"key":"strand","asset_id":"com.redshift3d.redshift4c4d.nodes.core.hairrandomcolor"}],connections=[{"from":"strand","out":"out","to":"standardmaterial","in":"base_color"}],
            values={"strand":{"color":p["color"],"hueamount":0.04*v,"satamount":0.24*v,"valamount":0.44*v},"standardmaterial":{"refl_roughness":0.45,"refl_weight":0.35}})
        if not any(t.GetType()==c4d.Ttexture for t in source.GetTags()):
            base=plush(name+" base",values={"standardmaterial":{"base_color":p["color"],"refl_roughness":0.8,"refl_weight":0.1}})
            dispatch("assign_material",{"ids":[handle(source)],"material":base});out["base_material"]=base
    if material:dispatch("assign_material",{"ids":[fur["id"]],"material":material});out["material"]=material
    return out

def world_bounds(objects):
    """Lowest and highest corner of what these objects show, in world space."""
    low,high=[math.inf]*3,[-math.inf]*3;skip={getattr(c4d,n,None) for n in ("Olight","Ocamera","Orslight","Orscamera","Osky","Ofloor","Orssky","Orsenvironment")}|{KIND_IDS["redshift_fur"]}
    def visit(o):
        r=o.GetRad()
        if o.GetType() in skip:return
        if (r.x or r.y or r.z) and o.GetRenderMode()!=c4d.MODE_OFF:
            m,c=o.GetMg(),o.GetMp()
            for x in (-r.x,r.x):
                for y in (-r.y,r.y):
                    for z in (-r.z,r.z):
                        q=m*(c+c4d.Vector(x,y,z))
                        for i,v in enumerate((q.x,q.y,q.z)):low[i]=min(low[i],v);high[i]=max(high[i],v)
        if o.GetCache() is not None and o.GetType()!=c4d.Onull:return   # children of a generator are its input
        for child in siblings(o.GetDown()):visit(child)
    for o in objects:visit(o)
    if low[0]>high[0]:raise ValueError("These objects have no visible size")
    return low,high
def studio_layout(size,height,aspect,exposure=0.0):
    """Positions relative to the floor below the subject, seen from -Z. Area lights keep their exposure at any scale."""
    target=(0.0,0.47*height,0.0);power=2.0**exposure
    # Balanced in Redshift: a mid-gray subject stays mid-gray, on gray, dark and white backdrops.
    lights=[{"name":n,"position":[x*size,y*size,z*size],"size":s*size,"intensity":i*power,"color":c,"target":list(t)} for n,x,y,z,s,i,c,t in (
        ("Key light",-2.6,3.6,-3.6,2.4,32.0,"#FFFAF4",target),("Fill light",3.6,2.0,-3.2,3.0,6.0,"#F3F6FF",target),
        ("Rim light",0.9,3.0,1.6,0.9,16.0,"#FFF1E6",target),("Backdrop light",0.0,3.9,0.6,2.2,5.0,"#FFFFFF",(0.0,1.6*size,3.6*size)))]
    focal=70.0;half=math.atan(18.0/focal*min(1.0,1.0/aspect));distance=0.62*max(size,height)/math.sin(half)
    curve=[(-5.0+0.7*i,0.0) for i in range(9)]+[(1.4+2.2*math.sin(t*math.pi/80),2.2-2.2*math.cos(t*math.pi/80)) for t in range(41)]+[(3.6,2.2+0.7*i) for i in range(1,9)]
    return {"target":target,"lights":lights,"focal":focal,"distance":distance,"camera":(0.0,0.66*height,-distance),"backdrop":[(z*size,y*size) for z,y in curve],"half_width":10.0*size,"near":-1.2*distance}
def create_studio(doc,p):
    """Backdrop, four area lights and a camera around the subject. Runs inside a batch."""
    if "color" in p:setup_color(p["color"])
    subjects=[obj_only(i) for i in p["ids"]] if p.get("ids") else list(siblings(doc.GetFirstObject()))
    low,high=world_bounds(subjects);size=max(b-a for a,b in zip(low,high));height=high[1]-low[1];rd=doc.GetActiveRenderData()
    plan=studio_layout(size,height,rd[c4d.RDATA_XRES]/max(1,rd[c4d.RDATA_YRES]),p.get("exposure",0.0));make=lambda **a:dispatch("create_entity",a)["id"]
    group=make(kind="null",name=p.get("name","Studio"),position=[(low[0]+high[0])/2,low[1],(low[2]+high[2])/2],rotation=[p.get("angle",0.0),0.0,0.0])
    out={"id":group,"size":size,"lights":{}}
    turned=lambda q,t:list(look_rotation(q,t))
    L="REDSHIFT_LIGHT_PHYSICAL_"
    for l in plan["lights"]:
        out["lights"][l["name"]]=make(kind="redshift_light",name=l["name"],parent=group,position=l["position"],rotation=turned(l["position"],l["target"]),
            values={"REDSHIFT_LIGHT_TYPE":3,L+"AREA_SIZEX":l["size"],L+"AREA_SIZEY":l["size"],L+"INTENSITY":l["intensity"],L+"COLOR":l["color"],L+"AREA_VISIBLE_IN_RENDER":False})
    if p.get("backdrop",True):
        loft=make(kind="loft",name="Backdrop",parent=group,values={"LOFTOBJECT_SUBX":200,"LOFTOBJECT_SUBY":2})
        curve=[(min(plan["near"],plan["backdrop"][0][0]*2),0.0),*plan["backdrop"]]
        for x in (-plan["half_width"],plan["half_width"]):make(kind="spline",name="Backdrop curve",parent=loft,points=[[x,y,z] for z,y in curve])
        paint=dispatch("apply_node_material_graph",{"engine":"redshift","name":"Backdrop","values":{"standardmaterial":{"base_color":p.get("color","#A5A29E"),"refl_roughness":0.6,"refl_weight":0.25}}})["id"]
        dispatch("assign_material",{"ids":[loft],"material":paint});out.update(backdrop=loft,backdrop_material=paint)
    if p.get("camera",True):
        at=list(plan["camera"]);out["camera"]=make(kind="redshift_camera",name="Studio camera",parent=group,position=at,rotation=turned(at,plan["target"]),values={"RSCAMERAOBJECT_FOCAL_LENGTH":plan["focal"]})
    if render_engine(rd)!="redshift":out["note"]="These lights need Redshift; set render_engine to redshift with set_document_settings"
    return out
def ready_setup(name,p):
    """One undo step, and nothing left behind when a part of the setup fails."""
    build={"create_fur":create_fur,"create_studio":create_studio}[name]
    doc=c4d.documents.GetActiveDocument()
    if BATCHING:return build(doc,p)
    out=apply_edits([{"name":name,"arguments":p}])["results"][0]
    view=doc.GetActiveBaseDraw() if out.get("camera") else None
    if view is not None:view.SetSceneCamera(obj_only(out["camera"]));out["camera_active"]=True;c4d.EventAdd()   # not an edit, so undo still works
    return out

# ---- 3D file formats ----
IMPORTS=(".c4d",".fbx",".obj",".abc",".usd",".usda",".usdc",".usdz",".gltf",".glb",".stl")
EXPORTS={".fbx":"FORMAT_FBX_EXPORT",".obj":"FORMAT_OBJ2EXPORT",".abc":"FORMAT_ABCEXPORT",".usda":"FORMAT_USDEXPORT",".usdc":"FORMAT_USDEXPORT",".usdz":"FORMAT_USDEXPORT",".gltf":"FORMAT_GLTFEXPORT",".glb":"FORMAT_GLTFEXPORT",".stl":"FORMAT_STL_EXPORT"}
USD_ASCII,USD_BINARY,USD_CURRENT,USD_MANUAL,GLTF_TEXT,GLTF_BINARY=1003,1004,1040,1044,1028,1029
def export_options(ext,start,end,fps):
    """Settings the exporter needs so that the file really is what its extension says."""
    animated=start is not None
    if ext in (".glb",".gltf"):return {"GLTFEXPORTER_FILEFORMAT":GLTF_BINARY if ext==".glb" else GLTF_TEXT,"GLTFEXPORTER_PSRANIMATIONS":animated,"GLTFEXPORTER_MORPHANIMATIONS":animated}
    if ext.startswith(".usd"):
        out={"USDEXPORTER_FILEFORMAT":USD_ASCII if ext==".usda" else USD_BINARY,"USDEXPORTER_ZIP":ext==".usdz","USDEXPORTER_ANIMATION_FRAMES":USD_MANUAL if animated else USD_CURRENT}
        if animated:out.update(USDEXPORTER_ANIMATION_TIMEFROM=c4d.BaseTime(start,fps),USDEXPORTER_ANIMATION_TIMETO=c4d.BaseTime(end,fps))
        return out
    if ext==".abc":return {"ABCEXPORT_SELECTION_ONLY":False,"ABCEXPORT_SPLINES":True,"ABCEXPORT_FRAME_START":start,"ABCEXPORT_FRAME_END":end}
    if ext==".fbx":return {"FBXEXPORT_SELECTION_ONLY":False,"FBXEXPORT_TRACKS":animated,"FBXEXPORT_BAKE_ALL_FRAMES":False}
    return {}
def export_scene(doc,p):
    path=Path(p["path"]).expanduser();ext=path.suffix.lower()
    if not path.is_absolute() or ext not in EXPORTS:raise ValueError("Expected an absolute path ending in "+", ".join(EXPORTS))
    path=path.resolve()
    if not path.parent.is_dir():raise ValueError("The destination folder does not exist")
    taken=[f.name for f in (path,*([path.with_suffix(".mtl")] if ext==".obj" else [])) if f.exists()]
    if taken:raise ValueError("Existing files are never overwritten: "+", ".join(taken))
    fps=doc.GetFps();now=doc.GetTime().GetFrame(fps);start=end=None
    if p.get("animation"):
        start,end=p.get("start",doc.GetMinTime().GetFrame(fps)),p.get("end",doc.GetMaxTime().GetFrame(fps))
        if start>end or end-start>10000:raise ValueError("Invalid or oversized frame range")
        if ext in (".obj",".stl"):raise ValueError(f"{ext} export is a single frame; use abc, fbx, usd or gltf for animation")
    options=export_options(ext,start,end,fps)
    if ext==".abc" and start is None:options.update(ABCEXPORT_FRAME_START=now,ABCEXPORT_FRAME_END=now)
    source=doc
    if p.get("ids"):
        source=c4d.documents.IsolateObjects(doc,[obj_only(i) for i in p["ids"]])
        if source is None:raise RuntimeError("Could not isolate the given objects")
        source.SetFps(fps);source.SetMinTime(doc.GetMinTime());source.SetMaxTime(doc.GetMaxTime());source.SetTime(doc.GetTime())
    fid=getattr(c4d,EXPORTS[ext]);plugin=c4d.plugins.FindPlugin(fid,c4d.PLUGINTYPE_SCENESAVER);box={}
    if plugin is None or not plugin.Message(c4d.MSG_RETRIEVEPRIVATEDATA,box) or "imexporter" not in box:raise RuntimeError(f"The {ext} exporter is not available")
    exporter=box["imexporter"];previous={}
    earlier=set(path.parent.iterdir())
    try:
        for key,value in options.items():   # these are the user's own export preferences: restored below
            pid=getattr(c4d,key);previous[pid]=exporter[pid];exporter[pid]=value
        ok=c4d.documents.SaveDocument(source,str(path),c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,fid)
    finally:
        for pid,value in previous.items():exporter[pid]=value
    if not ok or not path.is_file() or path.stat().st_size==0:raise RuntimeError("Export failed")
    return {"path":str(path),"format":ext[1:],"size":path.stat().st_size,"frames":[start,end] if start is not None else [now,now],"other_files":sorted(f.name for f in set(path.parent.iterdir())-earlier if f!=path)}

OCTANE_MATERIALS={1029501,1029622}   # Octane material and mix material
SPACES={"net.maxon.nodespace.standard":"standard","com.redshift3d.redshift4c4d.class.nodespace":"redshift"}
CHANNELS=("COLOR","DIFFUSION","LUMINANCE","TRANSPARENCY","REFLECTION","ENVIRONMENT","FOG","BUMP","NORMAL","ALPHA","GLOW","DISPLACEMENT")
def node_spaces(mat):return [str(i) for i,_ in (mat.GetAllNimbusRefs() or [])]
def material_engine(mat):
    spaces=node_spaces(mat)
    if spaces:return "+".join(SPACES.get(x,x) for x in spaces)+" nodes"
    name=mat.GetTypeName().casefold()
    if mat.GetType() in OCTANE_MATERIALS or "octane" in name:return "octane"
    if mat.GetType()==c4d.Mrsgraph:return "redshift legacy graph"
    return "standard" if mat.GetType()==c4d.Mmaterial else name

def render_engine(rd):
    names={getattr(c4d,"RDATA_RENDERENGINE_"+n,None):n.casefold() for n in ("STANDARD","PHYSICAL","REDSHIFT","PREVIEWHARDWARE")}
    value=rd[c4d.RDATA_RENDERENGINE]
    if value in names:return names[value]
    plugin=c4d.plugins.FindPlugin(value,c4d.PLUGINTYPE_VIDEOPOST)
    return plugin.GetName() if plugin else str(value)

def renderer_capabilities(doc):
    """Read-only registry discovery. Presence is not proof of render/licensing success."""
    rd=doc.GetActiveRenderData()
    active_id=int(rd[c4d.RDATA_RENDERENGINE])
    relevant={"redshift":[], "octane":[]}
    posts=[]
    issues=[]
    for kind,symbol in (("video_post","PLUGINTYPE_VIDEOPOST"),("material","PLUGINTYPE_MATERIAL"),("object","PLUGINTYPE_OBJECT"),("shader","PLUGINTYPE_SHADER")):
        flag=getattr(c4d,symbol,None)
        if flag is None:continue
        try:plugins=c4d.plugins.FilterPluginList(flag,True)
        except Exception as exc:
            issues.append({"kind":kind,"error":type(exc).__name__})
            continue
        for plugin in plugins:
            try:
                row={"id":int(plugin.GetID()),"name":str(plugin.GetName()),"kind":kind}
            except (TypeError,ValueError,AttributeError):continue
            if kind=="video_post":posts.append(row)
            for engine,items in relevant.items():
                if engine in row["name"].casefold():items.append(row)
    builtins=[]
    for name in ("STANDARD","PHYSICAL","REDSHIFT","PREVIEWHARDWARE"):
        value=getattr(c4d,"RDATA_RENDERENGINE_"+name,None)
        if isinstance(value,int):builtins.append({"id":value,"name":name.casefold()})
    for rows in (posts,*relevant.values()):rows.sort(key=lambda row:(row["kind"],row["name"].casefold(),row["id"]))
    return {"active":{"id":active_id,"name":render_engine(rd)},"builtin_engine_ids":builtins,
            "video_post_registrations":posts,
            "renderer_registrations":{k:{"detected":bool(v),"plugins":v} for k,v in relevant.items()},
            "issues":issues,"note":"Registration is not a license, GPU, or live render test. Only explicit safe render tests confirm availability."}

def octane_renderer_id(doc):
    """Only offer an Octane smoke render when an unambiguous renderer is registered."""
    rows=renderer_capabilities(doc)["renderer_registrations"]["octane"]["plugins"]
    ids={row["id"] for row in rows if row["kind"]=="video_post" and
         re.sub(r"[^a-z0-9]","",row["name"].casefold()) in {"octanerender","octanerenderer"}}
    return next(iter(ids)) if len(ids)==1 else None

def scene_textures(doc,resolved=True):
    found=[]
    flags=c4d.ASSETDATA_FLAG_TEXTURESONLY|(0 if resolved else c4d.ASSETDATA_FLAG_DONOTRESOLVE)
    c4d.documents.GetAllAssetsNew(doc,False,"",flags,found)
    return found

def is_relative(name):
    if not name:return False
    if name.casefold().startswith("relative:"):return True
    return "://" not in name and not Path(name).is_absolute() and not re.match(r"[A-Za-z]:[\\/]|[/\\]",name)

def camera_from_handle(key):
    if key is None:return None
    cam=obj_only(key)
    allowed={getattr(c4d,k,None) for k in ("Ocamera","Orscamera")}
    if cam.GetType() not in allowed:raise ValueError("Expected a scene camera")
    return cam

def renderdata_from_handle(key):
    if key is None:return None
    rd=resolve(key)
    if not isinstance(rd,c4d.documents.RenderData):raise ValueError("Expected render settings")
    return rd

def take_from_handle(doc,key):
    td=doc.GetTakeData();node=resolve(key)
    if not any(node==t for t,_,_ in hierarchy(td.GetMainTake())):raise ValueError("Expected a take in the active document")
    return node

def renderer_id(value):
    if isinstance(value,str):return getattr(c4d,"RDATA_RENDERENGINE_"+value.upper())
    if isinstance(value,int) and not isinstance(value,bool):
        if value in {getattr(c4d,"RDATA_RENDERENGINE_"+x,None) for x in ("STANDARD","PHYSICAL","REDSHIFT","PREVIEWHARDWARE")}:return value
        plugin=c4d.plugins.FindPlugin(value,c4d.PLUGINTYPE_VIDEOPOST)
        if plugin is not None and plugin.GetInfo() & c4d.PLUGINFLAG_VIDEOPOST_ISRENDERER:return value
    raise ValueError("Unknown/unavailable renderer: use a known engine name or installed renderer plugin ID")

def set_renderer_id(doc,rd,pid):
    # A renderer represented by a video post also needs that video post
    # in the RenderData (setting the ID alone need not create it).
    plugin=c4d.plugins.FindPlugin(pid,c4d.PLUGINTYPE_VIDEOPOST)
    if plugin is not None and plugin.GetInfo() & c4d.PLUGINFLAG_VIDEOPOST_ISRENDERER:
        if not any(vp.GetType()==pid for vp in siblings(rd.GetFirstVideoPost())):
            vp=c4d.documents.BaseVideoPost(pid)
            if vp is None:raise RuntimeError("Renderer video post could not be initialized")
            rd.InsertVideoPost(vp);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,vp)
    rd[c4d.RDATA_RENDERENGINE]=pid

def project_file(doc):
    """Full path of an open project, or None while it has no file."""
    return str(Path(doc.GetDocumentPath())/doc.GetDocumentName()) if doc.GetDocumentPath() else None
def document_view(doc):
    fps=doc.GetFps();rd=doc.GetActiveRenderData();td=doc.GetTakeData();bd=doc.GetActiveBaseDraw()
    cam=bd.GetSceneCamera(doc) if bd else None
    editor=bd.GetEditorCamera() if bd else None
    view=cam or editor
    return {"color":color_view(doc),"name":doc.GetDocumentName(),"fps":fps,"frame":doc.GetTime().GetFrame(fps),"start":doc.GetMinTime().GetFrame(fps),"end":doc.GetMaxTime().GetFrame(fps),"width":rd[c4d.RDATA_XRES],"height":rd[c4d.RDATA_YRES],"render_engine":render_engine(rd),"path":doc.GetDocumentPath(),"unsaved_changes":bool(doc.GetChanged()),"render_data":handle(rd),"active_camera":handle(cam) if cam is not None and cam.GetDocument()==doc else None,"active_take":handle(td.GetCurrentTake()) if td else None,"viewport_camera":xform(view,"global") if view else None}

def scene_summary(doc):
    types=collections.Counter();meshes=[];points=polygons=hidden=objects=depth=0;used=set();lights=[];cameras=[]
    light_types={getattr(c4d,n,None) for n in ("Olight","Orslight")};camera_types={getattr(c4d,n,None) for n in ("Ocamera","Orscamera")}
    for o,_,dep in hierarchy(doc.GetFirstObject()):
        objects+=1;depth=max(depth,dep+1);types[o.GetTypeName()]+=1
        if o.GetRenderMode()==c4d.MODE_OFF:hidden+=1
        if isinstance(o,c4d.PolygonObject):
            points+=o.GetPointCount();polygons+=o.GetPolygonCount();meshes.append((o.GetPolygonCount(),objects,o))
        if o.GetType() in light_types:lights.append(o)
        if o.GetType() in camera_types:cameras.append(o)
        for tag in o.GetTags():
            if tag.GetType()==c4d.Ttexture:
                m=tag[c4d.TEXTURETAG_MATERIAL]
                if m is not None:used.add(unique_key(m))
    mats=doc.GetMaterials();textures=scene_textures(doc);rd=doc.GetActiveRenderData()
    unused=[m for m in mats if unique_key(m) not in used]
    missing=[t for t in textures if not t.get("exists")]
    brief=lambda o:{"id":handle(o),"name":o.GetName()}
    return {"document":doc.GetDocumentName(),"path":doc.GetDocumentPath(),"objects":objects,"max_depth":depth,"render_hidden_objects":hidden,
            "object_types":dict(types.most_common(40)),
            "editable_meshes":{"count":len(meshes),"points":points,"polygons":polygons,"heaviest":[{**brief(o),"polygons":n} for n,_,o in sorted(meshes,reverse=True)[:10]]},
            "note":"Mesh totals cover editable polygon objects only, not generator or clone output.",
            "lights":[brief(o) for o in lights[:50]],"cameras":[brief(o) for o in cameras[:50]],
            "materials":{"count":len(mats),"by_engine":dict(collections.Counter(material_engine(m) for m in mats)),"unassigned_count":len(unused),"unassigned":[brief(m) for m in unused[:50]]},
            "textures":{"count":len(textures),"missing_count":len(missing),"missing":[t.get("filename","") for t in missing[:50]]},
            "takes":sum(1 for _ in hierarchy(doc.GetTakeData().GetMainTake())) if doc.GetTakeData() else 0,"layers":len(layers(doc)),
            "render":{"engine":render_engine(rd),"width":rd[c4d.RDATA_XRES],"height":rd[c4d.RDATA_YRES]}}

def inspect_material(mat,limit,offset,query):
    if not isinstance(mat,c4d.BaseMaterial):raise ValueError("Expected material")
    out={"material":meta(mat,kind="material"),"engine":material_engine(mat)}
    spaces=node_spaces(mat)
    if spaces:
        out["graphs"]=[{"space":x,**graph_detail(material_graph(mat,x),limit,offset,query)} for x in spaces]
        return out
    if mat.GetType()==c4d.Mmaterial:
        out["enabled_channels"]=[c.casefold() for c in CHANNELS if getattr(c4d,"MATERIAL_USE_"+c,None) is not None and mat[getattr(c4d,"MATERIAL_USE_"+c)]]
    params,matched=describe(mat,limit,offset,query,True)
    out["parameters"]=params;out["matched_parameters"]=matched
    out["shaders"]=[]
    for sh,par,dep in hierarchy(mat.GetFirstShader()):
        if len(out["shaders"])>=60:out["shaders_truncated"]=True;break
        values,_=describe(sh,40,0,"",True)
        out["shaders"].append({**meta(sh,par,dep,"shader"),"parameters":[v for v in values if v.get("value") not in (None,"")]})
    if out["engine"]=="redshift legacy graph":out["note"]="Legacy XPresso-based Redshift graph: wires are not listed. Convert it to a node material to inspect them."
    return out

def absolute_textures(doc):
    """Store the full path of every texture found next to the file, so that the document can be saved elsewhere."""
    import maxon
    for t in scene_textures(doc):
        owner=t.get("owner");name=t.get("filename","")
        if owner is None or not t.get("exists") or is_relative(name) or "://" in name:continue
        if t.get("nodePath"):
            graph=owner.GetNodeMaterialReference().GetGraph(maxon.Id(t["nodeSpace"]))
            with graph.BeginTransaction() as transaction:
                graph.GetNode(maxon.NodePath(t["nodePath"])).SetPortValue(maxon.Url(name));transaction.Commit()
        elif t.get("paramId",-1)!=-1:owner[t["paramId"]]=name
def merge_usd(doc,path,flags):
    """Merge USD through a temporary .c4d file. Cinema 4D 2027.1 crashes when a USD file is merged directly after an earlier USD import was removed or undone."""
    import tempfile
    loaded=c4d.documents.LoadDocument(str(path),c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS,None)
    if loaded is None:raise RuntimeError("Could not read the USD file")
    absolute_textures(loaded)
    with tempfile.TemporaryDirectory(prefix="moosh-mcp-usd-") as folder:
        copy=str(Path(folder)/(path.stem+".c4d"))
        if not c4d.documents.SaveDocument(loaded,copy,c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("Could not convert the USD file")
        if not c4d.documents.MergeDocument(doc,copy,flags,None):raise RuntimeError("Merge failed")
def scene_path(value,existing=False,types=(".c4d",)):
    path=Path(value).expanduser()
    if not path.is_absolute() or path.suffix.lower() not in types:raise ValueError("Expected absolute local path ending in "+", ".join(types))
    path=path.resolve(strict=existing)
    if existing and not path.is_file():raise ValueError("Not a regular scene file")
    if not existing and (path.exists() or not path.parent.is_dir()):raise ValueError("Destination must not exist and must have an existing parent folder")
    return path
def save_copy(doc,path):
    snap=doc.GetClone()
    if not snap:raise RuntimeError("Could not clone document")
    if not c4d.documents.SaveDocument(snap,str(path),c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("Save failed")
    if not path.is_file() or path.stat().st_size==0:raise RuntimeError("Saved file not found")
    return {"path":str(path),"size":path.stat().st_size}
def save_project(doc,p):
    """Save the open project itself: to its own file, or to a new file that it then becomes."""
    if p.get("copy"):
        if "path" not in p:raise ValueError("A copy needs a path")
        return {**save_copy(doc,scene_path(p["path"])),"copy":True}
    folder,name=doc.GetDocumentPath(),doc.GetDocumentName()
    if "path" in p:path=scene_path(p["path"])
    else:
        path=Path(folder)/name
        if not folder or path.suffix.lower()!=".c4d" or not path.parent.is_dir():raise ValueError("This project has no .c4d file yet; give a path")
    if not os.access(path if path.exists() else path.parent,os.W_OK):raise PermissionError("No permission to write to "+str(path))
    moved=[]
    if folder and Path(folder).resolve()!=path.parent.resolve():moved=sorted({t["filename"] for t in scene_textures(doc,False) if is_relative(t.get("filename",""))})
    renamed="path" in p
    # Renaming marks the project as changed, so it has to happen before the save.
    if renamed:doc.SetDocumentPath(str(path.parent));doc.SetDocumentName(path.name)
    try:
        if not c4d.documents.SaveDocument(doc,str(path),c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("Save failed")
        if not path.is_file() or path.stat().st_size==0:raise RuntimeError("Saved file not found")
    except Exception:
        if renamed:doc.SetDocumentPath(folder);doc.SetDocumentName(name)
        doc.SetChanged();raise
    c4d.EventAdd()
    out={"path":str(path),"size":path.stat().st_size,"unsaved_changes":bool(doc.GetChanged())}
    if moved:out.update(relative_textures=moved[:50],note="These textures were found through the old folder; copy them beside the new file.")
    return out
# Asset Browser: descriptions are metadata-only; never load content to search.
# Public 2027 SDK examples/io/asset_metadata.py and asset_types.py describe
# metadata keys, repository lookup, asset URLs, and insertion/creation APIs.
ASSET_SUBTYPE_NAMES={"object":"Object","material":"Material","scene":"Scene",
                     "image":"MediaImage","movie":"MediaMovie"}
ASSET_TYPE_ALIASES={"model":"object","texture":"image"}

def asset_text(value):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD",str(value)).casefold()
                   if not unicodedata.combining(c)).strip()

def asset_meta_value(metadata,maxon,key,default=None):
    try:
        value=metadata.Get(getattr(maxon.ASSETMETADATA,key))
        return default if value is None else value
    except Exception:
        return default

def asset_ids(value):
    if value is None:return []
    if isinstance(value,str):return [value] if value else []
    try:return [str(item) for item in value if item]
    except TypeError:return [str(value)] if value else []

def asset_kind(metadata,maxon):
    subtype=asset_meta_value(metadata,maxon,"SubType",maxon.Id())
    for kind,suffix in ASSET_SUBTYPE_NAMES.items():
        expected=getattr(maxon.ASSETMETADATA,"SubType_ENUM_"+suffix,None)
        if expected is not None and subtype==expected:return kind
    return "file"

def asset_url(desc,maxon):
    # Logical asset:// URLs are safe to return as references. Never expose the
    # physical repository URL (it could contain credentials or personal paths).
    try:
        url=str(maxon.AssetInterface.GetAssetUrl(desc,True))
        if url.startswith("asset:///"):return url
    except Exception:
        pass
    return None

def asset_rank(row,query):
    q=asset_text(query)
    name=asset_text(row["name"]);aid=asset_text(row["asset_id"])
    categories=asset_text(" ".join(row.get("category_path",[])+row.get("category_ids",[])))
    keywords=asset_text(" ".join(row.get("keywords",[])+row.get("keyword_ids",[])))
    words=q.split()
    if not all(any(word in field for field in (name,aid,categories,keywords)) for word in words):
        return None
    if q and q==aid:return 10000
    if q and q==name:return 8000
    return (2000 if q and q in name else 0)+(1000 if q and name.startswith(q) else 0)+sum(
        100*(word in name)+50*(word in keywords)+25*(word in categories)+10*(word in aid)
        for word in words)

def asset_search(query,limit,node=False,asset_type="all",category=None,keywords=None,semantic=False):
    import maxon
    repo=maxon.AssetInterface.GetUserPrefsRepository()
    if not repo:raise RuntimeError("Asset Browser repository unavailable")
    query=query.strip();keywords=keywords or []
    requested=ASSET_TYPE_ALIASES.get(asset_type,asset_type)
    if not query and not category and not keywords and requested=="all":
        raise ValueError("Enter a search term or narrow by category, keywords or asset_type")
    lang=maxon.Resource.GetCurrentLanguage()
    group="node" if node else requested if requested in ("category","keyword") else "file"
    kind_types={"node":maxon.AssetTypes.NodeTemplate,"category":maxon.AssetTypes.Category,
                "keyword":maxon.AssetTypes.Keyword,"file":maxon.AssetTypes.File}
    typ=kind_types[group]()
    deadline=time.monotonic()+5
    out=[];labels={};catpaths={};seen=set();scanned=0;matched=0;metadata_failures=0;ended=False
    category_filter=asset_text(category or "")
    keyword_filters=[asset_text(x) for x in keywords]
    def named_asset(kind,aid):
        k=(kind,aid)
        if k not in labels:
            label=aid;parent=""
            try:
                d=repo.FindLatestAsset(kind_types[kind]().GetId(),maxon.Id(aid),maxon.Id(),maxon.ASSET_FIND_MODE.LATEST)
                if d:
                    label=str(d.GetMetaString(maxon.OBJECT.BASE.NAME,lang,aid)) or aid
                    parent=str(asset_meta_value(d.GetMetaData(),maxon,"Category","") or "")
            except Exception:pass
            labels[k]=(label[:128],parent)
        return labels[k]
    def category_path(category_id):
        if category_id in catpaths:return catpaths[category_id]
        ids=[];names=[];cid=category_id
        while cid and cid not in ids and len(ids)<16:
            ids.append(cid)
            label,cid=named_asset("category",cid)
            names.append(label)
        result=(list(reversed(names)),list(reversed(ids)))
        catpaths[category_id]=result
        return result
    def sort_key(row):return (-row["score"],asset_text(row["name"]),row["asset_id"])
    def receive(asset):
        nonlocal scanned,matched,metadata_failures,ended
        if time.monotonic()>deadline or scanned>=50000:
            ended=True;return False
        scanned+=1
        aid=str(asset.GetId())
        if aid in seen:return True
        seen.add(aid)
        try:
            md=asset.GetMetaData()
            label=str(asset.GetMetaString(maxon.OBJECT.BASE.NAME,lang,""))[:256]
        except Exception:
            metadata_failures+=1;return True
        kind=asset_kind(md,maxon) if group=="file" else group
        if requested!="all" and kind!=requested:return True
        cid=str(asset_meta_value(md,maxon,"Category","") or "")
        cats,catids=category_path(cid)
        if category_filter and not (category_filter in {asset_text(x) for x in cats+catids}
                 or category_filter==asset_text("/".join(cats))):return True
        keyids=list(dict.fromkeys(asset_ids(asset_meta_value(md,maxon,"Keywords"))+
                                  asset_ids(asset_meta_value(md,maxon,"UserKeywords"))))[:64]
        keynames=[named_asset("keyword",kid)[0] for kid in keyids]
        if any(f not in {asset_text(x) for x in keynames+keyids} for f in keyword_filters):return True
        row={"asset_id":aid,"name":label,"type":str(asset.GetTypeId()),"asset_type":kind,
             "category_id":cid or None,"category_path":cats,"category_ids":catids,
             "keywords":keynames,"keyword_ids":keyids}
        score=asset_rank(row,query)
        if score is None:return True
        # Delay expensive URL and version resolution until after filtering.
        try:row["version"]=str(asset.GetVersion())
        except Exception:pass
        url=asset_url(asset,maxon)
        if url:row["url"]=url
        row["score"]=score
        matched+=1
        out.append(row)
        # Keep only top candidates while scanning a large production library.
        if len(out)>=max(limit*2,100):
            out.sort(key=sort_key)
            del out[limit:]
        return True
    completed=repo.FindAssets(typ.GetId(),maxon.Id(),maxon.Id(),maxon.ASSET_FIND_MODE.LATEST,receive)
    out.sort(key=sort_key)
    truncated=ended or completed is False
    result={"assets":out[:limit],"ranking":"lexical_all_words","semantic_requested":bool(semantic),
            "scanned":scanned,"matched":matched,"metadata_failures":metadata_failures,"search_complete":not truncated and not metadata_failures,
            "bounded":truncated or bool(metadata_failures) or matched>limit}
    if semantic:result["note"]="Semantic search is not exposed by the supported public Python SDK; lexical metadata ranking was used."
    return result

def scene_assets_snapshot(doc):
    return ([o for o,_,_ in hierarchy(doc.GetFirstObject())],
            list(siblings(doc.GetFirstMaterial())))

def insert_scene_asset(doc,p):
    global LAST_UNDO
    if p.get("trusted") is not True:raise ValueError("Only trusted user-approved assets")
    import maxon
    repo=maxon.AssetInterface.GetUserPrefsRepository()
    if not repo:raise RuntimeError("Asset Browser repository unavailable")
    aid=maxon.Id(p["asset_id"])
    desc=repo.FindLatestAsset(maxon.AssetTypes.File(),aid,maxon.Id(),maxon.ASSET_FIND_MODE.LATEST)
    if not desc:raise ValueError("Asset not found")
    kind=asset_kind(desc.GetMetaData(),maxon)
    if kind not in ("object","material"):raise ValueError("Only object and material assets are accepted")
    before_o,before_m=scene_assets_snapshot(doc)
    # Native asset loading owns its own undo; avoid nesting a bridge undo.
    LAST_UNDO=None
    if not maxon.AssetManagerInterface.LoadAssets(repo,[(aid,"")]):
        raise RuntimeError("Asset insertion failed; inspect the document before retrying")
    if active()!=doc:raise RuntimeError("Asset loading changed the active document; inspect before retrying")
    after_o,after_m=scene_assets_snapshot(doc)
    # Unique IDs can change during imports. Compare C4D object references,
    # using stable identity buckets to avoid quadratic scans on large scenes.
    def added(before,after):
        keys={};names={}
        for o in before:
            keys.setdefault(unique_key(o),[]).append(o)
            names.setdefault((o.GetType(),o.GetName()),[]).append(o)
        return [o for o in after if not any(o==old for old in
                keys.get(unique_key(o),[])+names.get((o.GetType(),o.GetName()),[]))]
    objects=added(before_o,after_o);materials=added(before_m,after_m)
    c4d.EventAdd()
    return {"inserted":str(aid),"asset_type":kind,"objects_count":len(objects),"materials_count":len(materials),
            "objects":[meta(o,o.GetUp(),kind="object") for o in objects[:200]],
            "tags":[meta(t,o,kind="tag") for o in objects[:200] for t in o.GetTags()][:200],
            "materials":[meta(m,kind="material") for m in materials[:200]],
            "truncated":len(objects)>200 or len(materials)>200 or sum(len(o.GetTags()) for o in objects)>200,
            "undo":"native_asset_browser"}

def publish_scene_asset(doc,p):
    if p.get("confirm") is not True or p.get("user_created") is not True:
        raise PermissionError("Explicit user approval and user-created content are required")
    name=p["name"].strip()
    if not name:raise ValueError("Asset name must not be empty")
    item=resolve(p["id"])
    if isinstance(item,c4d.BaseObject):
        kind="object"
        # The publisher is not an alternate route to creating executable assets.
        descendants=[item]+[o for o,_,_ in hierarchy(item.GetDown())]
        if any(is_scripted(o) or any(is_scripted(t) for t in o.GetTags()) for o in descendants):
            raise PermissionError("Python-bearing content is not published by this tool")
    elif isinstance(item,c4d.BaseMaterial):
        kind="material"
        if is_scripted(item):raise PermissionError("Python-bearing content is not published by this tool")
    else:raise ValueError("Expected a scene object or material handle")
    import maxon
    # This repository is the local user preferences folder (documented SDK).
    # Do not allow a caller-provided remote/shared repository or existing ID.
    repo=maxon.AssetInterface.GetUserPrefsRepository()
    if not repo or not repo.IsWritable():raise RuntimeError("Local user-preferences repository unavailable or read-only")
    category=maxon.Id(p.get("category_id","net.maxon.assetcategory.uncategorized"))
    if "category_id" in p and not repo.FindLatestAsset(maxon.AssetTypes.Category().GetId(),category,maxon.Id(),maxon.ASSET_FIND_MODE.LATEST):
        raise ValueError("Unknown category id")
    # A caller-supplied boolean is not owner consent to a non-undoable
    # library write. Require the person at Cinema 4D to approve the exact
    # source and destination, with no approval saved for later requests.
    def display(value):return "".join(c if c.isprintable() else " " for c in str(value))
    message=("Moosh MCP: save a new private "+kind+" asset?\n"
             "Source: "+display(item.GetName())+"\n"
             "Asset name: "+display(name)+"\n"
             "Category: "+display(category)+"\n"
             "Destination: local user-preferences Asset Browser repository. "
             "Connected dependencies may be stored. This cannot be undone with Scene Undo.")
    if not c4d.gui.QuestionDialog(message):raise PermissionError("Owner declined local asset publication")
    if active()!=doc or item.GetDocument()!=doc:raise RuntimeError("Scene changed during approval; nothing was published")
    uid=maxon.AssetInterface.MakeUuid("moosh_"+kind,False)
    store=maxon.StoreAssetStruct(category,repo,repo)
    metadata=maxon.AssetMetaData()
    # False means do not copy asset dependencies which already exist outside
    # this repository. The scene object/material itself and connected content
    # are stored through the documented Cinema 4D convenience API.
    if kind=="object":
        desc=maxon.AssetCreationInterface.CreateObjectAsset(item,doc,store,uid,name,"1.0",metadata,False)
    else:
        desc=maxon.AssetCreationInterface.CreateMaterialAsset(doc,item,store,uid,name,"1.0",metadata,False)
    if not desc:raise RuntimeError("Asset creation returned no description; inspect the library before retrying")
    found=repo.FindLatestAsset(maxon.AssetTypes.File().GetId(),desc.GetId(),maxon.Id(),maxon.ASSET_FIND_MODE.LATEST)
    if not found:raise RuntimeError("Asset created but not visible in repository; inspect before retrying")
    result={"published":True,"asset_id":str(desc.GetId()),"name":name,"asset_type":kind,
            "repository":"user_preferences_local","category_id":str(category),"undoable":False}
    url=asset_url(found,maxon)
    if url:result["url"]=url
    return result

def render_queue():
    b=c4d.documents.GetBatchRender()
    if b is None:raise RuntimeError("Render Queue not available")
    return b
RENDER_FINAL=("finished","stopped","error","error2","removed")
FORMATS={"png":("FILTER_PNG",".png",(8,16)),"exr":("FILTER_EXR",".exr",(16,32)),"tif":("FILTER_TIF",".tif",(8,16,32)),"jpg":("FILTER_JPG",".jpg",(8,)),"mp4":("FILTER_MOVIE",".mp4",(8,))}
PASSES={   # multi-pass of the Standard renderer, AOV of Redshift
 "depth":("DEPTH","DEPTH"),"normals":("MAT_NORMAL","NORMALS"),"motion_vectors":("MOTIONVECTOR","MOTION_VECTORS"),"ambient_occlusion":("AMBIENTOCCLUSION","AMBIENT_OCCLUSION"),
 "diffuse":("DIFFUSE","DIFFUSE_LIGHTING"),"specular":("SPECULAR","SPECULAR_LIGHTING"),"reflections":("REFLECTION","REFLECTIONS"),"refractions":("TRANSPARENCY","REFRACTIONS"),
 "global_illumination":("RADIOSITY","GLOBAL_ILLUMINATION"),"shadows":("SHADOW","SHADOWS"),"emission":("MAT_LUMINANCE","EMISSION"),"cryptomatte":(None,"CRYPTOMATTE")}
def redshift_post(rd):
    post=rd.GetFirstVideoPost()
    while post is not None and post.GetType()!=c4d.RDATA_RENDERENGINE_REDSHIFT:post=post.GetNext()
    return post
def set_passes(rd,names,folder,separate):
    """Configure the passes of a snapshot. All of them go into the job folder, never to a path stored in the scene."""
    names=list(dict.fromkeys(names));keep="scene" in names;wanted=[n for n in names if n!="scene"]
    rd[c4d.RDATA_MULTIPASS_ENABLE]=rd[c4d.RDATA_MULTIPASS_SAVEIMAGE]=bool(names)
    post=redshift_post(rd)
    if render_engine(rd)=="redshift":
        import redshift
        if not names:
            if post is not None:post[c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE]=c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE_DISABLE
            return
        if post is None:post=redshift.FindAddVideoPost(rd,c4d.RDATA_RENDERENGINE_REDSHIFT)
        aovs=list(redshift.RendererGetAOVs(post)) if keep else []
        present={a.GetParameter(c4d.REDSHIFT_AOV_TYPE) for a in aovs}
        for n in wanted:
            kind=getattr(c4d,"REDSHIFT_AOV_TYPE_"+PASSES[n][1])
            if kind in present:continue
            aov=redshift.RSAOV();aov.SetParameter(c4d.REDSHIFT_AOV_TYPE,kind);aov.SetParameter(c4d.REDSHIFT_AOV_ENABLED,True);aov.SetParameter(c4d.REDSHIFT_AOV_NAME,n);aovs.append(aov)
        for a in aovs:a.SetParameter(c4d.REDSHIFT_AOV_FILE_ENABLED,False);a.SetParameter(c4d.REDSHIFT_AOV_MULTIPASS_ENABLED,True)
        if not redshift.RendererSetAOVs(post,aovs):raise RuntimeError("Redshift refused the passes")
        post[c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE]=c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE_ENABLE
    elif not names:return
    else:
        missing=[n for n in wanted if PASSES[n][0] is None]
        if missing:raise ValueError("Only available with Redshift: "+", ".join(missing))
        if not keep:
            for old in list(siblings(rd.GetFirstMultipass())):old.Remove()
        for n in wanted:
            item=c4d.BaseList2D(c4d.Zmultipass);item[c4d.MULTIPASSOBJECT_TYPE]=getattr(c4d,"VPBUFFER_"+PASSES[n][0]);rd.InsertMultipass(item)
    rd[c4d.RDATA_MULTIPASS_FILENAME]=str(folder/"pass");rd[c4d.RDATA_MULTIPASS_SAVEFORMAT]=c4d.FILTER_EXR;rd[c4d.RDATA_MULTIPASS_SAVEDEPTH]=c4d.RDATA_MULTIPASS_SAVEDEPTH_32
    rd[c4d.RDATA_MULTIPASS_SAVEONEFILE]=not separate;rd[c4d.RDATA_MULTIPASS_SUFFIX]=True
def redshift_settings(rd,what):
    engine=render_engine(rd)
    if engine!="redshift":raise ValueError(f"{what} needs Redshift; this render uses {engine}")
    import redshift
    return redshift.FindAddVideoPost(rd,c4d.RDATA_RENDERENGINE_REDSHIFT)
def set_draft(rd):
    """Fewer samples plus denoising. About four times faster on a scene of metal cards, with nearly the same picture."""
    post=redshift_settings(rd,"Draft quality");key=lambda n:getattr(c4d,"REDSHIFT_RENDERER_"+n)
    threshold=key("UNIFIED_ADAPTIVE_ERROR_THRESHOLD");post[threshold]=max(post[threshold],0.25)
    auto=key("ENABLE_AUTOMATIC_SAMPLING")
    if post[auto]:post[auto]=False;post[key("UNIFIED_MIN_SAMPLES")]=4;post[key("UNIFIED_MAX_SAMPLES")]=64   # it ignores the limits and takes up to 8192
    for name,most in (("UNIFIED_MIN_SAMPLES",4),("UNIFIED_MAX_SAMPLES",64),("BRUTE_FORCE_GI_NUM_RAYS",64),("CAUSTICS_BRUTE_FORCE_GI_NUM_RAYS",64),("PROGRESSIVE_RENDERING_NUM_PASSES",64)):post[key(name)]=min(post[key(name)],most)
    for name in ("REFLECT","REFRACT","AO","LIGHT","VOLUME","SINGLE_SCATTERING","MULTIPLE_SCATTERING"):post[key(name+"_SAMPLES_ENABLED")]=False
    post[key("DENOISE_ENABLED")]=True;post[key("DENOISE_ENGINE")]=c4d.REDSHIFT_RENDERER_DENOISE_ENGINE_OIDN;post[key("DENOISE_OIDN_QUALITY")]=0
def set_clay(snap,rd):
    """One gray material and a neutral light from the camera side. Only for a snapshot: it switches the scene's lights off."""
    post=redshift_settings(rd,"A clay render")
    post[c4d.REDSHIFT_RENDERER_MATERIAL_OVERRIDE_ENABLED]=True;post[c4d.REDSHIFT_RENDERER_MATERIAL_OVERRIDE_COLOR]=c4d.Vector(0.5,0.5,0.5)
    lights={getattr(c4d,n,None) for n in ("Olight","Orslight","Orssky","Orsenvironment")}
    for obj,_,_ in list(hierarchy(snap.GetFirstObject())):
        if obj.GetType() in lights:obj[c4d.ID_BASEOBJECT_GENERATOR_FLAG]=False
    dome=c4d.BaseObject(c4d.Orslight);dome[c4d.REDSHIFT_LIGHT_TYPE]=c4d.REDSHIFT_LIGHT_TYPE_DOME;dome[c4d.REDSHIFT_LIGHT_DOME_MULTIPLIER]=0.6
    lamp=c4d.BaseObject(c4d.Orslight);lamp[c4d.REDSHIFT_LIGHT_TYPE]=c4d.REDSHIFT_LIGHT_TYPE_PHYSICAL_INFINITE
    turn=c4d.utils.HPBToMatrix(c4d.Vector(-0.7,-0.7,0));bd=snap.GetActiveBaseDraw()
    camera=(bd.GetSceneCamera(snap) or bd.GetEditorCamera()) if bd is not None else None
    if camera is not None:
        view=camera.GetMg();view.off=c4d.Vector();turn=view*turn
    lamp.SetMg(turn)
    for light in (dome,lamp):snap.InsertObject(light)
PREVIEW_MODES=("render_preview_image","capture_viewport")
def queue_position(b,snapshot):
    return next((i for i in range(b.GetElementCount()) if os.path.realpath(b.GetElement(i))==os.path.realpath(snapshot)),None)

def maybe_show_picture_viewer(jid):
    j=RENDER_JOBS[jid]
    if j.get("picture_viewer")!="pending":return
    if j["state"] not in RENDER_FINAL:return
    if j["state"]!="finished" or not j["files"]:
        j["picture_viewer"]="not_shown";return
    # Do not open a Picture Viewer window while another render is running.
    if render_queue().IsRendering() or any(v for v in render_running_flags().values()):return
    if not WRITE:
        j["picture_viewer"]="permission_revoked";return
    j["picture_viewer"]="failed"
    try:
        bmp=c4d.bitmaps.BaseBitmap()
        if bmp.InitWith(j["files"][-1])[0]!=c4d.IMAGERESULT_OK:raise RuntimeError("Could not open rendered image")
        c4d.bitmaps.ShowBitmap(bmp,Path(j["files"][-1]).name)
        j["picture_viewer"]="shown"
    except Exception as exc:j["picture_viewer_error"]=str(exc)[:200]

def refresh_render(jid):
    """Update a job from the queue. A final state is kept: it is never re-read or lost."""
    j=RENDER_JOBS[jid]
    if j["state"] in RENDER_FINAL:
        if j["temporary"] and not j["released"]:release_render(jid)
        maybe_show_picture_viewer(jid)
        return
    states={getattr(c4d,k):k[3:].casefold() for k in ("RM_PROGRESS","RM_PROGRESS_WITH_WARNING","RM_FINISHED","RM_STOPPED","RM_ERROR","RM_ERROR2","RM_PAUSED","RM_QUEUE","RM_NONE") if hasattr(c4d,k)}
    b=render_queue();pos=queue_position(b,j["snapshot"])
    state=states.get(b.GetElementStatus(pos),"unknown") if pos is not None else "removed"
    written=lambda pattern:sorted(str(p) for p in Path(j["directory"]).glob(pattern) if p.is_file() and p.stat().st_size>0)
    # A video file exists from the first frame on but is only usable at the end.
    j["files"]=written("frame*"+FORMATS[j["format"]][1]) if j["format"]!="mp4" or state=="finished" else []
    if j["passes"]:j["pass_files"]=written("pass*")
    if state!=j["state"] and state in RENDER_FINAL:
        j["finished"]=time.monotonic()
        activity(j["mode"],state,j["finished"]-j["started"],j["directory"])
    j["state"]=state
    if state in ("error","error2"):j["message"]="Cinema 4D reported a render error"+("; missing textures are likely" if b.GetTextureError() else "")
    if state in RENDER_FINAL and j["temporary"]:release_render(jid)
    if state in RENDER_FINAL:maybe_show_picture_viewer(jid)

def release_render(jid):
    """Take a finished bridge job out of the queue and delete its temporary snapshot."""
    j=RENDER_JOBS[jid];b=render_queue()
    if b.IsRendering():return False
    if queue_position(b,j["snapshot"]) is not None and not b.DelFile(j["snapshot"]):return False
    j["released"]=True
    if j["temporary"]:
        try:Path(j["snapshot"]).unlink()
        except FileNotFoundError:pass
    return True

OWN_SNAPSHOT=re.compile(r"[\\/](?:MooshMCP-[0-9a-f]{12}[\\/]snapshot|\.moosh-mcp-[0-9a-f]{12})\.c4d$")
def clear_leftovers(b):
    """Drop queue entries of an earlier bridge session, recognised by their generated names.
    The queue outlives plugin reloads and restarts, but RENDER_JOBS does not."""
    if b.IsRendering():return
    known={os.path.realpath(j["snapshot"]) for j in RENDER_JOBS.values()}
    for path in [b.GetElement(i) for i in range(b.GetElementCount())]:
        if OWN_SNAPSHOT.search(path) and os.path.realpath(path) not in known:b.DelFile(path)

def render_view(jid):
    j=RENDER_JOBS[jid];end=j.get("finished") or time.monotonic();done=len(j["files"]);total=j["frames"]
    if j["format"]=="mp4" and done:done=total
    out={k:j[k] for k in ("mode","directory","state","files","message","engine","format")}
    out.update(j.get("look",{}))
    if j["passes"]:out["pass_files"]=j["pass_files"]
    if "picture_viewer" in j:out["picture_viewer"]=j["picture_viewer"]
    if "picture_viewer_error" in j:out["picture_viewer_error"]=j["picture_viewer_error"]
    if "viewport" in j:out["viewport"]=j["viewport"]
    out.update(job_id=jid,frames_done=done,frames_total=total,progress=1.0 if j["state"]=="finished" else round(min(done/total,1.0),3),elapsed_seconds=round(end-j["started"],1))
    if "stop_at" in j and j["state"] not in RENDER_FINAL:out["stop_ignored_seconds"]=round(time.monotonic()-j["stop_at"],1)
    if done and done<total and j["state"] not in RENDER_FINAL:out["eta_seconds"]=round((end-j["started"])/done*(total-done),1)
    return out

# Public SDK exposes the Render Queue entries, not the Picture Viewer history.
# https://developers.maxon.net/docs/py/2027_0_0/modules/c4d.documents/BatchRender/index.html
def render_running_flags():
    def query(*names):
        for name in names:
            flag=getattr(c4d,name,None)
            if flag is not None:
                try:return bool(c4d.CheckIsRunning(flag))
                except Exception:pass
        return None
    return {"editor":query("CHECKISRUNNING_EDITORRENDERING","CHECKISRUNNING_INTERNALRENDERING"),
            "external":query("CHECKISRUNNING_EXTERNALRENDERING")}

def queue_state(b,i):
    states={getattr(c4d,k):k[3:].casefold() for k in ("RM_PROGRESS","RM_PROGRESS_WITH_WARNING","RM_FINISHED","RM_STOPPED","RM_ERROR","RM_ERROR2","RM_PAUSED","RM_QUEUE","RM_NONE") if hasattr(c4d,k)}
    return states.get(b.GetElementStatus(i),"unknown")

def observe_sequence(prefix,extension,frame_range,naming,limit=20000,seconds=0.5):
    """Inspect ONLY the configured file prefix. Existing files may predate this render.
    Exact frame numbers and nonzero sizes are observed, not proof of complete writes."""
    path=Path(prefix);folder=path.parent
    if path.suffix.casefold()==extension:path=path.with_suffix("")
    name=path.name
    if not name or not path.is_absolute() or not folder.is_dir():
        return {"available":False,"reason":"Output directory is unavailable"}
    start,end,step=frame_range
    # The numbered formats documented by RDATA_NAMEFORMAT: 0/3 are Name0000.ext,
    # 1/4 Name0000, 2/5 Name.0000 without extension, and 6 Name.0000.ext.
    separator="." if naming in (2,5,6) else ""
    digits=3 if naming in (3,4,5) else 4
    suffix="" if naming in (1,2,4,5) else extension
    if naming is None:
        return {"available":False,"reason":"Filename convention is not known"}
    rx=re.compile(r"^"+re.escape(name+separator)+r"(-?\d{"+str(digits)+r",})"+re.escape(suffix)+r"$",re.IGNORECASE)
    single=re.compile(r"^"+re.escape(name)+r"(?:"+re.escape(extension)+r")?$",re.IGNORECASE)
    observed={};truncated=False;deadline=time.monotonic()+seconds
    try:
        with os.scandir(folder) as entries:
            for count,entry in enumerate(entries):
                if count>=limit or time.monotonic()>deadline:truncated=True;break
                m=rx.fullmatch(entry.name)
                if m:
                    frame=int(m.group(1))
                    if not start<=frame<=end or (frame-start)%step:continue
                elif start==end and single.fullmatch(entry.name):frame=start
                else:continue
                try:
                    stat=entry.stat(follow_symlinks=False)
                    if not entry.is_file(follow_symlinks=False) or stat.st_size<=0:continue
                except OSError:continue
                item={"frame":frame,"file":entry.path,"bytes":stat.st_size,"modified_epoch":stat.st_mtime}
                if frame not in observed or stat.st_mtime>observed[frame]["modified_epoch"]:observed[frame]=item
    except OSError:
        return {"available":False,"reason":"Cannot read the output directory"}
    total=1+(end-start)//step
    latest=sorted(observed.values(),key=lambda x:x["modified_epoch"],reverse=True)[:10]
    return {"available":True,"expected_frames":total,"nonempty_matching_frames":len(observed),
            "matching_fraction":round(len(observed)/total,4),"scan_truncated":truncated,
            "latest_files":latest,"highest_matching_frame":max(observed) if observed else None,
            "confidence":"disk_observation_only: matching files may be old or still being written"}

def read_render_output(doc,rd,project_folder,token_context=None):
    """Read settings; do not evaluate the scene, run render tokens or change render data."""
    def get(symbol,default=None):
        key=getattr(c4d,symbol,None)
        if key is None:return default
        try:return rd[key]
        except Exception:return default
    fps=doc.GetFps()
    if not fps or fps<=0:return {"available":False,"reason":"Frame rate is unavailable"}
    mode=get("RDATA_FRAMESEQUENCE")
    start=end=None
    if mode==getattr(c4d,"RDATA_FRAMESEQUENCE_CURRENTFRAME",None):start=end=doc.GetTime().GetFrame(fps)
    elif mode==getattr(c4d,"RDATA_FRAMESEQUENCE_ALLFRAMES",None):
        start,end=doc.GetMinTime().GetFrame(fps),doc.GetMaxTime().GetFrame(fps)
    elif mode==getattr(c4d,"RDATA_FRAMESEQUENCE_PREVIEWRANGE",None):
        start,end=doc.GetLoopMinTime().GetFrame(fps),doc.GetLoopMaxTime().GetFrame(fps)
    elif mode==getattr(c4d,"RDATA_FRAMESEQUENCE_MANUAL",None):
        start,end=get("RDATA_FRAMEFROM").GetFrame(fps),get("RDATA_FRAMETO").GetFrame(fps)
    step=max(1,int(get("RDATA_FRAMESTEP",1) or 1))
    raw=str(get("RDATA_PATH","") or "")
    fmt=get("RDATA_FORMAT")
    extension=next((v[1] for k,v in FORMATS.items() if k!="mp4" and fmt==getattr(c4d,v[0],None)),None)
    data={"settings":rd.GetName(),"frame_range":[start,end,step],"fps":fps,"output_path_setting":raw,
          "save_enabled":bool(get("RDATA_SAVEIMAGE")),"renderer":render_engine(rd)}
    def unsupported(reason):return {**data,"available":False,"reason":reason}
    if not data["save_enabled"]:return unsupported("Image saving is disabled; the Picture Viewer may keep images in memory")
    if not raw or "://" in raw:return unsupported("Output is a URL or has no concrete filename; no folders scanned")
    # Resolve only documented static tokens, with no calls to registered token hooks
    # (user-supplied tokens may execute arbitrary Python). Names with separators are ambiguous.
    known={"rs":rd.GetName(),**(token_context or {})}
    def static_token(m):
        value=known.get(m.group(1))
        return value if isinstance(value,str) and value and value not in (".","..") and not re.search(r'[/\\:$]',value) else m.group(0)
    resolved=re.sub(r"\$([a-zA-Z_][a-zA-Z_0-9]*)",static_token,raw)
    if "$" in resolved:return unsupported("Output has unresolved tokens; dynamic or custom token hooks are never executed")
    if start is None or end is None or end<start:return unsupported("Frame range is unsupported or unavailable")
    if not extension:return unsupported("Output is a movie or unsupported image format; frame counting is unavailable")
    # Never guess a relative output directory of an unsaved project, or a foreign OS path.
    path=Path(resolved)
    if not path.is_absolute():
        if not project_folder or not is_relative(raw):return unsupported("Relative output has no known project directory")
        path=Path(project_folder)/path
    if path.is_dir():return unsupported("Output names a directory rather than a specific filename prefix")
    naming=get("RDATA_NAMEFORMAT")
    nameformat=next((i for i in range(7) if naming==getattr(c4d,"RDATA_NAMEFORMAT_"+str(i),None)),None)
    if naming is None:nameformat=None
    return {**data,"observed_prefix":str(path),**observe_sequence(path,extension,(start,end,step),nameformat)}

def queue_output_observation(row):
    """Explicit inspection of a user-added queue scene. Load render settings ONLY,
    never objects/materials, and never insert the temporary document into the editor."""
    scene=row["scene_path"]
    if not Path(scene).is_absolute() or Path(scene).suffix.casefold()!=".c4d" or not Path(scene).is_file():
        return {"available":False,"reason":"Queue scene file is unavailable"}
    if not hasattr(c4d,"SCENEFILTER_ONLY_RENDERDATA"):
        return {"available":False,"reason":"This SDK cannot load render settings without loading scene objects"}
    # Do not load missing/non-active plugins or xrefs, and do not permit dialogs.
    flags=c4d.SCENEFILTER_ONLY_RENDERDATA|getattr(c4d,"SCENEFILTER_IGNOREXREFS",0)|getattr(c4d,"SCENEFILTER_IGNOREMISSINGPLUGINSINNONACTIVERENDERDATA",0)
    loaded=c4d.documents.LoadDocument(scene,flags,None)
    if loaded is None:return {"available":False,"reason":"Could not load only the render settings"}
    selected=row.get("render_settings")
    rd=loaded.GetActiveRenderData()
    if selected and (rd is None or rd.GetName()!=selected):
        rd=next((x for x in siblings(loaded.GetFirstRenderData()) if x.GetName()==selected),None)
    if rd is None:return {"available":False,"reason":"Selected render settings no longer exist"}
    context={"prj":Path(scene).stem,"take":row.get("take"),"camera":row.get("camera")}
    return {**read_render_output(loaded,rd,str(Path(scene).parent),context),
            "settings_source":"saved_scene_render_data; queue output overrides, active take and running snapshot may differ"}

def queue_status(job_id=None,inspect_outputs=False,offset=0,limit=50):
    if job_id and job_id not in RENDER_JOBS:raise ValueError("Unknown bridge-owned job")
    b=render_queue();wanted=[job_id] if job_id else list(RENDER_JOBS)
    for jid in wanted:refresh_render(jid)
    count=b.GetElementCount();rows=[];running=b.IsRendering()
    if not job_id:
        owners={os.path.realpath(j["snapshot"]):jid for jid,j in RENDER_JOBS.items() if not j["released"]}
        # Saved-settings reads can be expensive; inspect at most five entries per request.
        page_size=min(limit,5) if inspect_outputs else limit
        for i in range(offset,min(offset+page_size,count)):
            try:
                scene=b.GetElement(i);owner=owners.get(os.path.realpath(scene))
                row={"index":i,"scene_path":scene,"state":queue_state(b,i),"bridge_owned":bool(owner),"job_id":owner}
                for key,method in (("enabled","GetEnableElement"),("take","GetActiveTakeName"),("render_settings","GetActiveRenderSettingsName"),("camera","GetActiveCameraName")):
                    try:
                        fn=getattr(b,method)
                        row[key]=fn(i,False) if key=="camera" else fn(i)
                    except (AttributeError,TypeError,IndexError,RuntimeError):row[key]=None
                if inspect_outputs and not owner:
                    try:row["output_observation"]=queue_output_observation(row)
                    except Exception as exc:row["output_observation"]={"available":False,"reason":f"{type(exc).__name__}: could not inspect render settings"}
                rows.append(row)
            except (IndexError,RuntimeError):break   # Queue can change while rendering; next poll retries.
    flags=render_running_flags()
    result={"queue_running":running,"queue_entries":count,"jobs":[render_view(jid) for jid in wanted],
            "queue_jobs":rows,"next_queue_offset":offset+len(rows) if not job_id and offset+len(rows)<count and rows else None,**flags}
    if not job_id:
        result["manual_render"]={"external_rendering":flags["external"],"editor_rendering":flags["editor"],
                                 "picture_viewer_progress":None,"note":"The public Python SDK does not expose Picture Viewer history or its exact frame progress."}
        # The running renderer may belong to a different document; this is only an explicit candidate.
        if inspect_outputs and flags["external"] and not running:
            try:
                d=active();context={"prj":Path(d.GetDocumentName()).stem}
                try:context["take"]=d.GetTakeData().GetCurrentTake().GetName()
                except Exception:pass
                try:
                    bd=d.GetRenderBaseDraw();camera=bd.GetSceneCamera(d)
                    if camera is None:camera=bd.GetEditorCamera()
                    if camera is not None:context["camera"]=camera.GetName()
                except Exception:pass
                result["manual_render"]["active_document_candidate"]={"document":d.GetDocumentName(),
                    **read_render_output(d,d.GetActiveRenderData(),d.GetDocumentPath(),context),
                    "settings_source":"active document only; not guaranteed to be the running Picture Viewer document"}
            except Exception as exc:result["manual_render"]["active_document_candidate"]={"available":False,"reason":type(exc).__name__}
    return result

def preview_root():
    ensure_state_dir()
    root=STATE_DIR/"previews";root.mkdir(mode=0o700,exist_ok=True)
    if root.is_symlink():raise RuntimeError("Preview directory must not be a link")
    busy={j["directory"] for j in RENDER_JOBS.values() if j["state"] not in RENDER_FINAL}
    old=sorted((d for d in root.glob("MooshMCP-*") if d.is_dir() and not d.is_symlink()),key=lambda d:d.stat().st_mtime,reverse=True)
    for d in old[20:]:
        if str(d) not in busy:shutil.rmtree(d,ignore_errors=True)
    for view in sorted(root.glob("view-*.png"),key=lambda f:f.stat().st_mtime,reverse=True)[20:]:view.unlink(missing_ok=True)
    return root

def current_safe_frame(frame,aspect):
    """The part of a view that is rendered. BaseDraw.GetSafeFrame() still describes the previous size until
    Cinema 4D redraws, which can take long; this is the same rectangle, to the pixel, without waiting."""
    width,height=frame["cr"]-frame["cl"]+1,frame["cb"]-frame["ct"]+1
    w,h=min(width,height*aspect),min(height,width/aspect);x,y=(width-w)/2,(height-h)/2
    first=lambda v:math.ceil(v-.5);last=lambda v:math.floor(v+.5)
    return {"cl":frame["cl"]+first(x),"ct":frame["ct"]+first(y),"cr":min(frame["cr"],frame["cl"]+last(x+w)),"cb":min(frame["cb"],frame["ct"]+last(y+h))}
def view_matrix(camera):
    """Where a view through this camera is now, without scale. BaseDraw.GetMg() waits for the next redraw as well."""
    out=c4d.Matrix();node=camera
    while node is not None:
        m=node.GetMl();out=c4d.Matrix(c4d.Vector(),m.v1.GetNormalized(),m.v2.GetNormalized(),m.v3.GetNormalized())*out;node=node.GetUp()
    out.off=camera.GetMg().off;return out
def viewport_context(doc):
    """Describe the actual active editor view, without touching it or copying desktop pixels."""
    out={"kind":"hardware_render_approximation","has_editor_overlays":False,
         "reason":"The public Python SDK does not expose editor frame-buffer pixels"}
    try:
        bd=doc.GetActiveBaseDraw();cam=bd.GetSceneCamera(doc)
        if cam is None:cam=bd.GetEditorCamera()
        frame=bd.GetFrame();aspect=doc.GetActiveRenderData()[c4d.RDATA_FILMASPECT] or 0
        out.update(editor_view=bd.GetName(),editor_camera=cam.GetName() if cam else None,
                   editor_frame=frame,safe_frame=current_safe_frame(frame,aspect) if aspect>0 and frame["cr"]>frame["cl"] else bd.GetSafeFrame(),
                   projection=bd.GetProjection(),editor_camera_matrix=json_value(view_matrix(cam) if cam else bd.GetMg()))
    except Exception:out["editor_context_unavailable"]=True
    return out

def set_snapshot_editor_camera(source,snapshot):
    """Approximate the active view on a detached render snapshot. Never alter live camera or view.
    A camera clone with no animated branches retains projection/lens settings."""
    bd=source.GetActiveBaseDraw()
    camera=bd.GetSceneCamera(source)
    if camera is None:camera=bd.GetEditorCamera()
    if camera is None or camera.GetType() not in (c4d.Ocamera,c4d.Orscamera):   # 2027 looks through a Redshift camera by default
        raise ValueError("Editor-view approximation requires a standard or Redshift camera; use view=render instead")
    render_view=snapshot.GetRenderBaseDraw()
    if render_view is None:raise RuntimeError("Snapshot has no render view")
    copy=camera.GetClone(c4d.COPYFLAGS_NO_BRANCHES)
    if copy is None:raise RuntimeError("Editor camera clone failed")
    # Camera child objects are not needed; keep only the cloned camera.
    for child in list(siblings(copy.GetDown())):child.Remove()
    snapshot.InsertObject(copy);copy.SetName("Moosh MCP editor view (snapshot only)")
    copy.SetMg(camera.GetMg());copy[c4d.CAMERA_PROJECTION]=bd.GetProjection()
    render_view.SetSceneCamera(copy,False)
    if render_view.GetSceneCamera(snapshot)!=copy:raise RuntimeError("Snapshot refused editor camera")
    return bd.GetFrame()

PREVIEW_MAX=1024
def set_render_size(rd,p):
    """Change width or height, and the film aspect with them, as Cinema 4D's own dialog does.
    The viewport frame follows the film aspect, and so does a render through a camera with a vertical fit."""
    if "width" not in p and "height" not in p:return
    if "width" in p:rd[c4d.RDATA_XRES]=p["width"]
    if "height" in p:rd[c4d.RDATA_YRES]=p["height"]
    rd[c4d.RDATA_FILMASPECT]=rd[c4d.RDATA_XRES]*(rd[c4d.RDATA_PIXELASPECT] or 1.0)/max(1,rd[c4d.RDATA_YRES])
def set_output_size(rd,p,preview=False,editor_size=None,even=False):
    """Size of one render, on its snapshot. Without a size of its own it keeps the scene's film aspect."""
    if preview:
        w,h=editor_size or (max(1,rd[c4d.RDATA_XRES]),max(1,rd[c4d.RDATA_YRES]))
        if "width" not in p and "height" not in p:scale=min(1.0,768/max(w,h));w,h=w*scale,h*scale   # keep the scene's framing
        else:w,h=p.get("width",p.get("height",0)*w/h),p.get("height",p.get("width",0)*h/w)
        w,h=preview_size(w,h)
        # The editor view is framed by the scene's film aspect, whatever the size of the panel.
        if editor_size or not("width" in p and "height" in p):rd[c4d.RDATA_XRES],rd[c4d.RDATA_YRES]=w,h
        else:set_render_size(rd,{"width":w,"height":h})
        return
    set_render_size(rd,p)
    if even:   # H.264 needs even sizes
        w,h=(max(16,int(rd[side])//2*2) for side in (c4d.RDATA_XRES,c4d.RDATA_YRES))
        if "width" in p or "height" in p:set_render_size(rd,{"width":w,"height":h})
        else:rd[c4d.RDATA_XRES],rd[c4d.RDATA_YRES]=w,h
def preview_size(width,height):
    """Fit a preview into the size limit without changing its proportions."""
    scale=min(1.0,PREVIEW_MAX/max(width,height))
    return tuple(max(16,min(PREVIEW_MAX,int(round(side*scale)))) for side in (width,height))

EDITOR_DRAWINGS=("HUD","GRID","BASEGRID","WORLDAXIS","HORIZON","GUIDELINES","LIGHT","CAMERA","NULL","HANDLES","OBJECTHANDLES","MULTIAXIS","DEFORMER","FIELD","JOINT","SDSCAGE")
def hide_editor_drawings(rd):
    """Leave labels, grid, light and camera outlines out of a viewport capture. Splines and geometry stay."""
    kind=c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE
    post=next((x for x in siblings(rd.GetFirstVideoPost()) if x.GetType()==kind),None)
    if post is None:post=c4d.documents.BaseVideoPost(kind);rd.InsertVideoPost(post)
    for name in EDITOR_DRAWINGS:
        flag=getattr(c4d,"VP_PREVIEWHARDWARE_DISPLAYFILTER_"+name,None)
        if flag is not None:post[flag]=False

def begin_render(doc,p,mode):
    b=render_queue()
    if b.IsRendering() or any(v for v in render_running_flags().values()):
        raise RuntimeError("A render is already running. No existing jobs were changed.")
    for jid,j in RENDER_JOBS.items():   # our own finished entries may be cleared; anyone else's may not
        if not j["released"]:
            refresh_render(jid)
            if j["state"] in RENDER_FINAL:release_render(jid)
    clear_leftovers(b)
    if b.GetElementCount()!=0:raise RuntimeError("Render Queue is occupied. No existing jobs were changed.")
    preview=mode in PREVIEW_MODES
    if "directory" in p:
        root=Path(p["directory"]).expanduser()
        if not root.is_absolute() or not root.is_dir():raise ValueError("An existing absolute output directory is required")
    elif preview:root=preview_root()
    else:raise ValueError("directory is required")
    kind=p.get("format","png");depth=p.get("bit_depth")
    if depth is not None and depth not in FORMATS[kind][2]:raise ValueError(f"{kind} supports bit_depth "+", ".join(map(str,FORMATS[kind][2])))
    viewport=viewport_context(doc) if mode=="capture_viewport" else None
    editor_size=None
    snap=doc.GetClone()
    if snap is None:raise RuntimeError("Snapshot clone failed")
    if viewport is not None:
        viewport["requested_view"]=p.get("view","render")
        if viewport["requested_view"]=="editor":
            if "frame" in p and p["frame"]!=doc.GetTime().GetFrame(doc.GetFps()):
                raise ValueError("Editor framing is only available at the current editor frame")
            rect=set_snapshot_editor_camera(doc,snap)
            editor_size=(max(1,rect["cr"]-rect["cl"]+1),max(1,rect["cb"]-rect["ct"]+1))
            viewport["snapshot_editor_camera"]=True
    rd=snap.GetActiveRenderData();fps=snap.GetFps();frame=p.get("frame",snap.GetTime().GetFrame(fps));frames=1
    if mode=="start_queued_render":
        start,end=p["start"],p["end"]
        if start>end or end-start>10000:raise ValueError("Invalid or oversized frame range")
        frames=end-start+1
        rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_MANUAL;rd[c4d.RDATA_FRAMESTEP]=1
        rd[c4d.RDATA_FRAMEFROM]=c4d.BaseTime(start,fps);rd[c4d.RDATA_FRAMETO]=c4d.BaseTime(end,fps)
    else:
        snap.SetTime(c4d.BaseTime(frame,fps))
        rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_CURRENTFRAME
    if preview:
        engine="PREVIEWHARDWARE" if mode=="capture_viewport" else {"scene":None,"standard":"STANDARD","redshift":"REDSHIFT"}[p.get("engine","scene")]
        if p.get("clay"):
            if engine=="STANDARD":raise ValueError("A clay render needs Redshift; leave out engine")
            engine="REDSHIFT"
        if engine:rd[c4d.RDATA_RENDERENGINE]=getattr(c4d,"RDATA_RENDERENGINE_"+engine)
        if mode=="capture_viewport":hide_editor_drawings(rd)
    set_output_size(rd,p,preview,editor_size,even=kind=="mp4")
    if p.get("clay"):
        rd[c4d.RDATA_RENDERENGINE]=c4d.RDATA_RENDERENGINE_REDSHIFT;set_clay(snap,rd)
    if p.get("quality")=="draft":set_draft(rd)
    rd[c4d.RDATA_SAVEIMAGE]=True
    rd[c4d.RDATA_FORMAT]=getattr(c4d,FORMATS[kind][0])
    if depth is None and "format" in p:depth=FORMATS[kind][2][0]
    if depth:rd[c4d.RDATA_FORMATDEPTH]=getattr(c4d,f"RDATA_FORMATDEPTH_{depth}")
    if "alpha" in p:rd[c4d.RDATA_ALPHACHANNEL]=p["alpha"]
    # Relative textures resolve against the scene's own folder, so such a snapshot must sit there briefly.
    project=doc.GetDocumentPath()
    beside=bool(project) and os.access(project,os.W_OK) and any(is_relative(t.get("filename","")) for t in scene_textures(doc,False))
    jid=uuid.uuid4().hex;folder=root.resolve()/("MooshMCP-"+jid[:12]);folder.mkdir(mode=0o700)
    rd[c4d.RDATA_PATH]=str(folder/"frame")
    try:set_passes(rd,p.get("passes",[]),folder,p.get("separate_passes",False))
    except Exception:folder.rmdir();raise
    scene=Path(project)/f".moosh-mcp-{jid[:12]}.c4d" if beside else folder/"snapshot.c4d"
    temporary=beside or (preview and "directory" not in p)
    try:
        if not c4d.documents.SaveDocument(snap,str(scene),c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("Snapshot save failed")
        if not b.AddFile(str(scene),0):raise RuntimeError("Queue rejected snapshot")
    except Exception:
        if temporary and scene.is_file():scene.unlink()
        raise
    RENDER_JOBS[jid]={"snapshot":str(scene),"directory":str(folder),"mode":mode,"state":"submitted","files":[],"pass_files":[],"passes":bool(p.get("passes")),"format":kind,"message":"","engine":render_engine(rd),
                      "frames":frames,"started":time.monotonic(),"finished":None,"temporary":temporary,"released":False}
    look={"quality":p.get("quality","scene"),**({"clay":True} if p.get("clay") else {})}
    RENDER_JOBS[jid]["look"]=look if mode!="capture_viewport" else {}
    if p.get("to_picture_viewer"):RENDER_JOBS[jid]["picture_viewer"]="pending"
    if viewport is not None:RENDER_JOBS[jid]["viewport"]=viewport
    keep_copies()
    b.SetUseNet(0,False);b.EnableElement(0,True);b.SetRendering(c4d.BR_START)
    return render_view(jid)

def owned_queue(jid):
    b=render_queue()
    if b.GetElementCount()!=1 or queue_position(b,RENDER_JOBS[jid]["snapshot"])!=0:raise RuntimeError("Other or modified queue entries; refuse to change")
    return b

def stop_owned_render(jid):
    b=owned_queue(jid)
    if b.IsRendering():
        RENDER_JOBS[jid].setdefault("stop_at",time.monotonic());b.SetRendering(c4d.BR_STOP)
    return {"stop_requested":True,"job_id":jid}

def render_image(jid,index,max_size):
    """Write a downscaled PNG copy that is small enough to return over MCP."""
    if jid not in RENDER_JOBS:raise ValueError("Unknown bridge-owned job")
    refresh_render(jid);j=RENDER_JOBS[jid]
    if j["format"]=="mp4":raise ValueError("This job writes a video; open the file listed by get_render_status")
    if not j["files"]:raise ValueError(f"No image yet; job state is {j['state']}")
    if not -len(j["files"])<=index<len(j["files"]):raise ValueError(f"index must be below {len(j['files'])}")
    source=j["files"][index];bmp=c4d.bitmaps.BaseBitmap()
    if bmp.InitWith(source)[0]!=c4d.IMAGERESULT_OK:raise RuntimeError("Could not read the rendered image")
    w,h=bmp.GetSize();scale=min(1.0,max_size/max(w,h))
    if scale<1.0:
        small=c4d.bitmaps.BaseBitmap()
        if small.Init(max(1,int(w*scale)),max(1,int(h*scale)),24)!=c4d.IMAGERESULT_OK:raise RuntimeError("Could not allocate the preview image")
        bmp.ScaleIt(small,256,True,False);bmp=small
    target=preview_root()/f"view-{jid[:12]}.png"
    if bmp.Save(str(target),c4d.FILTER_PNG)!=c4d.IMAGERESULT_OK:raise RuntimeError("Could not write the preview image")
    return {"job_id":jid,"source":source,"image_path":str(target),"width":bmp.GetBw(),"height":bmp.GetBh(),"original_size":[w,h]}

def material_graph(material,space):
    import maxon
    if not isinstance(material,c4d.BaseMaterial):raise ValueError("Expected material")
    g=material.GetNodeMaterialReference().GetGraph(maxon.Id(space))
    if g.IsNullValue():raise ValueError("Material has no graph in requested node space")
    return g
def graph_nodes(graph):
    import maxon
    return list(graph.GetViewRoot().GetInnerNodes(mask=maxon.NODE_KIND.NODE,includeThis=False))
def graph_meta(graph,limit=100,ports_of=None):
    """Nodes and their port names. ports_of limits the long port lists to these node paths."""
    out=[]
    for n in graph_nodes(graph)[:limit]:
        entry={"path":str(n.GetPath()),"id":str(n.GetId()),"asset_id":graph_asset_id(n)}
        if ports_of is None or entry["path"] in ports_of:
            for key,root in (("inputs",n.GetInputs()),("outputs",n.GetOutputs())):entry[key]=[port_name(p,root,n) for p in root.GetChildren()]
        out.append(entry)
    return out
def find_node(graph,selector):
    matches=[n for n in graph_nodes(graph) if str(n.GetPath())==selector or str(n.GetId())==selector]
    if len(matches)!=1:raise ValueError("Expected unique graph node ID/path")
    return matches[0]
def child_port(port,name):
    """The child with this ID, or None. Cinema 4D raises when a missing child is asked whether it is valid."""
    child=port.FindChild(name)
    try:return child if child.IsValid() else None
    except ValueError:return None
def find_port(node,selector,output=False):
    """Port ID with or without the asset ID in front, or a nested one such as "tex0/path"."""
    root=port=node.GetOutputs() if output else node.GetInputs()
    for part in selector.split("/"):
        found=child_port(port,part)
        if port is root and found is None:found=child_port(port,graph_asset_id(node)+"."+part)
        port=found
        if port is None:raise ValueError(f"Invalid {'output' if output else 'input'} port {selector}")
    return port
def port_name(port,root,node=None):
    """Port path. With its node given, the asset ID that starts nearly every port ID is left out."""
    parts=[]
    while port.IsValid() and port!=root:parts.append(str(port.GetId()));port=port.GetParent()
    if node is not None and parts:
        prefix=graph_asset_id(node)+".";short=parts[-1][len(prefix):] if parts[-1].startswith(prefix) else ""
        if short and child_port(root,short) is None:parts[-1]=short
    return "/".join(reversed(parts))
def graph_value(v):
    import maxon
    try:plain=maxon.MaxonConvert(v,maxon.CONVERSIONMODE.TOBUILTIN)   # maxon.Float64 and friends
    except Exception:plain=v
    if isinstance(plain,(bool,int,float)):v=plain
    if v is None or isinstance(v,(bool,int,str)):return v
    if isinstance(v,float):return v if math.isfinite(v) else None
    for fields in ("rgba","rgb","xyzw","xyz","xy"):
        if all(hasattr(v,f) for f in fields):return [graph_value(float(getattr(v,f))) for f in fields]
    text=str(v)
    return None if text in ("None","scheme://") else text[:300]
def graph_detail(graph,limit=50,offset=0,query="",all_ports=False):
    """Nodes with their port values and incoming wires."""
    import maxon
    nodes=graph_nodes(graph);query=query.casefold();out=[]
    for n in nodes[offset:offset+limit]:
        inputs=n.GetInputs();ports=[]
        for port in inputs.GetInnerNodes(maxon.NODE_KIND.ALL_MASK,False):
            name=port_name(port,inputs,n);wires=[]
            label=graph_label(port)
            if query and query not in (name+" "+label+" "+graph_label(n)).casefold():continue
            for src,_ in port.GetConnections(maxon.PORT_DIR.INPUT):
                owner=src.GetAncestor(maxon.NODE_KIND.NODE)
                wires.append({"node":str(owner.GetPath()),"port":port_name(src,owner.GetOutputs(),owner)})
            try:value=graph_value(port.GetPortValue())
            except Exception:value=None
            if value is None and not wires and not all_ports:continue
            entry={"port":name,"label":label}
            if value is not None:entry["value"]=value
            if wires:entry["from"]=wires
            ports.append(entry)
        out.append({"path":str(n.GetPath()),"id":str(n.GetId()),"asset_id":graph_asset_id(n),"label":graph_label(n),"inputs":ports,"outputs":[str(x.GetId()) for x in n.GetOutputs().GetChildren()]})
    return {"nodes":out,"total_nodes":len(nodes),"next_offset":offset+limit if offset+limit<len(nodes) else None}
# Ports that take text which cannot be code: names of a color space, a UV tag or an attribute. Empty is the default.
TEXT_PORTS=("colorspace","tspace_id","attribute","coord_attribute")
COLOR_SPACES={"auto":"","raw":"RS_INPUT_COLORSPACE_RAW","srgb":"RS_INPUT_COLORSPACE_SRGB","srgb_linear":"RS_INPUT_COLORSPACE_SRGB_LINEAR"}
def set_port(port,value):
    import maxon
    if isinstance(value,list):
        v=vector(value);old=port.GetPortValue()
        vector_type=getattr(maxon,"Vector",None)
        value=maxon.Vector(v.x,v.y,v.z) if isinstance(vector_type,type) and isinstance(old,vector_type) else maxon.Color(v.x,v.y,v.z)
    elif is_hex(value):
        if not isinstance(port.GetPortValue(),maxon.Color):raise ValueError("A hex value is only accepted on color ports")
        v=color(value);value=maxon.Color(v.x,v.y,v.z)
    elif isinstance(value,str) and str(port.GetId()).split(".")[-1] in TEXT_PORTS:
        if len(value)>200 or not value.isprintable():raise ValueError("Expected a name of at most 200 characters in one line")
        if str(port.GetId())=="colorspace":value=COLOR_SPACES.get(value.casefold(),value)
    elif isinstance(value,str):
        # Other string ports can hold code (OSL).
        if not isinstance(port.GetPortValue(),maxon.Url) and str(port.GetId())!="path":raise ValueError("Text is only accepted on texture paths and on "+", ".join(TEXT_PORTS))
        path=Path(value).expanduser()
        if not path.is_absolute() or not path.is_file():raise ValueError("Texture must be an existing absolute file path")
        value=maxon.Url(str(path))
    elif not isinstance(value,(bool,int,float)) or not math.isfinite(value):raise ValueError("Expected finite primitive, RGB or texture path")
    port.SetPortValue(value)
def graph_transaction(graph,fn):
    import maxon
    # ADD opens an undo step of its own. Inside a batch the material's own undo entry restores the graph instead.
    settings=maxon.DataDictionary();settings.Set(maxon.nodes.UndoMode,maxon.nodes.UNDO_MODE.NONE if BATCHING else maxon.nodes.UNDO_MODE.ADD)
    with graph.BeginTransaction(settings) as txn:
        result=fn()
        txn.Commit()
    if not BATCHING:c4d.EventAdd()
    return result
def graph_label(node):
    import maxon
    for attr in (getattr(getattr(getattr(maxon,"NODE",None),"BASE",None),"NAME",None),getattr(maxon,"EffectiveName",None)):
        if attr is not None:
            try:
                text=node.GetValue(attr)
                if text is not None and str(text).strip():return str(text)[:250]
            except Exception:pass
    return str(node.GetId())

def graph_asset_id(node):
    return str(node.GetValue("net.maxon.node.attribute.assetid")[0])

def graph_alias(node):
    # Asset identifiers are sometimes represented as a (name, version) tuple.
    return graph_asset_id(node).split(",")[0].strip("(' \"").split(".")[-1]

def graph_inputs(node):
    import maxon
    root=node.GetInputs()
    return [(port_name(port,root),port) for port in root.GetInnerNodes(maxon.NODE_KIND.PORT_MASK,False)]

def graph_space_for(mat,requested=None,engine=None):
    if not isinstance(mat,c4d.BaseMaterial):raise ValueError("Expected material")
    known=node_spaces(mat)
    requested=next((s for s,key in SPACES.items() if key==requested),requested)
    space=requested or (next((s for s,key in SPACES.items() if key==engine),None) if engine else None)
    if space is None:
        if len(known)!=1:raise ValueError("Select an explicit material node space: "+", ".join(known))
        space=known[0]
    if space not in known:raise ValueError("Material has no graph in selected node space")
    if engine and SPACES.get(space)!=engine:raise ValueError("Engine and node space disagree")
    return space

def graph_disconnect_input(port):
    import maxon
    port.RemoveConnections(maxon.PORT_DIR.INPUT,maxon.Wires.All())

def graph_port_not_script(port):
    import maxon
    owner=port.GetAncestor(maxon.NODE_KIND.NODE)
    aid=graph_asset_id(owner).casefold()
    if any(x in aid for x in ("osl","python","script","code")):
        raise PermissionError("Script-capable graph nodes cannot be edited by typed tools")

def graph_write_input(port,value,replace=False):
    import maxon
    graph_port_not_script(port)
    if list(port.GetConnections(maxon.PORT_DIR.INPUT)):
        if not replace:raise ValueError("Input is connected; use an explicit disconnection or replacement")
        graph_disconnect_input(port)
    set_port(port,value)
def write_ports(graph,plan,replace=False):
    """Write {key:(port,value)} and return the new values. A port still reports its old value until the transaction is committed."""
    graph_transaction(graph,lambda:[graph_write_input(port,value,replace) for port,value in plan.values()])
    return {key:graph_value(port.GetPortValue()) for key,(port,_) in plan.items()}

def graph_connect(source,target,replace=False):
    import maxon
    graph_port_not_script(source);graph_port_not_script(target)
    current=[src for src,_ in target.GetConnections(maxon.PORT_DIR.INPUT)]
    if len(current)==1 and current[0]==source:return
    if current and not replace:raise ValueError("Input is already connected; set replace_connections=true or disconnect it first")
    if current:graph_disconnect_input(target)
    source.Connect(target)

def graph_selectors(graph):
    nodes=graph_nodes(graph)
    out={str(n.GetPath()):n for n in nodes}
    for getter in (lambda n:str(n.GetId()),graph_alias):
        names=[getter(n) for n in nodes]
        for n,key in zip(nodes,names):
            if names.count(key)==1 and key not in out:out[key]=n
    return out

def apply_material_graph(doc,p):
    import maxon
    if "id" in p:
        if "name" in p:raise ValueError("Do not provide name when editing an existing material")
        mat=resolve(p["id"]);space=graph_space_for(mat,p.get("space"),p.get("engine"));graph=material_graph(mat,space);new=False
    else:
        engine=p.get("engine")
        if engine not in ("standard","redshift") or not p.get("name"):raise ValueError("New material requires a name and engine")
        space=next(s for s,k in SPACES.items() if k==engine)
        if "space" in p and p["space"]!=space:raise ValueError("Engine and node space disagree")
        mat=c4d.BaseMaterial(c4d.Mmaterial);mat.SetName(p["name"][:128])
        graph=mat.GetNodeMaterialReference().CreateDefaultGraph(maxon.Id(space))
        if graph.IsNullValue():raise RuntimeError("Graph creation failed")
        new=True
    engine=SPACES.get(space)
    prefixes={"standard":("net.maxon.pattern.node.",),"redshift":("com.redshift3d.redshift4c4d.nodes.core.",)}.get(engine,())
    configs=p.get("nodes",[]);keys=[n["key"] for n in configs]
    if len(keys)!=len(set(keys)) or any(not k for k in keys):raise ValueError("Duplicate or empty node alias")
    if any(not n["asset_id"].startswith(prefixes) or any(x in n["asset_id"].casefold() for x in ("osl","python","script","code")) for n in configs):
        raise PermissionError("Node creation permits known built-in non-script node families only")
    if p.get("remove_nodes") and not p.get("confirm_remove"):raise ValueError("confirm_remove=true is required to remove graph nodes")
    def modify():
        nodes=graph_selectors(graph)
        def pick(key):
            n=nodes.get(key)
            if n is None or not n.IsValid():raise ValueError("Unknown or removed graph node "+key)
            return n
        removed=[]
        for key in p.get("remove_nodes",[]):
            n=pick(key)
            removed.append(str(n.GetPath()));n.Remove()
        for cfg in configs:
            if cfg["key"] in nodes:raise ValueError("New node alias collides with an existing node selector: "+cfg["key"])
            nodes[cfg["key"]]=graph.AddChild(maxon.Id(),maxon.Id(cfg["asset_id"]))
        for cfg in p.get("disconnect_inputs",[]):graph_disconnect_input(find_port(pick(cfg["node"]),cfg["port"]))
        for cfg in [*configs,*[{"key":k,"values":v} for k,v in p.get("values",{}).items()]]:
            for port,value in cfg.get("values",{}).items():graph_write_input(find_port(pick(cfg["key"]),port),value,p.get("replace_connections",False))
        for conn in p.get("connections",[]):
            graph_connect(find_port(pick(conn["from"]),conn["out"],True),find_port(pick(conn["to"]),conn["in"]),p.get("replace_connections",False))
        return {"nodes":graph_meta(graph,ports_of=None if new else {str(nodes[k].GetPath()) for k in keys}),"aliases":{k:str(nodes[k].GetPath()) for k in keys},"removed_nodes":removed}
    if new:
        # Build detached first: a failed transaction cannot leave an empty material.
        data=graph_transaction(graph,modify)
        def insert():
            doc.InsertMaterial(mat);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,mat)
            return {"id":handle(mat),"space":space,**data}
        return change(doc,None,insert)
    return change(doc,mat,lambda:{"id":handle(mat),"space":space,**graph_transaction(graph,modify)})

# Surface aliases use only exact input-ID suffixes, never substring or UI-language guesses.
# A missing/ambiguous port is reported rather than writing a different material attribute.
SURFACE_ALIASES={
 "color":("base_color","basecolor","color"),
 "roughness":("refl_roughness","specular_roughness","roughness"),
 "metalness":("metalness","base_metalness"),
 "ior":("refl_ior","specular_ior","ior"),
 "reflectance":("refl_weight","specular_weight","reflectance"),
 "transmission":("transmission_weight","transmission"),
 "emission_color":("emission_color","emissioncolor"),
 "emission_strength":("emission_weight","emission_strength","emission_intensity"),
}
SURFACE_NODE_NAMES={"standardmaterial","openpbrmaterial","openpbrsurface","openpbr","standard_material"}
SURFACE_FIELDS=(*SURFACE_ALIASES,"luminance","enable_luminance")
def surface_values(p):
    vals={k:p[k] for k in SURFACE_FIELDS if k in p}
    if not vals:raise ValueError("Give at least one surface property")
    for k,v in vals.items():
        if k=="enable_luminance":
            if not isinstance(v,bool):raise ValueError("enable_luminance must be boolean")
        elif k in ("color","luminance","emission_color"):
            if k=="color" and is_hex(v) and v.strip().startswith("screen:"):raise ValueError("A screen color only fits emission; the look of a lit surface depends on the light. Use #RRGGBB, or view_transform neutral")
            if not is_hex(v):vector(v)
            if not isinstance(v,str) and any(x<0 for x in v):raise ValueError(k+" must have nonnegative components")
        elif isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<0 or (k=="ior" and v<1) or (k in ("roughness","metalness","reflectance","transmission") and v>1):
            raise ValueError("Invalid surface property value: "+k)
    if "luminance" in vals and "emission_color" in vals:raise ValueError("Use luminance or emission_color, not both")
    if "enable_luminance" in vals and "emission_strength" in vals:raise ValueError("Use enable_luminance or emission_strength, not both")
    return vals

def surface_port(node,key):
    # Priority order is semantic, not arbitrary: prefer the explicitly named
    # base/specular port of the selected surface node over a generic color.
    ports=graph_inputs(node)
    for alias in SURFACE_ALIASES.get(key,()):
        matches=[(name,port) for name,port in ports if name.rsplit("/",1)[-1].rsplit(".",1)[-1].casefold()==alias]
        if len(matches)==1:return matches[0]
        if len(matches)>1:raise ValueError("Ambiguous surface port for "+key+"; use set_graph_port")
    return None

def set_surface(doc,obj,p):
    import maxon
    if not isinstance(obj,c4d.BaseMaterial):raise ValueError("Expected material")
    vals=surface_values(p)
    spaces=node_spaces(obj)
    if spaces:
        space=graph_space_for(obj,p.get("space"));graph=material_graph(obj,space)
        if p.get("node"):n=find_node(graph,p["node"])
        else:
            candidates=[x for x in graph_nodes(graph) if graph_alias(x).casefold() in SURFACE_NODE_NAMES]
            if len(candidates)!=1:raise ValueError("Select a unique surface node using list_graph_nodes and node")
            n=candidates[0]
        plan={};unsupported=[];connected=[]
        for key,value in vals.items():
            field="emission_color" if key=="luminance" else key
            if key=="enable_luminance":field="emission_strength";value=1.0 if value else 0.0
            if field in plan:raise ValueError("Conflicting emission parameters")
            match=surface_port(n,field)
            if match is None:unsupported.append(key);continue
            name,port=match
            if list(port.GetConnections(maxon.PORT_DIR.INPUT)):connected.append(key);continue
            plan[field]=(key,name,port,value)
        def write():
            values=write_ports(graph,{key:(port,value) for key,_,port,value in plan.values()})
            return {key:{"port":port_name(port,n.GetInputs(),n),"value":values[key]} for key,_,port,_ in plan.values()}
        applied=change(doc,obj,write) if plan else {}
        return {"updated":bool(applied),"engine":material_engine(obj),"space":space,"node":str(n.GetPath()),"applied":applied,"unsupported":unsupported,"connected":connected}
    if obj.GetType()!=c4d.Mmaterial:
        # Octane/legacy Redshift parameters are version-dependent. Inspect then
        # explicitly use set_parameters; no guessed plugin parameter IDs.
        return {"updated":False,"engine":material_engine(obj),"applied":{},"unsupported":list(vals),"note":"Use inspect_material then set_parameters with verified parameter IDs for this plugin."}
    mapping={
        "color":("MATERIAL_COLOR_COLOR","MATERIAL_USE_COLOR"),
        "luminance":("MATERIAL_LUMINANCE_COLOR","MATERIAL_USE_LUMINANCE"),
        "emission_color":("MATERIAL_LUMINANCE_COLOR","MATERIAL_USE_LUMINANCE"),
        "emission_strength":("MATERIAL_LUMINANCE_BRIGHTNESS","MATERIAL_USE_LUMINANCE"),
        "transmission":("MATERIAL_TRANSPARENCY_BRIGHTNESS","MATERIAL_USE_TRANSPARENCY"),
        "ior":("MATERIAL_TRANSPARENCY_REFRACTION",None),
        "enable_luminance":("MATERIAL_USE_LUMINANCE",None),
    }
    plan=[];unsupported=[];connected=[]
    refprops={"roughness":("REFLECTION_LAYER_MAIN_VALUE_ROUGHNESS","REFLECTION_LAYER_MAIN_SHADER_ROUGHNESS"),
              "reflectance":("REFLECTION_LAYER_MAIN_VALUE_REFLECTION","REFLECTION_LAYER_MAIN_SHADER_REFLECTION")}
    for k,v in vals.items():
        if k in refprops:
            count=obj.GetReflectionLayerCount()
            index=p.get("reflection_layer",0 if count==1 else None)
            if index is None or index>=count:unsupported.append(k);continue
            layer=obj.GetReflectionLayerIndex(index);base=layer.GetDataID()
            sym,shader=refprops[k]
            if obj[base+getattr(c4d,shader)] is not None:connected.append(k);continue
            plan.append((k,base+getattr(c4d,sym),v,c4d.MATERIAL_USE_REFLECTION));continue
        if k not in mapping:unsupported.append(k);continue
        sym,toggle=mapping[k];pid=getattr(c4d,sym,None)
        if pid is None:unsupported.append(k);continue
        if k in ("color","luminance","emission_color"):v=color(v)
        plan.append((k,pid,v,getattr(c4d,toggle,None) if toggle else None))
    def edit():
        applied={}
        for k,pid,v,toggle in plan:
            if toggle is not None:obj[toggle]=True
            obj[pid]=v;applied[k]=json_value(obj[pid])
        # Explicit enable_luminance=false wins over an implicit enable.
        if "enable_luminance" in vals:obj[c4d.MATERIAL_USE_LUMINANCE]=vals["enable_luminance"]
        obj.Message(c4d.MSG_UPDATE);return applied
    applied=change(doc,obj,edit) if plan else {}
    return {"updated":bool(applied),"engine":material_engine(obj),"applied":applied,"unsupported":unsupported,"connected":connected}

# ---- XPresso graph API (classic GraphView, not Maxon node materials) ----
# IDs are resolved from the public c4d SDK constants. Explicit allowlist of
# non-code operators: topology is arbitrary; code/Python and unknown plugins
# remain unavailable through typed tools.
XPRESSO_NAMES=("ABS","ADAPTER","BOOL","BOX","CLAMP","CMP","COLLISION","COLORSPACE","COLORTEMP","COMMENT","CONDITION","CONST","CROSS","DEGREE","DETAILS","DISTANCE","DOT","EQU","FLOATFUNC","FLOATMATH","FREEZE","HIERARCHY","INV","ITERATE","MATH","MATRIX2VECT","MATRIXCALCHPB","MATRIXMULVECTOR","MEMORY","MG_DATA","MG_FALLOFF","MG_SAMPLE","MG_SELECTION","MG_WEIGHT","MIX","MONOFLOP","NEARESTPOINT","NEARESTPOINTONSPLINE","NEG","NIL","NOISE","NOT","OBJECT","ORDER","POINT","POLYGON","RANDOM","RANGEMAPPER","RAY","REAL2VECT","RESULT","SELECTION","SOUND","SPLINE","SPY","SWITCH","TIME","TRACK","TRIGGER","TRIGO","VECT2MATRIX","VECT2REAL","VECTCALCMATRIX","VERTEXCOLOR","WEIGHTMAP")
XPRESSO_ALIASES={"COMPARE":"CMP","VECTOR2MATRIX":"VECT2MATRIX","MATRIX2VECTOR":"MATRIX2VECT","VECTOR2REAL":"VECT2REAL","REAL2VECTOR":"REAL2VECT","TRIG":"TRIGO"}

def xpresso_operators():
    return {f"ID_OPERATOR_{name}":getattr(c4d,f"ID_OPERATOR_{name}") for name in XPRESSO_NAMES if isinstance(getattr(c4d,f"ID_OPERATOR_{name}",None),int)}

def xpresso_operator(value):
    ops=xpresso_operators()
    if isinstance(value,str):
        symbol=value.upper().removeprefix("ID_OPERATOR_")
        key=ops.get("ID_OPERATOR_"+XPRESSO_ALIASES.get(symbol,symbol))
    else:key=value if isinstance(value,int) and not isinstance(value,bool) else None
    if key not in ops.values():raise PermissionError("Unsupported or script-capable XPresso operator. Use list_xpresso_operators")
    return key

def xpresso_tags(obj):
    if isinstance(obj,c4d.BaseTag):return [obj] if obj.GetType()==c4d.Texpresso else []
    if isinstance(obj,c4d.BaseObject):return [tag for tag in obj.GetTags() if tag.GetType()==c4d.Texpresso]
    return []

def xpresso_tag(obj):
    tags=xpresso_tags(obj)
    if len(tags)!=1:raise ValueError("Select one XPresso tag explicitly (get_graph_spaces details=true)")
    return tags[0]

def xpresso_entries(tag):
    master=tag.GetNodeMaster()
    if master is None:raise ValueError("No XPresso graph")
    return master,[node for node,_,_ in hierarchy(master.GetRoot().GetDown())]

def xpresso_node_id(node):return handle(node)

def xpresso_get_node(tag,selector):
    _,nodes=xpresso_entries(tag)
    exact=[n for n in nodes if xpresso_node_id(n)==selector]
    if len(exact)==1:return exact[0]
    matches=[n for n in nodes if n.GetName()==selector]
    if len(matches)!=1:raise ValueError("Select a unique XPresso node ID")
    return matches[0]

def xpresso_port_key(port):return f"{port.GetMainID()}:{port.GetSubID()}"

def xpresso_port(node,selector,output=False):
    ports=(node.GetOutPorts() if output else node.GetInPorts()) or []
    s=str(selector)
    if re.fullmatch(r"#\d+",s):
        i=int(s[1:]);matches=ports[i:i+1]
    else:
        exact=[p for p in ports if xpresso_port_key(p)==s]
        matches=exact or [p for p in ports if str(p.GetMainID())==s or p.GetName(node)==s]
    if len(matches)!=1:raise ValueError("Ambiguous or invalid XPresso port: "+s+"; use main:sub or #index")
    return matches[0]

def xpresso_detail(tag,limit=100,offset=0,query="",values=False):
    _,nodes=xpresso_entries(tag);out=[];q=query.casefold()
    for n in nodes:
        ins=n.GetInPorts() or [];outs=n.GetOutPorts() or []
        row={"id":xpresso_node_id(n),"name":n.GetName(),"operator_id":n.GetOperatorID(),"inputs":[],"outputs":[]}
        for ports,key in ((ins,"inputs"),(outs,"outputs")):
            for i,port in enumerate(ports):
                entry={"id":xpresso_port_key(port),"index":i,"main_id":port.GetMainID(),"sub_id":port.GetSubID(),"label":port.GetName(n),"type":port.GetValueType(),"connected":port.GetNrOfConnections()}
                if values and key=="inputs":
                    try:entry["value"]=json_value(n[port.GetMainID()])
                    except Exception:pass
                if key=="outputs":
                    try:entry["to"]=[{"node":xpresso_node_id(t.GetNode()),"port":xpresso_port_key(t)} for t in port.GetDestination()]
                    except Exception:entry["wire_read_error"]=True
                row[key].append(entry)
        if not q or q in str(row).casefold():out.append(row)
    return {"space":"xpresso","tag":handle(tag),"nodes":out[offset:offset+limit],"total_nodes":len(out),"next_offset":offset+limit if offset+limit<len(out) else None}

def xpresso_validate_params(node,parameters):
    xpresso_operator(node.GetOperatorID())
    # Description entries are the supported SDK's actual typed fields.
    # set_values already validates type/links. Additional strict lookup avoids phantom IDs.
    for k in parameters:
        ids=param_ids(k);did,bc=find_param(node,ids)
        if bc is None:raise ValueError("Unknown XPresso parameter: "+k)
        if node.GetOperatorID()==getattr(c4d,"ID_OPERATOR_OBJECT",None) and ids==[getattr(c4d,"GV_OBJECT_OBJECT_ID",None)]:
            raise PermissionError("Use the fixed object handle when creating an Object operator")
        if any(s in (k+" "+bc.GetString(c4d.DESC_NAME)).casefold() for s in ("script","python","coffee","code","formula")):
            raise PermissionError("Script/code XPresso parameter refused")
    return set_values(node,parameters)

def xpresso_add_port(node,selector,output=False):
    ids=param_ids(selector);key=ids[0] if len(ids)==1 else descid(ids)
    if not output:xpresso_safe_object_port(node,selector)
    if isinstance(selector,list) and len(ids)>1 and node.GetOperatorID()==getattr(c4d,"ID_OPERATOR_OBJECT",None):
        linked=node[c4d.GV_OBJECT_OBJECT_ID]
        if linked is not None:key=find_param(linked,ids)[0]
    direction=c4d.GV_PORT_OUTPUT if output else c4d.GV_PORT_INPUT
    # AddPortIsOK validates the operator-specific resource identifier.
    if not node.AddPortIsOK(direction,key):raise ValueError("Operator refuses port "+str(selector))
    port=node.AddPort(direction,key,message=True)
    if port is None:raise RuntimeError("Could not add XPresso port")
    return port

def xpresso_safe_object_port(node,selector):
    # Writable Object-operator inputs must refer to an actual fixed, typed
    # scene parameter. Never let a typed graph write source code or redirect
    # its target to an arbitrary runtime object reference.
    if node.GetOperatorID()!=getattr(c4d,"ID_OPERATOR_OBJECT",None):return
    target=node[c4d.GV_OBJECT_OBJECT_ID]
    if target is None or is_scripted(target):raise PermissionError("Object operator has no trusted non-script target")
    ids=param_ids(selector)
    did,bc=find_param(target,ids)
    if bc is None:raise PermissionError("Unverified Object-operator input")
    kind=dtype_name(did[did.GetDepth()-1].dtype)
    if kind not in ("boolean","integer","number","vector","color","time"):
        raise PermissionError("Object-operator inputs must be numeric, boolean, vector, color or time")
    if any(x in bc.GetString(c4d.DESC_NAME).casefold() for x in ("script","python","coffee","code","formula")):
        raise PermissionError("Script-bearing parameter refused")

def xpresso_edit(doc,tag,fn):
    # On existing tags, record an undo block with a guaranteed sentinel before
    # touching graph data. On errors only roll back that block.
    global LAST_UNDO
    if BATCHING:
        return change(doc,tag,fn)
    check_write();c4d.StopAllThreads();doc.StartUndo()
    try:
        if not doc.AddUndo(c4d.UNDOTYPE_CHANGE_SMALL,doc.GetActiveRenderData()):
            raise RuntimeError("Could not open safe undo for XPresso")
        mark=mark_undo(doc)
    except BaseException:
        doc.EndUndo();raise
    try:
        if tag is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,tag)
        result=fn()
    except BaseException:
        doc.EndUndo();doc.DoUndo();LAST_UNDO=None;c4d.EventAdd();raise
    doc.EndUndo();c4d.EventAdd();LAST_UNDO=mark;return result

def xpresso_apply(doc,p):
    obj=resolve(p["id"]);new=False
    if p.get("tag"):
        tag=xpresso_tag(resolve(p["tag"]))
        if tag.GetObject()!=obj and tag!=obj:raise ValueError("XPresso tag does not belong to target")
    elif isinstance(obj,c4d.BaseTag):tag=xpresso_tag(obj)
    elif isinstance(obj,c4d.BaseObject):
        tag=c4d.BaseTag(c4d.Texpresso);tag.SetName(p.get("name","Moosh MCP XPresso")[:128]);new=True
    else:raise ValueError("Expected XPresso object/tag")
    if "value" in p and any(k in p for k in ("nodes","connections","values","add_ports","disconnect_inputs")):raise ValueError("Legacy value mode cannot be combined with graph specification")
    configs=p.get("nodes",[]);keys=[cfg["key"] for cfg in configs]
    if len(set(keys))!=len(keys) or any(not k for k in keys):raise ValueError("Duplicate or empty XPresso alias")
    for cfg in configs:xpresso_operator(cfg["operator"])
    def mutate():
        master,old=xpresso_entries(tag);root=master.GetRoot()
        if not new:master.AddUndo()
        aliases={xpresso_node_id(n):n for n in old}
        for key in {n.GetName() for n in old}:
            matches=[n for n in old if n.GetName()==key]
            if len(matches)==1 and key not in aliases:aliases[key]=matches[0]
        def pick(key):
            n=aliases.get(key)
            if n is None:raise ValueError("Unknown XPresso node "+key)
            xpresso_operator(n.GetOperatorID())
            return n
        approved_ports=[]
        def add_port(n,selector,output=False):
            port=xpresso_add_port(n,selector,output)
            if not output:approved_ports.append((n,xpresso_port_key(port)))
            return port
        if "value" in p:
            val=float(p["value"])
            if not math.isfinite(val):raise ValueError("Expected finite number")
            a=master.CreateNode(root,c4d.ID_OPERATOR_CONST,x=100,y=100);a[c4d.GV_CONST_VALUE]=val
            b=master.CreateNode(root,c4d.ID_OPERATOR_RESULT,x=260,y=100)
            if not a.GetOutPort(0).Connect(b.GetInPort(0)):raise RuntimeError("Could not connect XPresso operators")
        for i,cfg in enumerate(configs):
            key=cfg["key"]
            if key in aliases:raise ValueError("New XPresso alias collides with an existing node: "+key)
            op=master.CreateNode(root,xpresso_operator(cfg["operator"]),x=cfg.get("x",100+i*160),y=cfg.get("y",100))
            if op is None:raise RuntimeError("Could not create XPresso operator")
            aliases[key]=op
            if cfg.get("name"):op.SetName(cfg["name"][:128])
            if "object" in cfg:
                if op.GetOperatorID()!=getattr(c4d,"ID_OPERATOR_OBJECT",None):raise ValueError("object link applies only to Object operator")
                linked=resolve(cfg["object"])
                if is_scripted(linked):raise PermissionError("Cannot link a Python-bearing entity to XPresso")
                op[c4d.GV_OBJECT_OBJECT_ID]=linked
                if op[c4d.GV_OBJECT_OBJECT_ID]!=linked:raise RuntimeError("Could not link Object operator")
            if cfg.get("parameters"):xpresso_validate_params(op,cfg["parameters"])
            for selector in cfg.get("inputs",[]):add_port(op,selector)
            for selector in cfg.get("outputs",[]):add_port(op,selector,True)
        for cfg in p.get("add_ports",[]):add_port(pick(cfg["node"]),cfg["parameter"],cfg["direction"]=="output")
        for cfg in p.get("disconnect_inputs",[]):
            dest=xpresso_port(pick(cfg["node"]),cfg["port"])
            if dest.IsIncomingConnected() and not dest.Remove():raise RuntimeError("Could not disconnect XPresso input")
        for key,params in p.get("values",{}).items():xpresso_validate_params(pick(key),params)
        for conn in p.get("connections",[]):
            source=xpresso_port(pick(conn["from"]),conn["out"],True)
            dest_node=pick(conn["to"]);dest=xpresso_port(dest_node,conn["in"])
            if (dest_node,xpresso_port_key(dest)) not in approved_ports:xpresso_safe_object_port(dest_node,dest.GetMainID())
            if dest.IsIncomingConnected():
                if not p.get("replace_connections"):raise ValueError("XPresso input already connected")
                if not dest.Remove():raise RuntimeError("Could not remove existing XPresso connection")
            if not source.Connect(dest):raise RuntimeError("Could not connect XPresso ports")
        return {"nodes":len(xpresso_entries(tag)[1]),"aliases":{k:xpresso_node_id(aliases[k]) for k in keys}}
    if not new:
        return xpresso_edit(doc,tag,lambda:{"id":handle(tag),**mutate()})
    # A GraphView master is attached to the host tag. Insert under a guarded
    # undo block and roll back if any graph operation fails.
    def insert():
        obj.InsertTag(tag);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,tag)
        return {"id":handle(tag),**mutate()}
    return xpresso_edit(doc,None,insert)

def xpresso_port_value(port,value):
    tid=port.GetValueType()
    def types(*names):
        return {getattr(c4d,p+name,None) for name in names for p in ("ID_GV_VALUE_TYPE_","ID_GV_DATA_TYPE_")}
    numeric=isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)
    if tid in types("BOOL") and isinstance(value,bool):return value
    if tid in types("INTEGER") and numeric and int(value)==value:return int(value)
    if tid in types("REAL") and numeric:return float(value)
    if tid in types("VECTOR","NORMAL"):return vector(value)
    if tid in types("TIME") and numeric:return c4d.BaseTime(float(value))
    raise ValueError("Unsupported XPresso input value type; only verified numeric, bool, vector and time inputs are writable")

def xpresso_write_port(doc,tag,p):
    n=xpresso_get_node(tag,p["node"]);xpresso_operator(n.GetOperatorID());port=xpresso_port(n,p["port"])
    xpresso_safe_object_port(n,port.GetMainID())
    val=xpresso_port_value(port,p["value"])
    if port.IsIncomingConnected() and not p.get("replace_connection"):raise ValueError("XPresso input is connected")
    def edit():
        tag.GetNodeMaster().AddUndo()
        if port.IsIncomingConnected() and not port.Remove():raise RuntimeError("Could not disconnect XPresso input")
        # GraphView stores a shared default for multiple ports with one main ID.
        # The actual port's SDK value type is validated above. This also supports
        # dynamic inputs absent from a node's Attribute Manager description.
        n[port.GetMainID()]=val
        got=n[port.GetMainID()]
        if got is None:raise RuntimeError("Could not read the XPresso value back")
        return {"updated":True,"value":json_value(got),"shared_main_id":port.GetMainID()}
    return xpresso_edit(doc,tag,edit)

def dispatch(name,p):
    global LAST_UNDO
    if name not in TOOLS:raise ValueError("Unknown tool")
    if name in ("force_restart_cinema4d","list_dialogs","answer_dialog"):raise RuntimeError("Only the MCP adapter can do this; call it as a separate tool")
    if name=="exec_python":return enqueue_python(p["code"])
    if name=="get_python_status":return python_status(p["job_id"])
    if TOOLS[name]["write"]:
        if name=="call_command" and isinstance(p.get("command"),int):
            if not python_enabled():raise PermissionError("Arbitrary C4D commands require Full Console mode")
        elif name=="stop_render":
            if not WRITE:raise PermissionError("Write operations disabled")
        else:check_write()
    if name=="get_renderer_capabilities":return renderer_capabilities(active())
    if name=="ping":return {"bridge_version":VERSION,"cinema_version":c4d.GetC4DVersion(),"session_id":INSTANCE,"uptime_seconds":int(time.monotonic()-STARTED),"write_enabled":WRITE,"python_enabled":python_enabled(),"python_scope":"until_c4d_exit" if python_enabled() else "disabled","tools":len(TOOLS),"profile":PROFILE,"enabled_tools":len(permitted_tools()),"persistent_python_enabled":persistent_python_enabled()}
    if name=="get_render_status":
        return queue_status(p.get("job_id"),p.get("inspect_outputs",False),p.get("offset",0),p.get("limit",50))
    if name=="run_batch":
        calls=p["calls"]
        if not 1<=len(calls)<=12:raise ValueError("Batch size 1–12")
        out=[]
        for call in calls:
            n=call["name"]
            if n in ON_COPY:raise ValueError(f"Call {n} on its own, not in a batch")
            if n=="run_batch" or n not in TOOLS or TOOLS[n]["write"]:raise ValueError("Only read-only tools are allowed in a batch")
            validate(TOOLS[n]["inputSchema"],call["arguments"])
            out.append({"name":n,"result":(FAST[n] if n in FAST else lambda a,n=n:dispatch(n,a))(call["arguments"])})
        return out
    if name=="apply_edits":return apply_edits(p["calls"])
    if name=="get_render_image":return render_image(p["job_id"],p.get("index",-1),p.get("max_size",1024))
    if name=="list_documents":return [{"id":handle(d),"name":d.GetDocumentName(),"active":d==active(),"unsaved_changes":bool(d.GetChanged()),"path":project_file(d)} for d in docs()]
    if name in ON_COPY:return prepare_copy(active(),name,p)
    if name=="get_plugin_status":return plugin_status(p.get("query",""))
    if name=="run_plugin_command":return run_plugin_command(p["command"])
    if name=="restart_cinema4d":return request_restart(p.get("reason",""))
    if name=="set_active_document":
        d=resolve(p["id"],True);c4d.documents.SetActiveDocument(d); c4d.EventAdd();return {"active":d.GetDocumentName()}
    if name=="close_document":
        d=resolve(p["id"],True)
        if d.GetChanged():raise ValueError("Unsaved changes; save or close manually")
        c4d.documents.KillDocument(d);HANDLE_MAP.pop(p["id"],None);HANDLE_DOC.pop(p["id"],None);LAST_UNDO=None;c4d.EventAdd();return {"closed":True}
    if name=="reset_scene":
        return dispatch("new_document",{"name":p.get("name","New Scene")})
    if name=="open_document":
        if p.get("trusted") is not True:raise ValueError("Only trusted user-approved files")
        path=scene_path(p["path"],True)
        d=c4d.documents.LoadDocument(str(path),c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS,None)
        if not d:raise RuntimeError("Load failed")
        c4d.documents.InsertBaseDocument(d);c4d.documents.SetActiveDocument(d);c4d.EventAdd();LAST_UNDO=None
        return {"id":handle(d),"name":d.GetDocumentName()}
    if name=="new_document":
        d=c4d.documents.BaseDocument();d.SetDocumentName(p["name"][:128]);c4d.documents.InsertBaseDocument(d);c4d.documents.SetActiveDocument(d);c4d.EventAdd();LAST_UNDO=None;return {"id":handle(d),"name":d.GetDocumentName()}
    doc=active()
    if name in ("start_render","start_queued_render","render_to_file_blocking","render_preview_image","capture_viewport"):
        return begin_render(doc,p,name)
    if name in ("stop_render","remove_queued_render"):
        job=RENDER_JOBS.get(p["job_id"])
        if not job:raise ValueError("Unknown bridge-owned queue entry")
        if name=="stop_render":return stop_owned_render(p["job_id"])
        if job["released"]:return {"removed_from_queue":True,"files_preserved":True}
        b=owned_queue(p["job_id"])
        if b.IsRendering():raise RuntimeError("Stop the owned job before removing it")
        refresh_render(p["job_id"])
        if not job["released"] and not release_render(p["job_id"]):raise RuntimeError("Queue removal failed")
        return {"removed_from_queue":True,"files_preserved":True}
    if name=="call_command":
        if isinstance(p["command"],int):
            cmd=p["command"]
            if not c4d.IsCommandEnabled(cmd):raise ValueError("C4D command is unavailable")
            return {"command_id":cmd,"executed":bool(c4d.CallCommand(cmd))}
        mode=c4d.OVERVIEW_COMPLETE if p["command"]=="frame_all" else c4d.OVERVIEW_AKTU
        c4d.documents.FrameScene(doc,mode)
        return {"framed":p["command"]}
    if name=="export_scene":return export_scene(doc,p)
    if name=="save_document":
        return save_project(doc,p)
    if name=="merge_scene_file":
        if p.get("trusted") is not True:raise ValueError("Only trusted user-approved files")
        path=scene_path(p["path"],True,IMPORTS)
        known=list(siblings(doc.GetFirstObject()))
        def merge():
            flags=c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS|c4d.SCENEFILTER_MERGESCENE
            if hasattr(c4d,"SCENEFILTER_NOUNDO"):flags &= ~c4d.SCENEFILTER_NOUNDO
            if path.suffix.lower().startswith(".usd"):merge_usd(doc,path,flags)
            elif not c4d.documents.MergeDocument(doc,str(path),flags,None):raise RuntimeError("Merge failed")
            # Compare the objects themselves, in order: USD import gives existing objects new unique IDs.
            added=[];at=0
            for o in siblings(doc.GetFirstObject()):
                if at<len(known) and o==known[at]:at+=1
                else:added.append(o)
            if not added and path.suffix.lower()!=".c4d":raise RuntimeError("Cinema 4D found no objects in this file")
            return {"merged":True,"format":path.suffix.lower()[1:],"added":[meta(o,kind="object") for o in added[:200]],"added_count":len(added)}
        return change(doc,None,merge)
    if name in ("search_assets","list_graph_node_assets"):
        return asset_search(p.get("query",""),min(p.get("limit",30),200),name=="list_graph_node_assets",
                            p.get("asset_type","all"),p.get("category"),p.get("keywords"),p.get("semantic",False))
    if name=="insert_asset":return insert_scene_asset(doc,p)
    if name=="publish_asset":return publish_scene_asset(doc,p)
    if name=="get_document_settings":
        return document_view(doc)
    if name=="list_entities":
        kind=p.get("kind","all");limit=p.get("limit",1000);offset=p.get("offset",0);query=p.get("query","").casefold();deepest=p.get("max_depth",1<<30)
        def walk():
            if "root" in p:
                root=obj_only(p["root"]);yield root,root.GetUp(),0
                yield from hierarchy(root.GetDown(),root,1)
            else:yield from hierarchy(doc.GetFirstObject())
        def candidates():
            if kind in ("all","objects","tags"):
                for o,par,dep in walk():
                    if dep>deepest:continue
                    if kind!="tags":yield o,par,dep,"object"
                    if kind!="objects":
                        for tag in o.GetTags():yield tag,o,dep+1,"tag"
            if "root" in p:return
            if kind in ("all","materials"):
                for m in doc.GetMaterials():yield m,None,0,"material"
            if kind in ("all","layers"):
                for l,par,dep in layers(doc):yield l,par,dep,"layer"
            if kind=="render_data":
                for rd in siblings(doc.GetFirstRenderData()):yield rd,None,0,"render_data"
            if kind=="takes":
                for take,par,dep in hierarchy(doc.GetTakeData().GetMainTake()):yield take,par,dep,"take"
            if kind=="shaders":
                for parent in doc.GetMaterials():
                    for sh,par,dep in hierarchy(parent.GetFirstShader(),parent,1):yield sh,par,dep,"shader"
            if kind=="video_posts":
                for rd in siblings(doc.GetFirstRenderData()):
                    for vp in siblings(rd.GetFirstVideoPost()):yield vp,rd,1,"video_post"
        items=[];total=0
        for o,par,dep,what in candidates():
            if query and query not in o.GetName().casefold():continue
            if "type_id" in p and o.GetType()!=p["type_id"]:continue
            total+=1
            if offset<total<=offset+limit:
                info=meta(o,par,dep,what)
                if what=="render_data":info.update(active=o==doc.GetActiveRenderData(),render_engine=render_engine(o),resolution=[o[c4d.RDATA_XRES],o[c4d.RDATA_YRES]])
                if what=="take":
                    td=doc.GetTakeData(); info.update(active=o==td.GetCurrentTake(),camera=handle(o.GetCamera(td)),render_data=handle(o.GetRenderData(td)))
                items.append(info)
        more=total>offset+len(items)
        return {"entities":items,"total":total,"truncated":more,"next_offset":offset+len(items) if more else None}
    if name=="get_scene_summary":return scene_summary(doc)
    if name=="list_textures":
        rows=[t for t in scene_textures(doc) if not (p.get("missing_only") and t.get("exists"))]
        limit=p.get("limit",200);offset=p.get("offset",0)
        return {"textures":[{"file":t.get("filename",""),"exists":bool(t.get("exists")),"owner":{"id":handle(t["owner"]),"name":t["owner"].GetName()} if t.get("owner") is not None else None,"node_path":t.get("nodePath",""),"node_space":t.get("nodeSpace","")} for t in rows[offset:offset+limit]],"total":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}
    if name=="get_selection":
        if not p.get("detailed"):return [meta(o,kind="object") for o in doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_0)]
        objects=[meta(o,kind="object") for o in doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_CHILDREN|c4d.GETACTIVEOBJECTFLAGS_SELECTIONORDER)]
        return {"objects":objects,"tags":[meta(t,t.GetObject(),kind="tag") for t in doc.GetActiveTags()],"materials":[meta(m,kind="material") for m in doc.GetActiveMaterials()],"primary":objects[0]["id"] if objects else None}
    if name=="list_layers":return [{**meta(l,par,dep,"layer"),"flags":json_value(l.GetLayerData(doc,True))} for l,par,dep in layers(doc)]
    if name=="list_plugins":
        q=p.get("query","").casefold();out=[]
        if p.get("type")=="command":return [{"name":n,"id":i,"plugin":folder.name} for n,i,folder in plugin_commands() if q in n.casefold()][:min(p.get("limit",250),1000)]
        for plugin in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_OBJECT,True):
            if q in plugin.GetName().casefold():out.append({"name":plugin.GetName(),"id":plugin.GetID()})
        return out[:min(p.get("limit",250),1000)]
    if name=="set_selection":
        selected=[resolve(i) for i in p["ids"]]
        classes=(c4d.BaseObject,c4d.BaseTag,c4d.BaseMaterial)
        if any(not isinstance(o,classes) for o in selected):raise ValueError("Selection needs object, tag or material handles")
        if any(is_scripted(o) for o in selected):raise PermissionError("Python-bearing entities cannot be selected by this tool")
        mode=p.get("mode","replace")
        changed=[False]
        def select():
            if mode=="replace":
                represented=tuple(c for c in classes if any(isinstance(o,c) for o in selected))
                if p.get("all_types"):represented=classes
                elif not selected:represented=(c4d.BaseObject,)
                for old in doc.GetSelection():
                    if isinstance(old,represented):doc.SetSelection(old,c4d.SELECTION_SUB);changed[0]=True
            for o in selected:
                active_now=o.GetBit(c4d.BIT_ACTIVE)
                if (mode=="subtract" and active_now) or (mode!="subtract" and not active_now):
                    doc.SetSelection(o,c4d.SELECTION_SUB if mode=="subtract" else c4d.SELECTION_ADD);changed[0]=True
            # Reconcile selection state with the documented getters.
            doc.GetActiveObject();doc.GetActiveTag();doc.GetActiveMaterials()
            return {"selected":len(doc.GetSelection()),"mode":mode}
        result=change(doc,None,select)
        if not changed[0]:LAST_UNDO=None
        return result
    if name=="set_document_settings":
        fps=p.get("fps",doc.GetFps()); start=p.get("start",doc.GetMinTime().GetFrame(fps));end=p.get("end",doc.GetMaxTime().GetFrame(fps))
        if start>end:raise ValueError("Start must be <= end")
        if BATCHING and any(k in p for k in ("fps","start","end","frame","active_camera","active_take")):raise ValueError("Timeline and activation changes are not guaranteed undoable in a batch")
        take=take_from_handle(doc,p["active_take"]) if "active_take" in p else None
        camera=camera_from_handle(p["active_camera"]) if "active_camera" in p else None
        if "active_camera" in p and doc.GetActiveBaseDraw() is None:raise RuntimeError("No active viewport")
        engine=renderer_id(p["render_engine"]) if "render_engine" in p else None
        if BATCHING and "view_transform" in p:raise ValueError("The view transform cannot be changed inside a batch")
        view=view_index(doc,p["view_transform"]) if "view_transform" in p else None
        def edit():
            if view is not None:
                doc[c4d.DOCUMENT_OCIO_VIEW_TRANSFORM]=view;doc.UpdateOcioColorSpaces()
            if take is not None:doc.GetTakeData().SetCurrentTake(take)
            if "active_camera" in p:doc.GetActiveBaseDraw().SetSceneCamera(camera)
            rd=doc.GetActiveRenderData()
            if "fps" in p:doc.SetFps(fps)
            if "start" in p:doc.SetMinTime(c4d.BaseTime(start,fps))
            if "end" in p:doc.SetMaxTime(c4d.BaseTime(end,fps))
            if "frame" in p:doc.SetTime(c4d.BaseTime(p["frame"],fps))
            if "width" in p or "height" in p:
                doc.AddUndo(c4d.UNDOTYPE_CHANGE,rd)
                set_render_size(rd,p)
            if "render_engine" in p:
                doc.AddUndo(c4d.UNDOTYPE_CHANGE,rd);set_renderer_id(doc,rd,engine)
            return {"updated":True,"settings":document_view(doc)}
        result=change(doc,None,edit)
        # A pure timeline/activation edit may produce no undo record; never
        # let the bridge consume the user's prior undo item in that case.
        if not any(k in p for k in ("width","height","render_engine")):LAST_UNDO=None
        return result
    if name=="apply_node_material_graph":return apply_material_graph(doc,p)
    if name in ("create_fur","create_studio"):return ready_setup(name,p)
    if name=="create_entity":
        kind=p.get("kind")
        if "look_at" in p and "rotation" in p:raise ValueError("Give either look_at or rotation")
        parent=resolve(p["parent"]) if p.get("parent") else None
        entity=new_object(p);entity.SetName(p["name"][:128])
        if kind=="tag":
            if not isinstance(parent,c4d.BaseObject):raise ValueError("Tag requires parent object")
        elif kind=="shader":
            if not isinstance(parent,(c4d.BaseMaterial,c4d.BaseShader,c4d.BaseTag,c4d.BaseObject)):raise ValueError("Shader requires a material, shader, tag or object parent")
        elif kind=="video_post":
            parent=parent or doc.GetActiveRenderData()
            if not isinstance(parent,c4d.documents.RenderData):raise ValueError("Video post requires render settings parent")
            if not entity.RenderEngineCheck(parent[c4d.RDATA_RENDERENGINE]):raise ValueError("Video post not supported by this renderer")
        elif isinstance(entity,c4d.BaseMaterial):
            if parent is not None:raise ValueError("Materials do not have object parents")
            kind="material"
        else:
            if parent is not None and not isinstance(parent,c4d.BaseObject):raise ValueError("Expected parent object")
            set_xform(entity,p);kind="object"
        if parent is not None and is_scripted(parent):raise PermissionError("Cannot edit a Python-bearing parent")
        def insert():
            if kind=="material":doc.InsertMaterial(entity)
            elif kind=="tag":parent.InsertTag(entity)
            elif kind=="shader":parent.InsertShader(entity)
            elif kind=="video_post":parent.InsertVideoPost(entity)
            else:
                doc.InsertObject(entity,parent)
                if "look_at" in p:
                    try:aim(entity,p["look_at"])
                    except Exception:entity.Remove();raise
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,entity)
            out=meta(entity,parent,0,kind)
            if p.get("values"):
                try:out["values"]=set_values(entity,p["values"])
                except Exception:entity.Remove();raise
            return out
        return change(doc,None,insert)
    if name=="assign_material":
        mat=resolve(p["material"])
        if not isinstance(mat,c4d.BaseMaterial):raise ValueError("material must be a material handle")
        targets=[obj_only(i) for i in p["ids"]]
        projection=getattr(c4d,"TEXTURETAG_PROJECTION_"+p.get("projection","uvw").upper());selection=p.get("selection","")
        def assign():
            out=[]
            for o in targets:
                tag=next((t for t in o.GetTags() if t.GetType()==c4d.Ttexture and t[c4d.TEXTURETAG_RESTRICTION]==selection),None) if p.get("replace",True) else None
                if tag is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,tag)
                else:
                    existing=[t for t in o.GetTags() if t.GetType()==c4d.Ttexture]
                    tag=c4d.BaseTag(c4d.Ttexture);o.InsertTag(tag,existing[-1] if existing else None);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,tag)
                    tag[c4d.TEXTURETAG_RESTRICTION]=selection
                tag[c4d.TEXTURETAG_MATERIAL]=mat;tag[c4d.TEXTURETAG_PROJECTION]=projection
                out.append({"object":handle(o),"tag":handle(tag),"material":mat.GetName()})
            return {"assigned":out}
        return change(doc,None,assign)
    if name=="create_render_data":
        matches=[r for r in siblings(doc.GetFirstRenderData()) if r.GetName()==p["name"]]
        if p.get("update_existing") and len(matches)!=1:raise ValueError("Expected unique existing render settings name")
        update=p.get("update_existing",False)
        if BATCHING and p.get("activate",True):raise ValueError("Render settings activation is not guaranteed undoable in a batch; use activate=false")
        rd=matches[0] if update else doc.GetActiveRenderData().GetClone()
        if rd is None:raise RuntimeError("Could not clone render settings")
        engine=renderer_id(p["render_engine"]) if "render_engine" in p else None
        if "start" in p or "end" in p:
            fps=doc.GetFps()
            start=p.get("start",rd[c4d.RDATA_FRAMEFROM].GetFrame(fps))
            end=p.get("end",rd[c4d.RDATA_FRAMETO].GetFrame(fps))
            if start>end:raise ValueError("Start must be <= end")
        def insert_rd():
            if not update:
                rd.SetName(p["name"][:128]);doc.InsertRenderData(rd);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,rd)
            set_render_size(rd,p)
            if engine is not None:set_renderer_id(doc,rd,engine)
            if "start" in p or "end" in p:
                rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_MANUAL
                rd[c4d.RDATA_FRAMEFROM]=c4d.BaseTime(start,fps);rd[c4d.RDATA_FRAMETO]=c4d.BaseTime(end,fps)
            if p.get("activate",True):doc.SetActiveRenderData(rd)
            return {"id":handle(rd),"name":rd.GetName(),"active":rd==doc.GetActiveRenderData(),"render_engine":render_engine(rd),"resolution":[rd[c4d.RDATA_XRES],rd[c4d.RDATA_YRES]]}
        return change(doc,rd if update else None,insert_rd)
    if name=="create_take":
        td=doc.GetTakeData()
        update=p.get("update_existing",False)
        matches=[t for t,_,_ in hierarchy(td.GetMainTake().GetDown()) if t.GetName()==p["name"]]
        if update and len(matches)!=1:raise ValueError("Expected unique existing non-main take name")
        if update and "parent" in p:raise ValueError("Updating a take does not reparent it")
        parent=take_from_handle(doc,p["parent"]) if "parent" in p else td.GetCurrentTake()
        camera=camera_from_handle(p["camera"]) if "camera" in p else None
        rd=renderdata_from_handle(p["render_data"]) if "render_data" in p else None
        def add_take():
            take=matches[0] if update else td.AddTake(p["name"][:128],parent,None)
            if not take:raise RuntimeError("Take creation failed")
            if update:doc.AddUndo(c4d.UNDOTYPE_CHANGE,take)
            if "camera" in p:take.SetCamera(td,camera)
            if "render_data" in p:take.SetRenderData(td,rd)
            if p.get("activate"):td.SetCurrentTake(take)
            return {"id":handle(take),"name":take.GetName(),"camera":handle(take.GetCamera(td)),"render_data":handle(take.GetRenderData(td)),"active":td.GetCurrentTake()==take}
        return change(doc,None,add_take)
    if name=="create_layer":
        parent=resolve(p["parent"]) if p.get("parent") else None
        if parent is not None and not isinstance(parent,c4d.documents.LayerObject):raise ValueError("Parent must be layer")
        layer=c4d.documents.LayerObject();layer.SetName(p["name"][:128])
        def insert_layer():
            layer.InsertUnder(parent or doc.GetLayerObjectRoot());doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,layer);return meta(layer,parent,0,"layer")
        return change(doc,None,insert_layer)
    if name=="undo":return undo_last(doc)
    if name=="list_xpresso_operators":
        q=p.get("query","").casefold();limit=p.get("limit",250);offset=p.get("offset",0)
        ops=[{"symbol":k,"id":v} for k,v in sorted(xpresso_operators().items()) if q in k.casefold() or q in str(v)]
        return {"operators":ops[offset:offset+limit],"total":len(ops),"next_offset":offset+limit if offset+limit<len(ops) else None}
    if name=="apply_xpresso_graph":return xpresso_apply(doc,p)
    obj=resolve(p["id"])
    if name=="set_take_override":
        td=doc.GetTakeData()
        if is_scripted(obj):raise PermissionError("Cannot override Python-bearing entity")
        if ("take_id" in p)==("take_name" in p):raise ValueError("Give take_id or take_name")
        if "take_id" in p:
            take=take_from_handle(doc,p["take_id"])
            if take.IsMain():raise ValueError("Expected non-main take")
        else:
            matches=[t for t,_,_ in hierarchy(td.GetMainTake().GetDown()) if t.GetName()==p["take_name"]]
            if len(matches)!=1:raise ValueError("Expected unique non-main take")
            take=matches[0]
        if ("channel" in p)==("parameter" in p):raise ValueError("Give channel or parameter")
        ids=channel_ids(p["channel"]) if "channel" in p else param_ids(p["parameter"])
        if "channel" in p:
            obj=obj_only(p["id"])
            did=c4d.DescID(c4d.DescLevel(ids[0],c4d.DTYPE_VECTOR,0));value=vector(p["value"])
        else:
            did,bc=find_param(obj,ids)
            # An unknown container key must not be accepted as an override.
            if bc is None and not (len(ids)==2 and ids[-1] in (c4d.VECTOR_X,c4d.VECTOR_Y,c4d.VECTOR_Z) and find_param(obj,ids[:1])[1] is not None):raise ValueError("Parameter not described by target")
            value=convert(obj,did,bc,p["value"])
        old=obj.GetParameter(did,c4d.DESCFLAGS_GET_0)
        def override():
            node=take.FindOrAddOverrideParam(td,obj,did,value,old)
            if node is None:raise RuntimeError("Override failed")
            doc.AddUndo(c4d.UNDOTYPE_CHANGE,node)
            if not node.SetParameter(did,value,c4d.DESCFLAGS_SET_0):raise ValueError("Override value rejected")
            node.UpdateSceneNode(td,did)
            return {"take":take.GetName(),"take_id":handle(take),"overridden":p.get("channel",ids),"value":json_value(node.GetParameter(did,c4d.DESCFLAGS_GET_0))}
        return change(doc,None,override)
    if name=="send_modeling_command":
        o=obj_only(p["id"])
        if p["command"]=="explode_segments":return explode_spline(doc,o,p.get("name"))
        return model_copy(doc,o,p["command"],p.get("name")) if p["command"] in COPY_COMMANDS else model_edit(doc,o,p["command"],p)
    if name=="get_transform":
        obj=obj_only(p["id"]);space=p.get("space","local")
        return sample_transforms(doc,obj,p["frames"],space) if "frames" in p else xform(obj,space)
    if name=="get_entity_description":
        entries,matched=describe(obj,p.get("limit",250),p.get("offset",0),p.get("query",""),p.get("include_values",False))
        return {"entity":meta(obj),"parameters":entries,"matched":matched}
    if name=="inspect_material":return inspect_material(obj,p.get("limit",50),p.get("offset",0),p.get("query",""))
    if name=="get_parameters":
        out=[]
        for i in p["parameters"][:250]:
            try:out.append({"id":i,"value":json_value(obj.GetParameter(find_param(obj,param_ids(i))[0],c4d.DESCFLAGS_GET_0))})
            except Exception as e:out.append({"id":i,"error":str(e)})
        return out
    if name=="get_entity_layer":
        l=obj.GetLayerObject(doc);return meta(l,kind="layer") if l else None
    if name=="get_mesh":
        limit=min(p.get("limit",10000),100000);offset=p.get("offset",0)
        if isinstance(obj,c4d.SplineObject):
            segment_count=obj.GetSegmentCount();r={"kind":"spline","points":obj.GetPointCount(),"segments":segment_count,"polygons":0,"interpolation_type":obj.GetInterpolationType(),"closed":obj.IsClosed()}
            if p.get("include_geometry"):
                r["vertices"]=json_value(obj.GetAllPoints()[offset:offset+limit])
                r["segment_info"]=[obj.GetSegment(i) for i in range(offset,min(offset+limit,segment_count))] if segment_count else [{"cnt":r["points"],"closed":r["closed"],"implicit":True}]
                r["tangents"]=json_value([obj.GetTangent(i) for i in range(offset,min(offset+limit,obj.GetTangentCount()))])
                r["truncated"]=max(r["points"],segment_count)>offset+limit
            if p.get("edges"):raise ValueError("Unique edge enumeration is for polygon geometry")
            return r
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Only editable polygon and spline objects")
        r={"kind":"polygon","points":obj.GetPointCount(),"polygons":obj.GetPolygonCount()}
        if p.get("include_geometry"):
            r["vertices"]=json_value(obj.GetAllPoints()[offset:offset+limit]);r["faces"]=[[x.a,x.b,x.c,x.d] for x in obj.GetAllPolygons()[offset:offset+limit]]
            r["truncated"]=r["points"]>offset+limit or r["polygons"]>offset+limit
        if p.get("edges"):
            edges=mesh_edge_map(obj.GetAllPolygons());r["edge_count"]=len(edges)
            r["edges"]=[{"index":i,**edges[i]} for i in range(offset,min(len(edges),offset+limit))]
            r["truncated"]=r.get("truncated",False) or len(edges)>offset+limit
        return r
    if name=="list_user_data":
        return [{"id":desc_parts(did),"name":bc.GetString(c4d.DESC_NAME),"value":json_value(obj.GetParameter(did,c4d.DESCFLAGS_GET_0))} for did,bc in obj.GetUserDataContainer()]
    if name=="list_animation_tracks":
        return [{"index":i,"name":t.GetName(),"id":desc_parts(t.GetDescriptionID()),"key_count":t.GetCurve().GetKeyCount()} for i,t in enumerate(obj.GetCTracks())]
    if name=="get_keyframes":
        track=obj.GetCTracks()[p["track_index"]];curve=track.GetCurve()
        return [key_view(curve,i,doc.GetFps(),track.GetTrackCategory()) for i in range(min(curve.GetKeyCount(),10000))]
    if name=="get_shader_tree":
        if not isinstance(obj,c4d.BaseMaterial):raise ValueError("Expected material")
        return [meta(s,par,dep,"shader") for s,par,dep in hierarchy(obj.GetFirstShader())]
    if name=="get_graph_spaces":
        if isinstance(obj,c4d.BaseMaterial):
            spaces=node_spaces(obj)
            return {"spaces":spaces,"engine":material_engine(obj),"editor_space":str(c4d.GetActiveNodeSpaceId()) if hasattr(c4d,"GetActiveNodeSpaceId") else None} if p.get("details") else spaces
        tags=xpresso_tags(obj)
        return {"spaces":["xpresso"] if tags else [],"tags":[meta(t,kind="tag") for t in tags]} if p.get("details") else (["xpresso"] if tags else [])
    if name=="set_keyframe":
        animate(doc,obj_only(p["id"]),channel_ids(p["channel"]),[{"frame":p["frame"],"value":p["value"]}])
        return {"channel":p["channel"],"frame":p["frame"],"value":float(p["value"])}
    if name=="animate_parameter":
        if ("channel" in p)==("parameter" in p):raise ValueError("Give either channel or parameter")
        return animate(doc,obj,channel_ids(p["channel"]) if "channel" in p else param_ids(p["parameter"]),p["keys"],p.get("easing"),p.get("before"),p.get("after"),p.get("replace",False))
    if name in ("remove_keyframe","remove_animation_track"):
        tracks=obj.GetCTracks();idx=p["track_index"]
        if not 0<=idx<len(tracks):raise ValueError("Track index out of range")
        track=tracks[idx]
        if name=="remove_animation_track":
            def remove_track():
                doc.AddUndo(c4d.UNDOTYPE_DELETEOBJ,track);track.Remove();return {"removed":True}
            return change(doc,obj,remove_track)
        curve=track.GetCurve();ki=p["key_index"]
        if not 0<=ki<curve.GetKeyCount():raise ValueError("Key index out of range")
        return change(doc,track,lambda:(curve.DelKey(ki),{"removed":True})[1])
    if name=="add_user_data":
        if is_scripted(obj):raise PermissionError("Cannot edit Python-bearing entity")
        kind=p["kind"];dtype={"float":c4d.DTYPE_REAL,"integer":c4d.DTYPE_LONG,"bool":c4d.DTYPE_BOOL,"text":c4d.DTYPE_STRING,"vector":c4d.DTYPE_VECTOR,"color":c4d.DTYPE_COLOR}[kind]
        bc=c4d.GetCustomDatatypeDefault(dtype);bc[c4d.DESC_NAME]=p["name"][:128]
        numeric=kind in ("float","integer")
        def user_value(v):
            if kind in ("float","integer"):
                if isinstance(v,bool) or not isinstance(v,(int,float)) or (kind=="integer" and int(v)!=v):raise ValueError("Wrong numeric user-data value")
                return int(v) if kind=="integer" else float(v)
            if kind=="bool" and isinstance(v,bool):return v
            if kind=="text" and isinstance(v,str):return v
            if kind in ("vector","color"):return color(v) if kind=="color" else vector(v)
            raise ValueError("Wrong user-data type")
        if any(k in p for k in ("minimum","maximum","step","unit")) and not numeric:raise ValueError("Range/options apply to numeric user data")
        if "minimum" in p and "maximum" in p and p["minimum"]>p["maximum"]:raise ValueError("Invalid user-data range")
        if "step" in p and p["step"]<=0:raise ValueError("Step must be positive")
        for key,const in (("minimum","DESC_MIN"),("maximum","DESC_MAX"),("step","DESC_STEP"),("default","DESC_DEFAULT")):
            if key in p:bc[getattr(c4d,const)]=user_value(p[key])
        if "unit" in p:bc[c4d.DESC_UNIT]=getattr(c4d,"DESC_UNIT_"+p["unit"].upper())
        value=user_value(p["value"]) if "value" in p else None
        def add_user():
            did=obj.AddUserData(bc)
            if did is None:raise RuntimeError("Cinema 4D refused user data")
            if value is not None and not obj.SetParameter(did,value,c4d.DESCFLAGS_SET_0):raise ValueError("Initial user-data value rejected")
            return {"parameter":desc_parts(did),"value":json_value(obj.GetParameter(did,c4d.DESCFLAGS_GET_0))}
        return change(doc,obj,add_user)
    if name=="remove_user_data":
        did=descid(p["parameter"])
        for uid,_ in obj.GetUserDataContainer():
            if desc_parts(uid)==p["parameter"]:return change(doc,obj,lambda:(obj.RemoveUserData(uid),{"removed":True})[1])
        raise ValueError("Unknown user-data parameter")
    if name=="set_mesh":
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Expected editable polygon object")
        vs=[vector(v) for v in p["vertices"]]
        current=[(f.a,f.b,f.c,f.d) for f in obj.GetAllPolygons()]
        faces=mesh_faces(p["faces"],len(vs)) if "faces" in p else current
        if "faces" not in p and len(vs)!=obj.GetPointCount():raise ValueError("Point count must match existing topology; pass faces to change topology")
        topology_changed=len(vs)!=obj.GetPointCount() or faces!=current
        if topology_changed:
            if not p.get("topology_confirm"):raise ValueError("Set topology_confirm=true to replace mesh topology")
            blocked=topology_tags(obj)
            if blocked:raise ValueError("Mesh has tags which may contain topology-dependent data: "+", ".join(blocked)+". Remove them with remove_entity first if they are not needed")
        def write_mesh():
            if topology_changed:
                if not obj.ResizeObject(len(vs),len(faces)):raise RuntimeError("Mesh allocation failed")
                for i,f in enumerate(faces):obj.SetPolygon(i,c4d.CPolygon(*f))
                obj.GetPointS().DeselectAll();obj.GetPolygonS().DeselectAll();obj.GetEdgeS().DeselectAll()
            obj.SetAllPoints(vs);obj.Message(c4d.MSG_UPDATE)
            return {"id":handle(obj),"points":obj.GetPointCount(),"polygons":obj.GetPolygonCount(),"topology_changed":topology_changed}
        return change(doc,obj,write_mesh)
    if name=="set_mesh_selection":
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Expected editable polygon object")
        kind=p["kind"];sel=getattr(obj,SELECTIONS[kind])()
        if ("indices" in p)==("where" in p):raise ValueError("Give either indices or where")
        if "where" in p:p={**p,"indices":shape_indices(doc,obj,kind,p["where"]),"edge_index_space":"unique"}
        ix=p["indices"]
        if kind=="edges":
            edges=mesh_edge_map(obj.GetAllPolygons())
            unique=p.get("edge_index_space","polygon")=="unique"
            if unique:
                if any(not 0<=i<len(edges) for i in ix):raise ValueError("Unique edge index out of range")
                selected=[edges[i] for i in set(ix)]
            else:
                occ={i:e for e in edges for i in e["indices"]}
                if any(i not in occ for i in ix):raise ValueError("Invalid polygon edge occurrence (triangles have no edge 2)")
                selected=[occ[i] for i in set(ix)]
            occurrences={i for edge in selected for i in edge["indices"]}
        else:
            count=obj.GetPointCount() if kind=="points" else obj.GetPolygonCount()
            if any(not 0<=i<count for i in ix):raise ValueError("Index out of range")
            occurrences=set(ix)
        if BATCHING and p.get("activate"):raise ValueError("Editor mode activation is not guaranteed undoable in a batch")
        def select():
            sel.DeselectAll()
            for i in occurrences:sel.Select(i)
            if p.get("activate"):
                doc.SetActiveObject(obj,c4d.SELECTION_NEW)
                doc.SetMode(getattr(c4d,{"points":"Mpoints","edges":"Medges","polygons":"Mpolygons"}[kind]))
            return {"selected":len(set(ix)),"edge_index_space":p.get("edge_index_space","polygon") if kind=="edges" else None,"selected_occurrences":len(occurrences)}
        return change(doc,obj,select)
    if name=="list_mograph_clones":
        from c4d.modules import mograph
        md=mograph.GeGetMoData(obj)
        if md is None:return {"count":0,"positions":[]}
        mats=md.GetArray(c4d.MODATA_MATRIX) or [];lim=min(p.get("limit",1000),10000)
        return {"count":md.GetCount(),"positions":[json_value(m.off) for m in mats[:lim]],"truncated":len(mats)>lim}
    if name=="set_material_surface":return set_surface(doc,obj,p)
    if name=="list_graph_nodes":
        space=p.get("space")
        if space=="xpresso" or (space is None and not isinstance(obj,c4d.BaseMaterial)):
            return xpresso_detail(xpresso_tag(obj),p.get("limit",100),p.get("offset",0),p.get("query",""),p.get("include_values",False))
        graph=material_graph(obj,graph_space_for(obj,space))
        if p.get("include_values") or p.get("offset") or p.get("query"):
            return graph_detail(graph,p.get("limit",100),p.get("offset",0),p.get("query",""),all_ports=True)
        return graph_meta(graph,min(p.get("limit",100),1000))
    if name=="set_graph_port":
        if p["space"]=="xpresso":return xpresso_write_port(doc,xpresso_tag(obj),p)
        graph=material_graph(obj,graph_space_for(obj,p["space"]));node=find_node(graph,p["node"])
        port=find_port(node,p["port"])
        return change(doc,obj,lambda:{"updated":True,**write_ports(graph,{"value":(port,p["value"])},p.get("replace_connection",False))})
    if name=="remove_graph_node":
        if p.get("confirm") is not True:raise ValueError("Explicit confirmation required")
        if p["space"]=="xpresso":
            tag=xpresso_tag(obj);node=xpresso_get_node(tag,p["node"])
            xpresso_operator(node.GetOperatorID())
            def remove_xpresso():
                tag.GetNodeMaster().AddUndo();node.Remove();return {"removed":True}
            return xpresso_edit(doc,tag,remove_xpresso)
        graph=material_graph(obj,graph_space_for(obj,p["space"]));node=find_node(graph,p["node"])
        return change(doc,obj,lambda:graph_transaction(graph,lambda:(node.Remove(),{"removed":True})[1]))
    if name=="remove_entity":
        if p.get("confirm") is not True:raise ValueError("Confirm the removal explicitly")
        if not isinstance(obj,(c4d.BaseObject,c4d.BaseTag,c4d.BaseMaterial,c4d.documents.LayerObject)):raise ValueError("Unsupported entity type")
        def remove():
            doc.AddUndo(c4d.UNDOTYPE_DELETEOBJ,obj);obj.Remove();HANDLE_MAP.pop(p["id"],None);HANDLE_DOC.pop(p["id"],None);return {"removed":True}
        return change(doc,None,remove)
    if name=="set_transform":return change(doc,obj,lambda:(set_xform(obj_only(p["id"]),p),aim(obj_only(p["id"]),p["look_at"]) if "look_at" in p else None,xform(obj,p.get("space","local")))[2])
    if name=="set_parameters":
        def edit():
            if "name" in p:obj.SetName(p["name"][:128])
            values=set_values(obj,p.get("values",{}))
            return {**meta(obj),"values":values}
        return change(doc,obj,edit)
    if name=="clone_entity":
        o=obj;clone=o.GetClone()
        if clone is None:raise RuntimeError("Could not clone entity")
        clone.SetName(p["name"][:128])
        if is_scripted(o):raise PermissionError("Cannot clone Python-bearing entity")
        if isinstance(o,c4d.BaseObject):
            # Cloning a scripted descendant/tag would introduce persistent code.
            for child,_,_ in hierarchy(o.GetDown()):
                if is_scripted(child) or any(is_scripted(t) for t in child.GetTags()):raise PermissionError("Cannot clone hierarchy containing Python-bearing entities")
            if any(is_scripted(t) for t in o.GetTags()):raise PermissionError("Cannot clone object containing Python-bearing tags")
            parent=obj_only(p["new_parent"]) if p.get("new_parent") else (None if "new_parent" in p else o.GetUp())
            if parent is not None and is_scripted(parent):raise PermissionError("Cannot insert into Python-bearing parent")
            def insert_clone():
                if "new_parent" in p:doc.InsertObject(clone,parent);clone.SetMg(o.GetMg())
                else:doc.InsertObject(clone,o.GetUp(),o)
                doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,clone);return meta(clone,parent,0,"object")
        elif isinstance(o,c4d.BaseMaterial):
            if "new_parent" in p:raise ValueError("Material has no parent")
            def insert_clone():
                doc.InsertMaterial(clone,o);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,clone);return meta(clone,kind="material")
        elif isinstance(o,c4d.BaseTag):
            if "new_parent" in p:raise ValueError("Tag clone stays on same object")
            def insert_clone():
                owner=o.GetObject();owner.InsertTag(clone,o);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,clone);return meta(clone,owner,kind="tag")
        else:raise ValueError("Expected object, material or tag")
        return change(doc,None,insert_clone)
    if name=="move_in_hierarchy":
        o=obj_only(p["id"]);parent=obj_only(p["parent"]) if p.get("parent") else None
        check=parent
        while check:
            if check==o:raise ValueError("Cannot create cyclic hierarchy")
            check=check.GetUp()
        if "before" in p and "after" in p:raise ValueError("Specify at most one before/after sibling")
        sibling=obj_only(p.get("before",p.get("after"))) if ("before" in p or "after" in p) else None
        if sibling is not None and (sibling==o or sibling.GetUp()!=parent):raise ValueError("Sibling must be different and have the requested parent")
        mat=o.GetMg()
        def move():
            o.Remove()
            if sibling is not None:
                if "before" in p:o.InsertBefore(sibling)
                else:o.InsertAfter(sibling)
            else:doc.InsertObject(o,parent)
            o.SetMg(mat);return meta(o,parent,0,"object")
        return change(doc,o,move)
    if name=="set_entity_layer":
        layer=resolve(p["layer"]) if p.get("layer") else None
        if layer and not isinstance(layer,c4d.documents.LayerObject):raise ValueError("Expected layer")
        return change(doc,obj,lambda:(obj.SetLayerObject(layer),{"layer":handle(layer)})[1])
    if name=="set_layer_flags":
        if not isinstance(obj,c4d.documents.LayerObject):raise ValueError("Expected layer")
        return change(doc,obj,lambda:(obj.SetLayerData(doc,p["flags"]),json_value(obj.GetLayerData(doc,True)))[1])
    raise ValueError("Unimplemented tool")

class Request(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.0"
    def log_message(self,*a):pass
    def setup(self):
        super().setup();self.connection.settimeout(8)
    def reply(self,status,data):
        b=json.dumps(data,allow_nan=False,ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type","application/json");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
    def do_POST(self):
        if self.path!="/rpc":return self.reply(404,{"error":"Unknown endpoint"})
        if not TOKEN or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+TOKEN):return self.reply(401,{"error":"Unauthorized"})
        if self.headers.get("Origin") is not None:return self.reply(403,{"error":"Browser origins not accepted"})
        try:
            n=int(self.headers.get("Content-Length","0"))
            if n<=0 or n>4*1024*1024:raise ValueError("Invalid request length")
            raw=json.loads(self.rfile.read(n))
            if not isinstance(raw,dict) or not {"name","arguments"}<=set(raw)<={"name","arguments","request_id","client"} or not isinstance(raw["arguments"],dict):raise ValueError("Malformed request")
            name,args=raw["name"],raw["arguments"]
            if name=="client_bye":
                with CLIENTS_LOCK:CLIENTS.pop(str((raw.get("client") or {}).get("id","")),None)
                return self.reply(200,{"ok":True,"result":None})
            touch_client(raw.get("client"),None if name=="client_hello" or name in POLLS else name)
            if name=="client_hello":return self.reply(200,{"ok":True,"result":{"session_id":INSTANCE}})
            if name not in TOOLS:raise ValueError("Unknown tool")
            validate(TOOLS[name]["inputSchema"],args)
            require_profile(name,args)
            if TOOLS[name]["write"]:args.pop("request_id",None)
            if name in FAST:
                try:return self.reply(200,{"ok":True,"result":FAST[name](args)})
                except Exception as exc:return self.reply(200,{"ok":False,"error":str(exc)})
            entry=submit(name,args,raw.get("request_id") or uuid.uuid4().hex)
            rid=entry["request_id"]
            if not entry["done"].wait(WAIT_SECONDS):
                if expire(entry):return self.reply(504,{"ok":False,"state":"expired","request_id":rid,"error":"Cinema 4D's main thread was busy. This call never started, so it is safe to send again."})
                if not entry["done"].is_set():return self.reply(202,{"ok":False,"state":"running","request_id":rid,"error":"Still running in Cinema 4D. Poll get_request_status; do not send it again."})
            if entry["state"]=="finished":answer={"ok":True,"result":entry["result"],"request_id":rid}
            else:answer={"ok":False,"state":entry["state"],"error":entry["error"] or "The bridge stopped before this call started; it was not executed","request_id":rid}
            if not TOOLS[name]["write"]:
                with LEDGER_LOCK:LEDGER.pop(rid,None)   # reads need no replay protection
            self.reply(200,answer)
        except Exception as e:self.reply(400,{"ok":False,"error":str(e)})

FAST={"get_python_status":lambda a:python_status(a["job_id"]),
      "cancel_python_job":lambda a:cancel_python(a["job_id"]),
      "get_request_status":lambda a:request_status(a["request_id"]),
      "list_jobs":lambda a:list_jobs(a.get("limit",20))}

class BridgeServer(ThreadingHTTPServer):
    daemon_threads=True
    # On Windows SO_REUSEADDR would let another process share this port.
    allow_reuse_address=os.name!="nt"

def start():
    global HTTP,TOKEN,WRITE,INSTANCE,STARTED,LAST_UNDO,PYTHON_ENABLED,PYTHON_UNTIL,PERSISTENT_PYTHON
    if HTTP:return True
    STARTED=time.monotonic()
    PYTHON_ENABLED=False;PERSISTENT_PYTHON=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
    with PYTHON_LOCK:PYTHON_JOBS.clear()
    TOKEN=secrets.token_urlsafe(32);WRITE=True;INSTANCE=uuid.uuid4().hex;HANDLE_MAP.clear();HANDLE_INDEX.clear();HANDLE_DOC.clear();LAST_UNDO=None
    with LEDGER_LOCK:LEDGER.clear()
    ALLOWED_PLUGINS.clear()
    with CLIENTS_LOCK:CLIENTS.clear()
    try:
        profile_settings()
        HTTP=BridgeServer(("127.0.0.1",PORT),Request)
        connection_file()
        threading.Thread(target=HTTP.serve_forever,name="MooshMCP",daemon=True).start()
        activity("bridge","started");NATIVE["at"]=tuple(time.monotonic()+s for s in (4,15,60))
        print("[Moosh MCP] local server started; scene edits on, full Python off.")
        return True
    except Exception as e:
        if HTTP:HTTP.server_close()
        HTTP=None;TOKEN=None;WRITE=False
        print("[Moosh MCP] failed:",e);return False

def stop():
    global HTTP,TOKEN,WRITE,LAST_UNDO,PYTHON_ENABLED,PYTHON_UNTIL,PERSISTENT_PYTHON
    WRITE=False;LAST_UNDO=None;TOKEN=None;PYTHON_ENABLED=False;PERSISTENT_PYTHON=False;PYTHON_UNTIL=0
    forget_copies()   # a program that closes normally is not recovered
    ALLOWED_PLUGINS.clear()
    PYTHON_NAMESPACE.clear()
    while True:
        try:
            jid,_=PYTHON_QUEUE.get_nowait()
            with PYTHON_LOCK:PYTHON_JOBS[jid].update(state="cancelled")
        except queue.Empty:break
    while True:
        try:expire(JOBS.get_nowait())
        except queue.Empty:break
    if HTTP:
        HTTP.shutdown();HTTP.server_close();HTTP=None
        activity("bridge","stopped")
    with CLIENTS_LOCK:CLIENTS.clear()
    try:STATE_FILE.unlink()
    except FileNotFoundError:pass
    print("[Moosh MCP] stopped.")
    return True

def drain():
    """Run queued work for a short slice, then yield back to Cinema 4D."""
    global DRAINING
    if DRAINING:return   # a handler can pump messages and re-enter here
    DRAINING=True
    try:
        try:
            jid,code=PYTHON_QUEUE.get_nowait();run_python_job(jid,code)
        except queue.Empty:pass
        until=time.monotonic()+MAIN_BUDGET
        while True:
            try:entry=JOBS.get_nowait()
            except queue.Empty:return
            run_entry(entry)
            if time.monotonic()>=until:break
        if not JOBS.empty():c4d.SpecialEventAdd(TIMER_ID)
    finally:DRAINING=False

class TestRenders:
    """The render part of the self-test: one small job after the other, because the queue takes only one."""
    MAGIC={"png":b"\x89PNG","exr":b"\x76\x2f\x31\x01","jpg":b"\xff\xd8\xff"}
    def __init__(self,folder):
        doc=c4d.documents.BaseDocument();cube=c4d.BaseObject(c4d.Ocube);doc.InsertObject(cube)
        size={"directory":str(folder),"width":64,"height":48};passes=["depth","normals"];engines=["STANDARD"]
        if c4d.plugins.FindPlugin(c4d.Orslight,c4d.PLUGINTYPE_OBJECT):engines.append("REDSHIFT")
        self.doc=doc;self.job=None;self.results=[];self.todo=[("STANDARD","render_preview_image",size,1)]
        for engine in engines:self.todo+=[(engine,"start_render",{**size,"format":"exr","bit_depth":32,"passes":passes},1),(engine,"start_queued_render",{**size,"start":0,"end":1,"passes":passes,"separate_passes":True},2)]
        self.todo+=[("STANDARD","start_render",{**size,"format":kind,**more},1) for kind,more in (("tif",{"bit_depth":16,"alpha":True}),("jpg",{}))]
        self.todo.append(("STANDARD","start_queued_render",{**size,"format":"mp4","start":0,"end":9},10))
        # A third-party engine is tested only with its live registered ID, never a hard-coded guess.
        octane=octane_renderer_id(doc)
        if octane is not None:self.todo.append((octane,"start_render",{**size,"format":"png"},1))
    def step(self):
        """Called by the timer; False when everything is done."""
        if self.job:
            view=render_view(self.job)
            if view["state"] not in RENDER_FINAL:return True
            self.finish(view)
            if not release_render(self.job):return True
            self.job=None
        elif self.todo:
            engine,mode,args,frames=self.current=self.todo.pop(0)
            self.doc.GetActiveRenderData()[c4d.RDATA_RENDERENGINE]=engine if isinstance(engine,int) else getattr(c4d,"RDATA_RENDERENGINE_"+engine)
            try:self.job=begin_render(self.doc,args,mode)["job_id"]
            except Exception as exc:self.save({"error":f"{type(exc).__name__}: {exc}"},False)
        else:self.save(None,True);return False
        return True
    def finish(self,view):
        if self.results and self.results[-1].get("job_id")==self.job:return
        engine,mode,args,frames=self.current;kind=args.get("format","png");ok=view["state"]=="finished" and view["frames_done"]==frames and len(view["files"])==(1 if kind=="mp4" else frames)
        if ok and kind in self.MAGIC:ok=all(Path(f).read_bytes()[:8].startswith(self.MAGIC[kind]) for f in view["files"])
        if ok and kind=="mp4":ok=Path(view["files"][0]).read_bytes()[4:8]==b"ftyp"
        if ok and "passes" in args:
            wanted=frames*(len(args["passes"]) if args.get("separate_passes") else 1);ok=len(view["pass_files"])>=wanted
            view["layers"]=sorted(set(re.findall(rb"[\w .-]*(?:depth|normal)[\w .-]*",Path(view["pass_files"][0]).read_bytes()[:4000],re.I)))[:12] if ok else []
            view["layers"]=[x.decode("ascii","replace") for x in view["layers"]]
        if kind!="mp4":
            try:view["image"]=render_image(self.job,-1,32)
            except Exception as exc:ok=False;view["image_error"]=f"{type(exc).__name__}: {exc}"
        self.save({"job_id":self.job,**view},ok)
    def save(self,entry,ok):
        if entry is not None:self.results.append({"test":" ".join(map(str,self.current[:2]))+" "+self.current[2].get("format","png"),"ok":ok,**entry})
        ensure_state_dir();(STATE_DIR/"self-test-render.json").write_text(json.dumps({"done":entry is None,"results":self.results},indent=2),encoding="utf-8")

REOPEN=False
class Timer(c4d.plugins.MessageData):
    refreshed=0.0
    def GetTimer(self):return 100
    def CoreMessage(self,mid,bc):
        global TEST_RENDER,REOPEN
        if mid not in (c4d.MSG_TIMER,TIMER_ID):return True
        if time.monotonic()-self.refreshed>=1.0:
            self.refreshed=time.monotonic()
            for jid in list(RENDER_JOBS):
                try:refresh_render(jid)
                except Exception as exc:RENDER_JOBS[jid]["message"]=str(exc)[:200]
            watch_recovery()
            try:keep_connection()
            except OSError:pass
        if TEST_RENDER and not TEST_RENDER.step():TEST_RENDER=None
        if REOPEN:REOPEN=False;reopen_projects()   # before the first call is answered
        restart_step();native_step()
        if HTTP:drain()
        return True

def auto_start(on=None):
    """Whether the bridge starts together with Cinema 4D. Kept between sessions; on by default."""
    path=STATE_DIR/"auto-start.json"
    if on is not None:ensure_state_dir();path.write_text(json.dumps({"on":bool(on)}),encoding="utf-8")
    try:return json.loads(path.read_text(encoding="utf-8")).get("on") is not False
    except (OSError,ValueError,AttributeError):return True
def recovery(on=None):
    """Whether a frozen render may be ended and the projects opened again without a question. On, unless the person switched it off in the panel."""
    path=STATE_DIR/"recovery-on.json"
    if on is not None:
        ensure_state_dir();path.write_text(json.dumps({"on":bool(on)}),encoding="utf-8")
        if not on:forget_copies()
    try:return json.loads(path.read_text(encoding="utf-8")).get("on") is not False
    except (OSError,ValueError,AttributeError):return True
COPIES={"at":0.0,"files":{}}   # project -> (its state when it was copied, path of the copy)
COPY_SECONDS=60
def forget_copies():(STATE_DIR/"recovery.json").unlink(missing_ok=True)
def keep_copies():
    """Note the open projects, with a copy of each one that has unsaved changes. Without a complete set there is no note, so the person is asked."""
    if not recovery():return
    COPIES["at"]=time.monotonic();projects=[];files={}
    try:
        folder=STATE_DIR/"recovery";ensure_state_dir();folder.mkdir(mode=0o700,exist_ok=True);front=c4d.documents.GetActiveDocument()
        for doc in sorted(docs(),key=lambda d:d==front):
            path=project_file(doc)
            if not doc.GetChanged():
                if path and Path(path).is_file():projects.append(path)
                continue
            key=(path,doc.GetDocumentName(),id(doc) if path is None else 0);state=doc.GetDirty(c4d.DIRTYFLAGS_ALL);old=COPIES["files"].get(key)
            if old and old[0]==state and Path(old[1]).is_file():copy=old[1]
            else:
                copy=str(folder/f"{uuid.uuid4().hex[:12]}.c4d");clone=doc.GetClone()
                if clone is None or not c4d.documents.SaveDocument(clone,copy,c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("a project could not be copied")
            files[key]=(state,copy);projects.append({"copy":copy,"folder":doc.GetDocumentPath(),"name":doc.GetDocumentName()})
        (STATE_DIR/"recovery.json").write_text(json.dumps({"pid":os.getpid(),"written":time.time(),"projects":projects,"directories":[j["directory"] for j in RENDER_JOBS.values() if j["state"] not in RENDER_FINAL]}),encoding="utf-8")
        for _,stale in COPIES["files"].values():
            if stale not in [f for _,f in files.values()]:Path(stale).unlink(missing_ok=True)
        COPIES["files"]=files
        for f in folder.glob("*.c4d"):   # left by a program that froze; kept for a week in case the person misses something
            if re.fullmatch(r"[0-9a-f]{12}\.c4d",f.name) and time.time()-f.stat().st_mtime>7*86400 and str(f) not in [c for _,c in files.values()]:f.unlink(missing_ok=True)
    except Exception as exc:forget_copies();activity("recovery","failed",0.0,str(exc)[:120])
def watch_recovery():
    """While a render of the bridge runs the copies stay fresh; afterwards they no longer allow a restart without a question."""
    if all(j["state"] in RENDER_FINAL for j in RENDER_JOBS.values()):forget_copies()
    elif time.monotonic()-COPIES["at"]>=COPY_SECONDS:keep_copies()
NATIVE={"at":()}   # moments at which the native server is looked at, because it may start after the bridge
def native_names(folder):
    """The command that stops the native MCP server, in every language it is shipped with."""
    found=set()
    for f in folder.glob("res/strings_*/c4d_strings.str"):
        try:found.update(re.findall(r'IDS_MCPADAPTER_CMD_DISABLE_NAME\s+"([^"]+)"',f.read_text(encoding="utf-8")))
        except (OSError,UnicodeError):pass
    return found
def take_over():
    """Two MCP servers on one Cinema 4D confuse the client, so Maxon's own is switched off through its command or its option."""
    folder=Path(c4d.storage.GeGetStartupPath())/"resource/mxn_plugins/mcp_adapter"
    if not folder.is_dir():return "absent"
    names=native_names(folder)
    pages=[p for p in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_PREFS,True) if p.GetName()=="MCP"]
    page=pages[0] if len(pages)==1 else None
    if page is None or not page[1001]:return "off"   # 1001: Allow MCP Server; without AI features the page does not exist
    commands=[p.GetID() for p in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_COMMAND,True) if p.GetName() in names]
    if len(commands)==1 and c4d.IsCommandEnabled(commands[0]):c4d.CallCommand(commands[0])
    if page[1001]:page[1001]=False
    return "stopped" if not page[1001] else "still on"
def clients_take_over():
    for name in ("codex","claude-code","claude-desktop"):
        try:
            gone=client_config("takeover",name)["removed"]
            if gone:activity("native MCP","removed from client",0.0,name)
        except Exception as exc:activity("native MCP","client unchanged",0.0,f"{name}: {exc}"[:120])
def native_step():
    if not HTTP:return
    due=[t for t in NATIVE["at"] if time.monotonic()>=t]
    if not due:return
    first=len(NATIVE["at"])==3;NATIVE["at"]=tuple(t for t in NATIVE["at"] if t not in due)
    try:
        state=take_over()
        if state in ("stopped","still on"):activity("native MCP",state)
    except Exception as exc:activity("native MCP","failed",0.0,str(exc)[:120])
    if first and (Path(__file__).parent/"source.json").is_file():threading.Thread(target=clients_take_over,name="MooshNative",daemon=True).start()
def windowless():
    """Command line, Team Render and Python-only versions must not take the port of the Cinema 4D on screen."""
    return c4d.GeGetVersionType() in (c4d.VERSIONTYPE_COMMANDLINE,c4d.VERSIONTYPE_TEAMRENDER_CLIENT,c4d.VERSIONTYPE_TEAMRENDER_SERVER,c4d.VERSIONTYPE_CPYTHON,c4d.VERSIONTYPE_CPYTHON3,c4d.VERSIONTYPE_CINEWARE)

class Start(c4d.plugins.CommandData):
    def Execute(self,doc):return start()
class Stop(c4d.plugins.CommandData):
    def Execute(self,doc):return stop()
def set_write(on):
    """Turning edits on always asks the person at the computer."""
    global WRITE
    if on and not WRITE:WRITE=bool(c4d.gui.QuestionDialog("Allow the authenticated local MCP client to edit this Cinema 4D session? Changes can affect active projects. You can disable this at any time."))
    elif not on:
        WRITE=False
        set_python(False)
    print("[Moosh MCP] write access",WRITE)
    return WRITE
def set_python(on):
    global PYTHON_ENABLED,PYTHON_UNTIL,PERSISTENT_PYTHON
    if on and not PYTHON_ENABLED:
        if "exec_python" not in permitted_tools():raise PermissionError("Full Python is not available in this tool profile")
        PYTHON_ENABLED=bool(c4d.gui.QuestionDialog("Enable FULL Python Console until Cinema 4D closes? Any authenticated local MCP client can execute Python as Cinema 4D, read/write files accessible to your account, and run application commands. Only enable for a trusted client. Stop the bridge or toggle Full Python Console again to disable."))
    elif not on:PYTHON_ENABLED=False;PERSISTENT_PYTHON=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
    print("[Moosh MCP] Full Python Console",PYTHON_ENABLED)
    return PYTHON_ENABLED
def set_persistent_python(on):
    global PERSISTENT_PYTHON
    if not on:
        PERSISTENT_PYTHON=False
        return False
    if not HTTP or PROFILE!="all" or not WRITE or not python_enabled():
        raise PermissionError("Start the bridge with All tools, Edit scene and Full Python enabled first")
    if not PERSISTENT_PYTHON:
        PERSISTENT_PYTHON=bool(c4d.gui.QuestionDialog(
            "Moosh MCP: allow typed creation/editing of Python-bearing scene nodes until this Cinema 4D session ends? "
            "These scripts can execute automatically during evaluation, rendering or reopening the saved .c4d file, "
            "including on another person's computer, and can access files and the network. "
            "They remain in the scene even after you turn off bridge permission. "
            "Enable only for a trusted client and project."))
    return persistent_python_enabled()
class ToggleWrite(c4d.plugins.CommandData):
    def Execute(self,doc):
        if not HTTP:return False
        set_write(not WRITE);return True
class TogglePython(c4d.plugins.CommandData):
    def Execute(self,doc):
        if not HTTP:return False
        set_python(not PYTHON_ENABLED);return True

# ---- Plugins on disk and in memory ----
PLUGIN_CODE={".pyp",".pypv",".py",".xdl64",".xlib",".cdl64",".dylib",".dll",".res",".str",".h"}
PLUGIN_ENTRY={".pyp",".pypv",".xdl64",".xlib",".cdl64"}   # a folder without one of these is no plugin
PLUGIN_FILES=None      # what was on disk when Cinema 4D read its plugins
ALLOWED_PLUGINS=set()  # plugin folders whose commands the person allowed; empty again when the bridge stops
def plugin_roots():
    """Folders in which Cinema 4D looks for plugins that people install."""
    found=[Path(__file__).parent.parent,Path(c4d.storage.GeGetC4DPath(c4d.C4D_PATH_STARTUPWRITE))/"plugins",Path(c4d.storage.GeGetStartupPath())/"plugins"]
    return [p for p in dict.fromkeys(p.resolve() for p in found) if p.is_dir()]
def file_digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def plugin_files(roots=None,known=None):
    """{plugin: {code file: (size, time, digest)}}. A digest tells a real change from the same file copied again."""
    out={}
    for root in plugin_roots() if roots is None else roots:
        for top in sorted(root.iterdir()):
            if top.name.startswith("."):continue
            files={}
            for folder,names,entries in os.walk(top) if top.is_dir() else [(str(root),[],[top.name])]:
                names[:]=[n for n in names if n!="__pycache__" and not n.startswith(".")]
                for entry in entries:
                    path=Path(folder)/entry
                    if path.suffix.lower() not in PLUGIN_CODE:continue
                    try:
                        st=path.stat();name=path.relative_to(top).as_posix() if top.is_dir() else entry
                        old=(known or {}).get(str(top),{}).get(name)
                        files[name]=old if old and old[:2]==(st.st_size,st.st_mtime_ns) else (st.st_size,st.st_mtime_ns,file_digest(path) if st.st_size<=2_000_000 else None)
                    except OSError:continue   # it was removed or replaced while being read
            if any(Path(name).suffix.lower() in PLUGIN_ENTRY for name in files):out[str(top)]=files
    return out
def remember_plugins(roots=None):
    """Kept in sys: "Reload Python Plugins" loads this file again, but not the modules that plugins import."""
    global PLUGIN_FILES
    if getattr(sys,"moosh_mcp_plugin_files",None) is None:sys.moosh_mcp_plugin_files=plugin_files(roots)
    PLUGIN_FILES=sys.moosh_mcp_plugin_files
def same_file(a,b):return a[0]==b[0] and (a[2]==b[2] if a[2] and b[2] else a[1]==b[1])
def plugin_folder(filename,roots):
    """The installed plugin a registered entry was loaded from, or None for the parts of Cinema 4D itself."""
    if not filename:return None
    path=Path(filename).resolve()
    return next((root/path.relative_to(root).parts[0] for root in roots if root in path.parents),None)
def plugin_status(query):
    if PLUGIN_FILES is None:raise RuntimeError("The plugin folders are still being read; try again in a moment")
    roots=plugin_roots();now=plugin_files(roots,PLUGIN_FILES);registered={}
    for entry in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_ANY,True):
        folder=plugin_folder(entry.GetFilename(),roots)
        if folder:registered.setdefault(str(folder),{})[entry.GetName()]=None
    out=[]
    for top in sorted({*now,*PLUGIN_FILES},key=lambda t:Path(t).name.casefold()):
        old,new=PLUGIN_FILES.get(top),now.get(top)
        files=[] if old is None or new is None else sorted(f for f in {*old,*new} if f not in old or f not in new or not same_file(old[f],new[f]))
        state="new_on_disk" if old is None else "removed" if new is None else "changed_on_disk" if files else "current"
        out.append({"name":Path(top).name,"path":top,"state":state,**({"files":files[:20],"changed_files":len(files)} if files else {}),"registered":list(registered.get(top,()))[:20]})
    return {"restart_needed":any(x["state"]!="current" for x in out),"plugins":[x for x in out if query.casefold() in x["name"].casefold()]}
def plugin_commands():
    """(name, id, folder) of the commands that installed plugins add. Moosh MCP's own are left out: they grant access."""
    roots=plugin_roots();own=Path(__file__).resolve().parent;out={}
    for entry in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_COMMAND,True):
        folder=plugin_folder(entry.GetFilename(),roots)
        if folder and folder!=own:out[entry.GetID()]=(entry.GetName(),entry.GetID(),folder)
    return sorted(out.values(),key=lambda x:(x[0].casefold(),x[1]))
def run_plugin_command(command):
    global LAST_UNDO
    known=plugin_commands();found=[x for x in known if (x[1]==command if isinstance(command,int) else x[0].casefold()==command.strip().casefold())]
    if not found:
        words=set(re.findall(r"\w+",str(command).casefold()));near=[n for n,_,_ in known if words&set(re.findall(r"\w+",n.casefold()))][:8]
        raise ValueError("No command of an installed plugin matches"+(". Similar: "+", ".join(near) if near else "")+". See list_plugins with type=command.")
    if len(found)>1:raise ValueError("Several commands have this name; use one of the IDs "+", ".join(str(x[1]) for x in found))
    name,pid,folder=found[0]
    if not c4d.IsCommandEnabled(pid):raise ValueError(f'"{name}" is not available right now; it may need a selection')
    if folder not in ALLOWED_PLUGINS:
        if not c4d.gui.QuestionDialog(f'An MCP client wants to run "{name}" of the plugin "{folder.name}".\n\nAllow it to run the commands of this plugin until Cinema 4D closes or the bridge stops? They can change the open project.'):
            raise PermissionError("The person did not allow the commands of this plugin. Do not ask again unless they want it.")
        ALLOWED_PLUGINS.add(folder)
    LAST_UNDO=None   # the command makes undo steps of its own
    return {"command_id":pid,"name":name,"plugin":folder.name,"executed":c4d.CallCommand(pid) is not False}

# ---- Panel ----
def clock(seconds):
    seconds=int(seconds);return f"{seconds//3600}:{seconds//60%60:02d}:{seconds%60:02d}"
def bar(fraction):
    if fraction is None:return "[..........]"
    n=int(round(fraction*10));return "["+"#"*n+"."*(10-n)+f"] {int(fraction*100)}%"
def activity_log_text(limit=100):
    rows=list(ACTIVITY)[::-1]
    if limit is not None:rows=rows[:limit]
    return "\n".join(f"{a['time']}  {a['state']:<9} {a['seconds']:>6.2f}s  {a['name']}"+(f"  {a['detail']}" if a["detail"] else "") for a in rows)

def copy_activity_log():
    # Local clipboard, only in response to the person's panel button.
    # Copy all retained Activity entries; never read credentials or files.
    text=activity_log_text(None)
    if not text:return False
    if c4d.CopyStringToClipboard(text) is False:raise RuntimeError("Could not copy activity log")
    return True

def panel_texts():
    """Status, client, job and log text of the panel."""
    if HTTP:status=f"Running on 127.0.0.1:{PORT}, {clock(time.monotonic()-STARTED)}   |   Edits: {'ON' if WRITE else 'off'}   |   Full Python: {'ON' if PYTHON_ENABLED else 'off'}"
    else:status="Stopped"
    clients=[f"{c['name']} {c['version']}  (pid {c['pid']})  calls: {c['calls']}"+(f"  last: {c['last_tool']}" if c["last_tool"] else "") for c in connected_clients()]
    rows=[]
    for jid in list(RENDER_JOBS)[-8:]:
        j=render_view(jid)
        rows.append(f"{bar(j['progress'])} {j['mode']}: {j['state']}, {j['frames_done']}/{j['frames_total']} frames, {clock(j['elapsed_seconds'])}"+(f", about {clock(j['eta_seconds'])} left" if "eta_seconds" in j else "")+(f"  {j['message']}" if j["message"] else ""))
    with PYTHON_LOCK:scripts=[python_view(j) for j in list(PYTHON_JOBS.values())[-8:]]
    for j in scripts:
        note=(j.get("error") or j["message"]).strip().split("\n")[-1]
        rows.append(f"{bar(j['progress'])} script {j['job_id'][:8]}: {j['state']}, {clock(j.get('elapsed_seconds',0))}"+(f"  {note}" if note else ""))
    return status,"\n".join(clients) or "No client connected","\n".join(rows[::-1]) or "No jobs yet",activity_log_text() or "No activity yet"

# ---- Updates: git and tests run in a separate process, never on the main thread ----
UPDATE_EVERY=24*3600
def update_settings(**changes):
    ensure_state_dir();path=STATE_DIR/"update-check.json"
    try:data=json.loads(path.read_text(encoding="utf-8"))
    except (OSError,ValueError):data={}
    data={"daily":data.get("daily") is not False}
    if changes:data.update(changes);path.write_text(json.dumps(data),encoding="utf-8")
    return data
def updater(*args):
    """Run update.py of the clone this plugin was installed from."""
    import subprocess
    try:source=json.loads((Path(__file__).parent/"source.json").read_text(encoding="utf-8"))
    except (OSError,ValueError):raise RuntimeError("Run install.py from a git clone to enable updates") from None
    script=Path(source["root"])/"update.py"
    if not script.is_file():raise RuntimeError("The clone this plugin was installed from has moved; run install.py again")
    env={k:v for k,v in os.environ.items() if not k.startswith("PYTHON")}
    r=subprocess.run([source["python"],str(script),*args,"--prefs",source["prefs"]],cwd=source["root"],env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=1500,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:answer=json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError,IndexError):raise RuntimeError("The updater gave no answer: "+r.stderr.strip()[-300:]) from None
    if "error" in answer:raise RuntimeError(answer["error"])
    return answer
def client_config(action,name):
    import subprocess
    source=json.loads((Path(__file__).parent/"source.json").read_text(encoding="utf-8"))
    script=Path(source["root"])/"client_config.py"
    env={k:v for k,v in os.environ.items() if not k.startswith("PYTHON")}
    result=subprocess.run([source["python"],str(script),action,name,"--python",source["python"]],cwd=source["root"],env=env,stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=30,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:answer=json.loads(result.stdout)
    except ValueError:raise RuntimeError("Client configuration helper did not respond") from None
    if "error" in answer:raise RuntimeError(answer["error"])
    return answer
def update_view(info):
    if not info["available"]:return "current",f"Version {info['current']} is up to date"
    if info["blocked"]:return "blocked",f"Version {info['latest']} is available. {info['blocked']}."
    return "available",f"Version {info['latest']} is available"
def start_update(info=None):
    """Look for a version, or install the one described by info."""
    if UPDATE["state"] in ("checking","updating"):return None
    UPDATE.update(state="updating" if info else "checking",text=f"Testing and installing {info['latest']}..." if info else "Checking for updates...",info=None)
    def work():
        try:
            if info:
                done=updater("apply",info["latest"],"--commit",info["commit"])
                UPDATE.update(state="updated",restart_asked=False,text=f"Updated to {done['to']}. Restart Cinema 4D and reconnect the MCP client.")
            else:
                found=updater("check");state,text=update_view(found);UPDATE.update(info=found,text=text,state=state)
        except Exception as e:UPDATE.update(state="error",text=f"Update: {e}")
        activity("update",UPDATE["state"],0.0,UPDATE["text"])
    if not info:UPDATE["checked"]=time.monotonic()
    t=threading.Thread(target=work,daemon=True);t.start();return t
def update_due():
    """True when the panel should look by itself: when it first opens, then once a day."""
    if UPDATE["state"] in ("checking","updating","updated"):return False
    if UPDATE["checked"] is not None and time.monotonic()-UPDATE["checked"]<UPDATE_EVERY:return False
    return update_settings()["daily"]
def update_question(info):
    notes=[n if len(n)<=100 else n[:97]+"..." for n in info["notes"][:12]]
    return f"Install Moosh MCP {info['latest']} (now {info['current']}, commit {info['commit'][:10]})?\n\n"+"\n".join("- "+n for n in notes)+"\n\nIt is tested first and the current version is backed up. Cinema 4D must be restarted afterwards."

SAVE_COMMAND=12098   # Cinema 4D's own Save; it asks for a file name when the project has none
def restart_due():
    """True once after each update, so the panel asks by itself only one time."""
    return UPDATE["state"]=="updated" and not UPDATE["restart_asked"]
RESTART_AT=None        # set while the answer about a restart is still on its way to the client
CLOSING=None           # when Cinema 4D was told to restart
CLOSE_SECONDS=30
REOPEN_SECONDS=600
def offer_restart():
    """Ask to restart now or later, after an update."""
    UPDATE["restart_asked"]=True
    if not c4d.gui.QuestionDialog("Moosh MCP was updated. Restart Cinema 4D now to use the new version? Your saved projects are opened again.\n\nChoose No to keep working. The new version is then used the next time Cinema 4D opens."):
        UPDATE["text"]="Updated. The new version is used the next time Cinema 4D opens."
        return False
    problem=settle_projects()
    if problem:
        if problem!=CANCELLED:c4d.gui.MessageDialog(problem)
        return False
    write_reopen();return restart_now()
CANCELLED="The person cancelled the restart"
def settle_projects():
    """Every changed project is asked about first; nothing is saved before all answers are in. Returns what prevents the restart, or None."""
    if any(j["state"] not in RENDER_FINAL for j in RENDER_JOBS.values()) or c4d.CheckIsRunning(c4d.CHECKISRUNNING_EXTERNALRENDERING):return "A render is running. Restart when it is finished."
    keep=[]
    for doc in docs():
        if not doc.GetChanged():continue
        answer=c4d.gui.MessageDialog(f'Moosh MCP: save the changes to "{doc.GetDocumentName()}" before restarting?\n\nYes: save. No: restart without saving them. Cancel: do not restart.',c4d.GEMB_YESNOCANCEL)
        if answer==c4d.GEMB_R_YES:keep.append(doc)
        elif answer!=c4d.GEMB_R_NO:return CANCELLED
    front=c4d.documents.GetActiveDocument()
    for doc in keep:
        c4d.documents.SetActiveDocument(doc);c4d.CallCommand(SAVE_COMMAND)
        if doc.GetChanged():break
    if keep:c4d.documents.SetActiveDocument(front)
    # Checked again at the end: a client may have edited a project while another one was being saved.
    unsaved=[doc.GetDocumentName() for doc in keep if doc.GetChanged()]
    return "Not restarted. These projects still have unsaved changes: "+", ".join(unsaved) if unsaved else None
def write_reopen():
    """Note the open projects for the next start, the front one last. Returns (paths, names without a file)."""
    front=c4d.documents.GetActiveDocument();paths=[];lost=[]
    for doc in sorted(docs(),key=lambda d:d==front):
        path=project_file(doc)
        if path and Path(path).is_file():paths.append(path)
        elif path or doc.GetChanged():lost.append(doc.GetDocumentName())
    ensure_state_dir();(STATE_DIR/"reopen.json").write_text(json.dumps({"written":time.time(),"projects":paths}),encoding="utf-8")
    return paths,lost
def reopen_projects():
    """Open the projects of a restart once. The note is removed first, so a project that crashes is not opened again and again."""
    note=STATE_DIR/"reopen.json"
    try:text=note.read_text(encoding="utf-8");note.unlink()
    except OSError:return []
    try:data=json.loads(text);fresh=0<=time.time()-data["written"]<=REOPEN_SECONDS;paths=data["projects"]
    except (ValueError,TypeError,KeyError):return []
    opened=[];blank=[d for d in docs() if not d.GetDocumentPath() and not d.GetChanged()]
    for path in paths if fresh and isinstance(paths,list) else []:
        kept=path if isinstance(path,dict) else None   # a copy made during a render that froze
        if kept:path=kept.get("copy")
        if not isinstance(path,str) or not Path(path).is_absolute() or Path(path).suffix.lower()!=".c4d" or not Path(path).is_file():continue
        doc=c4d.documents.LoadDocument(path,c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS,None)
        if doc is None:continue
        if kept:doc.SetDocumentPath(str(kept.get("folder") or ""));doc.SetDocumentName(str(kept.get("name") or "Recovered"));doc.SetChanged()
        c4d.documents.InsertBaseDocument(doc);c4d.documents.SetActiveDocument(doc);opened.append(path)
    if opened:
        for doc in blank:c4d.documents.KillDocument(doc)   # the empty project of every start
        c4d.EventAdd()
        activity("restart","finished",0.0,f"{len(opened)} project(s) opened again")
    return opened
def restart_now():
    if c4d.RestartMe():return True
    (STATE_DIR/"reopen.json").unlink(missing_ok=True)
    c4d.gui.MessageDialog("Cinema 4D could not restart itself. Please close and open it by hand.");return False
def request_restart(reason):
    """A client asks; the person decides. The restart itself waits until the answer has been sent."""
    global RESTART_AT
    why=" ".join(reason.split())[:200]
    if not c4d.gui.QuestionDialog("An MCP client asks to restart Cinema 4D."+(f"\n\nReason it gives: {why}" if why else "")+"\n\nRestart now? You are asked about unsaved projects first, and saved projects are opened again."):
        return {"restarting":False,"reason":"The person chose not to restart now"}
    problem=settle_projects()
    if problem:return {"restarting":False,"reason":problem}
    paths,lost=write_reopen();RESTART_AT=time.monotonic()+1.5
    return {"restarting":True,"reopens":paths,"not_reopened":lost}
def restart_step():
    global RESTART_AT,CLOSING
    if RESTART_AT is None:return
    if CLOSING is not None:
        if time.monotonic()-CLOSING<CLOSE_SECONDS:return
        RESTART_AT=CLOSING=None;(STATE_DIR/"reopen.json").unlink(missing_ok=True)   # still here: the person cancelled in a question of Cinema 4D
    elif time.monotonic()>=RESTART_AT:
        CLOSING=time.monotonic()
        if not restart_now():RESTART_AT=CLOSING=None

# Status-only highlighting. Messages and paths always keep the normal theme color.
POSITIVE_STATES={"finished","success","succeeded","complete","completed","ok","done","started"}
NEGATIVE_STATES={"cancelled","canceled","error","error2","failed","failure","stopped","denied","refused","expired","timeout"}
PENDING_STATES={"running","queued","pending","waiting","checking","updating","in_progress"}
def activity_status_parts(line,kind):
    if kind=="activity":
        match=re.match(r"^\d{2}:\d{2}:\d{2}\s+([a-zA-Z0-9_-]+)",line)
    else:
        match=re.match(r"^\[[^]]+\]\s*(?:\d+%\s+)?[^:]+:\s+([a-zA-Z0-9_-]+)(?=[,\s]|$)",line)
    if not match:return line,"","",None
    word=match.group(1).casefold()
    category="positive" if word in POSITIVE_STATES else "negative" if word in NEGATIVE_STATES else "pending" if word in PENDING_STATES else None
    a,b=match.span(1)
    return line[:a],line[a:b],line[b:],category

def log_palette(dark):
    # High contrast in either C4D UI theme; keep actual status words visible.
    return ({"positive":(0.36,0.82,0.46),"negative":(1.0,0.43,0.43),"pending":(0.95,0.79,0.36)} if dark else
            {"positive":(0.05,0.42,0.16),"negative":(0.66,0.08,0.10),"pending":(0.48,0.29,0.03)})

class StatusLogArea(c4d.gui.GeUserArea):
    """Read-only native scrollable log canvas; the Copy log button retains plain text."""
    def __init__(self,kind,min_height):
        super().__init__()
        self.kind=kind;self.min_height=min_height;self.rows=[];self.char_width=8;self.row_height=16
    def Init(self):
        try:
            self.DrawSetFont(c4d.FONT_MONOSPACED)
            self.char_width=max(7,self.DrawGetTextWidth("M"))
            self.row_height=max(14,self.DrawGetFontHeight()+2)
        except (AttributeError,RuntimeError,TypeError):pass
        return True
    def GetMinSize(self):
        # Include extra space for non-ASCII file names, and let the native
        # scroll group handle overflow instead of increasing the panel width.
        width=max((len(row) for row in self.rows),default=0)*self.char_width+12
        return max(460,width),max(self.min_height,len(self.rows)*self.row_height+8)
    def set_text(self,text):
        rows=text.splitlines() or [""]
        if rows==self.rows:return
        old=self.GetMinSize();self.rows=rows
        if self.GetMinSize()!=old:self.LayoutChanged()
        self.Redraw()
    def DrawMsg(self,x1,y1,x2,y2,msg):
        self.OffScreenOn()
        rgb=self.GetColorRGB(c4d.COLOR_BG_DARK1)
        dark=(rgb["r"]*0.2126+rgb["g"]*0.7152+rgb["b"]*0.0722)<128
        bg=c4d.Vector(rgb["r"]/255,rgb["g"]/255,rgb["b"]/255)
        fg_rgb=self.GetColorRGB(c4d.COLOR_TEXT)
        fg=c4d.Vector(fg_rgb["r"]/255,fg_rgb["g"]/255,fg_rgb["b"]/255)
        palette={k:c4d.Vector(*v) for k,v in log_palette(dark).items()}
        self.DrawSetPen(bg);self.DrawRectangle(x1,y1,x2,y2)
        self.DrawSetFont(c4d.FONT_MONOSPACED)
        first=max(0,(y1-4)//self.row_height)
        last=min(len(self.rows),(y2-4)//self.row_height+1)
        for index in range(first,last):
            line=self.rows[index];prefix,word,suffix,kind=activity_status_parts(line,self.kind)
            y=4+index*self.row_height;x=6
            for part,color in ((prefix,fg),(word,palette.get(kind,fg)),(suffix,fg)):
                if not part:continue
                self.DrawSetTextCol(color,bg);self.DrawText(part,x,y)
                x+=self.DrawGetTextWidth(part)

class Panel(c4d.gui.GeDialog):
    STATUS,TOGGLE,ACCESS,CLIENTS_BOX,JOBS_BOX,LOG_BOX,STOP_RENDER,PREVIEWS,UPDATE_TEXT,UPDATE_BUTTON,UPDATE_DAILY,PROFILE_SELECT,CLIENT_SELECT,CLIENT_ADD,CLIENT_COPY,CLIENT_REMOVE,PERSISTENT_ACCESS,COPY_LOG,JOBS_SCROLL,LOG_SCROLL,AUTO_START,RECOVER=range(1001,1023)
    LEVELS=("Read only","Edit scene","Edit scene + full Python")
    def CreateLayout(self):
        self.SetTitle("Moosh MCP")
        self.shown={}
        self.copied_until=0.0
        fit=c4d.BFH_SCALEFIT;left=c4d.BFH_LEFT
        self.GroupBegin(0,fit|c4d.BFV_SCALEFIT,1,0);self.GroupBorderSpace(8,8,8,8)
        self.AddStaticText(self.STATUS,fit,name="")
        self.GroupBegin(0,fit,5,1)
        self.AddButton(self.TOGGLE,left,90,name="Start")
        self.AddStaticText(0,left,name="Access")
        self.AddComboBox(self.ACCESS,left,210)
        for i,label in enumerate(self.LEVELS):self.AddChild(self.ACCESS,i,label)
        self.AddButton(self.STOP_RENDER,left,110,name="Stop render")
        self.AddButton(self.PREVIEWS,left,130,name="Show previews")
        self.GroupEnd()
        self.AddCheckbox(self.AUTO_START,left,330,0,"Start with Cinema 4D")
        self.AddCheckbox(self.RECOVER,left,420,0,"Restart by itself when a render freezes (projects are kept)")
        self.AddCheckbox(self.PERSISTENT_ACCESS,left,330,0,"Allow Python-bearing scene nodes (session)")
        self.GroupBegin(0,fit,2,1)
        self.AddStaticText(0,left,name="Tool profile")
        self.AddComboBox(self.PROFILE_SELECT,fit,230)
        for i,label in enumerate(PROFILE_LABELS):self.AddChild(self.PROFILE_SELECT,i,label)
        self.GroupEnd()
        self.GroupBegin(0,fit,5,1)
        self.AddStaticText(0,left,name="MCP client")
        self.AddComboBox(self.CLIENT_SELECT,fit,150)
        for i,label in enumerate(("Codex","Claude Code","Claude Desktop")):self.AddChild(self.CLIENT_SELECT,i,label)
        self.AddButton(self.CLIENT_ADD,left,90,name="Install...")
        self.AddButton(self.CLIENT_COPY,left,90,name="Copy config")
        self.AddButton(self.CLIENT_REMOVE,left,90,name="Remove...")
        self.GroupEnd()
        style=c4d.DR_MULTILINE_READONLY|c4d.DR_MULTILINE_MONOSPACED
        self.AddStaticText(0,fit,name="Connected clients")
        self.AddMultiLineEditText(self.CLIENTS_BOX,fit|c4d.BFV_FIT,460,36,style)
        self.status_areas={}
        for box,scroll,title,height,kind in ((self.JOBS_BOX,self.JOBS_SCROLL,"Jobs",80,"jobs"),(self.LOG_BOX,self.LOG_SCROLL,"Activity",120,"activity")):
            self.AddStaticText(0,fit,name=title)
            flags=fit|(c4d.BFV_SCALEFIT if box==self.LOG_BOX else c4d.BFV_FIT)
            self.ScrollGroupBegin(scroll,flags,c4d.SCROLLGROUP_VERT|c4d.SCROLLGROUP_HORIZ|c4d.SCROLLGROUP_AUTOVERT|c4d.SCROLLGROUP_AUTOHORIZ|c4d.SCROLLGROUP_BORDERIN,460,height)
            self.GroupBegin(0,c4d.BFH_SCALEFIT|c4d.BFV_SCALEFIT,1,0);self.GroupBorderSpace(0,0,0,0)
            self.AddUserArea(box,c4d.BFH_SCALEFIT|c4d.BFV_SCALEFIT,460,height)
            area=StatusLogArea(kind,height);self.status_areas[box]=area
            self.AttachUserArea(area,box)
            self.GroupEnd();self.GroupEnd()
        self.AddButton(self.COPY_LOG,left,115,name="⧉ Copy log")
        self.GroupBegin(0,fit,3,1)
        self.AddStaticText(self.UPDATE_TEXT,fit,name="")
        self.AddCheckbox(self.UPDATE_DAILY,left,130,0,"Check daily")
        self.AddButton(self.UPDATE_BUTTON,left,150,name="Check for updates")
        self.GroupEnd()
        self.GroupEnd()
        return True
    def InitValues(self):
        self.SetBool(self.UPDATE_DAILY,update_settings()["daily"])
        self.SetBool(self.AUTO_START,auto_start());self.SetBool(self.RECOVER,recovery())
        if not HTTP:profile_settings()
        self.SetInt32(self.CLIENT_SELECT,0)
        self.refresh();self.SetTimer(500);return True
    def Timer(self,msg):
        self.refresh()
        if restart_due():offer_restart()
        elif update_due():start_update()
        elif UPDATE["state"]=="idle":UPDATE["text"]=f"Version {VERSION}"
    def show(self,key,value,apply):
        """Touch a gadget only when it changes, so scrolling and open menus survive the timer."""
        if self.shown.get(key)!=value:self.shown[key]=value;apply(value)
    def refresh(self):
        for box,text in zip((self.STATUS,self.CLIENTS_BOX,self.JOBS_BOX,self.LOG_BOX),panel_texts()):
            if box in self.status_areas:
                self.show(box,text,lambda v,b=box:self.status_areas[b].set_text(v))
            else:self.show(box,text,lambda v,b=box:self.SetString(b,v))
        self.show(self.TOGGLE,"Stop" if HTTP else "Start",lambda v:self.SetString(self.TOGGLE,v))
        self.show(self.ACCESS,2 if PYTHON_ENABLED else int(WRITE),lambda v:self.SetInt32(self.ACCESS,v))
        self.show(self.PROFILE_SELECT,PROFILE_NAMES.index(PROFILE),lambda v:self.SetInt32(self.PROFILE_SELECT,v))
        self.show(self.PERSISTENT_ACCESS,persistent_python_enabled(),lambda v:self.SetBool(self.PERSISTENT_ACCESS,v))
        self.show("persistent enabled",bool(HTTP and WRITE and python_enabled() and PROFILE=="all"),lambda v:self.Enable(self.PERSISTENT_ACCESS,v))
        self.show(self.COPY_LOG,"✓ Copied" if time.monotonic()<self.copied_until else "⧉ Copy log",lambda v:self.SetString(self.COPY_LOG,v))
        self.show("copy log enabled",bool(ACTIVITY),lambda v:self.Enable(self.COPY_LOG,v))
        self.show(self.UPDATE_TEXT,UPDATE["text"],lambda v:self.SetString(self.UPDATE_TEXT,v))
        self.show(self.UPDATE_BUTTON,{"available":"Update...","updated":"Restart..."}.get(UPDATE["state"],"Check for updates"),lambda v:self.SetString(self.UPDATE_BUTTON,v))
        self.show("update enabled",UPDATE["state"] not in ("checking","updating"),lambda v:self.Enable(self.UPDATE_BUTTON,v))
        self.show("access enabled",bool(HTTP),lambda v:self.Enable(self.ACCESS,v))
        self.show("render enabled",self.running_render() is not None,lambda v:self.Enable(self.STOP_RENDER,v))
    def running_render(self):
        return next((jid for jid,j in RENDER_JOBS.items() if j["state"] not in RENDER_FINAL),None)
    def Command(self,mid,msg):
        try:
            if mid==self.TOGGLE:stop() if HTTP else start()
            elif mid==self.ACCESS and HTTP:
                level=self.GetInt32(self.ACCESS)
                # Lower rights first; each higher right asks for its own confirmation.
                if level<2 and PYTHON_ENABLED:set_python(False)
                if level<1:set_write(False)
                elif not WRITE:set_write(True)
                if level==2 and WRITE:set_python(True)
                self.shown.pop(self.ACCESS,None)
            elif mid==self.PERSISTENT_ACCESS:
                set_persistent_python(self.GetBool(self.PERSISTENT_ACCESS))
                self.shown.pop(self.PERSISTENT_ACCESS,None)
            elif mid==self.PROFILE_SELECT:
                selected=PROFILE_NAMES[self.GetInt32(self.PROFILE_SELECT)]
                if selected!=PROFILE:
                    profile_settings(selected)
                    self.shown.pop(self.PROFILE_SELECT,None)
                    c4d.gui.MessageDialog("Tool profile changed. Edit and Full Python access are now off. Reconnect clients that cache their tool list.")
            elif mid in (self.CLIENT_ADD,self.CLIENT_COPY,self.CLIENT_REMOVE):
                name=("codex","claude-code","claude-desktop")[self.GetInt32(self.CLIENT_SELECT)]
                action={self.CLIENT_ADD:"install",self.CLIENT_COPY:"copy",self.CLIENT_REMOVE:"remove"}[mid]
                if action=="copy":
                    answer=client_config(action,name);c4d.CopyStringToClipboard(answer["text"])
                    c4d.gui.MessageDialog("Moosh MCP configuration copied. It contains no session token.")
                else:
                    preview=client_config("preview",name)
                    if c4d.gui.QuestionDialog(f"{action.capitalize()} Moosh MCP for {name}?\n\n{preview['path']}\n\nOnly the Moosh MCP entry is changed and the previous configuration is backed up. Reopen the client afterwards."):
                        answer=client_config(action,name);c4d.gui.MessageDialog(answer["message"])
            elif mid==self.COPY_LOG:
                if copy_activity_log():self.copied_until=time.monotonic()+2.0
            elif mid==self.STOP_RENDER and self.running_render():stop_owned_render(self.running_render())
            elif mid==self.AUTO_START:auto_start(self.GetBool(self.AUTO_START))
            elif mid==self.RECOVER:recovery(self.GetBool(self.RECOVER))
            elif mid==self.UPDATE_DAILY:update_settings(daily=bool(self.GetBool(self.UPDATE_DAILY)))
            elif mid==self.UPDATE_BUTTON:
                info=UPDATE["info"]
                if UPDATE["state"]=="updated":offer_restart()
                elif UPDATE["state"]!="available":start_update()
                elif c4d.gui.QuestionDialog(update_question(info)):start_update(info)
            elif mid==self.PREVIEWS:c4d.storage.ShowInFinder(str(preview_root()),True)
        except Exception as e:c4d.gui.MessageDialog(f"Moosh MCP: {e}")
        self.refresh();return True
class PanelCommand(c4d.plugins.CommandData):
    def Execute(self,doc):
        global PANEL
        if PANEL is None:PANEL=Panel()
        return PANEL.Open(c4d.DLG_TYPE_ASYNC,PANEL_ID,-1,-1,560,490)
    def RestoreLayout(self,secret):
        global PANEL
        if PANEL is None:PANEL=Panel()
        return PANEL.Restore(PANEL_ID,secret)
class SelfTest(c4d.plugins.CommandData):
    def Execute(self,doc):
        global WRITE,LAST_UNDO,TEST_RENDER,PYTHON_ENABLED,PYTHON_UNTIL
        if HTTP:
            c4d.gui.MessageDialog("Stop Moosh MCP before running the isolated self-test.")
            return False
        original=active()
        test=c4d.documents.BaseDocument()
        test.SetDocumentName("Moosh MCP Self-Test (Temporary)")
        c4d.documents.InsertBaseDocument(test)
        c4d.documents.SetActiveDocument(test)
        results=[]
        def call(name,args):
            try:
                value=dispatch(name,args)
                results.append({"tool":name,"ok":True})
                return value
            except Exception as ex:
                results.append({"tool":name,"ok":False,"error":f"{type(ex).__name__}: {ex}"})
                return None
        try:
            WRITE=True
            cube=call("create_entity",{"kind":"cube","name":"TEST Cube","position":[1,2,3]})
            call("get_document_settings",{})
            if cube:
                h=cube["id"]
                for n,args in [
                    ("get_transform",{"id":h}),
                    ("get_entity_description",{"id":h,"limit":3}),
                    ("get_parameters",{"id":h,"parameters":[c4d.PRIM_CUBE_LEN]}),
                    ("set_transform",{"id":h,"position":[4,5,6]}),
                    ("set_parameters",{"id":h,"name":"TEST renamed"}),
                    ("set_selection",{"ids":[h]}),
                    ("get_selection",{}),
                    ("clone_entity",{"id":h,"name":"TEST clone"}),
                    ("list_entities",{}),
                    ("add_user_data",{"id":h,"name":"TEST","kind":"float"}),
                    ("list_user_data",{"id":h}),
                    ("set_keyframe",{"id":h,"channel":"position.x","frame":10,"value":10}),
                    ("list_animation_tracks",{"id":h}),
                    ("get_keyframes",{"id":h,"track_index":0}),
                    ("list_mograph_clones",{"id":h}),
                ]:call(n,args)
                layer=call("create_layer",{"name":"TEST Layer"})
                if layer:
                    call("set_entity_layer",{"id":h,"layer":layer["id"]})
                    call("get_entity_layer",{"id":h})
                    call("list_layers",{})
                    call("set_layer_flags",{"id":layer["id"],"flags":{"view":True}})
            mat=call("create_entity",{"kind":"material","name":"TEST Mat"})
            if mat:
                call("get_shader_tree",{"id":mat["id"]})
                call("get_graph_spaces",{"id":mat["id"]})
                call("set_material_surface",{"id":mat["id"],"color":[0.2,0.4,0.6]})
            poly=c4d.PolygonObject(3,1);poly.SetName("TEST Polygon")
            poly.SetAllPoints([c4d.Vector(0,0,0),c4d.Vector(1,0,0),c4d.Vector(0,1,0)])
            poly.SetPolygon(0,c4d.CPolygon(0,1,2));test.InsertObject(poly)
            ph=handle(poly)
            call("get_mesh",{"id":ph,"include_geometry":True})
            call("set_mesh",{"id":ph,"vertices":[[0,0,0],[2,0,0],[0,2,0]]})
            call("set_mesh_selection",{"id":ph,"kind":"points","indices":[0,2]})
            call("remove_entity",{"id":ph,"confirm":True})
            call("undo",{})
            call("search_assets",{"query":"cube","limit":2})
            call("search_assets",{"query":"", "asset_type":"material","limit":2,"semantic":True})
            call("list_graph_node_assets",{"query":"color","limit":2})
            import tempfile
            with tempfile.TemporaryDirectory(prefix="moosh-mcp-selftest-") as folder:
                filename=str(Path(folder)/"test.c4d")
                saved=call("save_document",{"path":filename})
                if saved:
                    loaded=call("open_document",{"path":filename,"trusted":True})
                    if loaded:
                        call("set_active_document",{"id":handle(test)})
                        call("close_document",{"id":loaded["id"]})
                    call("merge_scene_file",{"path":filename,"trusted":True})
            if cube:
                xp=call("apply_xpresso_graph",{"id":cube["id"],"name":"TEST XPresso","value":2})
                call("list_xpresso_operators",{"query":"CONST","limit":5})
                if xp:
                    call("get_graph_spaces",{"id":cube["id"],"details":True})
                    call("list_graph_nodes",{"id":xp["id"],"space":"xpresso","include_values":True})
                    call("apply_xpresso_graph",{"id":cube["id"],"tag":xp["id"],"nodes":[{"key":"a","operator":"CONST"},{"key":"b","operator":"RESULT"}],"connections":[{"from":"a","out":"#0","to":"b","in":"#0"}]})
            gm=call("apply_node_material_graph",{"name":"TEST Nodes","engine":"standard","nodes":[{"key":"extra","asset_id":"net.maxon.pattern.node.effect.blend"}]})
            if gm:
                call("list_graph_nodes",{"id":gm["id"],"space":gm["space"]})
                extra=[n for n in gm["nodes"] if n["asset_id"]=="net.maxon.pattern.node.effect.blend"]
                if extra:call("remove_graph_node",{"id":gm["id"],"space":gm["space"],"node":extra[0]["path"],"confirm":True})
                call("apply_node_material_graph",{"id":gm["id"],"nodes":[{"key":"new_blend","asset_id":"net.maxon.pattern.node.effect.blend"}]})
                call("list_graph_nodes",{"id":gm["id"],"space":gm["space"],"include_values":True})
            # Every advertised kind must exist, so a wrong constant cannot go unnoticed.
            for kind in KINDS:
                made=call("create_entity",{"kind":kind,"name":"TEST "+kind,**({"points":[[0,0,0],[0,100,0],[50,150,0]],"closed":True} if kind=="spline" else {})})
                results[-1]["kind"]=kind
                if made:call("remove_entity",{"id":made["id"],"confirm":True})
            def expect(label,ok,detail=None):results.append({"tool":label,"ok":bool(ok),**({} if ok else {"detail":json_value(detail)})})
            def refuse(label,name,args,words):
                try:dispatch(name,args);expect(label,False,"was accepted")
                except Exception as ex:expect(label,words in str(ex),str(ex))
            refuse("publication requires explicit approval","publish_asset",{"id":"unused","name":"TEST declined","confirm":False,"user_created":True},"Explicit user approval")
            built=call("apply_edits",{"calls":[
                {"name":"create_entity","arguments":{"kind":"cloner","name":"TEST Cloner"}},
                {"name":"create_entity","arguments":{"kind":"sphere","name":"TEST Clone Source","parent":"$0.id","values":{"PRIM_SPHERE_RAD":25,"PRIM_SPHERE_SUB":12}}},
                {"name":"create_entity","arguments":{"kind":"effector_random","name":"TEST Random"}},
                {"name":"set_parameters","arguments":{"id":"$0.id","values":{"ID_MG_MOTIONGENERATOR_EFFECTORLIST":["$2.id"]}}}
            ]})
            if built:
                r=built["results"]
                expect("values applied",r[1].get("values",{}).get("PRIM_SPHERE_RAD")==25,r[1])
                expect("effector linked",[o["id"] for o in r[3]["values"]["ID_MG_MOTIONGENERATOR_EFFECTORLIST"]["objects"]]==[r[2]["id"]],r[3])
                call("get_entity_description",{"id":r[0]["id"],"query":"mode","include_values":True})
            before=[o.GetName() for o,_,_ in hierarchy(test.GetFirstObject())]
            refuse("batch rollback","apply_edits",{"calls":[{"name":"create_entity","arguments":{"kind":"cube","name":"TEST must vanish"}},{"name":"set_parameters","arguments":{"id":"$0.id","values":{"NO_SUCH_SYMBOL":1}}}]},"rolled back")
            expect("rollback restored scene",before==[o.GetName() for o,_,_ in hierarchy(test.GetFirstObject())],[o.GetName() for o,_,_ in hierarchy(test.GetFirstObject())])
            refuse("batch refuses python","apply_edits",{"calls":[{"name":"exec_python","arguments":{"code":"1"}}]},"Not allowed")
            refuse("python generator refused","create_entity",{"type_id":c4d.Opython,"name":"TEST"},"Python")
            if cube:
                vec=call("set_parameters",{"id":cube["id"],"values":{"PRIM_CUBE_LEN":[10,20,30],"PRIM_CUBE_LEN,VECTOR_Y":44}})
                if vec:expect("vector component",vec["values"]["PRIM_CUBE_LEN,VECTOR_Y"]==44,vec)
                if mat:call("assign_material",{"ids":[cube["id"]],"material":mat["id"],"projection":"cubic"})
            if mat:call("inspect_material",{"id":mat["id"]})
            if gm:
                found=call("inspect_material",{"id":gm["id"]})
                if found:expect("standard graph read",any(n["inputs"] for g in found["graphs"] for n in g["nodes"]),found["engine"])
            if c4d.plugins.FindPlugin(c4d.Orslight,c4d.PLUGINTYPE_OBJECT):
                core="com.redshift3d.redshift4c4d.nodes.core."
                rs=call("apply_node_material_graph",{"name":"TEST Redshift","engine":"redshift","nodes":[{"key":"tex","asset_id":core+"texturesampler"}],
                    "values":{"standardmaterial":{core+"standardmaterial.refl_roughness":0.33}},
                    "connections":[{"from":"tex","out":core+"texturesampler.outcolor","to":"standardmaterial","in":core+"standardmaterial.base_color"}]})
                if rs:
                    neutral=call("set_material_surface",{"id":rs["id"],"roughness":0.42})
                    if neutral:expect("neutral Redshift surface roughness",neutral.get("updated") and abs(neutral["applied"]["roughness"]["value"]-0.42)<0.0001,neutral)
                    found=call("inspect_material",{"id":rs["id"]})
                    if found:
                        ports=[p for g in found["graphs"] for n in g["nodes"] for p in n["inputs"]]
                        expect("redshift value read back",any(p["port"].endswith("refl_roughness") and isinstance(p.get("value"),float) and abs(p["value"]-(0.42 if neutral and neutral.get("updated") else 0.33))<1e-4 for p in ports),ports)
                        expect("redshift wire read back",any(p["port"].endswith("base_color") and p.get("from") for p in ports),ports)
            call("get_renderer_capabilities",{})
            call("get_scene_summary",{})
            call("list_textures",{})
            page=call("list_entities",{"kind":"objects","limit":2,"query":"test"})
            if page:expect("paging",len(page["entities"])==2 and page["next_offset"]==2,page["next_offset"])
            call("create_render_data",{"name":"TEST Render"})
            call("create_take",{"name":"TEST Take"})
            if cube:
                call("set_take_override",{"id":cube["id"],"take_name":"TEST Take","channel":"position","value":[1,2,3]})
                call("send_modeling_command",{"id":cube["id"],"command":"make_editable","name":"TEST Editable"})
                call("call_command",{"command":"frame_all"})
            self.pipeline(test,call,expect,refuse)
            self.scene_parity(test,call,expect,refuse)
            # Internal-only console smoke test while HTTP is stopped.
            PYTHON_ENABLED=True;PYTHON_UNTIL=time.monotonic()+30
            jid=enqueue_python("print('Moosh Cinema 4D console OK'); result = {'version': c4d.GetC4DVersion(), 'document': doc.GetDocumentName()}")["job_id"]
            jid,code=PYTHON_QUEUE.get_nowait()
            run_python_job(jid,code)
            status=python_status(jid)
            results.append({"tool":"exec_python","ok":status["state"]=="finished" and status.get("result",{}).get("version")==c4d.GetC4DVersion(),"status":status})
            jid=enqueue_python("progress(0.5, 'half')\nprint('before')\nprogress(0.6)\nprint('after')")["job_id"]
            jid,code=PYTHON_QUEUE.get_nowait()
            PYTHON_JOBS[jid]["cancel_requested"]=True
            run_python_job(jid,code)
            status=python_status(jid)
            expect("script cancel",status["state"]=="cancelled" and status["stdout"]=="",status)
            PYTHON_ENABLED=False;PYTHON_UNTIL=0;PYTHON_NAMESPACE.clear()
            ensure_state_dir()
            testdir=STATE_DIR/"self-test-renders"
            testdir.mkdir(exist_ok=True)
            TEST_RENDER=TestRenders(testdir)
            queue_check=call("get_render_status",{})
            if queue_check is not None:
                results.append({"tool":"render queue monitoring metadata","ok":all(k in queue_check for k in ("queue_jobs","external","editor","manual_render"))})
            # Exercise the editor camera approximation on a detached clone. This changes only
            # the temporary snapshot; the real viewport and its scene camera stay untouched.
            try:
                d=active();ctx=viewport_context(d);bd=d.GetActiveBaseDraw()
                original_camera=bd.GetSceneCamera(d);clone=d.GetClone()
                rect=set_snapshot_editor_camera(d,clone)
                ok=(not ctx.get("editor_context_unavailable") and ctx.get("has_editor_overlays") is False
                    and "cr" in rect and bd.GetSceneCamera(d)==original_camera)
                results.append({"tool":"editor camera snapshot","ok":ok})
            except Exception as exc:results.append({"tool":"editor camera snapshot","ok":False,"error":f"{type(exc).__name__}: {exc}"})
            call("run_batch",{"calls":[{"name":"get_document_settings","arguments":{}},{"name":"get_selection","arguments":{}}]})
        except Exception as ex:
            import traceback
            results.append({"tool":"self-test aborted","ok":False,"error":f"{type(ex).__name__}: {ex}","trace":traceback.format_exc()[-800:]})
        finally:
            WRITE=False;LAST_UNDO=None;HANDLE_MAP.clear();HANDLE_INDEX.clear();HANDLE_DOC.clear()
            PYTHON_ENABLED=False;PYTHON_UNTIL=0;PYTHON_NAMESPACE.clear()
            ensure_state_dir()
            report=STATE_DIR/"self-test.json"
            report.write_text(json.dumps(results,indent=2),encoding="utf-8")
            os.chmod(report,0o600)
            try:
                if original in docs():c4d.documents.SetActiveDocument(original)
            except ReferenceError:pass
            c4d.documents.KillDocument(test)
            c4d.EventAdd()
        print("[Moosh MCP] self-test:",sum(r["ok"] for r in results),"/",len(results))
        for r in results:
            if not r["ok"]:print("[Moosh MCP] failed:",json.dumps(r)[:600])
        return True
    def scene_parity(self,test,call,expect,refuse):
        """Additional native SDK validation on the throw-away self-test document."""
        group=call("create_entity",{"kind":"null","name":"TEST Parity Parent","position":[10,0,0]})
        if not group:return
        box=call("create_entity",{"kind":"cube","name":"TEST Parity Cube","parent":group["id"],"position":[5,0,0]})
        if not box:return
        bid=box["id"]
        world=call("get_transform",{"id":bid,"space":"global"})
        expect("global position",world and abs(world["position"][0]-15)<0.001,world)
        moved=call("set_transform",{"id":bid,"space":"global","position":[20,0,0]})
        expect("set global position",moved and abs(moved["position"][0]-20)<0.001,moved)
        call("animate_parameter",{"id":bid,"channel":"position.x","keys":[{"frame":0,"value":0,"easing":"linear"},{"frame":10,"value":10}]})
        time=test.GetTime()
        samples=call("get_transform",{"id":bid,"frames":[0,10],"space":"global"})
        expect("sample transform clone",samples and [round(x["position"][0]) for x in samples["samples"]]==[10,20] and test.GetTime()==time,samples)
        camera=call("create_entity",{"kind":"camera","name":"TEST Parity Cam"})
        tag=call("create_entity",{"kind":"tag","type_symbol":"Ttargetexpression","name":"TEST Target","parent":camera["id"],"values":{"1001":bid}}) if camera else None
        mat=call("create_entity",{"kind":"material","name":"TEST Parity Mat"})
        if mat:
            shader=call("create_entity",{"kind":"shader","type_symbol":"Xbitmap","name":"TEST Bitmap","parent":mat["id"]})
            if shader:call("set_parameters",{"id":mat["id"],"values":{"MATERIAL_COLOR_SHADER":shader["id"]}})
        if tag and mat:
            call("set_selection",{"ids":[bid,tag["id"],mat["id"]],"all_types":True})
            sel=call("get_selection",{"detailed":True})
            expect("mixed selection",sel and tag["id"] in [t["id"] for t in sel["tags"]] and mat["id"] in [m["id"] for m in sel["materials"]],sel)
        rd=call("create_render_data",{"name":"TEST Parity RD","width":320,"height":180,"activate":False})
        if camera and rd:
            take=call("create_take",{"name":"TEST Parity Take","camera":camera["id"],"render_data":rd["id"]})
            if take:
                result=call("set_take_override",{"id":bid,"take_id":take["id"],"parameter":"PRIM_CUBE_LEN","value":[30,40,50]})
                expect("generic take override",result and result["value"]==[30.0,40.0,50.0],result)
                expect("take camera/data",take["camera"]==camera["id"] and take["render_data"]==rd["id"],take)
        user=call("add_user_data",{"name":"TEST Range","kind":"float","id":bid,"minimum":0,"maximum":100,"step":1,"value":50})
        expect("user data initial value",user and user["value"]==50,user)
        sp=call("create_entity",{"kind":"spline","name":"TEST Multi Spline","points":[[0,0,0],[10,0,0],[0,0,5],[10,0,5]],"segments":[{"count":2},{"count":2}]})
        if sp:
            geometry=call("get_mesh",{"id":sp["id"],"include_geometry":True})
            expect("spline segments",geometry and len(geometry["segment_info"])==2,geometry)
            split=call("send_modeling_command",{"id":sp["id"],"command":"explode_segments"})
            expect("spline explode preserves original",split and len(split["created"])==2 and alive(resolve(sp["id"])),split)
        poly=c4d.PolygonObject(3,1);poly.SetName("TEST Topology")
        poly.SetAllPoints([c4d.Vector(0),c4d.Vector(10,0,0),c4d.Vector(0,10,0)])
        poly.SetPolygon(0,c4d.CPolygon(0,1,2));test.InsertObject(poly);poly.Message(c4d.MSG_UPDATE)
        ph=handle(poly)
        refuse("topology confirmation","set_mesh",{"id":ph,"vertices":[[0,0,0],[10,0,0],[0,10,0],[10,10,0]],"faces":[[0,1,2],[2,1,3]]},"topology_confirm")
        resized=call("set_mesh",{"id":ph,"vertices":[[0,0,0],[10,0,0],[0,10,0],[10,10,0]],"faces":[[0,1,2],[2,1,3]],"topology_confirm":True})
        if resized:
            expect("mesh topology resized",resized["points"]==4 and resized["polygons"]==2,resized)
            edges=call("get_mesh",{"id":resized["id"],"edges":True})
            if edges:
                shared=next((e for e in edges["edges"] if len(e["indices"])==2),None)
                if shared:
                    selected=call("set_mesh_selection",{"id":resized["id"],"kind":"edges","indices":[shared["index"]],"edge_index_space":"unique"})
                    expect("shared edge both sides",selected and selected["selected_occurrences"]==2,selected)
    def pipeline(self,test,call,expect,refuse):
        """Animation, modeling, file formats and render passes."""
        import tempfile
        near=lambda a,b,tol=0.1:len(a)==len(b) and all(abs(x-y)<=tol for x,y in zip(a,b))
        def curve(obj,*ids):
            track=next(t for t in obj.GetCTracks() if desc_parts(t.GetDescriptionID())==list(ids))
            return lambda *frames:[track.GetCurve().GetValue(c4d.BaseTime(f,test.GetFps())) for f in frames]
        mat=call("create_entity",{"kind":"material","name":"TEST Keep"})
        box=call("create_entity",{"kind":"cube","name":"TEST Pipeline"});bid=box["id"];obj=resolve(bid)
        call("assign_material",{"ids":[bid],"material":mat["id"]})
        ends=[{"frame":0,"value":0},{"frame":30,"value":100}]
        for easing,middle in (("linear",[16.67,50,83.33]),("ease_in_out",[5.61,50,94.39]),("step",[0,0,0]),([.34,1.56,.64,1],[61.44,108.74,103.14])):
            call("animate_parameter",{"id":bid,"parameter":"PRIM_CUBE_FRAD","keys":ends,"easing":easing,"replace":True})
            got=curve(obj,c4d.PRIM_CUBE_FRAD)(5,15,25);expect(f"easing {easing}",near(got,middle),got)
        call("animate_parameter",{"id":bid,"channel":"position","keys":[{"frame":0,"value":[0,0,0],"easing":"linear"},{"frame":10,"value":[10,20,30]}],"after":"offset_repeat"})
        for loop,want in (("off",[10,20,20,20]),("repeat",[10,20,10,10]),("offset_repeat",[10,20,30,50]),("continue",[10,20,30,50]),("oscillate",[10,20,10,10])):
            call("animate_parameter",{"id":bid,"channel":"position.y","keys":[{"frame":0,"value":0,"easing":"linear"},{"frame":10,"value":20}],"after":loop});got=[]
            for f in (5,10,15,25):
                test.SetTime(c4d.BaseTime(f,test.GetFps()));test.ExecutePasses(None,True,False,False,c4d.BUILDFLAGS_NONE);got.append(obj.GetRelPos().y)
            expect(f"loop {loop}",near(got,want),got)
        test.SetTime(c4d.BaseTime(0));test.ExecutePasses(None,True,False,False,c4d.BUILDFLAGS_NONE)
        call("animate_parameter",{"id":mat["id"],"parameter":"MATERIAL_COLOR_COLOR","keys":[{"frame":0,"value":[1,0,0]},{"frame":10,"value":[0,0,1]}]})
        expect("material keys",len(resolve(mat["id"]).GetCTracks())==3,len(resolve(mat["id"]).GetCTracks()))
        call("animate_parameter",{"id":bid,"parameter":"PRIM_CUBE_DOFILLET","keys":[{"frame":0,"value":False},{"frame":12,"value":True}]})
        index=next(t["index"] for t in dispatch("list_animation_tracks",{"id":bid}) if t["id"]==[c4d.PRIM_CUBE_DOFILLET])
        got=call("get_keyframes",{"id":bid,"track_index":index});expect("switch keys",[(k["frame"],bool(k["value"])) for k in got or []]==[(0,False),(12,True)],got)
        refuse("text is not keyed","animate_parameter",{"id":bid,"parameter":"ID_BASELIST_NAME","keys":[{"frame":0,"value":"x"}]},"cannot be animated")
        # Modeling
        edit=lambda i,command,**more:call("send_modeling_command",{"id":i,"command":command,**more})
        def mesh(select=None,kind="polygons"):
            made=dispatch("send_modeling_command",{"id":bid,"command":"make_editable","name":"TEST Mesh"})[0]["id"]
            if select is not None:dispatch("set_mesh_selection",{"id":made,"kind":kind,"indices":select})
            return made
        call("remove_animation_track",{"id":bid,"track_index":index});obj[c4d.PRIM_CUBE_DOFILLET]=False
        m=mesh();tag=resolve(m).GetTag(c4d.Ttexture)
        expect("editable copy keeps the material",tag is not None and tag[c4d.TEXTURETAG_MATERIAL]==resolve(mat["id"]) and alive(obj),m)
        size=lambda r:(r["points"],r["polygons"]) if r else None
        r=edit(m,"subdivide");expect("subdivide",size(r)==(26,24),r)
        call("undo",{});expect("modeling undo",any(o.GetName()=="TEST Mesh" and o.GetPointCount()==8 for o in test.GetObjects()),None)
        for command,select,more,want in (("extrude",[0],{"offset":50,"selection":"polygons"},(12,10)),("extrude",None,{"offset":20,"group":False},(32,30)),("inset",[0],{"offset":20,"selection":"polygons"},(12,10)),("bevel",None,{"offset":10},None),
                                         ("mirror",None,{"axis":"x","offset":100},(12,12)),("triangulate",None,{},(8,12)),("delete",[0],{"selection":"polygons"},(8,5)),("disconnect",[0],{"selection":"polygons"},(12,6)),("reverse_normals",None,{},(8,6)),("align_normals",None,{},(8,6))):
            r=edit(mesh(select),command,**more);expect(f"{command} {'selection' if select else 'all'}",r and (size(r)==want if want else r["polygons"]>6),r)
        r=edit(mesh([0]),"split",selection="polygons",name="TEST Split");expect("split",r and size(r)==(8,5) and len(r.get("created",[]))==1,r)
        m=mesh([0]);edit(m,"disconnect",selection="polygons");r=edit(m,"optimize");expect("optimize",size(r)==(8,6),r)
        r=edit(mesh([0],"edges"),"bevel",selection="edges",offset=10,levels=2);expect("bevel one edge",r and r["polygons"]>6,r)
        refuse("modeling needs a mesh","send_modeling_command",{"id":bid,"command":"subdivide"},"make_editable")
        refuse("modeling needs a selection","send_modeling_command",{"id":mesh(),"command":"extrude","offset":5,"selection":"polygons"},"selected")
        group=call("create_entity",{"kind":"null","name":"TEST Group"})
        for x in (0,300):call("create_entity",{"kind":"cube","name":"TEST Part","parent":group["id"],"position":[x,0,0]})
        r=edit(group["id"],"connect",name="TEST Joined");expect("connect",r and resolve(r[0]["id"]).GetPointCount()==16 and resolve(group["id"]).GetDown() is not None,r)
        bent=call("create_entity",{"kind":"sphere","name":"TEST Bent"});r=edit(bent["id"],"current_state");expect("current state",r and isinstance(resolve(r[0]["id"]),c4d.PolygonObject),r)
        # Files: every format must be what its extension says and open again
        magic={".glb":b"glTF",".gltf":b"{",".usda":b"#usda",".usdc":b"PXR-USDC",".usdz":b"PK"}
        with tempfile.TemporaryDirectory(prefix="moosh-mcp-selftest-") as folder:
            for ext in EXPORTS:
                target=Path(folder)/ext[1:];target.mkdir();target=target/("scene"+ext)
                r=call("export_scene",{"path":str(target),"ids":[bid],**({"animation":True,"start":0,"end":20} if ext in (".abc",".fbx",".glb",".usdc") else {})})
                if not r:continue
                head=target.read_bytes()[:16].lstrip();expect(f"{ext} content",head.startswith(magic.get(ext,b"")),str(head))
                r=call("merge_scene_file",{"path":str(target),"trusted":True});expect(f"{ext} opens again",r and r["added_count"]>0 and alive(obj) and not any(resolve(o["id"])==obj for o in r["added"]),r)
                if r:
                    for o in r["added"]:resolve(o["id"]).Remove()
            refuse("export never overwrites","export_scene",{"path":str(target)},"never overwritten")
            refuse("export checks the type","export_scene",{"path":str(Path(folder)/"x.exe")},"ending in")
        # Plugin cycle and measuring
        r=call("list_documents",{});expect("unsaved changes in the project list",r and all("unsaved_changes" in d and "path" in d for d in r),r)
        if PLUGIN_FILES is not None:
            r=call("get_plugin_status",{});expect("plugin status",r and "restart_needed" in r,r)
        r=call("list_plugins",{"type":"command"});expect("own commands are not offered",r is not None and not any(x["id"] in (START_ID,STOP_ID,WRITE_ID,TEST_ID,PYTHON_ID,PANEL_ID) for x in r),r)
        refuse("Cinema 4D's own commands","run_plugin_command",{"command":SAVE_COMMAND},"No command")
        ball=c4d.BaseObject(c4d.Osphere);ball.SetName("TEST Growing");test.InsertObject(ball)
        ring=c4d.BaseObject(c4d.Osphere);ring.SetName("TEST Still");test.InsertObject(ring)
        track=c4d.CTrack(ball,c4d.DescID(c4d.DescLevel(c4d.PRIM_SPHERE_RAD,c4d.DTYPE_REAL,0)));ball.InsertTrackSorted(track)
        for frame,value in ((0,10.0),(20,50.0)):track.GetCurve().AddKey(c4d.BaseTime(frame,test.GetFps()))["key"].SetValue(track.GetCurve(),value)
        time_before=test.GetTime();r=measure_scene(test,0,5,1000);seen={o["name"]:o for o in r["objects"]}
        expect("measures what is recalculated",seen["TEST Growing"]["recalculated"]=="5/5 frames" and seen["TEST Still"]["recalculated"]=="0/5 frames" and seen["TEST Still"]["polygons"]>0 and ball.GetDeformMode(),r)
        test.SetTime(time_before)
        try:
            job=prepare_copy(test,"measure_scene",{"start":0,"end":5});folder=Path(job["folder"]);data=json.loads((folder/"job.json").read_text(encoding="utf-8"))
            copy=c4d.documents.LoadDocument(str(folder/"scene.c4d"),c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS,None);places=list(scene_entities(copy))
            expect("IDs fit the copy",all(places[i].GetType()==kind and places[i].GetName()==name for i,kind,name in data["handles"].values()) and len(data["handles"])>0)
            shutil.rmtree(folder)
        except Exception as ex:expect("copy for a test",False,str(ex))
        ball.Remove();ring.Remove()
        # Passes are set on a copy and must not keep file paths of the scene
        for engine in ("STANDARD","REDSHIFT"):
            if engine=="REDSHIFT" and not c4d.plugins.FindPlugin(c4d.Orslight,c4d.PLUGINTYPE_OBJECT):continue
            rd=test.GetActiveRenderData().GetClone();rd[c4d.RDATA_RENDERENGINE]=getattr(c4d,"RDATA_RENDERENGINE_"+engine)
            holder=c4d.documents.BaseDocument();holder.InsertRenderData(rd)
            set_passes(rd,["depth","normals"],Path("/moosh"),False)
            if engine=="REDSHIFT":
                import redshift
                kinds=sorted(a.GetParameter(c4d.REDSHIFT_AOV_TYPE) for a in redshift.RendererGetAOVs(redshift_post(rd)));want=sorted((c4d.REDSHIFT_AOV_TYPE_DEPTH,c4d.REDSHIFT_AOV_TYPE_NORMALS))
            else:kinds=sorted(x[c4d.MULTIPASSOBJECT_TYPE] for x in siblings(rd.GetFirstMultipass()));want=sorted((c4d.VPBUFFER_DEPTH,c4d.VPBUFFER_MAT_NORMAL))
            expect(f"{engine.lower()} passes",kinds==want and rd[c4d.RDATA_MULTIPASS_ENABLE],kinds)
            set_passes(rd,[],Path("/moosh"),False)
            expect(f"{engine.lower()} passes off",not rd[c4d.RDATA_MULTIPASS_ENABLE] and (engine=="STANDARD" or redshift_post(rd)[c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE]==c4d.REDSHIFT_RENDERER_AOV_GLOBAL_MODE_DISABLE))
def PluginMessage(mid,data):
    global REOPEN
    if mid==c4d.C4DPL_PROGRAM_STARTED and not windowless():
        REOPEN=True
        if auto_start():start()
    if mid in (c4d.C4DPL_END,c4d.C4DPL_ENDACTIVITY,c4d.C4DPL_RELOADPYTHONPLUGINS):
        if PANEL is not None and PANEL.IsOpen():PANEL.Close()
        if HTTP:stop()
    return True

if __name__=="__main__":
    c4d.plugins.RegisterMessagePlugin(TIMER_ID,"Moosh MCP Timer",0,Timer())
    threading.Thread(target=remember_plugins,args=(plugin_roots(),),daemon=True).start()
    # The panel comes last: on "Reload Python Plugins" Cinema 4D refuses IDs it did not know at launch.
    for pid,name,command,icon_file in [(START_ID,"Moosh MCP: Start",Start(),"start.png"),(STOP_ID,"Moosh MCP: Stop",Stop(),"stop.png"),(WRITE_ID,"Moosh MCP: Toggle Write Access",ToggleWrite(),"write.png"),(TEST_ID,"Moosh MCP: Self Test (Temporary Scene)",SelfTest(),"test.png"),(PYTHON_ID,"Moosh MCP: Toggle Full Python Console",TogglePython(),"console.png"),(PANEL_ID,"Moosh MCP: Panel",PanelCommand(),"start.png")]:
        icon=c4d.bitmaps.BaseBitmap()
        if icon.InitWith(str(Path(__file__).parent/"res"/icon_file))[0]!=c4d.IMAGERESULT_OK:icon=None
        try:c4d.plugins.RegisterCommandPlugin(pid,name,0,icon,"Local authenticated MCP bridge",command)
        except TypeError:print(f"[Moosh MCP] restart Cinema 4D to add '{name}'.")
    print(f"[Moosh MCP] {VERSION} installed. Open Extensions > Moosh MCP: Panel.")
