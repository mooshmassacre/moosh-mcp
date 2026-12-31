"""Hex colors, view transform, draft and clay renders. The numbers come from Cinema 4D 2027."""
import sys, types, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load,Node

class Vec:
    def __init__(self,x=0,y=0,z=0):self.x,self.y,self.z=float(x),float(y),float(z)
    def rgb(self):return [round(v,3) for v in (self.x,self.y,self.z)]
class Case(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.p.WRITE=True;self.c4d.Vector=Vec
        self.asked=[];self.ocio=True
        def transform(v,kind):
            self.asked.append((v.rgb(),kind));return Vec(1.411,.234,-.002) if kind==self.c4d.COLORSPACETRANSFORMATION_OCIO_VIEW_TO_RENDERING else Vec(.648,.164,.044)
        conv=types.SimpleNamespace(IsOcioConverter=lambda:self.ocio,TransformColor=transform)
        self.c4d.document.GetColorConverter=lambda:conv

class Hex(Case):
    def test_hex_is_converted_into_the_render_space(self):
        self.assertEqual(self.p.color("#FF5A1F").rgb(),[.648,.164,.044])
        self.assertEqual(self.asked,[([1.0,.353,.122],self.c4d.COLORSPACETRANSFORMATION_OCIO_SRGB_TO_RENDERING)])
    def test_screen_color_undoes_the_view_and_is_never_negative(self):
        self.assertEqual(self.p.color("screen:#ff5a1f").rgb(),[1.411,.234,0.0])
        self.assertEqual(self.asked[0][1],self.c4d.COLORSPACETRANSFORMATION_OCIO_VIEW_TO_RENDERING)
    def test_short_hex(self):
        self.p.color("#f00");self.assertEqual(self.asked[0][0],[1,0,0])
    def test_numbers_stay_untouched(self):
        self.assertEqual(self.p.color([.1,.2,.3]).rgb(),[.1,.2,.3]);self.assertEqual(self.asked,[])
    def test_document_without_color_management_uses_the_plain_value(self):
        self.ocio=False;self.assertEqual(self.p.color("#FF5A1F").rgb(),[1.0,.353,.122])
        with self.assertRaisesRegex(ValueError,"OpenColorIO"):self.p.color("screen:#FF5A1F")
    def test_wrong_text_is_refused(self):
        for bad in ("FF5A1F","#12","#GG0000","red","screen:red","#FF5A1F00"):
            with self.assertRaisesRegex(ValueError,"#RRGGBB",msg=bad):self.p.color(bad)

class Where(Case):
    def convert(self,kind,value):
        obj=types.SimpleNamespace(GetParameter=lambda *_:Vec());did=types.SimpleNamespace(GetDepth=lambda:1);level=types.SimpleNamespace(dtype=getattr(self.c4d,kind))
        return self.p.convert(obj,type("Did",(),{"GetDepth":lambda _:1,"__getitem__":lambda _,i:level})(),{},value)
    def test_color_parameter_accepts_hex_and_a_position_does_not(self):
        self.assertEqual(self.convert("DTYPE_COLOR","#FF5A1F").rgb(),[.648,.164,.044])
        with self.assertRaises(ValueError):self.convert("DTYPE_VECTOR","#FF5A1F")
    def test_surface_accepts_hex(self):
        self.p.surface_values({"color":"#FF5A1F","emission_color":"screen:#FF5A1F"})
    def test_screen_color_is_refused_for_a_lit_surface(self):
        with self.assertRaisesRegex(ValueError,"emission"):self.p.surface_values({"color":"screen:#FF5A1F"})
    def port(self,value):
        maxon=sys.modules["maxon"];maxon.Color=type("Color",(),{"__init__":lambda s,*v:setattr(s,"v",[round(x,3) for x in v])});maxon.Url=type("Url",(),{})
        port=types.SimpleNamespace(GetPortValue=lambda:value(maxon),GetId=lambda:"base_color",written=None);port.SetPortValue=lambda v:setattr(port,"written",v);return port
    def test_node_port_accepts_hex_only_for_colors(self):
        port=self.port(lambda m:m.Color(0,0,0));self.p.set_port(port,"#FF5A1F");self.assertEqual(port.written.v,[.648,.164,.044])
        port=self.port(lambda m:0.5)
        with self.assertRaisesRegex(ValueError,"color"):self.p.set_port(port,"#FF5A1F")

class Readback(Case):
    def test_node_tools_report_the_value_after_the_commit(self):
        """Inside a transaction a port still returns its old value."""
        sys.modules["maxon"].PORT_DIR=types.SimpleNamespace(INPUT=0)
        state={"old":.5,"new":None}
        port=types.SimpleNamespace(GetPortValue=lambda:state["old"],GetId=lambda:"roughness",GetConnections=lambda _:[])
        port.SetPortValue=lambda v:state.update(new=v)
        def transaction(graph,fn):
            out=fn();state["old"]=state["new"];return out
        with mock.patch.object(self.p,"graph_transaction",transaction),mock.patch.object(self.p,"graph_port_not_script",lambda _:None),mock.patch.object(self.p,"graph_value",lambda v:v):
            self.assertEqual(self.p.write_ports(None,{"roughness":(port,.2)}),{"roughness":.2})

class View(Case):
    NAMES=["ACES 2.0 SDR-video","ACES 1.0 SDR-video","Un-tone-mapped","Log","Raw"]
    def setUp(self):
        super().setUp();self.doc=self.c4d.document;self.doc.GetOcioViewTransformNames=lambda:self.NAMES
    def test_names_and_short_names(self):
        for text,index in (("neutral",2),("aces",0),("ACES 1.0 SDR-video",1),("raw",4)):self.assertEqual(self.p.view_index(self.doc,text),index)
    def test_unknown_name_lists_the_choices(self):
        with self.assertRaisesRegex(ValueError,"Un-tone-mapped"):self.p.view_index(self.doc,"filmic")
    def test_needs_color_management(self):
        self.ocio=False
        with self.assertRaisesRegex(ValueError,"OpenColorIO"):self.p.view_index(self.doc,"neutral")

class Post(dict):
    def GetType(self):return 0
class Quality(Case):
    def setUp(self):
        super().setUp();self.post=Post();P="REDSHIFT_RENDERER_"
        self.k=lambda n:getattr(self.c4d,P+n)
        self.post.update({self.k("UNIFIED_ADAPTIVE_ERROR_THRESHOLD"):.01,self.k("UNIFIED_MIN_SAMPLES"):4,self.k("UNIFIED_MAX_SAMPLES"):1024,self.k("BRUTE_FORCE_GI_NUM_RAYS"):256,self.k("PROGRESSIVE_RENDERING_NUM_PASSES"):1024,self.k("REFLECT_SAMPLES_ENABLED"):True,self.k("ENABLE_AUTOMATIC_SAMPLING"):False,self.k("CAUSTICS_BRUTE_FORCE_GI_NUM_RAYS"):256})
        rs=types.ModuleType("redshift");rs.FindAddVideoPost=lambda rd,_:self.post
        p=mock.patch.dict(sys.modules,redshift=rs);p.start();self.addCleanup(p.stop);self.engine="redshift"
        p=mock.patch.object(self.p,"render_engine",lambda _:self.engine);p.start();self.addCleanup(p.stop)
    def test_draft_loosens_the_noise_limit_and_denoises(self):
        self.p.set_draft(object())
        self.assertEqual([self.post[self.k(n)] for n in ("UNIFIED_ADAPTIVE_ERROR_THRESHOLD","DENOISE_ENABLED","UNIFIED_MAX_SAMPLES","REFLECT_SAMPLES_ENABLED")],[.25,True,64,False])
        self.assertEqual(self.post[self.k("PROGRESSIVE_RENDERING_NUM_PASSES")],64)
    def test_draft_never_raises_a_lower_setting(self):
        self.post[self.k("UNIFIED_ADAPTIVE_ERROR_THRESHOLD")]=.5;self.post[self.k("UNIFIED_MAX_SAMPLES")]=16;self.p.set_draft(object())
        self.assertEqual((self.post[self.k("UNIFIED_ADAPTIVE_ERROR_THRESHOLD")],self.post[self.k("UNIFIED_MAX_SAMPLES")]),(.5,16))
    def test_draft_switches_automatic_sampling_off(self):
        """It is on in new scenes and ignores the limits: a can with drops rendered with up to 8192 samples."""
        auto=self.k("ENABLE_AUTOMATIC_SAMPLING");self.post[auto]=True;self.post[self.k("UNIFIED_MAX_SAMPLES")]=16;self.p.set_draft(object())
        self.assertIs(self.post[auto],False);self.assertEqual((self.post[self.k("UNIFIED_MIN_SAMPLES")],self.post[self.k("UNIFIED_MAX_SAMPLES")]),(4,64))   # the 16 was not in use
    def test_draft_uses_fewer_rays_for_caustics(self):
        rays=self.k("CAUSTICS_BRUTE_FORCE_GI_NUM_RAYS");self.post[rays]=256;self.p.set_draft(object());self.assertEqual(self.post[rays],64)
    def test_draft_needs_redshift(self):
        self.engine="standard"
        with self.assertRaisesRegex(ValueError,"Redshift.*standard"):self.p.set_draft(object())
    def test_clay_uses_one_material_and_its_own_light(self):
        class Obj(Node):
            def __init__(self,kind):super().__init__(str(kind));self.kind=kind;self.data={}
            def __setitem__(self,k,v):self.data[k]=v
            def SetMg(self,m):self.mg=m
        lamp,cube=Obj(self.c4d.Orslight),Obj(self.c4d.Ocube);snap=self.c4d.document;snap.objects=[lamp,cube]
        for o in snap.objects:o.doc=snap
        added=[];snap.InsertObject=added.append;snap.GetActiveBaseDraw=lambda:None;self.c4d.BaseObject=Obj;self.c4d.utils.HPBToMatrix=lambda v:"turn"
        self.p.set_clay(snap,object())
        self.assertTrue(self.post[self.k("MATERIAL_OVERRIDE_ENABLED")])
        self.assertEqual(lamp.data,{self.c4d.ID_BASEOBJECT_GENERATOR_FLAG:False});self.assertEqual(cube.data,{})
        self.assertEqual([o.data[self.c4d.REDSHIFT_LIGHT_TYPE] for o in added],[self.c4d.REDSHIFT_LIGHT_TYPE_DOME,self.c4d.REDSHIFT_LIGHT_TYPE_PHYSICAL_INFINITE])

class Catalog(Case):
    def test_tools_offer_the_new_options(self):
        tools={t["name"]:t["inputSchema"]["properties"] for t in self.p.CATALOG}
        for name in ("render_preview_image","start_render","start_queued_render","render_to_file_blocking"):self.assertLessEqual({"quality","clay"},set(tools[name]),name)
        self.assertNotIn("clay",tools["capture_viewport"]);self.assertIn("view_transform",tools["set_document_settings"])
        for name,args in (("set_material_surface",{"id":"a","color":"#FF5A1F"}),("animate_parameter",{"id":"a","parameter":"X","keys":[{"frame":0,"value":"#FF5A1F"}]})):
            self.p.validate(next(t for t in self.p.CATALOG if t["name"]==name)["inputSchema"],args)

if __name__=="__main__":unittest.main()
