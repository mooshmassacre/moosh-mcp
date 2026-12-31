from pathlib import Path
import json
root=Path(__file__).parent
ref=json.loads((root/'reference_inventory.json').read_text(encoding='utf-8'))
S={'type':'string'}; I={'type':'integer'}; B={'type':'boolean'}; N={'type':'number'}; V={'type':'array','items':N,'minItems':3,'maxItems':3}; A=lambda t:{'type':'array','items':t}; O={'type':'object'}
R=lambda low,high:{'type':'integer','minimum':low,'maximum':high}
OFFSET={'type':'integer','minimum':0}
CALLS=lambda most:{'type':'array','minItems':1,'maxItems':most,'items':{'type':'object','properties':{'name':S,'arguments':O},'required':['name','arguments'],'additionalProperties':False}}
RETRY={'type':'string','minLength':8,'maxLength':128,'description':'Optional. Resending the same ID and arguments returns the first result instead of repeating the edit.'}
KINDS=['null','cube','sphere','plane','cylinder','cone','torus','capsule','pyramid','disc','tube','platonic','landscape',
 'spline','spline_circle','spline_rectangle','spline_text','spline_helix','spline_star','spline_nside','spline_arc','spline_flower','spline_formula',
 'text','extrude','lathe','sweep','loft','subdivision_surface','symmetry','boolean','boole_legacy','instance','connect','array','volume_builder','volume_mesher',
 'bend','twist','bulge','taper','shear','ffd','spherify','smoothing','displacer','spline_wrap','shrink_wrap',
 'cloner','matrix','fracture','voronoi_fracture','tracer',
 'effector_plain','effector_random','effector_step','effector_shader','effector_delay','effector_target','effector_time','effector_sound','effector_formula','effector_spline',
 'camera','light','floor','sky','background','environment','redshift_light','redshift_camera','redshift_sun_sky','redshift_environment','redshift_proxy','redshift_volume','material']
tools=[]
def tool(name,desc,props={},required=(),write=False):
 if write:props={**props,'request_id':RETRY}
 tools.append({'name':name,'title':name.replace('_',' ').title(),'description':desc,'inputSchema':{'type':'object','properties':props,'required':list(required),'additionalProperties':False},'write':write})
tool('ping','Check the live bridge and Cinema 4D version, session, and write permission.')
tool('list_documents','List documents currently open, with handles and active status.')
tool('get_document_settings','Read the active document timeline, fps and render dimensions.')
tool('list_entities','List object hierarchy, tags, materials and layers of the active document. For large scenes start with get_scene_summary, then filter by name query, type_id or root and page with offset. Handles are valid only in this bridge session.',{'limit':R(1,10000),'offset':OFFSET,'kind':{'type':'string','enum':['all','objects','tags','materials','layers']},'query':S,'type_id':I,'root':S,'max_depth':OFFSET})
tool('get_scene_summary','Compact overview of a scene of any size: object counts by type, heaviest meshes, lights, cameras, materials by engine, unassigned materials, missing textures, takes and render settings.')
tool('list_textures','List texture files used by the active document with owner and whether each file exists.',{'missing_only':B,'limit':R(1,1000),'offset':OFFSET})
tool('get_entity_description','Search the editable parameters of an entity: ID, symbol, type, unit, options of a menu and optionally current values. Use query to narrow it, then set_parameters.',{'id':S,'limit':R(1,1000),'offset':OFFSET,'query':S,'include_values':B},['id'])
tool('get_parameters','Read parameter values by numeric ID, symbol such as PRIM_CUBE_LEN, or nested ID array.',{'id':S,'parameters':A({'anyOf':[I,S,A(I)]})},['id','parameters'])
tool('get_transform','Read relative position, rotation in radians, and scale.',{'id':S},['id'])
tool('get_selection','List currently selected scene objects.')
tool('list_layers','Read layer hierarchy and flags.')
tool('get_entity_layer','Get the layer assigned to an entity.',{'id':S},['id'])
tool('get_mesh','Read polygon object point/polygon counts and bounded geometry data.',{'id':S,'include_geometry':B,'limit':{'type':'integer','minimum':1,'maximum':100000}},['id'])
tool('list_user_data','Read custom properties and their values.',{'id':S},['id'])
tool('list_animation_tracks','Read animation tracks and key counts.',{'id':S},['id'])
tool('get_keyframes','Read time and scalar value of animation keys.',{'id':S,'track_index':{'type':'integer','minimum':0}},['id','track_index'])
tool('get_shader_tree','Read shader hierarchy of an existing material.',{'id':S},['id'])
tool('inspect_material','Read a material in depth. Node materials (Standard, Redshift): nodes, port values, texture paths and wires per node space. Classic and Octane materials: parameters and the full shader tree with values. Page nodes with limit/offset; query filters ports or parameters.',{'id':S,'limit':R(1,500),'offset':OFFSET,'query':S},['id'])
tool('get_graph_spaces','Read node-space identifiers present on a material.',{'id':S},['id'])
tool('list_plugins','List registered object plugins by name/type; optional case-insensitive name filter.',{'query':S,'limit':{'type':'integer','minimum':1,'maximum':1000}})
tool('create_entity','Create an object or classic material. Covers primitives, splines (kind spline takes points), text, generators, deformers, MoGraph cloners and effectors, volumes, lights, cameras and Redshift objects. type_id creates any other installed object type. values sets parameters by symbol or ID in the same step. Python-bearing objects are refused.',{'kind':{'type':'string','enum':KINDS},'type_id':I,'name':S,'parent':S,'position':V,'rotation':V,'scale':V,'values':O,'points':{'type':'array','items':V,'minItems':2,'maxItems':100000},'spline_type':{'type':'string','enum':['linear','cubic','akima','bspline','bezier']},'closed':B},['name'],True)
tool('assign_material','Assign a material to one or more objects through a texture tag. By default the tag with the same selection restriction is reused; replace=false stacks a new tag.',{'ids':{'type':'array','items':S,'minItems':1,'maxItems':1000},'material':S,'projection':{'type':'string','enum':['spherical','cylindrical','flat','cubic','frontal','spatial','uvw','shrinkwrap','cameramap']},'selection':S,'replace':B},['ids','material'],True)
tool('apply_edits','Apply up to 50 edits as one undo step. If any edit fails, all are rolled back. An argument "$0.id" is replaced by field id of the result of call 0. Only scene edits are accepted: no Python, renders, files, document switching or nested batches.',{'calls':CALLS(50)},['calls'],True)
tool('set_transform','Set local transform of an object (rotation in radians); one undo step.',{'id':S,'position':V,'rotation':V,'scale':V},['id'],True)
tool('set_parameters','Rename an entity and/or set parameters. Keys are symbols (PRIM_CUBE_LEN), numeric IDs or "ID,ID". Values: number, boolean, text, [x,y,z] for vectors and colors, option number or symbol for menus, entity handle for links, list of handles for object lists such as ID_MG_MOTIONGENERATOR_EFFECTORLIST, {"frame":n} for times. Angles are radians, percentages fractions. Returns the values read back. Python-bearing entities are refused.',{'id':S,'name':S,'values':O},['id'],True)
tool('set_selection','Replace object selection with listed handles.',{'ids':A(S)},['ids'],True)
tool('clone_entity','Duplicate an object into the same hierarchy with a new name.',{'id':S,'name':S},['id','name'],True)
tool('move_in_hierarchy','Parent an existing object under another object or scene root, preserving world transform.',{'id':S,'parent':{'anyOf':[S,{'type':'null'}]}},['id','parent'],True)
tool('create_layer','Create a named scene layer under an optional layer parent.',{'name':S,'parent':S},['name'],True)
tool('set_entity_layer','Assign an existing layer or clear assignment.',{'id':S,'layer':{'anyOf':[S,{'type':'null'}]}},['id','layer'],True)
tool('set_layer_flags','Change visibility/render/manager/locked flags on a layer.',{'id':S,'flags':{'type':'object','properties':{x:B for x in ['view','render','manager','locked']},'additionalProperties':False}},['id','flags'],True)
tool('set_document_settings','Change current frame, frame range, fps, render dimensions and/or render engine.',{'fps':{'type':'integer','minimum':1,'maximum':240},'frame':I,'start':I,'end':I,'width':{'type':'integer','minimum':16,'maximum':16384},'height':{'type':'integer','minimum':16,'maximum':16384},'render_engine':{'type':'string','enum':['standard','physical','redshift']}},[],True)
tool('set_active_document','Activate a document already open by its handle.',{'id':S},['id'],True)
tool('new_document','Create and activate a blank document; leaves other documents untouched.',{'name':S},['name'],True)
tool('undo','Undo the last bridge-owned change in the same active document, if no intervening document modifications occurred.',{},[],True)
tool('get_render_status','Inspect render activity and bridge-owned jobs: state, frames done, progress, elapsed time, ETA and files.',{'job_id':S})
tool('get_render_image','Show a finished image of a bridge-owned render job, downscaled to max_size pixels. index picks a frame file, -1 is the latest.',{'job_id':S,'index':I,'max_size':R(64,2048)},['job_id'])
tool('get_request_status','Find out what happened to an earlier call by its request ID, without running anything. Use it after a timeout instead of repeating an edit.',{'request_id':S},['request_id'])
tool('list_jobs','List console scripts, renders, running calls, recent activity and connected clients. Answers even while a script occupies Cinema 4D.',{'limit':R(1,100)})
tool('cancel_python_job','Cancel a pending console job, or ask a running one to stop at its next progress() call.',{'job_id':S},['job_id'])
tool('run_batch','Execute up to 12 read-only tool calls at once. For edits use apply_edits.',{'calls':CALLS(12)},['calls'])
tool('set_keyframe','Insert or update a scalar key on an allowed transform channel (position, rotation, scale X/Y/Z). Values in local units/radians.',{'id':S,'channel':{'type':'string','enum':[f'{a}.{b}' for a in ['position','rotation','scale'] for b in ['x','y','z']]},'frame':I,'value':N},['id','channel','frame','value'],True)
tool('remove_keyframe','Remove one key from an existing animation track using its index.',{'id':S,'track_index':{'type':'integer','minimum':0},'key_index':{'type':'integer','minimum':0}},['id','track_index','key_index'],True)
tool('remove_animation_track','Remove an animation track with undo.',{'id':S,'track_index':{'type':'integer','minimum':0}},['id','track_index'],True)
tool('add_user_data','Add a scalar, bool, or text custom property to an entity.',{'id':S,'name':S,'kind':{'type':'string','enum':['float','integer','bool','text']}},['id','name','kind'],True)
tool('remove_user_data','Remove an existing user-data entry with undo.',{'id':S,'parameter':A(I)},['id','parameter'],True)
tool('set_mesh','Edit point positions of an existing polygon object, preserving topology.',{'id':S,'vertices':{'type':'array','items':V,'maxItems':100000}},['id','vertices'],True)
tool('set_mesh_selection','Replace point or polygon component selection on editable polygon geometry.',{'id':S,'kind':{'type':'string','enum':['points','polygons']},'indices':{'type':'array','items':{'type':'integer','minimum':0},'maxItems':100000}},['id','kind','indices'],True)
tool('list_mograph_clones','Read bounded MoGraph clone matrix positions for an evaluated object.',{'id':S,'limit':{'type':'integer','minimum':1,'maximum':10000}},['id'])
tool('create_render_data','Duplicate active render settings and activate the named copy; leaves previous settings intact.',{'name':S},['name'],True)
tool('create_take','Create a named child take under the current take without switching it.',{'name':S},['name'],True)
tool('set_material_surface','Edit color and luminance of a classic standard material. Does not modify node materials.',{'id':S,'color':V,'luminance':V,'enable_luminance':B},['id'],True)
tool('list_graph_nodes','Read root-level nodes for a selected material node space.',{'id':S,'space':S,'limit':{'type':'integer','minimum':1,'maximum':1000}},['id'])
tool('remove_entity','Remove a named scene object, tag, material, or layer with undo. Explicit confirmation argument required.',{'id':S,'confirm':{'type':'boolean','const':True}},['id','confirm'],True)
tool('save_document','Save a copy of the active document to a new .c4d file. Never overwrites an existing path.',{'path':S},['path'],True)
tool('open_document','Open a user-approved, trusted local .c4d scene as a separate document; does not replace a saved project.',{'path':S,'trusted':{'type':'boolean','const':True}},['path','trusted'],True)
tool('merge_scene_file','Merge a user-approved trusted .c4d file into the active scene with undo.',{'path':S,'trusted':{'type':'boolean','const':True}},['path','trusted'],True)
tool('close_document','Close an unmodified document. Refuses to discard unsaved changes.',{'id':S},['id'],True)
tool('reset_scene','Start a new blank scene while preserving any modified existing scene.',{'name':S},[],True)
tool('search_assets','Search Asset Browser file assets by name or exact identifier, bounded to local repository metadata.',{'query':S,'limit':{'type':'integer','minimum':1,'maximum':200}},['query'])
tool('insert_asset','Insert an explicitly trusted object or material asset using its Cinema 4D asset ID.',{'asset_id':S,'trusted':{'type':'boolean','const':True}},['asset_id','trusted'],True)
tool('list_graph_node_assets','List registered node template asset IDs and names matching the requested query.',{'query':S,'limit':{'type':'integer','minimum':1,'maximum':200}},['query'])
render_props={'directory':S,'frame':I,'width':{'type':'integer','minimum':16,'maximum':8192},'height':{'type':'integer','minimum':16,'maximum':8192}}
tool('start_render','Queue an isolated single-frame PNG render in a new subfolder, using a scene snapshot. Refuses to alter other render queue jobs.',render_props,['directory'],True)
tool('start_queued_render','Queue an isolated PNG sequence into a new subfolder. Refuses when any other render queue entry is present.',{**render_props,'start':I,'end':I},['directory','start','end'],True)
tool('render_to_file_blocking','Queue a single-frame snapshot and wait on the MCP client for the owned job; Cinema 4D is not intentionally blocked.',render_props,['directory'],True)
PREVIEW='Shows the image in the result. Without directory it is kept in a private preview folder, where only the latest 20 are retained. Without width/height the scene aspect ratio is kept (longest side 768); the maximum is 1024.'
tool('render_preview_image','Render one frame of a scene snapshot as a small preview with the engine of the scene, or the given one. '+PREVIEW,{**render_props,'engine':{'type':'string','enum':['scene','standard','redshift']}},[],True)
tool('capture_viewport','Fast hardware-preview render through the active scene camera; an approximation, not a literal UI capture. '+PREVIEW,render_props,[],True)
tool('stop_render','Stop only a render queue job created by this bridge; refuses when other queue jobs exist.',{'job_id':S},['job_id'],True)
tool('remove_queued_render','Remove only a bridge-created finished or stopped queue entry. Keeps snapshot and output files.',{'job_id':S},['job_id'],True)
tool('call_command','Execute viewport framing or a C4D command ID in Full Python Console mode. Use only commands explicitly authorized by the user.',{'command':{'anyOf':[{'type':'string','enum':['frame_all','frame_selected']},I]}},['command'],True)
tool('set_take_override','Set a numeric/vector transform override on a uniquely named non-main take.',{'id':S,'take_name':S,'channel':{'type':'string','enum':['position','rotation','scale']},'value':V},['id','take_name','channel','value'],True)
tool('send_modeling_command','Create an editable snapshot of an existing object without replacing the original.',{'id':S,'command':{'type':'string','enum':['make_editable']},'name':S},['id','command','name'],True)
tool('apply_node_material_graph','Create a Standard or Redshift node material: default graph plus built-in nodes, port values and wires. Default nodes are addressed by node ID or short name (standardmaterial, output). A port is its full ID; nested ports use "port/path". Texture paths must be existing absolute files. Never modifies an existing material.',{'name':S,'engine':{'type':'string','enum':['standard','redshift']},'nodes':{'type':'array','maxItems':32,'items':{'type':'object','properties':{'key':S,'asset_id':S,'values':O},'required':['key','asset_id'],'additionalProperties':False}},'values':{'type':'object','description':'Port values of default nodes: {"standardmaterial":{"<port ID>":[1,0,0]}}'},'connections':{'type':'array','maxItems':64,'items':{'type':'object','properties':{'from':S,'out':S,'to':S,'in':S},'required':['from','out','to','in'],'additionalProperties':False}}},['name','engine'],True)
tool('apply_xpresso_graph','Add a new XPresso tag with a connected scalar constant and result operator; no Python nodes or edits to existing tags.',{'id':S,'name':S,'value':N},['id','name','value'],True)
tool('set_graph_port','Set a number, boolean, RGB value or texture path on an input port of a material graph node. Nested ports use "port/path"; texture files must exist.',{'id':S,'space':S,'node':S,'port':S,'value':{'anyOf':[N,B,V,S]}},['id','space','node','port','value'],True)
tool('remove_graph_node','Remove an explicitly identified top-level material graph node with transaction undo.',{'id':S,'space':S,'node':S,'confirm':{'type':'boolean','const':True}},['id','space','node','confirm'],True)
tool('exec_python','Run Python in Cinema 4D on the main thread, with persistent console namespace containing c4d, maxon, doc, and op. Call progress(fraction, "message") inside long loops: it reports progress and lets the job be cancelled. Full Console mode must be manually enabled. Returns the output, or a job ID when it takes longer. Code has the same privileges as Cinema 4D; use only the user-authorized operations.',{'code':{'type':'string','minLength':1,'maxLength':100000}},['code'],True)
tool('get_python_status','Return state, progress, live stdout/stderr and the result variable of a submitted console job. Does not execute code.',{'job_id':S},['job_id'])
(root/'plugin/Moosh MCP/tools.json').write_text(json.dumps(tools,indent=2)+'\n',encoding='utf-8',newline='\n')
(root/'coverage.json').write_text(json.dumps({'original_inventory':ref,'implemented':{t['name']:ref.get(t['name'],'bridge') for t in tools},'pending':{n:g for n,g in ref.items() if n not in {t['name'] for t in tools}}},indent=2)+'\n',encoding='utf-8',newline='\n')
print(f'{len(tools)} tools of {len(ref)} reference tools')
