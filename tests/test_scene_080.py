"""Offline regressions for scene-parity helpers. Native SDK behavior still needs Cinema 4D."""
import types, unittest
from unittest import mock
import fake_c4d

class SceneParity(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=fake_c4d.load()

    def test_topology_validation(self):
        self.assertEqual(self.p.mesh_faces([[0,1,2],[0,2,3,3],[0,1,2,3]],4),
                         [(0,1,2,2),(0,2,3,3),(0,1,2,3)])
        for invalid in ([[0,0,1]],[[0,1,4]],[[True,1,2]],[[0,1]],[[0,1,2,1]]):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                self.p.mesh_faces(invalid,4)

    def test_shared_edge_maps_both_occurrences(self):
        poly=lambda a,b,c,d:types.SimpleNamespace(a=a,b=b,c=c,d=d)
        edges=self.p.mesh_edge_map([poly(0,1,2,2),poly(2,1,3,3)])
        self.assertEqual(len(edges),5)
        self.assertEqual(next(e for e in edges if e["vertices"]==[1,2])["indices"],[1,4])
        self.assertTrue(all(i not in (2,6) for e in edges for i in e["indices"]))

    def test_renderer_validates_video_post_renderer_flag(self):
        self.c4d.plugins.FindPlugin=lambda *a:types.SimpleNamespace(GetInfo=lambda:self.c4d.PLUGINFLAG_VIDEOPOST_ISRENDERER)
        self.assertEqual(self.p.renderer_id(12345),12345)
        self.c4d.plugins.FindPlugin=lambda *a:types.SimpleNamespace(GetInfo=lambda:0)
        with self.assertRaisesRegex(ValueError,"Unknown/unavailable"):self.p.renderer_id(12345)
        self.c4d.plugins.FindPlugin=lambda *a:None
        with self.assertRaises(ValueError):self.p.renderer_id(54321)

    def test_world_position_preserves_existing_matrix_basis(self):
        self.c4d.Vector=lambda *v:tuple(v)
        matrix=types.SimpleNamespace(off=(1,2,3),v1="axis1",v2="axis2",v3="axis3")
        obj=types.SimpleNamespace(GetMg=lambda:matrix,SetMg=mock.Mock())
        self.p.set_xform(obj,{"space":"global","position":[8,9,10]})
        obj.SetMg.assert_called_once_with(matrix)
        self.assertEqual((matrix.off,matrix.v1,matrix.v2,matrix.v3),((8,9,10),"axis1","axis2","axis3"))

    def test_transform_sampling_evaluates_clone_only(self):
        target=object()
        clone=mock.Mock()
        clone.GetFps.return_value=24
        clone.ExecutePasses.return_value=True
        doc=mock.Mock()
        doc.GetClone.return_value=clone
        self.c4d.BaseTime=lambda frame,fps:(frame,fps)
        with mock.patch.object(self.p,"object_path",return_value=[0]),mock.patch.object(self.p,"lookup_object_path",return_value=target),mock.patch.object(self.p,"xform",return_value={"position":[0,0,0]}) as xform:
            result=self.p.sample_transforms(doc,object(),[1,10],"local")
        self.assertEqual([x["frame"] for x in result["samples"]],[1,10])
        self.assertEqual(clone.SetTime.call_args_list,[mock.call((1,24)),mock.call((10,24))])
        self.assertEqual(clone.ExecutePasses.call_args_list,[mock.call(None,True,False,False,self.c4d.BUILDFLAGS_NONE)]*2)
        doc.SetTime.assert_not_called()
        xform.assert_called_with(target,"local")

    def test_schema_backwards_compatibility_and_new_arguments(self):
        schemas={t["name"]:t["inputSchema"] for t in self.p.CATALOG}
        for name,args in (
            ("get_transform",{"id":"o"}),
            ("get_transform",{"id":"o","space":"global","frames":[0,12]}),
            ("create_entity",{"name":"old","kind":"cube"}),
            ("create_entity",{"name":"tag","kind":"tag","parent":"obj","type_symbol":"Ttargetexpression"}),
            ("create_entity",{"name":"multi","kind":"spline","points":[[0,0,0],[1,0,0],[0,1,0],[1,1,0]],"segments":[{"count":2},{"count":2}]}),
            ("create_render_data",{"name":"Octane","render_engine":123456}),
            ("set_take_override",{"id":"o","take_name":"T","channel":"position","value":[1,2,3]}),
            ("set_take_override",{"id":"o","take_id":"t","parameter":"PRIM_CUBE_LEN","value":[1,2,3]}),
            ("set_mesh",{"id":"o","vertices":[[1,2,3]]}),
            ("set_mesh",{"id":"o","vertices":[[1,2,3],[0,0,0],[0,1,0]],"faces":[[0,1,2]],"topology_confirm":True}),
            ("set_mesh_selection",{"id":"o","kind":"edges","indices":[0],"edge_index_space":"unique"}),
            ("send_modeling_command",{"id":"s","command":"explode_segments"}),
            ("add_user_data",{"id":"o","name":"Slider","kind":"float","minimum":0,"maximum":100,"unit":"percent","value":50}),
        ):
            self.p.validate(schemas[name],args)

if __name__=="__main__":unittest.main()
