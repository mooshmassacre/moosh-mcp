"""Independent Cinema 4D Python SDK bridge. Local, opt-in, no native modifications."""
import c4d
import json, os, time, uuid, queue, threading, secrets, hmac, math
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION="0.5.1"
PORT=5577
# Private development IDs; obtain registered Plugin IDs before public distribution.
TIMER_ID=1069781
START_ID=1069782
STOP_ID=1069783
WRITE_ID=1069784
TEST_ID=1069785
PYTHON_ID=1069786
STATE_DIR=Path.home()/".moosh-c4d-mcp"
STATE_FILE=STATE_DIR/"connection.json"
CATALOG=json.loads((Path(__file__).parent/"tools.json").read_text())
TOOLS={t["name"]:t for t in CATALOG}
JOBS=queue.Queue(maxsize=16)
INSTANCE=uuid.uuid4().hex
STARTED=time.monotonic()
HANDLE_MAP={}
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

def python_enabled():
    return PYTHON_ENABLED

def python_status(job_id):
    with PYTHON_LOCK:
        j=PYTHON_JOBS.get(job_id)
        if j is None:raise ValueError("Unknown Python job")
        return dict(j)

def enqueue_python(code):
    if not python_enabled():raise PermissionError("Full Python Console is disabled. Enable explicitly in Cinema 4D.")
    if not isinstance(code,str) or not 0<len(code)<=100000:raise ValueError("Code must be 1–100000 characters")
    compile(code,"<Moosh MCP Console>","exec")
    with PYTHON_LOCK:
        if any(j["state"] in ("pending","running") for j in PYTHON_JOBS.values()):raise RuntimeError("A Python console job is already active")
        while len(PYTHON_JOBS)>=20:PYTHON_JOBS.pop(next(iter(PYTHON_JOBS)))
        jid=uuid.uuid4().hex
        PYTHON_JOBS[jid]={"job_id":jid,"state":"pending"}
    PYTHON_QUEUE.put_nowait((jid,code))
    return {"job_id":jid,"state":"pending","instruction":"Poll get_python_status; do not submit a duplicate"}

def run_python_job(jid,code):
    import contextlib, io, traceback, maxon
    if not python_enabled():
        with PYTHON_LOCK:PYTHON_JOBS[jid].update(state="cancelled",error="Full console disabled before execution")
        return
    with PYTHON_LOCK:PYTHON_JOBS[jid].update(state="running")
    class Buffer(io.TextIOBase):
        def __init__(self):self.chunks=[];self.size=0;self.truncated=False
        def write(self,text):
            n=len(text);left=max(0,65536-self.size)
            if left:self.chunks.append(text[:left]);self.size+=min(left,n)
            if n>left:self.truncated=True
            return n
        def getvalue(self):return "".join(self.chunks)+("\n[truncated]" if self.truncated else "")
    out,err=Buffer(),Buffer()
    ns=PYTHON_NAMESPACE
    ns.update({"__name__":"__moosh_c4d_console__","c4d":c4d,"maxon":maxon,"doc":active(),"op":active().GetActiveObject()})
    ns.pop("result",None)
    payload={}
    try:
        with contextlib.redirect_stdout(out),contextlib.redirect_stderr(err):
            exec(compile(code,"<Moosh MCP Console>","exec"),ns,ns)
        value=ns.get("result")
        try:
            v=json_value(value);serialized=json.dumps(v,ensure_ascii=False,allow_nan=False)
            payload["result"]=v if len(serialized)<65536 else {"truncated":True,"representation":serialized[:65536]}
        except Exception:payload["result"]=str(value)[:65536]
        payload["state"]="finished"
    except BaseException:
        payload.update(state="error",error=traceback.format_exc()[-65536:])
    payload["stdout"]=out.getvalue();payload["stderr"]=err.getvalue()
    with PYTHON_LOCK:PYTHON_JOBS[jid].update(payload)
    c4d.EventAdd()

def ensure_state_dir():
    STATE_DIR.mkdir(mode=0o700,exist_ok=True)
    if STATE_DIR.is_symlink() or STATE_DIR.stat().st_uid != os.getuid():
        raise RuntimeError("Connection directory is not a private user directory")
    os.chmod(STATE_DIR,0o700)

def connection_file():
    ensure_state_dir()
    temp=STATE_DIR/(f"connection.{uuid.uuid4().hex}.tmp")
    fd=os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
    with os.fdopen(fd,"w") as f:
        json.dump({"host":"127.0.0.1","port":PORT,"token":TOKEN,"session":INSTANCE},f)
    os.replace(temp,STATE_FILE)

def json_value(v):
    if isinstance(v,c4d.Vector): return [v.x,v.y,v.z]
    if isinstance(v,c4d.BaseTime): return {"seconds":v.Get()}
    if isinstance(v,c4d.BaseList2D): return {"name":v.GetName(),"type":v.GetType()}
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
    for obj in siblings(node):
        yield obj,parent,depth
        yield from hierarchy(obj.GetDown(),obj,depth+1)

def docs(): return list(siblings(c4d.documents.GetFirstDocument()))
def active():
    doc=c4d.documents.GetActiveDocument()
    if doc is None: raise RuntimeError("No active document")
    return doc

def handle(obj):
    if obj is None:return None
    for key,old in list(HANDLE_MAP.items()):
        try:
            if old==obj:return key
        except ReferenceError:HANDLE_MAP.pop(key,None)
    if len(HANDLE_MAP)>=30000:raise RuntimeError("Handle limit reached; restart bridge")
    key=uuid.uuid4().hex
    HANDLE_MAP[key]=obj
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
    return {"id":handle(obj),"name":obj.GetName(),"type_id":obj.GetType(),"kind":kind,"parent":handle(parent),"depth":depth}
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
    c4d.StopAllThreads()
    doc.StartUndo()
    try:
        if obj is not None:doc.AddUndo(c4d.UNDOTYPE_CHANGE,obj)
        r=fn()
    finally:doc.EndUndo()
    c4d.EventAdd()
    LAST_UNDO=(doc,doc.GetDirty(c4d.DIRTYFLAGS_ALL))
    return r

def scene_path(value,existing=False):
    path=Path(value).expanduser()
    if not path.is_absolute() or path.suffix.lower()!=".c4d":raise ValueError("Expected absolute local .c4d path")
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
def queue_status(job_id=None):
    b=render_queue()
    states={getattr(c4d,k,-999):k[3:].lower() for k in ("RM_PROGRESS","RM_FINISHED","RM_STOPPED","RM_ERROR","RM_ERROR2","RM_PAUSED","RM_QUEUE","RM_NONE")}
    result={"queue_running":b.IsRendering(),"queue_entries":b.GetElementCount(),"jobs":[]}
    for jid,j in list(RENDER_JOBS.items()):
        if job_id and jid!=job_id:continue
        pos=next((i for i in range(b.GetElementCount()) if os.path.realpath(b.GetElement(i))==os.path.realpath(j["snapshot"])),None)
        state=states.get(b.GetElementStatus(pos),"unknown") if pos is not None else "removed"
        files=[str(p) for p in Path(j["directory"]).glob("frame*.png") if p.is_file() and p.stat().st_size>0]
        result["jobs"].append({**j,"job_id":jid,"state":state,"files":sorted(files)})
    if job_id and not result["jobs"]:raise ValueError("Unknown bridge-owned job")
    return result
def begin_render(doc,p,mode):
    b=render_queue()
    if b.IsRendering() or b.GetElementCount()!=0:raise RuntimeError("Render Queue is occupied. No existing jobs were changed.")
    root=Path(p["directory"]).expanduser()
    if not root.is_absolute() or not root.is_dir():raise ValueError("An existing absolute output directory is required")
    jid=uuid.uuid4().hex;folder=root.resolve()/("MooshMCP-"+jid[:12]);folder.mkdir(mode=0o700)
    scene=folder/"snapshot.c4d"
    snap=doc.GetClone()
    if snap is None:raise RuntimeError("Snapshot clone failed")
    rd=snap.GetActiveRenderData();fps=snap.GetFps();frame=p.get("frame",snap.GetTime().GetFrame(fps))
    if mode=="start_queued_render":
        start,end=p["start"],p["end"]
        if start>end or end-start>10000:raise ValueError("Invalid or oversized frame range")
        rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_MANUAL
        rd[c4d.RDATA_FRAMEFROM]=c4d.BaseTime(start,fps);rd[c4d.RDATA_FRAMETO]=c4d.BaseTime(end,fps)
    else:
        snap.SetTime(c4d.BaseTime(frame,fps))
        rd[c4d.RDATA_FRAMESEQUENCE]=c4d.RDATA_FRAMESEQUENCE_CURRENTFRAME
    if mode in ("render_preview_image","capture_viewport"):
        rd[c4d.RDATA_RENDERENGINE]=c4d.RDATA_RENDERENGINE_STANDARD if mode=="render_preview_image" else c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE
        rd[c4d.RDATA_XRES]=min(p.get("width",512),1024);rd[c4d.RDATA_YRES]=min(p.get("height",512),1024)
    else:
        if "width" in p:rd[c4d.RDATA_XRES]=p["width"]
        if "height" in p:rd[c4d.RDATA_YRES]=p["height"]
    rd[c4d.RDATA_SAVEIMAGE]=True;rd[c4d.RDATA_PATH]=str(folder/"frame")
    rd[c4d.RDATA_FORMAT]=c4d.FILTER_PNG;rd[c4d.RDATA_MULTIPASS_ENABLE]=False
    if not c4d.documents.SaveDocument(snap,str(scene),c4d.SAVEDOCUMENTFLAGS_DONTADDTORECENTLIST,c4d.FORMAT_C4DEXPORT):raise RuntimeError("Snapshot save failed")
    if not b.AddFile(str(scene),0):raise RuntimeError("Queue rejected snapshot")
    RENDER_JOBS[jid]={"snapshot":str(scene),"directory":str(folder),"mode":mode}
    b.SetUseNet(0,False);b.EnableElement(0,True);b.SetRendering(c4d.BR_START)
    return {**RENDER_JOBS[jid],"job_id":jid,"state":"submitted"}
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
            out.append({"name":n,"result":dispatch(n,call["arguments"])})
        return out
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
        b=render_queue()
        if b.GetElementCount()!=1 or os.path.realpath(b.GetElement(0))!=os.path.realpath(job["snapshot"]):raise RuntimeError("Other or modified queue entries; refuse to change")
        if name=="stop_render":
            if b.IsRendering():b.SetRendering(c4d.BR_STOP)
            return {"stop_requested":True,"job_id":p["job_id"]}
        if b.IsRendering():raise RuntimeError("Stop the owned job before removing it")
        if not b.DelFile(job["snapshot"]):raise RuntimeError("Queue removal failed")
        return {"removed_from_queue":True,"files_preserved":True}
    if name=="call_command":
        if isinstance(p["command"],int):
            cmd=p["command"]
            if not c4d.IsCommandEnabled(cmd):raise ValueError("C4D command is unavailable")
            return {"command_id":cmd,"executed":bool(c4d.CallCommand(cmd))}
        mode=c4d.OVERVIEW_COMPLETE if p["command"]=="frame_all" else c4d.OVERVIEW_AKTU
        c4d.documents.FrameScene(doc,mode)
        return {"framed":p["command"]}
    if name=="save_document":
        return save_copy(doc,scene_path(p["path"]))
    if name=="merge_scene_file":
        if p.get("trusted") is not True:raise ValueError("Only trusted user-approved files")
        path=scene_path(p["path"],True)
        def merge():
            flags=c4d.SCENEFILTER_OBJECTS|c4d.SCENEFILTER_MATERIALS|c4d.SCENEFILTER_MERGESCENE
            if hasattr(c4d,"SCENEFILTER_NOUNDO"):flags &= ~c4d.SCENEFILTER_NOUNDO
            if not c4d.documents.MergeDocument(doc,str(path),flags,None):raise RuntimeError("Merge failed")
            return {"merged":True}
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
        fps=doc.GetFps();rd=doc.GetActiveRenderData();return {"name":doc.GetDocumentName(),"fps":fps,"frame":doc.GetTime().GetFrame(fps),"start":doc.GetMinTime().GetFrame(fps),"end":doc.GetMaxTime().GetFrame(fps),"width":rd[c4d.RDATA_XRES],"height":rd[c4d.RDATA_YRES]}
    if name=="list_entities":
        items=[];kind=p.get("kind","all");limit=min(p.get("limit",1000),10000)
        for o,par,dep in hierarchy(doc.GetFirstObject()):
            if kind in ("all","objects"):items.append(meta(o,par,dep,"object"))
            if kind in ("all","tags"):
                for tag in o.GetTags():items.append(meta(tag,o,dep+1,"tag"))
            if len(items)>=limit:break
        if kind in ("all","materials") and len(items)<limit:
            for m in doc.GetMaterials():items.append(meta(m,None,0,"material"))
        if kind in ("all","layers") and len(items)<limit:
            for l,par,dep in layers(doc):items.append(meta(l,par,dep,"layer"))
        return {"entities":items[:limit],"truncated":len(items)>=limit}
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
            return {"updated":True}
        return change(doc,doc,edit)
    if name=="apply_node_material_graph":
        import maxon
        space={"standard":"net.maxon.nodespace.standard","redshift":"com.redshift3d.redshift4c4d.class.nodespace"}[p["engine"]]
        allowed={"standard":{"net.maxon.pattern.node.generator.image","net.maxon.pattern.node.effect.blend"},"redshift":{"com.redshift3d.redshift4c4d.nodes.core.texturesampler","com.redshift3d.redshift4c4d.nodes.core.rscolormix"}}[p["engine"]]
        configs=p.get("nodes",[]);keys=[n["key"] for n in configs]
        if len(keys)!=len(set(keys)) or any(n["asset_id"] not in allowed for n in configs):raise ValueError("Duplicate key or non-allowlisted node type")
        mat=c4d.BaseMaterial(c4d.Mmaterial);mat.SetName(p["name"][:128])
        graph=mat.GetNodeMaterialReference().CreateDefaultGraph(maxon.Id(space))
        if graph.IsNullValue():raise RuntimeError("Graph creation failed")
        def add_graph():
            doc.InsertMaterial(mat);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,mat)
            def add_nodes():
                nodes={str(n.GetId()):n for n in graph_nodes(graph)}
                for cfg in configs:nodes[cfg["key"]]=graph.AddChild(maxon.Id(),maxon.Id(cfg["asset_id"]))
                for conn in p.get("connections",[]):
                    src=nodes[conn["from"]].GetOutputs().FindChild(conn["out"])
                    dst=nodes[conn["to"]].GetInputs().FindChild(conn["in"])
                    if not src.IsValid() or not dst.IsValid():raise ValueError("Invalid node port")
                    src.Connect(dst)
            graph_transaction(graph,add_nodes)
            return {"id":handle(mat),"space":space,"nodes":graph_meta(graph)}
        return change(doc,None,add_graph)
    if name=="create_entity":
        kind=p["kind"];parent=obj_only(p["parent"]) if p.get("parent") else None
        ty={"cube":c4d.Ocube,"sphere":c4d.Osphere,"plane":c4d.Oplane,"cylinder":c4d.Ocylinder,"cone":c4d.Ocone,"torus":c4d.Otorus,"capsule":c4d.Ocapsule,"null":c4d.Onull,"camera":c4d.Ocamera,"light":c4d.Olight}
        entity=c4d.BaseMaterial(c4d.Mmaterial) if kind=="material" else c4d.BaseObject(ty[kind])
        entity.SetName(p["name"][:128])
        if kind!="material":set_xform(entity,p)
        def insert():
            if kind=="material":doc.InsertMaterial(entity)
            else:doc.InsertObject(entity,parent)
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,entity)
            return meta(entity,parent,0,kind)
        return change(doc,None,insert)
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
        o=obj_only(p["id"]);clone=o.GetClone()
        clone.SetName(p["name"][:128]);dummy=c4d.documents.BaseDocument();dummy.InsertObject(clone)
        result=c4d.utils.SendModelingCommand(command=c4d.MCOMMAND_MAKEEDITABLE,list=[clone],mode=c4d.MODELINGCOMMANDMODE_ALL,bc=c4d.BaseContainer(),doc=dummy)
        if not isinstance(result,list) or not result:raise RuntimeError("No editable result")
        copies=[r.GetClone() for r in result]
        def insert():
            for item in copies:doc.InsertObject(item);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,item)
            return [meta(item,kind="object") for item in copies]
        return change(doc,None,insert)
    if name=="get_transform":return xform(obj_only(p["id"]))
    if name=="get_entity_description":
        entries=[]
        for bc,did,_ in obj.GetDescription(c4d.DESCFLAGS_DESC_0):
            entries.append({"id":desc_parts(did),"name":bc.GetString(c4d.DESC_NAME)})
            if len(entries)>=p.get("limit",250):break
        return {"entity":meta(obj),"parameters":entries}
    if name=="get_parameters":
        out=[]
        for i in p["parameters"][:250]:
            try:out.append({"id":i,"value":json_value(obj.GetParameter(descid(i),c4d.DESCFLAGS_GET_0))})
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
        track=obj.GetCTracks()[p["track_index"]];curve=track.GetCurve();return [{"frame":curve.GetKey(i).GetTime().GetFrame(doc.GetFps()),"value":curve.GetKey(i).GetValue()} for i in range(min(curve.GetKeyCount(),10000))]
    if name=="get_shader_tree":
        if not isinstance(obj,c4d.BaseMaterial):raise ValueError("Expected material")
        return [meta(s,par,dep,"shader") for s,par,dep in hierarchy(obj.GetFirstShader())]
    if name=="get_graph_spaces":return [str(i) for i,_ in obj.GetAllNimbusRefs()]
    if name=="set_keyframe":
        o=obj_only(p["id"])
        group,axis=p["channel"].split(".")
        g={"position":c4d.ID_BASEOBJECT_REL_POSITION,"rotation":c4d.ID_BASEOBJECT_REL_ROTATION,"scale":c4d.ID_BASEOBJECT_REL_SCALE}[group]
        a={"x":c4d.VECTOR_X,"y":c4d.VECTOR_Y,"z":c4d.VECTOR_Z}[axis]
        did=c4d.DescID(c4d.DescLevel(g,c4d.DTYPE_VECTOR,0),c4d.DescLevel(a,c4d.DTYPE_REAL,0))
        value=float(p["value"])
        if not math.isfinite(value):raise ValueError("Nonfinite key")
        tm=c4d.BaseTime(p["frame"],doc.GetFps())
        def add_key():
            track=o.FindCTrack(did)
            if not track:
                track=c4d.CTrack(o,did);o.InsertTrackSorted(track);doc.AddUndo(c4d.UNDOTYPE_NEWOBJ,track)
            else:doc.AddUndo(c4d.UNDOTYPE_CHANGE,track)
            curve=track.GetCurve();key=curve.AddKey(tm)["key"];key.SetValue(curve,value)
            return {"channel":p["channel"],"frame":p["frame"],"value":value}
        return change(doc,o,add_key)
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
        pts=p["kind"]=="points";sel=obj.GetPointS() if pts else obj.GetPolygonS();count=obj.GetPointCount() if pts else obj.GetPolygonCount()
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
        port=node.GetInputs().FindChild(p["port"])
        if not port.IsValid():raise ValueError("Invalid input port")
        value=p["value"]
        if isinstance(value,list):
            v=vector(value);value=maxon.Color(v.x,v.y,v.z)
        elif not isinstance(value,(bool,int,float)) or not math.isfinite(value):raise ValueError("Expected finite primitive or RGB")
        def set_port():
            port.SetPortValue(value);return {"updated":True}
        return change(doc,obj,lambda:graph_transaction(graph,set_port))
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
        # Numeric primitive dimensions/segments only, not arbitrary data or script strings.
        allowed={getattr(c4d,k,None) for k in ("PRIM_CUBE_LEN","PRIM_CUBE_SUBX","PRIM_CUBE_SUBY","PRIM_CUBE_SUBZ","PRIM_SPHERE_RAD","PRIM_SPHERE_SUB","PRIM_PLANE_WIDTH","PRIM_PLANE_HEIGHT","PRIM_CYLINDER_RADIUS","PRIM_CYLINDER_HEIGHT","PRIM_CONE_TRAD","PRIM_CONE_BRAD","PRIM_CONE_HEIGHT","PRIM_TORUS_OUTERRAD","PRIM_TORUS_INNERRAD")}
        entries=[]
        for k,v in p.get("values",{}).items():
            i=int(k)
            if i not in allowed:raise ValueError("Parameter ID not in safe primitive allowlist")
            old=obj.GetParameter(descid(i),c4d.DESCFLAGS_GET_0)
            if isinstance(old,c4d.Vector):v=vector(v)
            elif not isinstance(v,(int,float)) or not math.isfinite(v):raise ValueError("Expected finite number")
            entries.append((i,v))
        def edit():
            if "name" in p:obj.SetName(p["name"][:128])
            for i,v in entries:
                if not obj.SetParameter(descid(i),v,c4d.DESCFLAGS_SET_0):raise ValueError(f"Parameter {i} rejected")
            return meta(obj)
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
            if n<=0 or n>256*1024:raise ValueError("Invalid request length")
            raw=json.loads(self.rfile.read(n))
            if set(raw)!={"name","arguments"} or not isinstance(raw["arguments"],dict):raise ValueError("Malformed request")
            if raw["name"]=="get_python_status":
                try:return self.reply(200,{"ok":True,"result":python_status(raw["arguments"]["job_id"])})
                except Exception as exc:return self.reply(200,{"ok":False,"error":str(exc)})
            job={"name":raw["name"],"args":raw["arguments"],"result":queue.Queue(maxsize=1),"deadline":time.monotonic()+8,"cancelled":threading.Event()}
            JOBS.put_nowait(job)
            try:result=job["result"].get(timeout=8)
            except queue.Empty:
                job["cancelled"].set();return self.reply(504,{"error":"Main thread busy; do not retry edits automatically"})
            self.reply(200,result)
        except Exception as e:self.reply(400,{"error":str(e)})

class BridgeServer(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True

def start():
    global HTTP,TOKEN,WRITE,INSTANCE,LAST_UNDO,PYTHON_ENABLED,PYTHON_UNTIL
    if HTTP:return True
    PYTHON_ENABLED=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
    with PYTHON_LOCK:PYTHON_JOBS.clear()
    TOKEN=secrets.token_urlsafe(32);WRITE=False;INSTANCE=uuid.uuid4().hex;HANDLE_MAP.clear();LAST_UNDO=None
    try:
        HTTP=BridgeServer(("127.0.0.1",PORT),Request)
        connection_file()
        threading.Thread(target=HTTP.serve_forever,name="MooshMCP",daemon=True).start()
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
    if HTTP:
        HTTP.shutdown();HTTP.server_close();HTTP=None
    while True:
        try:job=JOBS.get_nowait();job["cancelled"].set()
        except queue.Empty:break
    try:STATE_FILE.unlink()
    except FileNotFoundError:pass
    print("[Moosh MCP] stopped.")
    return True

class Timer(c4d.plugins.MessageData):
    def GetTimer(self):return 100
    def CoreMessage(self,mid,bc):
        global TEST_RENDER
        if mid!=c4d.MSG_TIMER:return True
        if TEST_RENDER:
            try:
                r=queue_status(TEST_RENDER)
                j=r["jobs"][0]
                if not r["queue_running"] and j["state"] in ("finished","error","error2","stopped","removed"):
                    (STATE_DIR/"self-test-render.json").write_text(json.dumps(j,indent=2))
                    if j["state"]!="removed" and r["queue_entries"]==1:
                        render_queue().DelFile(j["snapshot"])
                    TEST_RENDER=None
            except Exception as exc: print("[Moosh MCP] render self-test status",exc);TEST_RENDER=None
        if not HTTP:return True
        try:
            jid,code=PYTHON_QUEUE.get_nowait();run_python_job(jid,code);return True
        except queue.Empty:pass
        try:job=JOBS.get_nowait()
        except queue.Empty:return True
        if job["cancelled"].is_set() or time.monotonic()>=job["deadline"]:return True
        try:result={"ok":True,"result":dispatch(job["name"],job["args"])}
        except Exception as e:result={"ok":False,"error":f"{type(e).__name__}: {e}"}
        job["result"].put_nowait(result)
        return True

class Start(c4d.plugins.CommandData):
    def Execute(self,doc):return start()
class Stop(c4d.plugins.CommandData):
    def Execute(self,doc):return stop()
class ToggleWrite(c4d.plugins.CommandData):
    def Execute(self,doc):
        global WRITE
        if not HTTP:return False
        if WRITE:WRITE=False
        else:
            WRITE=c4d.gui.QuestionDialog("Allow the authenticated local MCP client to edit this Cinema 4D session? Changes can affect active projects. You can disable this at any time.")
        print("[Moosh MCP] write access",WRITE)
        return True
class TogglePython(c4d.plugins.CommandData):
    def Execute(self,doc):
        global PYTHON_ENABLED,PYTHON_UNTIL
        if not HTTP:return False
        if python_enabled():
            PYTHON_ENABLED=False;PYTHON_UNTIL=0.0;PYTHON_NAMESPACE.clear()
            print("[Moosh MCP] Full Python Console disabled")
            return True
        yes=c4d.gui.QuestionDialog("Enable FULL Python Console until Cinema 4D closes? Any authenticated local MCP client can execute Python as Cinema 4D, read/write files accessible to your account, and run application commands. Only enable for a trusted client. Stop the bridge or toggle Full Python Console again to disable.")
        if yes:
            PYTHON_ENABLED=True;PYTHON_UNTIL=0
            print("[Moosh MCP] Full Python Console enabled until Cinema 4D closes")
        return True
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
            call("create_render_data",{"name":"TEST Render"})
            call("create_take",{"name":"TEST Take"})
            if cube:
                call("set_take_override",{"id":cube["id"],"take_name":"TEST Take","channel":"position","value":[1,2,3]})
                call("send_modeling_command",{"id":cube["id"],"command":"make_editable","name":"TEST Editable"})
                call("call_command",{"command":"frame_all"})
            # Internal-only console smoke test while HTTP is stopped.
            PYTHON_ENABLED=True;PYTHON_UNTIL=time.monotonic()+30
            jid=enqueue_python("print('Moosh Cinema 4D console OK'); result = {'version': c4d.GetC4DVersion(), 'document': doc.GetDocumentName()}")["job_id"]
            jid,code=PYTHON_QUEUE.get_nowait()
            run_python_job(jid,code)
            status=python_status(jid)
            results.append({"tool":"exec_python","ok":status["state"]=="finished" and status.get("result",{}).get("version")==c4d.GetC4DVersion(),"status":status})
            PYTHON_ENABLED=False;PYTHON_UNTIL=0;PYTHON_NAMESPACE.clear()
            ensure_state_dir()
            testdir=STATE_DIR/"self-test-renders"
            testdir.mkdir(exist_ok=True)
            job=call("render_preview_image",{"directory":str(testdir),"width":64,"height":64})
            if job:TEST_RENDER=job["job_id"]
            call("get_render_status",{})
            call("run_batch",{"calls":[{"name":"get_document_settings","arguments":{}},{"name":"get_selection","arguments":{}}]})
        finally:
            WRITE=False;LAST_UNDO=None;HANDLE_MAP.clear()
            PYTHON_ENABLED=False;PYTHON_UNTIL=0;PYTHON_NAMESPACE.clear()
            ensure_state_dir()
            report=STATE_DIR/"self-test.json"
            report.write_text(json.dumps(results,indent=2))
            os.chmod(report,0o600)
            try:
                if original in docs():c4d.documents.SetActiveDocument(original)
            except ReferenceError:pass
            c4d.documents.KillDocument(test)
            c4d.EventAdd()
        print("[Moosh MCP] self-test:",sum(r["ok"] for r in results),"/",len(results))
        return True
def PluginMessage(mid,data):
    if mid==c4d.C4DPL_END:stop()
    return True

if __name__=="__main__":
    c4d.plugins.RegisterMessagePlugin(TIMER_ID,"Moosh MCP Timer",0,Timer())
    for pid,name,command,icon_file in [(START_ID,"Moosh MCP: Start (Read Only)",Start(),"start.png"),(STOP_ID,"Moosh MCP: Stop",Stop(),"stop.png"),(WRITE_ID,"Moosh MCP: Toggle Write Access",ToggleWrite(),"write.png"),(TEST_ID,"Moosh MCP: Self Test (Temporary Scene)",SelfTest(),"test.png"),(PYTHON_ID,"Moosh MCP: Toggle Full Python Console",TogglePython(),"console.png")]:
        icon=c4d.bitmaps.BaseBitmap()
        if icon.InitWith(str(Path(__file__).parent/"res"/icon_file))[0]!=c4d.IMAGERESULT_OK:icon=None
        c4d.plugins.RegisterCommandPlugin(pid,name,0,icon,"Local authenticated MCP bridge",command)
    print("[Moosh MCP] installed. Start via Extensions menu.")
