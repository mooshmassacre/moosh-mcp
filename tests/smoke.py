"""Live check against a running bridge. Reads only, plus one edit that must be refused while read-only."""
import asyncio,json,sys
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
 root=Path(__file__).resolve().parents[1]
 params=StdioServerParameters(command=sys.executable,args=[str(root/'server.py')])
 async with stdio_client(params) as (r,w):
  async with ClientSession(r,w) as s:
   init=await s.initialize()
   tools=(await s.list_tools()).tools
   print(init.serverInfo.name,init.serverInfo.version,len(tools))
   for name,args in [('ping',{}),('list_documents',{}),('get_document_settings',{}),('get_scene_summary',{}),('get_renderer_capabilities',{}),('list_entities',{'limit':5}),('list_textures',{}),('get_selection',{}),('list_layers',{}),('list_plugins',{'query':'Cube','limit':2}),('list_jobs',{}),('get_render_status',{}),('run_batch',{'calls':[{'name':'ping','arguments':{}},{'name':'list_jobs','arguments':{}}]})]:
    result=await s.call_tool(name,args);assert not result.isError,(name,result.content)
    print(name,'OK')
   renderer=json.loads((await s.call_tool('get_renderer_capabilities',{})).content[0].text)
   print("Renderer",renderer["active"],"registered:",{name:entry["detected"] for name,entry in renderer["renderer_registrations"].items()})
   ping=json.loads((await s.call_tool('ping',{})).content[0].text)
   if not ping['write_enabled']:
    denied=await s.call_tool('create_entity',{'kind':'cube','name':'READONLY CHECK'})
    assert denied.isError and 'Write operations disabled' in denied.content[0].text,denied.content
    print('write disabled OK')
asyncio.run(main())
