import asyncio, json, time
from pathlib import Path
from urllib.request import Request,urlopen
from urllib.error import HTTPError, URLError
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp import types

ROOT=Path(__file__).parent
CAT=json.loads((ROOT/"plugin/MooshMCPBridge/tools.json").read_text())
CONFIG=Path.home()/".moosh-c4d-mcp/connection.json"
server=Server("moosh-c4d-mcp",version="0.5.1",instructions="Independent local Cinema 4D bridge. Start the plugin in Cinema 4D. Editing requires manual write access and never retries failed write operations.")
@server.list_tools()
async def list_tools():
    return [types.Tool(name=t["name"],title=t["title"],description=t["description"],inputSchema=t["inputSchema"],annotations=types.ToolAnnotations(readOnlyHint=not t["write"],destructiveHint=False if not t["write"] else True,idempotentHint=not t["write"],openWorldHint=False)) for t in CAT]
def invoke(name,args):
    try:
        conf=json.loads(CONFIG.read_text())
        if conf.get("host")!="127.0.0.1" or conf.get("port")!=5577:raise ValueError("Unexpected endpoint")
        body=json.dumps({"name":name,"arguments":args},allow_nan=False).encode()
        req=Request("http://127.0.0.1:5577/rpc",data=body,headers={"Authorization":"Bearer "+conf["token"],"Content-Type":"application/json"})
        with urlopen(req,timeout=12) as res:answer=json.load(res)
        if answer.get("ok") is not True:raise RuntimeError(answer.get("error","Bridge failed"))
        return answer["result"]
    except FileNotFoundError:raise RuntimeError("Start Moosh MCP (Read Only) in Cinema 4D first")
    except (HTTPError,URLError) as exc:raise RuntimeError(f"Local bridge unavailable: {exc}. Do not retry a failed edit without checking scene.")
@server.call_tool()
async def call_tool(name,arguments):
    result=await asyncio.to_thread(invoke,name,arguments or {})
    if name=="exec_python":
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            await asyncio.sleep(0.4)
            status=await asyncio.to_thread(invoke,"get_python_status",{"job_id":result["job_id"]})
            if status["state"] in ("finished","error","cancelled"):
                result=status
                break
        else:result={**result,"state":"still_running","instruction":"Poll get_python_status; do not submit a duplicate"}
    if name=="render_to_file_blocking":
        deadline=time.monotonic()+300
        while time.monotonic()<deadline:
            await asyncio.sleep(1)
            status=await asyncio.to_thread(invoke,"get_render_status",{"job_id":result["job_id"]})
            job=status["jobs"][0]
            if job["state"] in ("finished","stopped","error","error2","removed"):
                result=job
                if job["state"]!="finished" or not job["files"]:raise RuntimeError("Render did not produce verified output: "+json.dumps(job))
                break
        else:result={**result,"state":"still_running","instruction":"Poll get_render_status; do not start a duplicate"}
    return [types.TextContent(type="text",text=json.dumps(result,ensure_ascii=False,indent=2))]
async def main():
    async with stdio_server() as (r,w):
        await server.run(r,w,server.create_initialization_options())
if __name__=="__main__":asyncio.run(main())
