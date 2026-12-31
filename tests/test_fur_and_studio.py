"""Fur, studio, mesh smoothing, selection by shape, aiming and errors that name the right argument."""
import asyncio, json, math, sys, types, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load
import server

def near(a,b,e=1e-6):return all(abs(x-y)<e for x,y in zip(a,b))
class Base(unittest.TestCase):
    def setUp(self):self.p,self.c4d=load()

class Meshes(Base):
    def test_the_tags_that_hold_points_and_polygons_do_not_block_new_faces(self):
        """Cinema 4D 2027 lists them on every mesh, so new faces were always refused."""
        for i,n in enumerate(("Tpoint","Tpolygon","Tphong","Tuvw")):setattr(self.c4d,n,5600+i)
        mesh=lambda *kinds:types.SimpleNamespace(GetTags=lambda:[types.SimpleNamespace(GetType=lambda k=k:k,GetName=lambda:"t") for k in kinds])
        self.assertTrue(self.p.topology_safe(mesh(5600,5601,5602)));self.assertFalse(self.p.topology_safe(mesh(5600,5603)))
        named=types.SimpleNamespace(GetTags=lambda:[types.SimpleNamespace(GetType=lambda:5603,GetName=lambda:"UVW")])
        self.assertEqual(self.p.topology_tags(named),["UVW"])
    def test_a_built_in_tag_is_found_without_a_typed_plugin(self):
        """FindPlugin(5612, TAG) is None for Phong, although Cinema 4D can create it."""
        made=[];self.p.is_scripted=lambda e:False
        self.c4d.plugins.FindPlugin=lambda pid,kind=None:object() if pid==5612 and kind is None else None
        self.c4d.BaseTag=lambda pid:made.append(pid) or "tag"
        self.assertEqual(self.p.new_object({"kind":"tag","type_id":5612}),"tag")
        with self.assertRaisesRegex(ValueError,"unavailable"):self.p.new_object({"kind":"tag","type_id":99})
        self.assertEqual(made,[5612])
    def test_a_type_of_another_kind_is_a_clear_error(self):
        class Refused(BaseException):pass
        self.c4d.plugins.FindPlugin=lambda pid,kind=None:object()
        def refuse(pid):raise Refused("could not allocate")
        self.c4d.BaseTag=refuse
        with self.assertRaisesRegex(ValueError,"not a tag"):self.p.new_object({"kind":"tag","type_id":5159})
    def grid(self,n=9):
        pts=[(float(x),(.4 if (x+y)%2 else -.4) if 0<x<n-1 and 0<y<n-1 else 0.0,float(y)) for y in range(n) for x in range(n)]
        return pts,[(y*n+x,y*n+x+1,(y+1)*n+x+1,(y+1)*n+x) for y in range(n-1) for x in range(n-1)]
    def test_relax_flattens_bumps_and_keeps_the_border(self):
        pts,faces=self.grid();out=self.p.relax(pts,faces,10)
        self.assertLess(max(abs(p[1]) for p in out),.12);self.assertEqual(out[0],pts[0]);self.assertEqual(out[4],pts[4])
    def test_relax_only_moves_the_chosen_points(self):
        pts,faces=self.grid();out=self.p.relax(pts,faces,5,{40});self.assertEqual([i for i,(a,b) in enumerate(zip(pts,out)) if a!=b],[40])
    def test_relax_does_not_shrink_a_closed_mesh(self):
        n,k=24,11;ring=lambda i,j:(math.sin(math.pi*(i+1)/(k+1))*math.cos(2*math.pi*j/n),math.cos(math.pi*(i+1)/(k+1)),math.sin(math.pi*(i+1)/(k+1))*math.sin(2*math.pi*j/n))
        c=[ring(i,j) for i in range(k) for j in range(n)]+[(0.0,1.0,0.0),(0.0,-1.0,0.0)]
        f=[(i*n+j,i*n+(j+1)%n,(i+1)*n+(j+1)%n,(i+1)*n+j) for i in range(k-1) for j in range(n)]+[(k*n,j,(j+1)%n) for j in range(n)]+[(k*n+1,(k-1)*n+j,(k-1)*n+(j+1)%n) for j in range(n)]
        radii=[math.dist(p,(0,0,0)) for p in self.p.relax(c,f,20)];self.assertGreater(min(radii),.93);self.assertLess(max(radii),1.07)
    def test_separate_pieces_of_a_mesh_are_found(self):
        self.assertEqual(self.p.mesh_pieces([(0,1,2,2),(3,4,5,5),(2,1,6,6)]),[[0,2],[1]])

class Shapes(Base):
    def ok(self,where,point,normal=(0,1,0),**k):return self.p.shape_test(where,**k)(point,normal)
    def test_sphere_and_box(self):
        self.assertTrue(self.ok({"sphere":{"center":[1,0,0],"radius":2}},(2,0,0)));self.assertFalse(self.ok({"sphere":{"center":[1,0,0],"radius":2}},(4,0,0)))
        self.assertTrue(self.ok({"box":{"min":[0,0,0],"max":[1,1,1]}},(.5,1,0)));self.assertFalse(self.ok({"box":{"min":[0,0,0],"max":[1,1,1]}},(.5,1.1,0)))
    def test_facing_uses_the_normal(self):
        where={"facing":{"direction":[0,5,0],"angle":math.radians(30)}}
        self.assertTrue(self.ok(where,(0,0,0),(0,1,0)));self.assertFalse(self.ok(where,(0,0,0),(1,0,0)))
        with self.assertRaisesRegex(ValueError,"polygons"):self.ok(where,(0,0,0),None)
    def test_conditions_combine_and_invert(self):
        where={"box":{"min":[0,0,0],"max":[9,9,9]},"sphere":{"center":[0,0,0],"radius":3}}
        self.assertFalse(self.ok(where,(8,0,0)));self.assertTrue(self.ok({**where,"invert":True},(8,0,0)))
        self.assertFalse(self.ok({"inside":"x"},(1,1,1),inside=lambda p:False));self.assertTrue(self.ok({"inside":"x"},(1,1,1),inside=lambda p:True))
    def test_an_empty_shape_is_refused(self):
        with self.assertRaisesRegex(ValueError,"inside, sphere, box or facing"):self.p.shape_test({"invert":True})

class Aim(Base):
    def test_look_rotation(self):
        look=self.p.look_rotation
        self.assertTrue(near(look((0,0,0),(0,0,9)),(0,0,0)));self.assertTrue(near(look((0,0,0),(5,0,0)),(-math.pi/2,0,0)));self.assertTrue(near(look((0,0,0),(0,0,-3)),(-math.pi,0,0)) or near(look((0,0,0),(0,0,-3)),(math.pi,0,0)))
        self.assertTrue(near(look((1,1,1),(1,6,1)),(0,math.pi/2,0)))
        with self.assertRaisesRegex(ValueError,"same place"):look((1,1,1),(1,1,1))
    def test_rotation_and_look_at_exclude_each_other(self):
        with self.assertRaisesRegex(ValueError,"look_at or rotation"):self.p.set_xform(None,{"look_at":[0,0,0],"rotation":[0,0,0]})

class Fur(Base):
    def test_the_look_is_the_same_at_any_size(self):
        a,b=self.p.fur_settings(100,{}),self.p.fur_settings(200,{})
        self.assertAlmostEqual(b["length"],2*a["length"]);self.assertAlmostEqual(b["thickness"],2*a["thickness"]);self.assertAlmostEqual(b["density"],a["density"]/4)
    def test_the_bear_of_the_test_is_the_plush_style(self):
        s=self.p.fur_settings(225,{});self.assertTrue(9<s["length"]<13);self.assertTrue(3<s["density"]<4);self.assertTrue(.1<s["thickness"]<.16)
    def test_styles_and_own_values(self):
        short,plush,long=(self.p.fur_settings(100,{"style":s})["length"] for s in("short","plush","long"));self.assertTrue(short<plush<long)
        s=self.p.fur_settings(100,{"length":3,"density":2});self.assertEqual(s["length"],3);self.assertAlmostEqual(s["density"],2*self.p.fur_settings(100,{})["density"])

    def test_a_wrong_color_is_named(self):
        for bad in("#zz","red"):
            with self.assertRaisesRegex(ValueError,"#RRGGBB"):self.p.setup_color(bad)
        for good in("#D98A45","#fff",[.1,.2,.3]):self.assertEqual(self.p.setup_color(good),good)
    def test_a_coarse_skin_is_refined_for_a_clean_edge(self):
        self.assertEqual(self.p.skin_levels(100000,200,10),0);self.assertGreaterEqual(self.p.skin_levels(800,200,10),1);self.assertLessEqual(6*4**self.p.skin_levels(6,200,.001),60000)
class Studio(Base):
    def test_lights_grow_with_the_subject(self):
        a,b=self.p.studio_layout(100,100,1),self.p.studio_layout(200,200,1)
        for x,y in zip(a["lights"],b["lights"]):
            self.assertTrue(near([2*v for v in x["position"]],y["position"]));self.assertAlmostEqual(2*x["size"],y["size"]);self.assertEqual(x["intensity"],y["intensity"])
    def test_the_subject_fits_the_camera(self):
        for aspect in(16/9,1,9/16):
            c=self.p.studio_layout(100,140,aspect);half=math.atan(18/c["focal"]*min(1,1/aspect));self.assertGreater(c["distance"]*math.sin(half),70)
    def test_exposure_is_in_stops(self):
        a,b=self.p.studio_layout(100,100,1),self.p.studio_layout(100,100,1,1);self.assertAlmostEqual(b["lights"][0]["intensity"],2*a["lights"][0]["intensity"])

class Hints(Base):
    schema={"type":"object","properties":{"id":{"type":"string"},"parent":{"type":"string"},"name":{"type":"string"}},"required":["id"],"additionalProperties":False}
    def both(self,schema,args,pattern):
        with self.assertRaisesRegex(ValueError,pattern):self.p.validate(schema,args)
        with self.assertRaisesRegex(ValueError,pattern):server.check_arguments(schema,args)
    def test_a_similar_name_is_suggested(self):self.both(self.schema,{"id":"x","new_parent":"y"},"unknown field new_parent.*Did you mean parent")
    def test_the_only_missing_field_is_suggested(self):
        self.both({"type":"object","properties":{"parameters":{"type":"array"},"id":{"type":"string"}},"required":["id","parameters"],"additionalProperties":False},{"id":"x","keys":[]},"unknown field keys; missing parameters.*Did you mean parameters")
    def test_otherwise_the_accepted_names_are_listed(self):self.both(self.schema,{"id":"x","zzzz":1},"unknown field zzzz.*Accepted: id, name, parent")
    def test_missing_fields_are_all_named(self):self.both({**self.schema,"required":["id","name"]},{},"missing id, name")
    def test_the_client_gets_these_messages(self):
        text=asyncio.run(self.answer("set_transform",{"identifier":"x"}));self.assertIn("missing id",text);self.assertIn("identifier",text)
    def test_wrong_types_are_still_refused_before_cinema_4d(self):
        with mock.patch.object(server,"invoke",side_effect=AssertionError("reached Cinema 4D")):self.assertIn("name",asyncio.run(self.answer("new_document",{"name":5})))
    async def answer(self,name,args):
        from mcp.shared.memory import create_connected_server_and_client_session as connect
        async with connect(server.server) as client:
            r=await client.call_tool(name,args);self.assertTrue(r.isError);return r.content[0].text

class Catalog(Base):
    def test_new_tools_work_in_batches(self):self.assertLessEqual({"create_fur","create_studio"},self.p.BATCH_EDITS&set(self.p.TOOLS))
    def test_new_options_are_offered(self):
        props=lambda n:self.p.TOOLS[n]["inputSchema"]["properties"]
        self.assertIn("look_at",props("set_transform"));self.assertIn("look_at",props("create_entity"));self.assertIn("where",props("set_mesh_selection"))
        self.assertIn("relax",props("send_modeling_command")["command"]["enum"]);self.assertIn("redshift_fur",props("create_entity")["kind"]["enum"])
if __name__=="__main__":unittest.main()
