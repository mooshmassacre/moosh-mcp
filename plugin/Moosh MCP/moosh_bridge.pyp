"""Independent Cinema 4D Python SDK bridge. Local, opt-in, no native modifications."""
import c4d
import collections, hashlib, json, os, re, shutil, sys, time, uuid, queue, threading, secrets, hmac, math
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION="0.7.0"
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
JOBS=queue.Queue(maxsize=64)
INSTANCE=uuid.uuid4().hex
STARTED=time.monotonic()
HANDLE_MAP={}
HANDLE_INDEX={}
HTTP=None
TOKEN=None
WRITE=False
LAST_UNDO=None
RENDER_JOBS={}
TEST_RENDER=None
PYTHON_ENABLED=False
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
UPDATE={"state":"idle","text":"","info":None,"checked":None}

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
        if not python_enabled():job.update(state="cancelled",error="Full console disabled before execution");return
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
        json.dump({"host":"127.0.0.1","port":PORT,"token":TOKEN,"session":INSTANCE},f)
    os.replace(temp,STATE_FILE)

def json_value(v):
    if isinstance(v,c4d.Vector): return [json_value(v.x),json_value(v.y),json_value(v.z)]
    if isinstance(v,c4d.Matrix): return {"off":json_value(v.off),"v1":json_value(v.v1),"v2":json_value(v.v2),"v3":json_value(v.v3)}
    if isinstance(v,c4d.BaseTime): return {"seconds":v.Get()}
    if isinstance(v,c4d.InExcludeData):
        items=[v.ObjectFromIndex(active(),i) for i in range(v.GetObjectCount())]
        return {"objects":[{"id":handle(o),"name":o.GetName(),"flags":v.GetFlags(i)} for i,o in enumerate(items) if o is not None]}
    if isinstance(v,c4d.BaseList2D): return {"id":handle(v),"name":v.GetName(),"type":v.GetType()}
    if isinstance(v,float) and not math.isfinite(v): return None
    if isinstance(v,(str,int,float,bool)) or v is None: return v
    if isinstance(v,dict):return {str(k):json_value(x) for k,x in v.items()}
    if isinstance(v,(list,tuple)):return [json_value(x) for x in v]
    return {"unsupported_type":type(v).__name__}

def vector(v):
    if not isinstance(v,list) or len(v)!=3 or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in v): raise ValueError("Expected three finite vector values")
    return c4d.Vector(*v)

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

def handle(obj):
    if obj is None:return None
    uid=unique_key(obj);keys=HANDLE_INDEX.setdefault(uid,[])
    for key in list(keys):
        old=HANDLE_MAP.get(key)
        try:
            if old is not None and old==obj:return key
        except ReferenceError:old=None
        if old is None:keys.remove(key);HANDLE_MAP.pop(key,None)
    if len(HANDLE_MAP)>=200000:
        for key in [k for k,o in HANDLE_MAP.items() if not alive(o)]:del HANDLE_MAP[key]
        if len(HANDLE_MAP)>=200000:raise RuntimeError("Handle limit reached; restart bridge")
    key=uuid.uuid4().hex
    HANDLE_MAP[key]=obj;keys.append(key)
    return key

def resolve(key,document=False):
    if key not in HANDLE_MAP:raise ValueError("Unknown or stale handle; list entities/documents again")
    obj=HANDLE_MAP[key]
    if document:
        if not any(obj==x for x in docs()):raise ValueError("Document closed")
    else:
        try:
            if obj.GetDocument()!=active():raise ValueError("Entity is not in the active document")
        except ReferenceError:raise ValueError("Entity no longer exists")
    return obj

def meta(obj,parent=None,depth=0,kind=None):
    return {"id":handle(obj),"name":obj.GetName(),"type_id":obj.GetType(),"type":obj.GetTypeName(),"kind":kind,"parent":handle(parent),"depth":depth}
def obj_only(key):
    obj=resolve(key)
    if not isinstance(obj,c4d.BaseObject):raise ValueError("Expected object")
    return obj

def layers(doc):
    return list(hierarchy(doc.GetLayerObjectRoot().GetDown()))
def descid(value):
    if isinstance(value,int):value=[value]
    if not isinstance(value,list) or not value or len(value)>3 or not all(isinstance(x,int) for x in value):raise ValueError("Invalid DescID")
    return c4d.DescID(*(c4d.DescLevel(x) for x in value))
def desc_parts(d):return [d[i].id for i in range(d.GetDepth())]
def xform(obj):return {"position":json_value(obj.GetRelPos()),"rotation":json_value(obj.GetRelRot()),"scale":json_value(obj.GetRelScale())}
def set_xform(obj,p):
    vals={k:vector(p[k]) for k in ("position","rotation","scale") if k in p}
    if "position" in vals:obj.SetRelPos(vals["position"])
    if "rotation" in vals:obj.SetRelRot(vals["rotation"])
    if "scale" in vals:obj.SetRelScale(vals["scale"])
def check_write():
    if not WRITE:raise PermissionError("Write operations disabled. Enable explicitly from Extensions > Moosh MCP: Toggle Write Access.")
    for s in ("CHECKISRUNNING_EXTERNALRENDERING","CHECKISRUNNING_INTERNALRENDERING","CHECKISRUNNING_PAINTER"):
        n=getattr(c4d,s,None)
        if n is not None and c4d.CheckIsRunning(n):raise RuntimeError("Cinema 4D is busy; no edit was made")
def change(doc,obj,fn):
    global LAST_UNDO
    check_write()
    if BATCHING:   # apply_edits owns the undo step and the refresh
        if obj is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,obj)
        return fn()
    c4d.StopAllThreads()
    doc.StartUndo()
    try:
        if obj is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,obj)
        r=fn()
    finally:doc.EndUndo()
    c4d.EventAdd()
    LAST_UNDO=(doc,doc.GetDirty(c4d.DIRTYFLAGS_ALL))
    return r

# ---- Argument validation (nested batch calls never pass through the MCP SDK's own check) ----
TYPES={"string":str,"object":dict,"array":list,"boolean":bool,"null":type(None)}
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
        if value<schema.get("minimum",value) or value>schema.get("maximum",value):raise ValueError(f"{path}: out of range")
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
        for k in schema.get("required",[]):
            if k not in value:raise ValueError(f"{path}: missing {k}")
        for k,x in value.items():
            if k in props:validate(props[k],x,f"{path}.{k}")
            elif schema.get("additionalProperties") is False:raise ValueError(f"{path}: unknown field {k}")

# ---- Atomic edit batches ----
# Only edits that go through change(), so every one of them can be rolled back.
BATCH_EDITS={"create_entity","set_transform","set_parameters","clone_entity","move_in_hierarchy","create_layer","set_entity_layer","set_layer_flags","set_document_settings","set_keyframe","animate_parameter","remove_keyframe","remove_animation_track","add_user_data","remove_user_data","set_mesh","set_mesh_selection","set_material_surface","assign_material","create_render_data","apply_xpresso_graph","remove_entity","send_modeling_command"}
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

def apply_edits(calls):
    global BATCHING,LAST_UNDO
    bad=[c["name"] for c in calls if c["name"] not in BATCH_EDITS]
    if bad:raise ValueError("Not allowed in an edit batch: "+", ".join(sorted(set(bad))))
    doc=active();results=[];failure=None
    c4d.StopAllThreads()
    doc.StartUndo()
    # Guarantees this undo step is never empty, so a rollback cannot reach the user's own last action.
    doc.AddUndo(c4d.UNDOTYPE_CHANGE_SMALL,doc.GetActiveRenderData())
    BATCHING=True
    try:
        for i,call in enumerate(calls):
            try:
                args=resolve_refs(call["arguments"],results)
                args.pop("request_id",None)
                validate(TOOLS[call["name"]]["inputSchema"],args)
                results.append(dispatch(call["name"],args))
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
    LAST_UNDO=(doc,doc.GetDirty(c4d.DIRTYFLAGS_ALL))
    return {"applied":len(results),"undo_steps":1,"results":results}

# ---- Entity kinds: names of c4d constants, resolved when used ----
KINDS={
 "null":"Onull","cube":"Ocube","sphere":"Osphere","plane":"Oplane","cylinder":"Ocylinder","cone":"Ocone","torus":"Otorus","capsule":"Ocapsule","pyramid":"Opyramid","disc":"Odisc","tube":"Otube","platonic":"Oplatonic","landscape":"Ofractal",
 "spline":"Ospline","spline_circle":"Osplinecircle","spline_rectangle":"Osplinerectangle","spline_text":"Osplinetext","spline_helix":"Osplinehelix","spline_star":"Osplinestar","spline_nside":"Osplinenside","spline_arc":"Osplinearc","spline_flower":"Osplineflower","spline_formula":"Osplineformula",
 "text":"Omgtext","extrude":"Oextrude","lathe":"Olathe","sweep":"Osweep","loft":"Oloft","subdivision_surface":"Osds","symmetry":"Osymmetry","boolean":"Obooleangenerator","boole_legacy":"Oboole","instance":"Oinstance","connect":"Oconnector","array":"Oarray","volume_builder":"Ovolumebuilder","volume_mesher":"Ovolumemesher",
 "bend":"Obend","twist":"Otwist","bulge":"Obulge","taper":"Otaper","shear":"Oshear","ffd":"Offd","spherify":"Ospherify","smoothing":"Ocasmooth","displacer":"Odisplacer","spline_wrap":"Omgsplinewrap","shrink_wrap":"Oshrinkwrap",
 "cloner":"Omgcloner","matrix":"Omgmatrix","fracture":"Omgfracture","voronoi_fracture":"Omgvoronoifracture","tracer":"Omgtracer",
 "effector_plain":"Omgplain","effector_random":"Omgrandom","effector_step":"Omgstep","effector_shader":"Omgshader","effector_delay":"Omgdelay","effector_target":"Omgeffectortarget","effector_time":"Omgtime","effector_sound":"Omgsound","effector_formula":"Omgformula","effector_spline":"Omgspline",
 "camera":"Ocamera","light":"Olight","floor":"Ofloor","sky":"Osky","background":"Obackground","environment":"Oenvironment",
 "redshift_light":"Orslight","redshift_camera":"Orscamera","redshift_sun_sky":"Orssky","redshift_environment":"Orsenvironment","redshift_proxy":"Orsproxy","redshift_volume":"Orsvolume",
}
SPLINE_TYPES={"linear":"SPLINETYPE_LINEAR","cubic":"SPLINETYPE_CUBIC","akima":"SPLINETYPE_AKIMA","bspline":"SPLINETYPE_BSPLINE","bezier":"SPLINETYPE_BEZIER"}
SCRIPT_TYPES={getattr(c4d,n,None) for n in ("Opython","Omgpython","Omgcoffee","Tpython")}|{440000277,440000051}
def is_scripted(obj):
    """Entities that carry source code. Editing those is exec_python by another name."""
    return obj.GetType() in SCRIPT_TYPES or "python" in obj.GetTypeName().casefold()

def new_object(p):
    kind=p.get("kind")
    if (kind is None)==("type_id" not in p):raise ValueError("Give either kind or type_id")
    if kind=="material":return c4d.BaseMaterial(c4d.Mmaterial)
    if kind=="spline" or "points" in p:
        if kind!="spline":raise ValueError("points only applies to kind spline")
        pts=[vector(v) for v in p.get("points",[])]
        if len(pts)<2:raise ValueError("A spline needs at least two points")
        sp=c4d.SplineObject(len(pts),getattr(c4d,SPLINE_TYPES[p.get("spline_type","linear")]))
        sp.SetAllPoints(pts);sp[c4d.SPLINEOBJECT_CLOSED]=bool(p.get("closed",False));sp.Message(c4d.MSG_UPDATE)
        return sp
    type_id=p["type_id"] if kind is None else getattr(c4d,KINDS[kind],None)
    if type_id is None:raise ValueError(f"{kind} does not exist in this Cinema 4D version")
    if type_id in SCRIPT_TYPES:raise PermissionError("Python-bearing objects are not created by this tool")
    if c4d.plugins.FindPlugin(type_id,c4d.PLUGINTYPE_OBJECT) is None:raise ValueError(f"{kind or type_id} is not available; its plugin may not be installed")
    try:obj=c4d.BaseObject(type_id)
    except BaseException as e:raise ValueError(f"Could not create {kind or type_id}: {e}")
    if is_scripted(obj):raise PermissionError("Python-bearing objects are not created by this tool")
    return obj

# ---- Parameters by numeric ID or symbol ----
UNITS={"DESC_UNIT_DEGREE":"radians","DESC_UNIT_PERCENT":"fraction (1 = 100%)","DESC_UNIT_METER":"scene units"}
DATA_NAMES={"DTYPE_BOOL":"boolean","DTYPE_LONG":"integer","DTYPE_REAL":"number","DTYPE_VECTOR":"vector","DTYPE_COLOR":"color","DTYPE_NORMAL":"vector","DTYPE_STRING":"text","DTYPE_FILENAME":"file","DTYPE_TEXTURE":"file","DTYPE_TIME":"time","DTYPE_BASELISTLINK":"link","CUSTOMDATATYPE_INEXCLUDE_LIST":"object_list"}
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
    if not 1<=len(out)<=3:raise ValueError("Invalid parameter ID")
    return out

def find_param(obj,ids):
    """Full DescID and description of a parameter; a bare DescID when it is not described."""
    for bc,did,_ in obj.GetDescription(c4d.DESCFLAGS_DESC_0):
        if desc_parts(did)==ids:return did,bc
        if len(ids)==2 and desc_parts(did)==ids[:1] and ids[1] in (c4d.VECTOR_X,c4d.VECTOR_Y,c4d.VECTOR_Z):
            return c4d.DescID(did[0],c4d.DescLevel(ids[1],c4d.DTYPE_REAL,0)),None
    return descid(ids),None

def convert(obj,did,bc,value):
    old=obj.GetParameter(did,c4d.DESCFLAGS_GET_0)
    kind=dtype_name(did[did.GetDepth()-1].dtype) if bc is not None else None
    if kind is None:   # e.g. one component of a vector
        kind=next((n for t,n in ((bool,"boolean"),(int,"integer"),(float,"number"),(c4d.Vector,"vector"),(str,"text"),(c4d.BaseTime,"time")) if isinstance(old,t)),"unsupported")
    number=isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value)
    if kind=="boolean" and isinstance(value,(bool,int)):return bool(value)
    if kind=="integer":
        if isinstance(value,str):return param_ids(value)[0]
        if isinstance(value,bool) or number and int(value)==value:return int(value)
    if kind=="number" and number:return float(value)
    if kind in ("vector","color"):return vector(value)
    if kind in ("text","file") and isinstance(value,str) and len(value)<=10000:return value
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
    if values and is_scripted(obj):raise PermissionError("Parameters of Python-bearing entities are not editable here")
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
def model_settings(command,p):
    """Command ID, settings and the component kind the command insists on, if any."""
    bc=c4d.BaseContainer()
    def put(**values):
        for key,value in values.items():bc[getattr(c4d,"MDATA_"+key)]=value
    if command=="subdivide":put(SUBDIVIDE_HYPER=bool(p.get("smooth",False)),SUBDIVIDE_SUB=p.get("levels",1));return c4d.MCOMMAND_SUBDIVIDE,bc,None
    if command=="optimize":
        put(OPTIMIZE_TOLERANCE=float(p.get("tolerance",0.01)),OPTIMIZE_POINTS=True,OPTIMIZE_POLYGONS=True,OPTIMIZE_UNUSEDPOINTS=True);return c4d.MCOMMAND_OPTIMIZE,bc,None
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
    cid,bc,needs=model_settings(command,p)
    if command=="bevel" and scope=="all":needs="edges"
    if needs and scope not in ("all",needs) :raise ValueError(f"{command} works on {needs}")
    if scope!="all" and getattr(obj,SELECTIONS[scope])().GetCount()==0:raise ValueError(f"No {scope} are selected; use set_mesh_selection first")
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

def scene_textures(doc,resolved=True):
    found=[]
    flags=c4d.ASSETDATA_FLAG_TEXTURESONLY|(0 if resolved else c4d.ASSETDATA_FLAG_DONOTRESOLVE)
    c4d.documents.GetAllAssetsNew(doc,False,"",flags,found)
    return found

def is_relative(name):
    if not name:return False
    if name.casefold().startswith("relative:"):return True
    return "://" not in name and not Path(name).is_absolute() and not re.match(r"[A-Za-z]:[\\/]|[/\\]",name)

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
def asset_search(query,limit,node=False):
    import maxon
    repo=maxon.AssetInterface.GetUserPrefsRepository()
    if not repo:raise RuntimeError("Asset Browser repository unavailable")
    query=query.strip().casefold()
    if not query:raise ValueError("Enter a search term")
    typ=maxon.AssetTypes.NodeTemplate() if node else maxon.AssetTypes.File()
    lang=maxon.Resource.GetCurrentLanguage()
    out=[];deadline=time.monotonic()+3
    def receive(asset):
        if len(out)>=limit or time.monotonic()>deadline:return False
        aid=str(asset.GetId());label=str(asset.GetMetaString(maxon.OBJECT.BASE.NAME,lang,""))
        if query in aid.casefold() or query in label.casefold():
            out.append({"asset_id":aid,"name":label,"type":str(asset.GetTypeId()) if hasattr(asset,"GetTypeId") else ("node" if node else "file")})
        return True
    repo.FindAssets(typ.GetId(),maxon.Id(),maxon.Id(),maxon.ASSET_FIND_MODE.LATEST,receive)
    return {"assets":out,"bounded":len(out)>=limit or time.monotonic()>deadline}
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
PREVIEW_MODES=("render_preview_image","capture_viewport")
def queue_position(b,snapshot):
    return next((i for i in range(b.GetElementCount()) if os.path.realpath(b.GetElement(i))==os.path.realpath(snapshot)),None)

def refresh_render(jid):
    """Update a job from the queue. A final state is kept: it is never re-read or lost."""
    j=RENDER_JOBS[jid]
    if j["state"] in RENDER_FINAL:
        if j["temporary"] and not j["released"]:release_render(jid)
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
    if j["passes"]:out["pass_files"]=j["pass_files"]
    out.update(job_id=jid,frames_done=done,frames_total=total,progress=1.0 if j["state"]=="finished" else round(min(done/total,1.0),3),elapsed_seconds=round(end-j["started"],1))
    if done and done<total and j["state"] not in RENDER_FINAL:out["eta_seconds"]=round((end-j["started"])/done*(total-done),1)
    return out

def queue_status(job_id=None):
    if job_id and job_id not in RENDER_JOBS:raise ValueError("Unknown bridge-owned job")
    b=render_queue();wanted=[job_id] if job_id else list(RENDER_JOBS)
    for jid in wanted:refresh_render(jid)
    return {"queue_running":b.IsRendering(),"queue_entries":b.GetElementCount(),"jobs":[render_view(jid) for jid in wanted]}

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

def begin_render(doc,p,mode):
    b=render_queue()
    if b.IsRendering():raise RuntimeError("A render is already running. No existing jobs were changed.")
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
    snap=doc.GetClone()
    if snap is None:raise RuntimeError("Snapshot clone failed")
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
        if engine:rd[c4d.RDATA_RENDERENGINE]=getattr(c4d,"RDATA_RENDERENGINE_"+engine)
        w,h=max(1,rd[c4d.RDATA_XRES]),max(1,rd[c4d.RDATA_YRES])
        if "width" not in p and "height" not in p:scale=min(1.0,768/max(w,h));w,h=w*scale,h*scale   # keep the scene's framing
        else:w,h=p.get("width",p.get("height",0)*w/h),p.get("height",p.get("width",0)*h/w)
        rd[c4d.RDATA_XRES]=max(16,min(int(round(w)),1024));rd[c4d.RDATA_YRES]=max(16,min(int(round(h)),1024))
    else:
        if "width" in p:rd[c4d.RDATA_XRES]=p["width"]
        if "height" in p:rd[c4d.RDATA_YRES]=p["height"]
        if kind=="mp4":   # H.264 needs even sizes
            for side in (c4d.RDATA_XRES,c4d.RDATA_YRES):rd[side]=max(16,int(rd[side])//2*2)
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
    b.SetUseNet(0,False);b.EnableElement(0,True);b.SetRendering(c4d.BR_START)
    return render_view(jid)

def owned_queue(jid):
    b=render_queue()
    if b.GetElementCount()!=1 or queue_position(b,RENDER_JOBS[jid]["snapshot"])!=0:raise RuntimeError("Other or modified queue entries; refuse to change")
    return b

def stop_owned_render(jid):
    b=owned_queue(jid)
    if b.IsRendering():b.SetRendering(c4d.BR_STOP)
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
def graph_meta(graph,limit=100):
    return [{"path":str(n.GetPath()),"id":str(n.GetId()),"asset_id":str(n.GetValue("net.maxon.node.attribute.assetid")[0]),
             "inputs":[str(p.GetId()) for p in n.GetInputs().GetChildren()],
             "outputs":[str(p.GetId()) for p in n.GetOutputs().GetChildren()]} for n in graph_nodes(graph)[:limit]]
def find_node(graph,selector):
    matches=[n for n in graph_nodes(graph) if str(n.GetPath())==selector or str(n.GetId())==selector]
    if len(matches)!=1:raise ValueError("Expected unique graph node ID/path")
    return matches[0]
def find_port(node,selector,output=False):
    """Port ID, or a nested one such as "<texture port>/path"."""
    port=node.GetOutputs() if output else node.GetInputs()
    for part in selector.split("/"):
        port=port.FindChild(part)
        if not port.IsValid():raise ValueError(f"Invalid {'output' if output else 'input'} port {selector}")
    return port
def port_name(port,root):
    parts=[]
    while port.IsValid() and port!=root:parts.append(str(port.GetId()));port=port.GetParent()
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
def graph_detail(graph,limit=50,offset=0,query=""):
    """Nodes with their port values and incoming wires."""
    import maxon
    nodes=graph_nodes(graph);query=query.casefold();out=[]
    for n in nodes[offset:offset+limit]:
        inputs=n.GetInputs();ports=[]
        for port in inputs.GetInnerNodes(maxon.NODE_KIND.ALL_MASK,False):
            name=port_name(port,inputs);wires=[]
            if query and query not in name.casefold():continue
            for src,_ in port.GetConnections(maxon.PORT_DIR.INPUT):
                owner=src.GetAncestor(maxon.NODE_KIND.NODE)
                wires.append({"node":str(owner.GetPath()),"port":str(src.GetId())})
            try:value=graph_value(port.GetPortValue())
            except Exception:value=None
            if value is None and not wires:continue
            entry={"port":name}
            if value is not None:entry["value"]=value
            if wires:entry["from"]=wires
            ports.append(entry)
        out.append({"path":str(n.GetPath()),"id":str(n.GetId()),"asset_id":str(n.GetValue("net.maxon.node.attribute.assetid")[0]),"inputs":ports,"outputs":[str(x.GetId()) for x in n.GetOutputs().GetChildren()]})
    return {"nodes":out,"total_nodes":len(nodes),"next_offset":offset+limit if offset+limit<len(nodes) else None}
def set_port(port,value):
    import maxon
    if isinstance(value,list):v=vector(value);value=maxon.Color(v.x,v.y,v.z)
    elif isinstance(value,str):
        # Text is accepted for texture paths only; other string ports can hold code (OSL).
        if not isinstance(port.GetPortValue(),maxon.Url) and str(port.GetId())!="path":raise ValueError("Text is only accepted on texture path ports")
        path=Path(value).expanduser()
        if not path.is_absolute() or not path.is_file():raise ValueError("Texture must be an existing absolute file path")
        value=maxon.Url(str(path))
    elif not isinstance(value,(bool,int,float)) or not math.isfinite(value):raise ValueError("Expected finite primitive, RGB or texture path")
    port.SetPortValue(value)
def graph_transaction(graph,fn):
    import maxon
    settings=maxon.DataDictionary();settings.Set(maxon.nodes.UndoMode,maxon.nodes.UNDO_MODE.ADD)
    with graph.BeginTransaction(settings) as txn:
        result=fn()
        txn.Commit()
    c4d.EventAdd()
    return result
def dispatch(name,p):
    global LAST_UNDO
    if name not in TOOLS:raise ValueError("Unknown tool")
    if name=="exec_python":return enqueue_python(p["code"])
    if name=="get_python_status":return python_status(p["job_id"])
    if TOOLS[name]["write"]:
        if name=="call_command" and isinstance(p.get("command"),int):
            if not python_enabled():raise PermissionError("Arbitrary C4D commands require Full Console mode")
        elif name=="stop_render":
            if not WRITE:raise PermissionError("Write operations disabled")
        else:check_write()
    if name=="ping":return {"bridge_version":VERSION,"cinema_version":c4d.GetC4DVersion(),"session_id":INSTANCE,"uptime_seconds":int(time.monotonic()-STARTED),"write_enabled":WRITE,"python_enabled":python_enabled(),"python_scope":"until_c4d_exit" if python_enabled() else "disabled","tools":len(TOOLS)}
    if name=="get_render_status":
        r=queue_status(p.get("job_id"))
        r.update({kind:bool(c4d.CheckIsRunning(getattr(c4d,flag))) if hasattr(c4d,flag) else None for kind,flag in (("editor","CHECKISRUNNING_INTERNALRENDERING"),("external","CHECKISRUNNING_EXTERNALRENDERING"))})
        return r
    if name=="run_batch":
        calls=p["calls"]
        if not 1<=len(calls)<=12:raise ValueError("Batch size 1–12")
        out=[]
        for call in calls:
            n=call["name"]
            if n=="run_batch" or n not in TOOLS or TOOLS[n]["write"]:raise ValueError("Only read-only tools are allowed in a batch")
            validate(TOOLS[n]["inputSchema"],call["arguments"])
            out.append({"name":n,"result":(FAST[n] if n in FAST else lambda a,n=n:dispatch(n,a))(call["arguments"])})
        return out
    if name=="apply_edits":return apply_edits(p["calls"])
    if name=="get_render_image":return render_image(p["job_id"],p.get("index",-1),p.get("max_size",1024))
    if name=="list_documents":return [{"id":handle(d),"name":d.GetDocumentName(),"active":d==active()} for d in docs()]
    if name=="set_active_document":
        d=resolve(p["id"],True);c4d.documents.SetActiveDocument(d); c4d.EventAdd();return {"active":d.GetDocumentName()}
    if name=="close_document":
        d=resolve(p["id"],True)
        if d.GetChanged():raise ValueError("Unsaved changes; save or close manually")
        c4d.documents.KillDocument(d);HANDLE_MAP.pop(p["id"],None);LAST_UNDO=None;c4d.EventAdd();return {"closed":True}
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
        return save_copy(doc,scene_path(p["path"]))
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
        return asset_search(p["query"],min(p.get("limit",30),200),name=="list_graph_node_assets")
    if name=="insert_asset":
        if p.get("trusted") is not True:raise ValueError("Only trusted user-approved assets")
        import maxon
        repo=maxon.AssetInterface.GetUserPrefsRepository()
        aid=maxon.Id(p["asset_id"]);desc=repo.FindLatestAsset(maxon.AssetTypes.File(),aid,maxon.Id(),maxon.ASSET_FIND_MODE.LATEST)
        if not desc:raise ValueError("Asset not found")
        subtype=desc.GetMetaData().Get(maxon.ASSETMETADATA.SubType,maxon.Id())
        allowed=[maxon.ASSETMETADATA.SubType_ENUM_Object,maxon.ASSETMETADATA.SubType_ENUM_Material]
        if subtype not in allowed:raise ValueError("Only object and material assets are accepted")
        if not maxon.AssetManagerInterface.LoadAssets(repo,[(aid,"")]):raise RuntimeError("Asset insertion failed")
        c4d.EventAdd();LAST_UNDO=None;return {"inserted":str(aid)}
    if name=="get_document_settings":
        fps=doc.GetFps();rd=doc.GetActiveRenderData();return {"name":doc.GetDocumentName(),"fps":fps,"frame":doc.GetTime().GetFrame(fps),"start":doc.GetMinTime().GetFrame(fps),"end":doc.GetMaxTime().GetFrame(fps),"width":rd[c4d.RDATA_XRES],"height":rd[c4d.RDATA_YRES],"render_engine":render_engine(rd),"path":doc.GetDocumentPath(),"unsaved_changes":bool(doc.GetChanged())}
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
        items=[];total=0
        for o,par,dep,what in candidates():
            if query and query not in o.GetName().casefold():continue
            if "type_id" in p and o.GetType()!=p["type_id"]:continue
            total+=1
            if offset<total<=offset+limit:items.append(meta(o,par,dep,what))
        more=total>offset+len(items)
        return {"entities":items,"total":total,"truncated":more,"next_offset":offset+len(items) if more else None}
    if name=="get_scene_summary":return scene_summary(doc)
    if name=="list_textures":
        rows=[t for t in scene_textures(doc) if not (p.get("missing_only") and t.get("exists"))]
        limit=p.get("limit",200);offset=p.get("offset",0)
        return {"textures":[{"file":t.get("filename",""),"exists":bool(t.get("exists")),"owner":{"id":handle(t["owner"]),"name":t["owner"].GetName()} if t.get("owner") is not None else None,"node_path":t.get("nodePath",""),"node_space":t.get("nodeSpace","")} for t in rows[offset:offset+limit]],"total":len(rows),"next_offset":offset+limit if offset+limit<len(rows) else None}
    if name=="get_selection":return [meta(o,kind="object") for o in doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_0)]
    if name=="list_layers":return [{**meta(l,par,dep,"layer"),"flags":json_value(l.GetLayerData(doc,True))} for l,par,dep in layers(doc)]
    if name=="list_plugins":
        q=p.get("query","").casefold();out=[]
        for plugin in c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_OBJECT,True):
            if q in plugin.GetName().casefold():out.append({"name":plugin.GetName(),"id":plugin.GetID()})
        return out[:min(p.get("limit",250),1000)]
    if name=="set_selection":
        selected=[obj_only(i) for i in p["ids"]]
        for o in doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_CHILDREN):o.DelBit(c4d.BIT_ACTIVE)
        for o in selected:doc.SetActiveObject(o,c4d.SELECTION_ADD)
        c4d.EventAdd();LAST_UNDO=None;return {"selected":len(selected)}
    if name=="set_document_settings":
        fps=p.get("fps",doc.GetFps()); start=p.get("start",doc.GetMinTime().GetFrame(fps));end=p.get("end",doc.GetMaxTime().GetFrame(fps))
        if start>end:raise ValueError("Start must be <= end")
        def edit():
            rd=doc.GetActiveRenderData()
            if "fps" in p:doc.SetFps(fps)
            if "start" in p:doc.SetMinTime(c4d.BaseTime(start,fps))
            if "end" in p:doc.SetMaxTime(c4d.BaseTime(end,fps))
            if "frame" in p:doc.SetTime(c4d.BaseTime(p["frame"],fps))
            if "width" in p or "height" in p:
                doc.AddUndo(c4d.UNDOTYPE_CHANGE,rd)
                if "width" in p:rd[c4d.RDATA_XRES]=p["width"]
                if "height" in p:rd[c4d.RDATA_YRES]=p["height"]
            if "render_engine" in p:
                doc.AddUndo(c4d.UNDOTYPE_CHANGE,rd);rd[c4d.RDATA_RENDERENGINE]=getattr(c4d,"RDATA_RENDERENGINE_"+p["render_engine"].upper())
            return {"updated":True}
        return change(doc,doc,edit)
    if name=="apply_node_material_graph":
        import maxon
        space={"standard":"net.maxon.nodespace.standard","redshift":"com.redshift3d.redshift4c4d.class.nodespace"}[p["engine"]]
        prefix={"standard":("net.maxon.pattern.node.",),"redshift":("com.redshift3d.redshift4c4d.nodes.core.",)}[p["engine"]]
        configs=p.get("nodes",[]);keys=[n["key"] for n in configs]
        if len(keys)!=len(set(keys)) or any(not n["asset_id"].startswith(prefix) or "osl" in n["asset_id"] for n in configs):raise ValueError("Duplicate key or node type outside the engine's built-in nodes")
        mat=c4d.BaseMaterial(c4d.Mmaterial);mat.SetName(p["name"][:128])
        graph=mat.GetNodeMaterialReference().CreateDefaultGraph(maxon.Id(space))
        if graph.IsNullValue():raise RuntimeError("Graph creation failed")
        def add_graph():
            doc.InsertMaterial(mat);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,mat)
            def add_nodes():
                defaults=graph_nodes(graph);nodes={str(n.GetId()):n for n in defaults}
                # Default nodes have generated IDs, so "standardmaterial" or "output" also works when unique.
                short=[str(n.GetValue("net.maxon.node.attribute.assetid")[0]).split(",")[0].strip("(").split(".")[-1] for n in defaults]
                for n,alias in zip(defaults,short):
                    if short.count(alias)==1:nodes.setdefault(alias,n)
                for cfg in configs:nodes[cfg["key"]]=graph.AddChild(maxon.Id(),maxon.Id(cfg["asset_id"]))
                def pick(key):
                    if key not in nodes:raise ValueError(f"Unknown node {key}; available: {', '.join(nodes)}")
                    return nodes[key]
                for cfg in [*configs,*[{"key":k,"values":v} for k,v in p.get("values",{}).items()]]:
                    for port,value in cfg.get("values",{}).items():set_port(find_port(pick(cfg["key"]),port),value)
                for conn in p.get("connections",[]):
                    find_port(pick(conn["from"]),conn["out"],True).Connect(find_port(pick(conn["to"]),conn["in"]))
            graph_transaction(graph,add_nodes)
            return {"id":handle(mat),"space":space,"nodes":graph_meta(graph)}
        return change(doc,None,add_graph)
    if name=="create_entity":
        parent=obj_only(p["parent"]) if p.get("parent") else None
        entity=new_object(p);material=isinstance(entity,c4d.BaseMaterial)
        entity.SetName(p["name"][:128])
        if not material:set_xform(entity,p)
        def insert():
            if material:doc.InsertMaterial(entity)
            else:doc.InsertObject(entity,parent)
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,entity)
            out=meta(entity,parent,0,"material" if material else "object")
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
        rd=doc.GetActiveRenderData().GetClone();rd.SetName(p["name"][:128])
        def insert_rd():
            doc.InsertRenderData(rd);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,rd);doc.SetActiveRenderData(rd)
            return {"name":rd.GetName()}
        return change(doc,None,insert_rd)
    if name=="create_take":
        td=doc.GetTakeData()
        def add_take():
            take=td.AddTake(p["name"][:128],td.GetCurrentTake(),None)
            if not take:raise RuntimeError("Take creation failed")
            return {"name":take.GetName()}
        return change(doc,None,add_take)
    if name=="create_layer":
        parent=resolve(p["parent"]) if p.get("parent") else None
        if parent is not None and not isinstance(parent,c4d.documents.LayerObject):raise ValueError("Parent must be layer")
        layer=c4d.documents.LayerObject();layer.SetName(p["name"][:128])
        def insert_layer():
            layer.InsertUnder(parent or doc.GetLayerObjectRoot());doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,layer);return meta(layer,parent,0,"layer")
        return change(doc,None,insert_layer)
    if name=="undo":
        if not LAST_UNDO or LAST_UNDO[0]!=doc or LAST_UNDO[1]!=doc.GetDirty(c4d.DIRTYFLAGS_ALL):raise RuntimeError("No verified current bridge undo; use Cinema 4D Undo manually")
        doc.DoUndo();LAST_UNDO=None;c4d.EventAdd();return {"undone":True}
    obj=resolve(p["id"])
    if name=="set_take_override":
        td=doc.GetTakeData()
        matches=[t for t,_,_ in hierarchy(td.GetMainTake().GetDown()) if t.GetName()==p["take_name"]]
        if len(matches)!=1:raise ValueError("Expected a unique non-main take")
        o=obj_only(p["id"]);par={"position":c4d.ID_BASEOBJECT_REL_POSITION,"rotation":c4d.ID_BASEOBJECT_REL_ROTATION,"scale":c4d.ID_BASEOBJECT_REL_SCALE}[p["channel"]]
        did=c4d.DescID(c4d.DescLevel(par,c4d.DTYPE_VECTOR,0));value=vector(p["value"]);old=o.GetParameter(did,c4d.DESCFLAGS_GET_0)
        def override():
            node=matches[0].FindOrAddOverrideParam(td,o,did,value,old)
            if node is None:raise RuntimeError("Override failed")
            node.UpdateSceneNode(td,did);return {"take":matches[0].GetName(),"overridden":p["channel"]}
        return change(doc,o,override)
    if name=="send_modeling_command":
        o=obj_only(p["id"])
        return model_copy(doc,o,p["command"],p.get("name")) if p["command"] in COPY_COMMANDS else model_edit(doc,o,p["command"],p)
    if name=="get_transform":return xform(obj_only(p["id"]))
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
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Only polygon meshes; generators must be converted manually")
        r={"points":obj.GetPointCount(),"polygons":obj.GetPolygonCount()}
        if p.get("include_geometry"):
            limit=min(p.get("limit",10000),100000)
            r["vertices"]=json_value(obj.GetAllPoints()[:limit]);r["faces"]=[[x.a,x.b,x.c,x.d] for x in obj.GetAllPolygons()[:limit]]
            r["truncated"]=r["points"]>limit or r["polygons"]>limit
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
    if name=="get_graph_spaces":return [str(i) for i,_ in obj.GetAllNimbusRefs()]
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
        dtype={"float":c4d.DTYPE_REAL,"integer":c4d.DTYPE_LONG,"bool":c4d.DTYPE_BOOL,"text":c4d.DTYPE_STRING}[p["kind"]]
        bc=c4d.GetCustomDatatypeDefault(dtype);bc[c4d.DESC_NAME]=p["name"][:128]
        return change(doc,obj,lambda:{"parameter":desc_parts(obj.AddUserData(bc))})
    if name=="remove_user_data":
        did=descid(p["parameter"])
        for uid,_ in obj.GetUserDataContainer():
            if desc_parts(uid)==p["parameter"]:return change(doc,obj,lambda:(obj.RemoveUserData(uid),{"removed":True})[1])
        raise ValueError("Unknown user-data parameter")
    if name=="set_mesh":
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Expected editable polygon object")
        vs=[vector(v) for v in p["vertices"]]
        if len(vs)!=obj.GetPointCount():raise ValueError("Point count must match existing topology")
        return change(doc,obj,lambda:(obj.SetAllPoints(vs),obj.Message(c4d.MSG_UPDATE),{"points":len(vs)})[2])
    if name=="set_mesh_selection":
        if not isinstance(obj,c4d.PolygonObject):raise ValueError("Expected editable polygon object")
        sel=getattr(obj,SELECTIONS[p["kind"]])();count={"points":obj.GetPointCount(),"edges":obj.GetPolygonCount()*4,"polygons":obj.GetPolygonCount()}[p["kind"]]
        ix=p["indices"]
        if any(not isinstance(i,int) or not 0<=i<count for i in ix):raise ValueError("Index out of range")
        def select():
            sel.DeselectAll()
            for i in ix:sel.Select(i)
            return {"selected":len(set(ix))}
        return change(doc,obj,select)
    if name=="list_mograph_clones":
        from c4d.modules import mograph
        md=mograph.GeGetMoData(obj)
        if md is None:return {"count":0,"positions":[]}
        mats=md.GetArray(c4d.MODATA_MATRIX) or [];lim=min(p.get("limit",1000),10000)
        return {"count":md.GetCount(),"positions":[json_value(m.off) for m in mats[:lim]],"truncated":len(mats)>lim}
    if name=="set_material_surface":
        if not isinstance(obj,c4d.BaseMaterial) or obj.GetType()!=c4d.Mmaterial or obj.GetAllNimbusRefs():raise ValueError("Expected classic standard material")
        color=vector(p["color"]) if "color" in p else None
        lum=vector(p["luminance"]) if "luminance" in p else None
        for v in (color,lum):
            if v and not all(0<=x<=1 for x in (v.x,v.y,v.z)):raise ValueError("Color components must be 0..1")
        def edit():
            if color is not None:obj[c4d.MATERIAL_USE_COLOR]=True;obj[c4d.MATERIAL_COLOR_COLOR]=color
            if lum is not None:obj[c4d.MATERIAL_LUMINANCE_COLOR]=lum
            if "enable_luminance" in p:obj[c4d.MATERIAL_USE_LUMINANCE]=p["enable_luminance"]
            obj.Message(c4d.MSG_UPDATE);return {"updated":True}
        return change(doc,obj,edit)
    if name=="list_graph_nodes":
        return graph_meta(material_graph(obj,p["space"]),min(p.get("limit",100),1000))
    if name=="set_graph_port":
        import maxon
        graph=material_graph(obj,p["space"]);node=find_node(graph,p["node"])
        port=find_port(node,p["port"])
        def write_port():
            set_port(port,p["value"]);return {"updated":True,"value":graph_value(port.GetPortValue())}
        return change(doc,obj,lambda:graph_transaction(graph,write_port))
    if name=="remove_graph_node":
        if p.get("confirm") is not True:raise ValueError("Explicit confirmation required")
        graph=material_graph(obj,p["space"]);node=find_node(graph,p["node"])
        return change(doc,obj,lambda:graph_transaction(graph,lambda:(node.Remove(),{"removed":True})[1]))
    if name=="apply_xpresso_graph":
        o=obj_only(p["id"]);val=float(p["value"])
        if not math.isfinite(val):raise ValueError("Expected finite number")
        def apply():
            tag=c4d.BaseTag(c4d.Texpresso);tag.SetName(p["name"][:128]);o.InsertTag(tag);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,tag)
            master=tag.GetNodeMaster();root=master.GetRoot()
            a=master.CreateNode(root,c4d.ID_OPERATOR_CONST,x=100,y=100);a[c4d.GV_CONST_VALUE]=val
            b=master.CreateNode(root,c4d.ID_OPERATOR_RESULT,x=260,y=100)
            if not a.GetOutPort(0).Connect(b.GetInPort(0)):raise RuntimeError("Could not connect XPresso operators")
            return {"id":handle(tag),"nodes":2}
        return change(doc,o,apply)
    if name=="remove_entity":
        if p.get("confirm") is not True:raise ValueError("Confirm the removal explicitly")
        if not isinstance(obj,(c4d.BaseObject,c4d.BaseTag,c4d.BaseMaterial,c4d.documents.LayerObject)):raise ValueError("Unsupported entity type")
        def remove():
            doc.AddUndo(c4d.UNDOTYPE_DELETEOBJ,obj);obj.Remove();HANDLE_MAP.pop(p["id"],None);return {"removed":True}
        return change(doc,None,remove)
    if name=="set_transform":return change(doc,obj,lambda:(set_xform(obj_only(p["id"]),p),xform(obj))[1])
    if name=="set_parameters":
        def edit():
            if "name" in p:obj.SetName(p["name"][:128])
            values=set_values(obj,p.get("values",{}))
            return {**meta(obj),"values":values}
        return change(doc,obj,edit)
    if name=="clone_entity":
        o=obj_only(p["id"]);clone=o.GetClone();clone.SetName(p["name"][:128])
        def insert_clone():
            doc.InsertObject(clone,o.GetUp(),o);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,clone);return meta(clone,o.GetUp(),0,"object")
        return change(doc,None,insert_clone)
    if name=="move_in_hierarchy":
        o=obj_only(p["id"]);parent=obj_only(p["parent"]) if p.get("parent") else None
        check=parent
        while check:
            if check==o:raise ValueError("Cannot create cyclic hierarchy")
            check=check.GetUp()
        mat=o.GetMg()
        def move():
            o.Remove();doc.InsertObject(o,parent);o.SetMg(mat);return meta(o,parent,0,"object")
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
    global HTTP,TOKEN,WRITE,INSTANCE,STARTED,LAST_UNDO,PYTHON_ENABLED,PYTHON_UNTIL
    if HTTP:return True
    STARTED=time.monotonic()
    PYTHON_ENABLED=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
    with PYTHON_LOCK:PYTHON_JOBS.clear()
    TOKEN=secrets.token_urlsafe(32);WRITE=False;INSTANCE=uuid.uuid4().hex;HANDLE_MAP.clear();HANDLE_INDEX.clear();LAST_UNDO=None
    with LEDGER_LOCK:LEDGER.clear()
    with CLIENTS_LOCK:CLIENTS.clear()
    try:
        HTTP=BridgeServer(("127.0.0.1",PORT),Request)
        connection_file()
        threading.Thread(target=HTTP.serve_forever,name="MooshMCP",daemon=True).start()
        activity("bridge","started")
        print("[Moosh MCP] local server started in read-only mode.")
        return True
    except Exception as e:
        if HTTP:HTTP.server_close()
        HTTP=None;TOKEN=None
        print("[Moosh MCP] failed:",e);return False

def stop():
    global HTTP,TOKEN,WRITE,LAST_UNDO,PYTHON_ENABLED,PYTHON_UNTIL
    WRITE=False;LAST_UNDO=None;TOKEN=None;PYTHON_ENABLED=False;PYTHON_UNTIL=0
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
            self.doc.GetActiveRenderData()[c4d.RDATA_RENDERENGINE]=getattr(c4d,"RDATA_RENDERENGINE_"+engine)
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

class Timer(c4d.plugins.MessageData):
    refreshed=0.0
    def GetTimer(self):return 100
    def CoreMessage(self,mid,bc):
        global TEST_RENDER
        if mid not in (c4d.MSG_TIMER,TIMER_ID):return True
        if time.monotonic()-self.refreshed>=1.0:
            self.refreshed=time.monotonic()
            for jid in list(RENDER_JOBS):
                try:refresh_render(jid)
                except Exception as exc:RENDER_JOBS[jid]["message"]=str(exc)[:200]
        if TEST_RENDER and not TEST_RENDER.step():TEST_RENDER=None
        if HTTP:drain()
        return True

class Start(c4d.plugins.CommandData):
    def Execute(self,doc):return start()
class Stop(c4d.plugins.CommandData):
    def Execute(self,doc):return stop()
def set_write(on):
    """Turning edits on always asks the person at the computer."""
    global WRITE
    if on and not WRITE:WRITE=bool(c4d.gui.QuestionDialog("Allow the authenticated local MCP client to edit this Cinema 4D session? Changes can affect active projects. You can disable this at any time."))
    elif not on:WRITE=False
    print("[Moosh MCP] write access",WRITE)
    return WRITE
def set_python(on):
    global PYTHON_ENABLED,PYTHON_UNTIL
    if on and not PYTHON_ENABLED:
        PYTHON_ENABLED=bool(c4d.gui.QuestionDialog("Enable FULL Python Console until Cinema 4D closes? Any authenticated local MCP client can execute Python as Cinema 4D, read/write files accessible to your account, and run application commands. Only enable for a trusted client. Stop the bridge or toggle Full Python Console again to disable."))
    elif not on:PYTHON_ENABLED=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
    print("[Moosh MCP] Full Python Console",PYTHON_ENABLED)
    return PYTHON_ENABLED
class ToggleWrite(c4d.plugins.CommandData):
    def Execute(self,doc):
        if not HTTP:return False
        set_write(not WRITE);return True
class TogglePython(c4d.plugins.CommandData):
    def Execute(self,doc):
        if not HTTP:return False
        set_python(not PYTHON_ENABLED);return True

# ---- Panel ----
def clock(seconds):
    seconds=int(seconds);return f"{seconds//3600}:{seconds//60%60:02d}:{seconds%60:02d}"
def bar(fraction):
    if fraction is None:return "[..........]"
    n=int(round(fraction*10));return "["+"#"*n+"."*(10-n)+f"] {int(fraction*100)}%"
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
    log=[f"{a['time']}  {a['state']:<9} {a['seconds']:>6.2f}s  {a['name']}"+(f"  {a['detail']}" if a["detail"] else "") for a in list(ACTIVITY)[::-1][:100]]
    return status,"\n".join(clients) or "No client connected","\n".join(rows[::-1]) or "No jobs yet","\n".join(log) or "No activity yet"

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
                UPDATE.update(state="updated",text=f"Updated to {done['to']}. Restart Cinema 4D and reconnect the MCP client.")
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

class Panel(c4d.gui.GeDialog):
    STATUS,TOGGLE,ACCESS,CLIENTS_BOX,JOBS_BOX,LOG_BOX,STOP_RENDER,PREVIEWS,UPDATE_TEXT,UPDATE_BUTTON,UPDATE_DAILY=range(1001,1012)
    LEVELS=("Read only","Edit scene","Edit scene + full Python")
    def CreateLayout(self):
        self.SetTitle("Moosh MCP")
        self.shown={}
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
        style=c4d.DR_MULTILINE_READONLY|c4d.DR_MULTILINE_MONOSPACED
        for box,title,height in ((self.CLIENTS_BOX,"Connected clients",36),(self.JOBS_BOX,"Jobs",80),(self.LOG_BOX,"Activity",120)):
            self.AddStaticText(0,fit,name=title)
            self.AddMultiLineEditText(box,fit|(c4d.BFV_SCALEFIT if box==self.LOG_BOX else c4d.BFV_FIT),460,height,style)
        self.GroupBegin(0,fit,3,1)
        self.AddStaticText(self.UPDATE_TEXT,fit,name="")
        self.AddCheckbox(self.UPDATE_DAILY,left,130,0,"Check daily")
        self.AddButton(self.UPDATE_BUTTON,left,150,name="Check for updates")
        self.GroupEnd()
        self.GroupEnd()
        return True
    def InitValues(self):
        self.SetBool(self.UPDATE_DAILY,update_settings()["daily"])
        self.refresh();self.SetTimer(500);return True
    def Timer(self,msg):
        self.refresh()
        if update_due():start_update()
        elif UPDATE["state"]=="idle":UPDATE["text"]=f"Version {VERSION}"
    def show(self,key,value,apply):
        """Touch a gadget only when it changes, so scrolling and open menus survive the timer."""
        if self.shown.get(key)!=value:self.shown[key]=value;apply(value)
    def refresh(self):
        for box,text in zip((self.STATUS,self.CLIENTS_BOX,self.JOBS_BOX,self.LOG_BOX),panel_texts()):
            self.show(box,text,lambda v,b=box:self.SetString(b,v))
        self.show(self.TOGGLE,"Stop" if HTTP else "Start",lambda v:self.SetString(self.TOGGLE,v))
        self.show(self.ACCESS,2 if PYTHON_ENABLED else int(WRITE),lambda v:self.SetInt32(self.ACCESS,v))
        self.show(self.UPDATE_TEXT,UPDATE["text"],lambda v:self.SetString(self.UPDATE_TEXT,v))
        self.show(self.UPDATE_BUTTON,"Update..." if UPDATE["state"]=="available" else "Check for updates",lambda v:self.SetString(self.UPDATE_BUTTON,v))
        self.show("update enabled",UPDATE["state"] not in ("checking","updating","updated"),lambda v:self.Enable(self.UPDATE_BUTTON,v))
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
            elif mid==self.STOP_RENDER and self.running_render():stop_owned_render(self.running_render())
            elif mid==self.UPDATE_DAILY:update_settings(daily=bool(self.GetBool(self.UPDATE_DAILY)))
            elif mid==self.UPDATE_BUTTON:
                info=UPDATE["info"]
                if UPDATE["state"]!="available":start_update()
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
                call("apply_xpresso_graph",{"id":cube["id"],"name":"TEST XPresso","value":2})
            gm=call("apply_node_material_graph",{"name":"TEST Nodes","engine":"standard","nodes":[{"key":"extra","asset_id":"net.maxon.pattern.node.effect.blend"}]})
            if gm:
                call("list_graph_nodes",{"id":gm["id"],"space":gm["space"]})
                extra=[n for n in gm["nodes"] if n["asset_id"]=="net.maxon.pattern.node.effect.blend"]
                if extra:call("remove_graph_node",{"id":gm["id"],"space":gm["space"],"node":extra[0]["path"],"confirm":True})
            # Every advertised kind must exist, so a wrong constant cannot go unnoticed.
            for kind in KINDS:
                made=call("create_entity",{"kind":kind,"name":"TEST "+kind,**({"points":[[0,0,0],[0,100,0],[50,150,0]],"closed":True} if kind=="spline" else {})})
                results[-1]["kind"]=kind
                if made:call("remove_entity",{"id":made["id"],"confirm":True})
            def expect(label,ok,detail=None):results.append({"tool":label,"ok":bool(ok),**({} if ok else {"detail":json_value(detail)})})
            def refuse(label,name,args,words):
                try:dispatch(name,args);expect(label,False,"was accepted")
                except Exception as ex:expect(label,words in str(ex),str(ex))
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
                    found=call("inspect_material",{"id":rs["id"]})
                    if found:
                        ports=[p for g in found["graphs"] for n in g["nodes"] for p in n["inputs"]]
                        expect("redshift value read back",any(p["port"].endswith("refl_roughness") and isinstance(p.get("value"),float) and abs(p["value"]-0.33)<1e-4 for p in ports),ports)
                        expect("redshift wire read back",any(p["port"].endswith("base_color") and p.get("from") for p in ports),ports)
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
            call("get_render_status",{})
            call("run_batch",{"calls":[{"name":"get_document_settings","arguments":{}},{"name":"get_selection","arguments":{}}]})
        except Exception as ex:
            import traceback
            results.append({"tool":"self-test aborted","ok":False,"error":f"{type(ex).__name__}: {ex}","trace":traceback.format_exc()[-800:]})
        finally:
            WRITE=False;LAST_UNDO=None;HANDLE_MAP.clear();HANDLE_INDEX.clear()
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
    if mid in (c4d.C4DPL_END,c4d.C4DPL_ENDACTIVITY,c4d.C4DPL_RELOADPYTHONPLUGINS):
        if PANEL is not None and PANEL.IsOpen():PANEL.Close()
        if HTTP:stop()
    return True

if __name__=="__main__":
    c4d.plugins.RegisterMessagePlugin(TIMER_ID,"Moosh MCP Timer",0,Timer())
    # The panel comes last: on "Reload Python Plugins" Cinema 4D refuses IDs it did not know at launch.
    for pid,name,command,icon_file in [(START_ID,"Moosh MCP: Start (Read Only)",Start(),"start.png"),(STOP_ID,"Moosh MCP: Stop",Stop(),"stop.png"),(WRITE_ID,"Moosh MCP: Toggle Write Access",ToggleWrite(),"write.png"),(TEST_ID,"Moosh MCP: Self Test (Temporary Scene)",SelfTest(),"test.png"),(PYTHON_ID,"Moosh MCP: Toggle Full Python Console",TogglePython(),"console.png"),(PANEL_ID,"Moosh MCP: Panel",PanelCommand(),"start.png")]:
        icon=c4d.bitmaps.BaseBitmap()
        if icon.InitWith(str(Path(__file__).parent/"res"/icon_file))[0]!=c4d.IMAGERESULT_OK:icon=None
        try:c4d.plugins.RegisterCommandPlugin(pid,name,0,icon,"Local authenticated MCP bridge",command)
        except TypeError:print(f"[Moosh MCP] restart Cinema 4D to add '{name}'.")
    print(f"[Moosh MCP] {VERSION} installed. Open Extensions > Moosh MCP: Panel.")
