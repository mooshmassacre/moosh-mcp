"""Measuring and trying edits on a copy of the scene, in a Cinema 4D without a window."""
import asyncio, base64, json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import fake_c4d, server

class Prepare(unittest.TestCase):
    """The part inside the open Cinema 4D: only a copy leaves it."""
    def setUp(self):
        self.p,self.c4d=fake_c4d.load();folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name).resolve();self.p.STATE_DIR=self.root/"state"
        self.doc=self.c4d.document;self.doc.GetDocumentPath=lambda:"/work";self.doc.GetDocumentName=lambda:"can.c4d"
        self.doc.GetTime=lambda:mock.Mock(GetFrame=lambda fps:12);self.doc.GetFps=lambda:30
        self.nodes=[fake_c4d.Node(n) for n in ("Can","Drops")]
        for n in self.nodes:n.doc=self.doc
        self.doc.objects=self.nodes
        self.p.scene_entities=lambda doc:list(doc.objects)
        self.p.unique_key=lambda o:o.name.encode();self.p.owner=lambda o:self.doc;self.p.active=lambda:self.doc
        def save(doc,path):path.write_text("copy");return {}
        self.p.save_copy=save;self.p.bench_python=lambda:self.root/"c4dpy";self.p.plugin_roots=lambda:[]
    def ask(self,name="measure_scene",**p):return self.p.dispatch(name,p)
    def test_writes_a_private_copy_and_leaves_the_project_alone(self):
        job=self.ask();folder=Path(job["folder"]);data=json.loads((folder/"job.json").read_text())
        self.assertEqual(folder.parent,self.p.STATE_DIR/"bench");self.assertEqual((folder/"scene.c4d").read_text(),"copy")
        self.assertEqual((data["tool"],data["frame"],data["project"]),("measure_scene",12,"/work"));self.assertEqual(self.doc.steps,[])
        if os.name!="nt":self.assertEqual(folder.stat().st_mode&0o777,0o700)
    def test_ids_are_sent_as_positions_and_mean_the_same_in_the_copy(self):
        drops=self.p.handle(self.nodes[1]);data=json.loads((Path(self.ask(graph=drops)["folder"])/"job.json").read_text())
        self.assertEqual(data["handles"][drops],[1,1,"Drops"])
        twins=[fake_c4d.Node(n) for n in ("Can","Drops")];copy=mock.Mock(objects=twins);self.p.HANDLE_MAP.clear();self.p.HANDLE_INDEX.clear()
        self.p.adopt_handles(copy,data["handles"]);self.assertIs(self.p.HANDLE_MAP[drops],twins[1]);self.assertEqual(self.p.handle(twins[1]),drops)
    def test_a_copy_in_another_order_is_refused(self):
        with self.assertRaisesRegex(RuntimeError,"does not match"):self.p.adopt_handles(mock.Mock(objects=[fake_c4d.Node("Drops"),fake_c4d.Node("Can")]),{"a":[1,1,"Drops"]})
    def test_objects_that_show_geometry_now_must_show_it_in_the_copy_too(self):
        """A copy whose generators were not built gave 1 ms per frame instead of 300."""
        self.p.shown_size=lambda o:(8,6) if o.name=="Drops" else (0,0);data=json.loads((Path(self.ask()["folder"])/"job.json").read_text())
        self.assertEqual([data["handles"][k][2] for k in data["filled"]],["Drops"])
        sizes={"Drops":(0,0)};dirty=[]
        for n in self.nodes:n.SetDirty=lambda flag,n=n:(dirty.append(n.name),sizes.update({n.name:self.later}))
        self.p.shown_size=lambda o:sizes.get(o.name,(0,0));self.p.evaluate=lambda *a:1.0
        self.later=(8,6);self.p.settle_copy(self.doc,12,data["filled"]);self.assertEqual(dirty,["Drops"])
        self.later=(0,0);sizes["Drops"]=(0,0)
        with self.assertRaisesRegex(RuntimeError,"Drops"):self.p.settle_copy(self.doc,12,data["filled"])
    def test_wrong_requests_are_answered_before_anything_is_copied(self):
        for name,args,why in (("measure_scene",{"start":9,"end":3},"range"),("measure_scene",{"start":0,"end":500},"range"),("measure_scene",{"graph":"nope"},"handle"),
                              ("test_on_copy",{},"calls or against"),("test_on_copy",{"against":"/x.c4d"},"trusted"),("test_on_copy",{"calls":[{"name":"save_document","arguments":{}}]},"Not allowed"),
                              ("test_on_copy",{"calls":[{"name":"create_entity","arguments":{"kind":"cube","name":"c"}},{"name":"set_transform","arguments":{"id":"x","place":[1,2,3]}}]},"Edit 1 .*place")):
            with self.assertRaisesRegex((ValueError,PermissionError),why):self.ask(name,**args)
        self.assertFalse((self.p.STATE_DIR/"bench").exists())
    def test_references_are_left_for_the_copy(self):
        self.ask("test_on_copy",calls=[{"name":"create_entity","arguments":{"kind":"cube","name":"c"}},{"name":"set_transform","arguments":{"id":"$0.id","position":"$0.position"}}])
    def test_profile_also_rules_the_edits_inside(self):
        self.p.PROFILE="inspect"
        with self.assertRaises(PermissionError):self.p.require_profile("test_on_copy",{"calls":[{"name":"create_entity","arguments":{}}]})
        self.p.require_profile("measure_scene",{})
    def test_batch_cannot_contain_them(self):
        with self.assertRaisesRegex(ValueError,"on its own"):self.p.dispatch("run_batch",{"calls":[{"name":"measure_scene","arguments":{}}]})
    def test_forgotten_copies_are_cleared_but_fresh_ones_stay(self):
        old,new=Path(self.ask()["folder"]),Path(self.ask()["folder"]);os.utime(old,(1,1));(old.parent/"note.txt").write_text("not ours");self.ask()
        self.assertFalse(old.exists());self.assertTrue(new.exists());self.assertTrue((old.parent/"note.txt").exists())

class Numbers(unittest.TestCase):
    def setUp(self):self.p,self.c4d=fake_c4d.load()
    def test_frame_times_use_the_middle_value(self):
        self.assertEqual(self.p.frame_times([10.0,12.0,300.0,11.0,10.5]),{"median":11.0,"fastest":10.0,"slowest":300.0})
    def test_part_cost_is_what_it_adds_to_the_parts_before_it(self):
        rows=self.p.own_costs([(0,50.0),(1,20.0),(2,15.0),(1,25.0)]);self.assertEqual(rows,[5.0,5.0,15.0,25.0])
    def test_shared_inputs_never_give_a_negative_cost(self):self.assertEqual(self.p.own_costs([(0,30.0),(1,28.0),(1,29.0)])[0],0.0)
    def test_picture_difference(self):
        class Bitmap:
            def __init__(self,f):self.f=f
            def GetBw(self):return 4
            def GetBh(self):return 2
            def GetPixel(self,x,y):return self.f(x,y)
        same=Bitmap(lambda x,y:(10,10,10));half=Bitmap(lambda x,y:(10,10,10) if x<2 else (110,10,10))
        self.assertEqual(self.p.picture_difference(same,same),{"changed_percent":0.0,"average_difference":0.0})
        self.assertEqual(self.p.picture_difference(same,half)["changed_percent"],50.0)

WORKER='''import json,os,sys,time
from pathlib import Path
here=Path(__file__).parent;mode=(here/"mode").read_text()
if mode=="crash":print("Segmentation fault",flush=True);os._exit(3)
if mode=="hang":(here/"pid").write_text(str(os.getpid()));time.sleep(60)
if mode=="error":out={"ok":False,"error":"ValueError: no"}
else:out={"ok":True,"result":{"frame_ms":{"median":5}},"images":["before.png","after.png"] if mode=="images" else []}
for n in out.get("images",[]):(here/n).write_bytes(b"PNG"+n.encode())
(here/"r.tmp").write_text(json.dumps(out));os.replace(here/"r.tmp",here/"result.json")
if mode=="lingers":time.sleep(60)
'''
class Run(unittest.TestCase):
    """The adapter starts, watches and ends the second Cinema 4D. A plain Python stands in for it."""
    def setUp(self):
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);self.state=Path(folder.name).resolve()
        p=mock.patch.object(server,"STATE",self.state);p.start();self.addCleanup(p.stop)
    def go(self,mode,seconds=20,folder=None):
        folder=folder or self.state/"bench/job-1";folder.mkdir(parents=True,exist_ok=True);(folder/"worker.py").write_text(WORKER);(folder/"mode").write_text(mode);self.folder=folder
        with mock.patch.object(server,"invoke",lambda *a,**k:{"folder":str(folder),"python":sys.executable,"modules":""}),mock.patch.object(server,"BENCH_SECONDS",seconds),mock.patch.object(server,"C4DPY",(Path(sys.executable).name,)):
            return server.run_on_copy("measure_scene",{},None)
    def test_result_comes_back_and_the_copy_is_removed(self):
        result,images=self.go("fine");self.assertEqual((result,images),({"frame_ms":{"median":5}},[]));self.assertFalse(self.folder.exists())
    def test_pictures_arrive_in_order(self):
        _,images=self.go("images");self.assertEqual([base64.b64decode(i.data) for i in images],[b"PNGbefore.png",b"PNGafter.png"])
    def test_errors_and_crashes_are_told_apart(self):
        with self.assertRaisesRegex(RuntimeError,"ValueError: no"):self.go("error")
        with self.assertRaisesRegex(RuntimeError,"closed unexpectedly.*Segmentation"):self.go("crash")
        self.assertFalse(self.folder.exists())
    def test_time_limit_ends_the_second_program(self):
        start=time.monotonic();pid=[]
        real=server.shutil.rmtree
        def keep(path,**k):pid.append(int((Path(path)/"pid").read_text()));real(path,**k)
        with mock.patch.object(server.shutil,"rmtree",keep),self.assertRaisesRegex(RuntimeError,"took longer"):self.go("hang",2)
        self.assertLess(time.monotonic()-start,15)
        if os.name!="nt":
            with self.assertRaises(ProcessLookupError):os.kill(pid[0],0)
    def test_program_that_does_not_close_is_not_waited_for(self):
        start=time.monotonic();self.go("lingers");self.assertLess(time.monotonic()-start,15)
    def test_only_the_private_folder_and_c4dpy_are_accepted(self):
        other=self.state/"elsewhere";other.mkdir()
        with self.assertRaisesRegex(RuntimeError,"Unexpected"):self.go("fine",folder=other)
        self.assertTrue(other.exists())
        with mock.patch.object(server,"invoke",lambda *a,**k:{"folder":str(self.state/"bench/job-1"),"python":"/bin/sh","modules":""}),self.assertRaisesRegex(RuntimeError,"Unexpected"):server.run_on_copy("measure_scene",{},None)

if __name__=="__main__":unittest.main()
