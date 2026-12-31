"""Bugs found while modeling with 0.8.0 in Cinema 4D 2027."""
import unittest
from unittest import mock
from fake_c4d import load,Node

def without(c4d,*names):
    """The fake module invents unknown constants; the real one does not have these."""
    invent=type(c4d).__getattr__
    def lookup(self,name):
        if name in names:raise AttributeError(f"module 'c4d' has no attribute '{name}'")
        return invent(self,name)
    c4d.__class__=type("Module2027",(type(c4d),),{"__getattr__":lookup})

class Case(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.p.WRITE=True
        without(self.c4d,"CHECKISRUNNING_INTERNALRENDERING","CHECKISRUNNING_PAINTER")

class NestedParameters(Case):
    """Controls of Scene Nodes objects spell their names in the ID: [777, "caus", "tics", 1], up to 13 levels."""
    IDS=[777,1667331443,1953063795,1]
    class Level:
        def __init__(self,id,dtype=0,creator=0):self.id=id;self.dtype=dtype
    class Did(list):
        def GetDepth(self):return len(self)
    def test_an_id_that_the_description_gave_is_accepted(self):
        self.assertEqual(self.p.param_ids(self.IDS),self.IDS)
        self.assertEqual(self.p.param_ids([777]*13),[777]*13)
        self.assertEqual(self.p.param_ids(",".join(map(str,self.IDS))),self.IDS)
        self.c4d.DescLevel=self.Level;self.c4d.DescID=lambda *levels:self.Did(levels)
        self.assertEqual(self.p.desc_parts(self.p.descid(self.IDS)),self.IDS)
    def test_one_component_of_a_nested_vector(self):
        c=self.c4d;c.DescLevel=self.Level;c.DescID=lambda *levels:self.Did(levels)
        full=self.Did(self.Level(i) for i in self.IDS)
        obj=type("Obj",(),{"GetDescription":lambda _,flags:[({},full,None)]})()
        did,bc=self.p.find_param(obj,self.IDS+[c.VECTOR_Y]);self.assertIsNone(bc)
        self.assertEqual(self.p.desc_parts(did),self.IDS+[c.VECTOR_Y]);self.assertEqual(did[-1].dtype,c.DTYPE_REAL)
    def test_endless_ids_are_refused(self):
        for bad in ([],[1]*33):
            with self.assertRaisesRegex(ValueError,"Invalid"):self.p.param_ids(bad)
            with self.assertRaisesRegex(ValueError,"Invalid"):self.p.descid(bad)

class Busy(Case):
    def running(self,*names):
        flags={getattr(self.c4d,"CHECKISRUNNING_"+n) for n in names};self.c4d.CheckIsRunning=lambda f:f in flags
    def test_sampling_works_without_the_old_constant(self):
        class Clone:
            def GetFps(self):return 30
            def SetTime(self,_):pass
            def ExecutePasses(self,*_):return True
        doc=type("Doc",(),{"GetClone":lambda _:Clone()})()
        self.c4d.BaseTime=lambda *a:a
        self.p.object_path=lambda _:[0];self.p.lookup_object_path=lambda *_:object();self.p.xform=lambda *_:{"position":[1,2,3]}
        self.assertEqual([s["frame"] for s in self.p.sample_transforms(doc,object(),[0,5],"local")["samples"]],[0,5])
    def test_edits_run_when_nothing_renders(self):
        self.p.check_write()
    def test_picture_viewer_render_is_named(self):
        self.running("EXTERNALRENDERING")
        for call in (self.p.check_write,lambda:self.p.sample_transforms(None,None,[1],"local")):
            with self.assertRaisesRegex(RuntimeError,"busy.*Picture Viewer"):call()
    def test_viewport_render_is_noticed_and_named(self):
        self.running("EDITORRENDERING")
        with self.assertRaisesRegex(RuntimeError,"busy.*viewport.*no edit was made"):self.p.check_write()

class Handles(Case):
    """Undo replaces an entity with a twin that has the same internal ID."""
    def setUp(self):
        super().setUp();self.doc=self.c4d.document
    def add(self,name,doc=None):
        node=Node(name);node.doc=doc or self.doc;node.doc.objects.append(node);return node
    def swap(self,old):
        twin=Node(old.name);twin.doc=old.doc
        old.doc.objects[old.doc.objects.index(old)]=twin;old.doc=None;return twin
    def test_id_follows_the_entity_through_an_undo(self):
        cube=self.add("cube");self.add("other");key=self.p.handle(cube);twin=self.swap(cube)
        self.assertIs(self.p.resolve(key),twin);self.assertEqual(self.p.handle(twin),key)
    def test_id_of_a_material_follows_too(self):
        steel=Node("steel");steel.doc=self.doc;key=self.p.handle(steel)
        twin=Node("steel");twin.doc=self.doc;steel.doc=None;self.doc.GetMaterials=lambda:[twin]
        self.assertIs(self.p.resolve(key),twin)
    def test_id_of_a_tag_follows_too(self):
        cube=self.add("cube");tag=Node("tag");tag.doc=self.doc;key=self.p.handle(tag)
        twin=Node("tag");twin.doc=self.doc;tag.doc=None;cube.GetTags=lambda:[twin]
        self.assertIs(self.p.resolve(key),twin)
    def test_removed_entity_stays_invalid(self):
        cube=self.add("cube");key=self.p.handle(cube);self.doc.objects.remove(cube);cube.doc=None
        with self.assertRaisesRegex(ValueError,"no longer exists"):self.p.resolve(key)
    def test_id_never_moves_to_another_document(self):
        cube=self.add("cube");key=self.p.handle(cube);self.doc.objects.remove(cube);cube.doc=None
        other=type(self.doc)();self.add("cube",other);self.c4d.document=other
        with self.assertRaisesRegex(ValueError,"not in the active document"):self.p.resolve(key)
    def test_entity_of_another_open_document_is_refused(self):
        cube=self.add("cube");key=self.p.handle(cube);self.c4d.document=type(self.doc)()
        with self.assertRaisesRegex(ValueError,"not in the active document"):self.p.resolve(key)
    def test_two_twins_are_not_guessed(self):
        cube=self.add("cube");key=self.p.handle(cube);self.swap(cube);self.add("cube")
        with self.assertRaisesRegex(ValueError,"list entities"):self.p.resolve(key)
    def test_same_name_without_internal_id_is_not_guessed(self):
        cube=self.add("cube");cube.FindUniqueID=lambda _:None;key=self.p.handle(cube);self.swap(cube).FindUniqueID=lambda _:None
        with self.assertRaisesRegex(ValueError,"no longer exists"):self.p.resolve(key)

class Preview(Case):
    def test_large_preview_keeps_its_proportions(self):
        self.assertEqual(self.p.preview_size(2800,1576),(1024,576))
        self.assertEqual(self.p.preview_size(1080,1920),(576,1024))
    def test_small_preview_is_unchanged(self):
        self.assertEqual(self.p.preview_size(960,540),(960,540))
    def test_extreme_shape_stays_renderable(self):
        self.assertEqual(self.p.preview_size(8192,16),(1024,16))
    def test_viewport_capture_hides_editor_drawings(self):
        class Post(dict):
            kind=self.c4d.RDATA_RENDERENGINE_PREVIEWHARDWARE
            def __init__(self,kind=None):self.made=kind
            def __bool__(self):return True   # an empty dict would end the search
            def GetType(self):return self.kind
            def GetNext(self):return None
        self.c4d.documents.BaseVideoPost=Post
        class Settings:
            post=None
            def GetFirstVideoPost(self):return self.post
            def InsertVideoPost(self,post):self.post=post
        fresh,used=Settings(),Settings();used.post=Post()
        for rd in (fresh,used):
            before=rd.post;self.p.hide_editor_drawings(rd)
            if before is not None:self.assertIs(rd.post,before)
            for name in ("HUD","GRID","LIGHT","CAMERA","HANDLES"):
                self.assertIs(rd.post[getattr(self.c4d,"VP_PREVIEWHARDWARE_DISPLAYFILTER_"+name)],False,name)
            for name in ("SPLINE","POLYGON","GENERATOR"):
                self.assertNotIn(getattr(self.c4d,"VP_PREVIEWHARDWARE_DISPLAYFILTER_"+name),rd.post,name)

class Undo(Case):
    def setUp(self):
        super().setUp();self.doc=self.c4d.document;self.p.active=lambda:self.doc
    def edit(self):return self.p.change(self.doc,None,lambda:"done")
    def redraw(self):self.doc.dirty+=4                          # Cinema 4D counts rebuilt caches as changes
    def undo(self):return self.p.dispatch("undo",{})
    def test_works_after_the_redraw_that_follows_an_edit(self):
        self.edit();self.redraw()
        self.assertEqual(self.undo(),{"undone":True});self.assertEqual(self.doc.steps,[])
    def test_works_after_a_batch(self):
        self.p.apply_edits([]);self.redraw()
        self.assertEqual(self.undo(),{"undone":True});self.assertEqual(self.doc.steps,[])
    def test_never_takes_back_what_the_person_did_afterwards(self):
        self.edit();self.redraw();self.doc.user_step("moved a light");steps=list(self.doc.steps)
        with self.assertRaisesRegex(RuntimeError,"Something else changed"):self.undo()
        self.assertEqual(self.doc.steps,steps);self.assertEqual(self.doc.undone,[])
    def test_leaves_the_scene_alone_when_the_person_undid_the_edit_already(self):
        self.doc.user_step("earlier work");self.edit();self.doc.DoUndo();steps=list(self.doc.steps)
        with self.assertRaisesRegex(RuntimeError,"No verified"):self.undo()
        self.assertEqual(self.doc.steps,steps)
    def test_only_the_last_edit_and_only_once(self):
        self.edit();self.edit();self.undo();self.assertEqual(len(self.doc.steps),1)
        with self.assertRaisesRegex(RuntimeError,"No verified"):self.undo()
        self.assertEqual(len(self.doc.steps),1)
    def test_refused_edit_cannot_be_undone_again(self):
        self.doc.user_step("earlier work")
        def fail():raise ValueError("bad value")
        with self.assertRaises(ValueError):self.p.change(self.doc,None,fail)
        with self.assertRaisesRegex(RuntimeError,"No verified"):self.undo()
        self.assertEqual(len(self.doc.steps),1)

class EditorCamera(Case):
    def capture(self,kind):
        source=mock.Mock();snapshot=mock.Mock();bd=source.GetActiveBaseDraw.return_value;bd.GetSceneCamera.return_value=None
        bd.GetEditorCamera.return_value.GetType.return_value=kind
        clone=mock.MagicMock();clone.GetDown.return_value=None;bd.GetEditorCamera.return_value.GetClone.return_value=clone
        snapshot.GetRenderBaseDraw.return_value.GetSceneCamera.return_value=clone
        self.p.set_snapshot_editor_camera(source,snapshot);return snapshot,clone,bd
    def test_redshift_editor_camera_of_2027_is_accepted(self):
        snapshot,clone,bd=self.capture(self.c4d.Orscamera)
        snapshot.InsertObject.assert_called_once_with(clone);clone.SetMg.assert_called_once_with(bd.GetEditorCamera.return_value.GetMg.return_value)   # the view's own matrix can be out of date
    def test_other_cameras_are_still_refused(self):
        with self.assertRaisesRegex(ValueError,"view=render"):self.capture(12345)

if __name__=="__main__":unittest.main()
