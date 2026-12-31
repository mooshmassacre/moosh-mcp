"""Shorter answers, short port names, edits of many entities at once and pictures together with edits."""
import asyncio, json, sys, types, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load
import server

RS="com.redshift3d.redshift4c4d.nodes.core.standardmaterial"
class Answers(unittest.TestCase):
    def test_answers_carry_no_layout_characters(self):
        self.assertEqual(server.as_text({"a":[1,2],"b":"é, ok"}),'{"a":[1,2],"b":"é, ok"}')
    def test_float_noise_is_cut_without_losing_precision(self):
        self.assertEqual(server.as_text([0.6484600901603699,12345678.25,1e-7,2.0,True,3]),"[0.64846009,12345678.25,1e-07,2.0,true,3]")
    def test_large_numbers_stay_exact(self):
        for v in (123456789.125,-987654321.5):self.assertEqual(json.loads(server.as_text(v)),v)
class Catalog(unittest.TestCase):
    def test_the_retry_help_is_said_once(self):
        self.assertFalse([t["name"] for t in server.CAT if "description" in t["inputSchema"]["properties"].get("request_id",{})])
        self.assertIn("request_id",server.server.instructions)
    def test_the_list_is_smaller(self):
        size=len(json.dumps([{k:t[k] for k in ("name","title","description","inputSchema")} for t in server.CAT],separators=(",",":")))
        self.assertLess(size,62000)   # 60,564 before, now with nine more tools

class Port:
    def __init__(self,name,children=()):
        self.name,self.kids,self.parent=name,list(children),None
        for k in self.kids:k.parent=self
    def GetId(self):return self.name
    def IsValid(self):
        if not self.name:raise ValueError("no target to copy for graphmodel")   # what Cinema 4D 2027 does for a missing child
        return True
    def GetParent(self):return self.parent
    def GetChildren(self):return self.kids
    def FindChild(self,name):return next((k for k in self.kids if k.name==name),Port(""))
class Node:
    def __init__(self,asset,inputs,outputs=()):
        self.asset=asset;self.inputs,self.outputs=Port("<",inputs),Port(">",outputs)
        for p in (self.inputs,self.outputs):p.node=self
    def GetInputs(self):return self.inputs
    def GetOutputs(self):return self.outputs
    def GetPath(self):return "n@1"
    def GetId(self):return "n@1"
    def GetValue(self,_):return (self.asset,)
class Ports(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.path=Port("path")
        self.node=Node(RS,[Port(RS+".base_color"),Port(RS+".tex0",[self.path]),Port("plain")],[Port(RS+".outcolor")])
    def test_short_and_full_names_find_the_same_port(self):
        want=self.node.inputs.kids[0]
        for name in ("base_color",RS+".base_color"):self.assertIs(self.p.find_port(self.node,name),want)
        self.assertIs(self.p.find_port(self.node,"tex0/path"),self.path);self.assertIs(self.p.find_port(self.node,"outcolor",True),self.node.outputs.kids[0])
        with self.assertRaisesRegex(ValueError,"Invalid input port nope"):self.p.find_port(self.node,"nope")
    def test_answers_use_the_short_names(self):
        self.assertEqual(self.p.port_name(self.path,self.node.inputs,self.node),"tex0/path")
        with mock.patch.object(self.p,"graph_nodes",lambda g:[self.node]):meta=self.p.graph_meta(None)[0]
        self.assertEqual((meta["inputs"],meta["outputs"]),(["base_color","tex0","plain"],["outcolor"]))
    def test_a_name_that_would_be_ambiguous_stays_full(self):
        node=Node(RS,[Port(RS+".color"),Port("color")])
        self.assertEqual([self.p.port_name(k,node.inputs,node) for k in node.inputs.kids],[RS+".color","color"])
    def test_space_accepts_the_engine_name(self):
        with mock.patch.object(self.p,"node_spaces",return_value=list(self.p.SPACES)):
            self.assertEqual(self.p.graph_space_for(self.c4d.BaseMaterial(),"redshift"),"com.redshift3d.redshift4c4d.class.nodespace")

class Many(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.p.WRITE=True;self.calls=[]
        self.items=[types.SimpleNamespace(GetName=lambda n=n:n,GetType=lambda t=t:t,GetUp=lambda:None) for n,t in (("Card 1",1),("Card 2",1),("card 3",2),("Discard",1))]
        self.p.batch_candidates=lambda doc,kind:list(self.items)
        self.p.handle=lambda o:"h:"+o.GetName()
        def dispatch(name,args):self.calls.append((name,args));return {"ok":1}
        self.p.dispatch=dispatch
    def test_name_with_wildcard_does_not_match_inside_other_words(self):
        out=self.p.apply_edits([{"name":"set_parameters","for_each":{"name":"card *"},"arguments":{"values":{"X":1}}}])
        self.assertEqual([a["id"] for _,a in self.calls],["h:Card 1","h:Card 2","h:card 3"])
        self.assertEqual((out["results"],out["undo_steps"]),([{"matched":3,"names":["Card 1","Card 2","card 3"]}],1))
    def test_type_and_ids_narrow_the_match(self):
        self.p.apply_edits([{"name":"set_parameters","for_each":{"name":"card *","type_id":2},"arguments":{"values":{}}}]);self.assertEqual([a["id"] for _,a in self.calls],["h:card 3"])
    def test_assignment_gets_all_objects_in_one_call(self):
        self.p.apply_edits([{"name":"assign_material","for_each":{"name":"card *"},"arguments":{"material":"m"}}])
        self.assertEqual(self.calls,[("assign_material",{"material":"m","ids":["h:Card 1","h:Card 2","h:card 3"]})])
    def test_no_match_is_an_error_and_rolls_back(self):
        with self.assertRaisesRegex(RuntimeError,"matched nothing.*rolled back"):self.p.apply_edits([{"name":"set_parameters","for_each":{"name":"Crad"},"arguments":{"values":{}}}])
    def test_a_selector_is_required(self):
        with self.assertRaisesRegex(RuntimeError,"name, type_id or ids"):self.p.apply_edits([{"name":"set_parameters","for_each":{"kind":"objects"},"arguments":{"values":{}}}])
    def test_tools_without_a_target_are_refused(self):
        with self.assertRaisesRegex(RuntimeError,"no target"):self.p.apply_edits([{"name":"create_entity","for_each":{"name":"card *"},"arguments":{"kind":"cube","name":"x"}}])
    def test_an_own_id_is_refused(self):
        with self.assertRaisesRegex(RuntimeError,"fills in id"):self.p.apply_edits([{"name":"set_parameters","for_each":{"name":"card *"},"arguments":{"id":"x","values":{}}}])
    def test_removing_a_parent_does_not_remove_the_child_twice(self):
        parent,child=self.items[0],self.items[1];child.GetUp=lambda:parent
        self.p.apply_edits([{"name":"remove_entity","for_each":{"name":"card *"},"arguments":{"confirm":True}}])
        self.assertEqual([a["id"] for _,a in self.calls],["h:Card 1","h:card 3"])
    def test_node_materials_are_allowed_in_batches(self):
        self.assertLessEqual({"apply_node_material_graph","set_graph_port","remove_graph_node","set_material_surface"},self.p.BATCH_EDITS)
    def test_a_node_transaction_inside_a_batch_leaves_undo_to_the_batch(self):
        """Measured in Cinema 4D 2027: ADD opens a step of its own, so one undo no longer restores the batch."""
        maxon=sys.modules["maxon"];used=[]
        class Settings:
            def Set(self,key,mode):used.append(mode)
        class Txn:
            def __enter__(self):return self
            def __exit__(self,*a):return False
            def Commit(self):pass
        maxon.DataDictionary=Settings;maxon.nodes=types.SimpleNamespace(UndoMode="u",UNDO_MODE=types.SimpleNamespace(ADD="add",NONE="none"))
        graph=types.SimpleNamespace(BeginTransaction=lambda s:Txn())
        self.p.graph_transaction(graph,lambda:1);self.p.BATCHING=True;self.p.graph_transaction(graph,lambda:1);self.assertEqual(used,["add","none"])

class Pictures(unittest.TestCase):
    def setUp(self):
        self.sent=[];self.fail=None
        def invoke(name,args,rid=None,wait=600,report=None):
            self.sent.append((name,args))
            if name==self.fail:raise RuntimeError("no picture")
            return {"applied":1} if name=="apply_edits" else {"job_id":"j"}
        async def wait(job,seconds,report):return True,{**job,"state":"finished"}
        image=server.types.ImageContent(type="image",data="AA==",mimeType="image/png")
        for target,value in (("invoke",invoke),("wait_render",wait),("load_image",lambda a:({"width":4,"height":3},image)),("remember_client",lambda:None),("reporter",lambda:None)):
            m=mock.patch.object(server,target,value);m.start();self.addCleanup(m.stop)
    def test_edits_can_bring_a_picture(self):
        for look,want in (("viewport",("capture_viewport",{})),("draft",("render_preview_image",{"quality":"draft"})),("clay",("render_preview_image",{"quality":"draft","clay":True})),("render",("render_preview_image",{}))):
            self.sent.clear();text,image=asyncio.run(server.run_tool("apply_edits",{"calls":[],"preview":look}))
            self.assertEqual(self.sent,[("apply_edits",{"calls":[]}),want]);self.assertEqual(json.loads(text.text)["preview"]["shown_size"],[4,3])
    def test_without_the_option_nothing_is_rendered(self):
        self.assertEqual(len(asyncio.run(server.run_tool("apply_edits",{"calls":[]}))),1);self.assertEqual(len(self.sent),1)
    def test_a_failed_picture_never_hides_that_the_edits_were_applied(self):
        self.fail="capture_viewport";out,=asyncio.run(server.run_tool("apply_edits",{"calls":[],"preview":"viewport"}))
        data=json.loads(out.text);self.assertEqual(data["applied"],1);self.assertIn("no picture",data["preview_error"])
class Waiting(unittest.TestCase):
    def test_short_jobs_are_noticed_quickly_and_long_ones_are_not_polled_often(self):
        naps=[]
        async def nap(s):naps.append(s)
        with mock.patch.object(server.asyncio,"sleep",nap),mock.patch.object(server,"post",lambda *a:{"n":len(naps)}):
            asyncio.run(server.poll("x",{},lambda s:s["n"]>=12,60,0.5,None,None))
        self.assertLessEqual(naps[0],0.1);self.assertLess(sum(naps[:3]),0.4);self.assertEqual(naps[-1],0.5);self.assertEqual(naps,sorted(naps))
if __name__=="__main__":unittest.main()
