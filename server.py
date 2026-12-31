"""stdio MCP adapter: forwards tool calls to the bridge plugin inside Cinema 4D."""
import asyncio, base64, difflib, hashlib, json, os, sys, time, uuid
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener
from urllib.error import HTTPError, URLError

def activate_runtime():
    """After an approved update, use the tested, isolated runtime on the next connection."""
    root=Path(__file__).resolve().parent
    key=hashlib.sha256(os.fsencode(str(root))).hexdigest()[:24]
    directory=Path.home()/".moosh-c4d-mcp"/"runtimes"/key
    pointer=directory/"active.json"
    if not pointer.exists():return
    try:
        name=json.loads(pointer.read_text(encoding="utf-8"))["environment"]
        if not isinstance(name,str) or not name.startswith("env-") or Path(name).name!=name:raise ValueError("Invalid runtime name")
        python=directory/name/("Scripts/python.exe" if os.name=="nt" else "bin/python")
        if not python.is_file():raise ValueError("Runtime interpreter missing")
    except (OSError,ValueError,KeyError,TypeError) as exc:
        raise RuntimeError("Moosh MCP update runtime missing or invalid; repair or roll back the update") from exc
    if os.path.normcase(os.path.abspath(sys.executable))!=os.path.normcase(os.path.abspath(python)):
        command=[str(python),str(root/"server.py"),*sys.argv[1:]]
        if os.name=="nt":
            # Keep the original MCP stdio process alive while the child uses its inherited pipes.
            import subprocess
            raise SystemExit(subprocess.call(command))
        os.execv(str(python),command)

if __name__=="__main__":activate_runtime()

import jsonschema
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types
import restart

ROOT=Path(__file__).parent
CAT=json.loads((ROOT/"plugin/Moosh MCP/tools.json").read_text(encoding="utf-8"))
WRITES={t["name"] for t in CAT if t["write"]}
STATE=Path.home()/".moosh-c4d-mcp"
CONFIG=STATE/"connection.json"
VERSION="0.12.1"
PORT=5577
PREVIEWS=("render_preview_image","capture_viewport")
# What apply_edits(preview=...) shows after the edits.
PICTURES={"viewport":("capture_viewport",{}),"draft":("render_preview_image",{"quality":"draft"}),"clay":("render_preview_image",{"quality":"draft","clay":True}),"render":("render_preview_image",{})}
# These ask about work of the running session; opening Cinema 4D could not answer them.
SESSION_ONLY={"get_request_status","list_jobs","get_render_status","get_render_image","get_python_status","cancel_python_job","stop_render"}
RENDER_FINAL=("finished","stopped","error","error2","removed")
MAX_IMAGE=4*1024*1024
CLIENT={"id":uuid.uuid4().hex,"name":"","version":"","pid":os.getpid()}
# The bridge is local: a configured system proxy must never see the token.
HTTP=build_opener(ProxyHandler({}))
server=Server("moosh-mcp",version=VERSION,instructions="Independent local Cinema 4D bridge. A tool call opens Cinema 4D when it is closed. Scene editing is on when the bridge starts, unless the person sets it to read only; full Python needs their approval. Start with get_scene_summary; use apply_edits for several related edits, with for_each to change many entities by name and preview to get a picture in the same answer. Otherwise look at the result with capture_viewport or render_preview_image. Tools that write accept request_id: resending the same ID and arguments returns the first result instead of repeating the edit. After a timeout call get_request_status or list_jobs before repeating anything.")

class Busy(RuntimeError):
    """Cinema 4D did not start the call; nothing was executed."""
class Closed(RuntimeError):
    """No bridge is listening; the call was not sent."""
class Pending(RuntimeError):
    """The call reached the bridge, but its outcome is not known yet."""

def post(name,args,rid=None,timeout=12):
    try:conf=json.loads(CONFIG.read_text(encoding="utf-8"))
    except FileNotFoundError:raise Closed("Start Moosh MCP in Cinema 4D first") from None
    if conf.get("host")!="127.0.0.1" or conf.get("port")!=PORT:raise RuntimeError("Unexpected endpoint")
    body={"name":name,"arguments":args,"client":CLIENT}
    if rid:body["request_id"]=rid
    req=Request(f"http://127.0.0.1:{PORT}/rpc",data=json.dumps(body,allow_nan=False).encode(),headers={"Authorization":"Bearer "+conf["token"],"Content-Type":"application/json"})
    try:
        with HTTP.open(req,timeout=timeout) as res:status,raw=res.status,res.read()
    except HTTPError as exc:status,raw=exc.code,exc.read()
    except URLError as exc:
        if isinstance(exc.reason,ConnectionRefusedError):raise Closed("Cinema 4D is not listening. Open it and run Moosh MCP: Start.") from None
        raise Pending(str(exc.reason)) from None
    except OSError as exc:raise Pending(str(exc) or type(exc).__name__) from None
    try:answer=json.loads(raw)
    except ValueError:raise RuntimeError(f"Bridge answered HTTP {status} without a readable message") from None
    if answer.get("ok") is True:return answer.get("result")
    message=answer.get("error") or f"HTTP {status}"
    if status==202:raise Pending(message)
    if status==504:raise Busy(message+" If it stays like this, offer the person force_restart_cinema4d.")
    if status==401:raise RuntimeError("The bridge rejected this session's token. Restart Moosh MCP in Cinema 4D.")
    raise RuntimeError(message)

def invoke(name,args,rid=None,wait=600,report=None):
    """Run one call. A lost or slow answer is looked up by ID; the call is never sent twice."""
    rid=rid or uuid.uuid4().hex
    try:
        try:return post(name,args,rid)
        except Closed:
            if name in SESSION_ONLY:raise
            restart.open_closed(post,report)
        return post(name,args,rid)
    except Pending as exc:reason=str(exc)
    deadline=time.monotonic()+wait;unknown=0
    while time.monotonic()<deadline:
        time.sleep(0.5)
        try:state=post("get_request_status",{"request_id":rid})
        except Pending:continue
        if state["state"]=="finished":return state["result"]
        if state["state"]=="error":raise RuntimeError(state["error"])
        if state["state"]=="expired":raise Busy(state["instruction"])
        if state["state"]=="unknown":
            unknown+=1
            if unknown>=3:
                if name not in WRITES:raise RuntimeError(f"No answer from Cinema 4D ({reason}). This was a read; it is safe to repeat.")
                raise RuntimeError(f"No answer from Cinema 4D ({reason}) and the bridge does not know request {rid}. Inspect the scene before repeating this edit.")
        elif report:report(None,f"{name}: {state['state']}, {state['elapsed_seconds']:.0f} s")
    raise RuntimeError(f"{name} is still running in Cinema 4D. Poll get_request_status with request_id {rid}; do not send it again.")

def remember_client():
    try:info=server.request_context.session.client_params.clientInfo
    except (LookupError,AttributeError):return
    CLIENT.update(name=info.name,version=info.version)

def reporter():
    """Function that sends MCP progress notifications, or None when the client asked for none."""
    ctx=server.request_context;token=ctx.meta.progressToken if ctx.meta else None
    if token is None:return None
    loop=asyncio.get_running_loop();last=[0.0]
    def report(fraction,message):
        last[0]=max(last[0]+1e-6,fraction or 0.0)   # the protocol requires increasing values
        asyncio.run_coroutine_threadsafe(ctx.session.send_progress_notification(token,last[0],1.0,message),loop)
    return report

async def poll(name,args,ready,seconds,interval,describe,report):
    """Poll a job until ready(status) or the time is up; short jobs are asked about sooner. Returns (done, last status)."""
    deadline=time.monotonic()+seconds;status=None;pause=min(0.05,interval)
    while time.monotonic()<deadline:
        await asyncio.sleep(pause);pause=min(interval,pause*1.6)
        try:status=await asyncio.to_thread(post,name,args)
        except (Busy,Pending):continue
        if ready(status):return True,status
        if report:report(*describe(status))
    return False,status

async def wait_render(job,seconds,report):
    done,status=await poll("get_render_status",{"job_id":job["job_id"]},lambda s:s["jobs"][0]["state"] in RENDER_FINAL,seconds,0.5,
        lambda s:(s["jobs"][0]["progress"],f"render {s['jobs'][0]['state']}, {s['jobs'][0]['frames_done']}/{s['jobs'][0]['frames_total']} frames"),report)
    last=status["jobs"][0] if status else job
    if not done:return False,{**last,"instruction":"Still rendering. Poll get_render_status, then get_render_image; do not start a duplicate"}
    if last["state"]!="finished" or not last["files"]:raise RuntimeError("Render did not produce verified output: "+json.dumps(last,ensure_ascii=False))
    return True,last

def load_image(args):
    """Fetch a render as MCP image content. Only files the bridge wrote to its preview folder are read."""
    size=args.get("max_size",1024)
    while True:
        info=invoke("get_render_image",{**args,"max_size":size})
        path=Path(info["image_path"]).resolve()
        if path.parent!=(STATE/"previews").resolve():raise RuntimeError("Unexpected preview location")
        data=path.read_bytes()
        if len(data)<=MAX_IMAGE:break
        if size<=128:raise RuntimeError("Preview image is too large to return")
        size//=2
    info.pop("image_path")
    return info,types.ImageContent(type="image",data=base64.b64encode(data).decode(),mimeType="image/png")

def visible_catalog():
    # The plugin publishes the allowed names without the client needing to interpret groups.
    # While the bridge runs, the authenticated RPC boundary is still authoritative.
    for path in (CONFIG,STATE/"profile.json"):
        try:
            data=json.loads(path.read_text(encoding="utf-8"))
            if data.get("profile")=="all":return CAT
            names=data.get("tools")
            if isinstance(names,list) and all(isinstance(n,str) for n in names):
                known=set(names)
                return [t for t in CAT if t["name"] in known]
        except (OSError,ValueError,AttributeError):pass
    return CAT

def restart_request(report):
    """Handled here: a frozen Cinema 4D cannot restart itself."""
    if "force_restart_cinema4d" not in {t["name"] for t in visible_catalog()}:raise PermissionError("force_restart_cinema4d is disabled by the current profile")
    try:pid=json.loads(CONFIG.read_text(encoding="utf-8")).get("pid")
    except (OSError,ValueError,AttributeError):pid=None
    return restart.force_restart(post,(Busy,Pending),pid,report)

@server.list_tools()
async def list_tools():
    remember_client()
    return [types.Tool(name=t["name"],title=t["title"],description=t["description"],inputSchema=t["inputSchema"],annotations=types.ToolAnnotations(readOnlyHint=not t["write"],destructiveHint=t["write"],idempotentHint=not t["write"],openWorldHint=False)) for t in visible_catalog()]

def compact(value):
    """Cut the noise of 32-bit floats (0.6484600901603699); nine digits hold everything Cinema 4D stores in them."""
    if isinstance(value,float):return float(f"{value:.9g}") if abs(value)<1e4 else value
    if isinstance(value,dict):return {k:compact(v) for k,v in value.items()}
    return [compact(v) for v in value] if isinstance(value,list) else value
def as_text(result):
    """Answers are read by a model: every space and digit costs time."""
    return json.dumps(compact(result),ensure_ascii=False,separators=(",",":"))

async def finish_picture(job,report):
    """Wait for a render and fetch its image. Returns (state, images)."""
    done,result=await wait_render(job,300,report)
    if not done:return result,[]
    info,image=await asyncio.to_thread(load_image,{"job_id":result["job_id"]})
    return {**result,"shown_size":[info["width"],info["height"]]},[image]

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
def check_arguments(schema,args):
    """Wrong arguments are answered here, before Cinema 4D is opened or asked."""
    problem=field_problem(schema,args)
    if problem:raise ValueError("arguments: "+problem)
    error=jsonschema.exceptions.best_match(jsonschema.Draft202012Validator(schema).iter_errors(args))
    if error:raise ValueError(f"arguments{error.json_path[1:]}: {error.message}")

@server.call_tool(validate_input=False)
async def call_tool(name,arguments):
    tool=next((t for t in CAT if t["name"]==name),None)
    if tool:check_arguments(tool["inputSchema"],arguments or {})
    return await run_tool(name,arguments)
async def run_tool(name,arguments):
    remember_client()
    args=dict(arguments or {});report=reporter();images=[]
    look=args.pop("preview",None) if name=="apply_edits" else None
    rid=args.pop("request_id",None) if name in WRITES else None
    if name=="force_restart_cinema4d":result=await asyncio.to_thread(restart_request,report)
    elif name=="get_render_image":
        result,image=await asyncio.to_thread(load_image,args);images=[image]
    else:result=await asyncio.to_thread(invoke,name,args,rid,600,report)
    if name=="exec_python":
        done,status=await poll("get_python_status",{"job_id":result["job_id"]},lambda s:s["state"] in ("finished","error","cancelled"),120,0.3,
            lambda s:(s["progress"],s["message"] or f"script {s['state']}"),report)
        result=status or result
        if not done:result={**result,"instruction":"Still running. Poll get_python_status; do not submit a duplicate"}
    if name in PREVIEWS or name=="render_to_file_blocking":
        result,images=await finish_picture(result,report)
    if look:
        # The edits are done: a problem with the picture must not look like a failed edit.
        try:
            tool,options=PICTURES[look];job=await asyncio.to_thread(invoke,tool,dict(options),None,600,report)
            state,images=await finish_picture(job,report)
            result={**result,"preview":{k:state[k] for k in ("job_id","state","shown_size","instruction") if k in state}}
        except Exception as exc:result={**result,"preview_error":f"The edits were applied, but there is no picture: {exc}"}
    return [types.TextContent(type="text",text=as_text(result)),*images]

async def heartbeat():
    """Keeps this client listed in the Cinema 4D panel."""
    while True:
        if CLIENT["name"] and CONFIG.exists():
            try:await asyncio.to_thread(post,"client_hello",{},None,3)
            except Exception:pass
        await asyncio.sleep(10)

async def main():
    beat=asyncio.create_task(heartbeat())
    try:
        async with stdio_server() as (r,w):
            await server.run(r,w,server.create_initialization_options())
    finally:
        beat.cancel()
        try:post("client_bye",{},None,1)
        except Exception:pass
if __name__=="__main__":asyncio.run(main())
