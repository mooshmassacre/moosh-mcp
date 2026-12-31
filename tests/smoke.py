import asyncio,json
from pathlib import Path
from mcp import ClientSession,StdioServerParameters
from mcp.client.stdio import stdio_client
async def main():
 root=Path(__file__).resolve().parents[1]
 params=StdioServerParameters(command=str(root/'.venv/bin/python'),args=[str(root/'server.py')])
 async with stdio_client(params) as (r,w):
  async with ClientSession(r,w) as s:
   init=await s.initialize()
   tools=(await s.list_tools()).tools
   print(init.serverInfo.name,len(tools))
   for name,args in [('ping',{}),('list_documents',{}),('get_document_settings',{}),('list_entities',{}),('get_selection',{}),('list_layers',{}),('list_plugins',{'query':'Cube','limit':2})]:
    result=await s.call_tool(name,args);assert not result.isError,(name,result.content)
    print(name,'OK')
   ping=json.loads((await s.call_tool('ping',{})).content[0].text)
   if not ping['write_enabled']:
    denied=await s.call_tool('create_entity',{'kind':'cube','name':'READONLY CHECK'})
    assert denied.isError
    print('write disabled OK')
asyncio.run(main())
