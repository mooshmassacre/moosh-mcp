"""Offline graph policy tests. Real C4D checks belong to the plugin self-test."""
import sys, types, unittest
from unittest import mock
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
import fake_c4d

class Graphs(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=fake_c4d.load()
        self.p.WRITE=True
    def test_catalog_legacy_and_extended_arguments(self):
        tools={t["name"]:t["inputSchema"] for t in self.p.CATALOG}
        self.p.validate(tools["apply_node_material_graph"],{"name":"legacy","engine":"standard"})
        self.p.validate(tools["apply_node_material_graph"],{"id":"material","nodes":[{"key":"tex","asset_id":"net.maxon.pattern.node.effect.blend"}],"disconnect_inputs":[{"node":"shader","port":"color"}]})
        self.p.validate(tools["apply_xpresso_graph"],{"id":"cube","name":"legacy","value":0.5})
        self.p.validate(tools["apply_xpresso_graph"],{"id":"cube","tag":"tag","nodes":[{"key":"ctl","operator":"CONST","parameters":{"GV_CONST_VALUE":2.0}},{"key":"dst","operator":"OBJECT","object":"cube","inputs":[[700,1000]]}],"connections":[{"from":"ctl","out":"#0","to":"dst","in":"#0"}]})
        self.assertIn("list_xpresso_operators",tools)
    def test_text_is_accepted_where_it_cannot_be_code(self):
        """Color space and UV channel could not be set at all; text in other ports can be a script."""
        class Port:
            def __init__(self,name):self.name=name;self.value=None
            def GetId(self):return self.name
            def GetPortValue(self):return None
            def SetPortValue(self,v):self.value=v
        maxon=types.ModuleType("maxon");maxon.Url=type("Url",(),{});maxon.Color=type("Color",(),{})
        with mock.patch.dict(sys.modules,maxon=maxon):
            for name,value,want in (("colorspace","raw","RS_INPUT_COLORSPACE_RAW"),("colorspace","ACEScg","ACEScg"),("com.redshift3d.redshift4c4d.nodes.core.texturesampler.tspace_id","Label","Label"),("com.redshift3d.redshift4c4d.nodes.core.maxonnoise.coord_attribute","","")):
                port=Port(name);self.p.set_port(port,value);self.assertEqual(port.value,want)
            for name,value in (("code","float x;"),("tspace_id","a\nb"),("colorspace","x"*201)):
                with self.assertRaises(ValueError):self.p.set_port(Port(name),value)
    def test_surface_validation(self):
        good=self.p.surface_values({"roughness":0.25,"metalness":0.9,"ior":1.45})
        self.assertEqual(good,{"roughness":0.25,"metalness":0.9,"ior":1.45})
        for args in ({},{"roughness":2},{"metalness":float("nan")},{"ior":0},{"emission_strength":-1},{"enable_luminance":True,"emission_strength":3}):
            with self.assertRaises(ValueError):self.p.surface_values(args)
    def test_surface_matching_does_not_guess(self):
        a,b,c=object(),object(),object()
        with mock.patch.object(self.p,"graph_inputs",return_value=[("net.foo.refl_roughness",a),("foo_roughness",b),("refl_roughness_texture",c)]):
            self.assertEqual(self.p.surface_port(None,"roughness"),("net.foo.refl_roughness",a))
            self.assertIsNone(self.p.surface_port(None,"transmission"))
        with mock.patch.object(self.p,"graph_inputs",return_value=[("a.refl_roughness",a),("b.refl_roughness",b)]):
            with self.assertRaisesRegex(ValueError,"Ambiguous"):self.p.surface_port(None,"roughness")
    def test_select_graph_space(self):
        m=self.c4d.BaseMaterial()
        with mock.patch.object(self.p,"node_spaces",return_value=list(self.p.SPACES)):
            with self.assertRaisesRegex(ValueError,"explicit"):self.p.graph_space_for(m)
            self.assertEqual(self.p.graph_space_for(m,engine="redshift"),"com.redshift3d.redshift4c4d.class.nodespace")
            with self.assertRaisesRegex(ValueError,"disagree"):self.p.graph_space_for(m,"net.maxon.nodespace.standard","redshift")
    def test_connected_input_protection(self):
        maxon=sys.modules["maxon"];maxon.PORT_DIR=types.SimpleNamespace(INPUT=1)
        old=object();src=mock.Mock();dest=mock.Mock()
        dest.GetConnections.return_value=[(old,None)]
        with mock.patch.object(self.p,"graph_port_not_script"),mock.patch.object(self.p,"graph_disconnect_input") as disconnect,mock.patch.object(self.p,"set_port") as setp:
            with self.assertRaisesRegex(ValueError,"connected"):self.p.graph_connect(src,dest)
            src.Connect.assert_not_called();disconnect.assert_not_called()
            self.p.graph_connect(src,dest,True)
            disconnect.assert_called_once_with(dest);src.Connect.assert_called_once_with(dest)
            with self.assertRaisesRegex(ValueError,"connected"):self.p.graph_write_input(dest,0.5)
            setp.assert_not_called()
    def test_xpresso_operators_and_ambiguous_ports(self):
        ops=self.p.xpresso_operators()
        self.assertEqual(self.p.xpresso_operator("CONST"),ops["ID_OPERATOR_CONST"])
        self.assertEqual(self.p.xpresso_operator("compare"),ops["ID_OPERATOR_CMP"])
        for operator in ("PYTHON","ID_OPERATOR_COFFEE","ID_OPERATOR_FORMULA","unknown",self.c4d.ID_OPERATOR_PYTHON):
            with self.assertRaises(PermissionError):self.p.xpresso_operator(operator)
        def port(main,sub):
            return types.SimpleNamespace(GetMainID=lambda:main,GetSubID=lambda:sub,GetName=lambda n:"Input")
        a,b=port(2000,5),port(2000,6)
        node=types.SimpleNamespace(GetInPorts=lambda:[a,b],GetOutPorts=lambda:[])
        with self.assertRaisesRegex(ValueError,"Ambiguous"):self.p.xpresso_port(node,"2000")
        self.assertIs(self.p.xpresso_port(node,"2000:6"),b)
        self.assertIs(self.p.xpresso_port(node,"#0"),a)
    def test_xpresso_input_types(self):
        real=types.SimpleNamespace(GetValueType=lambda:self.c4d.ID_GV_VALUE_TYPE_REAL)
        integer=types.SimpleNamespace(GetValueType=lambda:self.c4d.ID_GV_VALUE_TYPE_INTEGER)
        self.assertEqual(self.p.xpresso_port_value(real,0.5),0.5)
        self.assertEqual(self.p.xpresso_port_value(integer,3.0),3)
        with self.assertRaises(ValueError):self.p.xpresso_port_value(integer,3.2)
        with self.assertRaises(ValueError):self.p.xpresso_port_value(real,"script")
    def test_xpresso_failure_undoes_only_own_edit(self):
        doc=self.c4d.document;doc.steps=["user edit"]
        add=doc.AddUndo
        def undo(kind,obj):add(kind,obj);return True
        with mock.patch.object(doc,"AddUndo",undo):
            with self.assertRaisesRegex(ValueError,"bad"):
                self.p.xpresso_edit(doc,"tag",lambda:(_ for _ in ()).throw(ValueError("bad")))
            self.assertEqual(doc.steps,["user edit"])
            self.assertEqual(self.p.xpresso_edit(doc,"tag",lambda:"ok"),"ok")
            self.assertEqual(len(doc.steps),2)

if __name__=="__main__":unittest.main()
