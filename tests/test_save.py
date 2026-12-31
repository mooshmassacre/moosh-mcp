"""save_document saves the open project itself. The fake follows what Cinema 4D 2027 was measured to do."""
import sys, tempfile, unittest
from pathlib import Path
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load

class Project:
    """Renaming marks a project as changed; saving this very project clears the mark, saving a clone does not."""
    def __init__(self,folder="",name="Untitled 1",clone=False):self.folder,self.name,self.changed,self.is_clone,self.renames=folder,name,True,clone,0
    def GetDocumentPath(self):return self.folder
    def GetDocumentName(self):return self.name
    def SetDocumentPath(self,v):self.folder=v;self.changed=True;self.renames+=1
    def SetDocumentName(self,v):self.name=v;self.changed=True;self.renames+=1
    def GetChanged(self):return self.changed
    def SetChanged(self):self.changed=True
    def GetClone(self):return Project(self.folder,self.name,True)

class Save(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();self.p.WRITE=True;self.killed=[];self.works=True;self.textures=[]
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.dir=Path(tmp.name).resolve()
        def save(doc,path,flags,kind):
            if not self.works:return False
            Path(path).write_text("clone" if doc.is_clone else "self",encoding="utf-8");doc.changed=False;return True
        self.c4d.documents.SaveDocument=save;self.c4d.documents.KillDocument=self.killed.append
        self.p.scene_textures=lambda doc,resolved=True:[{"filename":f} for f in self.textures]
        self.doc=self.c4d.document=Project()
    def save(self,**a):return self.p.dispatch("save_document",a)
    def test_saving_makes_the_open_project_that_file(self):
        out=self.save(path=str(self.dir/"a.c4d"))
        self.assertEqual((self.doc.folder,self.doc.name,self.doc.changed),(str(self.dir),"a.c4d",False));self.assertEqual(out["path"],str(self.dir/"a.c4d"))
    def test_a_saved_project_can_be_closed(self):
        self.save(path=str(self.dir/"a.c4d"));self.p.resolve=lambda k,document=False:self.doc
        self.assertEqual(self.p.dispatch("close_document",{"id":"any"}),{"closed":True});self.assertEqual(self.killed,[self.doc])
    def test_without_a_path_it_saves_in_place_and_does_not_rename(self):
        self.save(path=str(self.dir/"a.c4d"));n=self.doc.renames;self.doc.changed=True;(self.dir/"a.c4d").write_text("old",encoding="utf-8")
        self.save();self.assertEqual(((self.dir/"a.c4d").read_text(encoding="utf-8"),self.doc.changed,self.doc.renames),("self",False,n))
    def test_a_project_without_a_file_needs_a_path(self):
        with self.assertRaisesRegex(ValueError,"no .c4d file yet"):self.save()
    def test_an_imported_file_is_never_overwritten(self):
        (self.dir/"m.fbx").write_text("fbx",encoding="utf-8");self.doc=self.c4d.document=Project(str(self.dir),"m.fbx")
        with self.assertRaisesRegex(ValueError,"no .c4d file yet"):self.save()
        self.assertEqual((self.dir/"m.fbx").read_text(encoding="utf-8"),"fbx")
    def test_another_existing_file_is_never_overwritten(self):
        (self.dir/"b.c4d").write_text("other",encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"must not exist"):self.save(path=str(self.dir/"b.c4d"))
        self.assertEqual((self.dir/"b.c4d").read_text(encoding="utf-8"),"other")
    def test_a_copy_leaves_the_project_as_it_is(self):
        self.save(path=str(self.dir/"c.c4d"),copy=True)
        self.assertEqual((self.doc.folder,self.doc.name,self.doc.changed,(self.dir/"c.c4d").read_text(encoding="utf-8")),("","Untitled 1",True,"clone"))
        with self.assertRaisesRegex(ValueError,"copy needs a path"):self.save(copy=True)
    def test_a_failed_save_restores_name_and_changed_mark(self):
        self.works=False
        with self.assertRaisesRegex(RuntimeError,"Save failed"):self.save(path=str(self.dir/"a.c4d"))
        self.assertEqual((self.doc.folder,self.doc.name,self.doc.changed),("","Untitled 1",True))
    def test_relative_textures_left_in_the_old_folder_are_reported(self):
        old=self.dir/"old";old.mkdir();self.doc=self.c4d.document=Project(str(old),"a.c4d");self.textures=["tex.png",str(self.dir/"abs.png")]
        self.assertEqual(self.save(path=str(self.dir/"a.c4d"))["relative_textures"],["tex.png"])
        self.assertNotIn("relative_textures",self.save())
    def test_the_schema_allows_saving_without_a_path(self):
        self.p.validate(self.p.TOOLS["save_document"]["inputSchema"],{})
class UndoAfterSave(unittest.TestCase):
    def test_undoing_a_saved_edit_counts_as_unsaved(self):
        """Cinema 4D itself reports no changes here, and the project could be closed without the difference."""
        p,c4d=load();p.WRITE=True;doc=c4d.document
        p.change(doc,None,lambda:None);doc.changed=False
        p.dispatch("undo",{});self.assertTrue(doc.changed)
if __name__=="__main__":unittest.main()
