"""Working on a plugin: unsaved projects, stale plugins, a normal restart and single plugin commands."""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
from fake_c4d import load
import restart, server

class Registered:
    """An entry of Cinema 4D's plugin list."""
    def __init__(self,pid,name,file=""):self.pid=pid;self.name=name;self.file=str(file)
    def GetID(self):return self.pid
    def GetName(self):return self.name
    def GetFilename(self):return self.file
class Project:
    def __init__(self,path="",changed=False,name=None):
        self.folder=str(Path(path).parent) if path else "";self.name=name or (Path(path).name if path else "Untitled 1");self.changed=changed;self.saves=True
    def GetDocumentName(self):return self.name
    def GetDocumentPath(self):return self.folder
    def GetChanged(self):return self.changed

class Base(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=load();folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup)
        self.root=Path(folder.name).resolve();self.p.STATE_DIR=self.root/"state";self.plugins=self.root/"plugins";self.plugins.mkdir()
        self.p.plugin_roots=lambda:[self.plugins];self.p.WRITE=True
        self.registered=[];self.kinds=[]
        def listed(kind,sort):self.kinds.append(kind);return list(self.registered)
        self.c4d.plugins.FilterPluginList=listed
        self.asked=[];self.yes=True
        self.c4d.gui.QuestionDialog=lambda text:self.asked.append(text) or self.yes
        self.c4d.gui.MessageDialog=lambda text,kind=None:self.asked.append(text)
    def file(self,name,text="x"):
        path=self.plugins/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text);return path

class Status(Base):
    def status(self,**p):return self.p.dispatch("get_plugin_status",p)
    def state(self,name):return next(x for x in self.status()["plugins"] if x["name"]==name)
    def begin(self):self.p.PLUGIN_FILES=self.p.plugin_files()
    def test_open_projects_say_whether_they_are_saved_and_where(self):
        a,b=Project("/work/can.c4d",True),Project();self.p.docs=lambda:[a,b];self.p.active=lambda:a;self.p.handle=lambda d:d.name
        self.assertEqual(self.p.dispatch("list_documents",{}),[{"id":"can.c4d","name":"can.c4d","active":True,"unsaved_changes":True,"path":"/work/can.c4d"},{"id":"Untitled 1","name":"Untitled 1","active":False,"unsaved_changes":False,"path":None}])
    def test_untouched_plugins_need_no_restart(self):
        self.file("Drops/Drops.pyp");self.begin();answer=self.status()
        self.assertFalse(answer["restart_needed"]);self.assertEqual(answer["plugins"][0]["state"],"current")
    def test_changed_code_asks_for_a_restart_and_names_the_files(self):
        self.file("Drops/Drops.pyp");self.file("Drops/core/graph.py","one");self.file("Other/Other.pyp");self.begin()
        self.file("Drops/core/graph.py","two");found=self.state("Drops")
        self.assertEqual((found["state"],found["files"]),("changed_on_disk",["core/graph.py"]))
        self.assertEqual(self.state("Other")["state"],"current");self.assertTrue(self.status()["restart_needed"])
    def test_same_content_copied_again_is_not_a_change(self):
        path=self.file("Drops/Drops.pyp");self.begin();os.utime(path,(1,1));self.assertEqual(self.state("Drops")["state"],"current")
    def test_new_and_removed_plugins(self):
        old=self.file("Old/Old.pyp");self.begin();old.unlink();self.file("New/New.pyp")
        self.assertEqual((self.state("New")["state"],self.state("Old")["state"]),("new_on_disk","removed"))
    def test_settings_caches_and_plain_folders_do_not_count(self):
        self.file("Drops/Drops.pyp");self.begin()
        self.file("Drops/settings.json");self.file("Drops/__pycache__/x.py");self.file("Notes/read.txt");self.file("Scripts/tool.py");self.file(".hidden/a.py")
        self.assertEqual([x["name"] for x in self.status()["plugins"]],["Drops"]);self.assertFalse(self.status()["restart_needed"])
    def test_shows_what_cinema_has_loaded_from_a_folder(self):
        code=self.file("Drops/Drops.pyp");self.registered=[Registered(7,"Drops",code),Registered(8,"Cube")];self.begin()
        self.assertEqual(self.state("Drops")["registered"],["Drops"])
    def test_folder_that_failed_to_load_shows_nothing_registered(self):
        self.file("Drops/Drops.pyp");self.begin();self.assertEqual(self.state("Drops")["registered"],[])
    def test_query_narrows_the_list_but_not_the_restart_answer(self):
        self.file("Drops/Drops.pyp","1");self.file("Other/Other.pyp");self.begin();self.file("Drops/Drops.pyp","2")
        answer=self.status(query="oth");self.assertEqual([x["name"] for x in answer["plugins"]],["Other"]);self.assertTrue(answer["restart_needed"])
    def test_unknown_start_is_said_instead_of_guessed(self):
        self.file("Drops/Drops.pyp");self.p.PLUGIN_FILES=None
        with self.assertRaisesRegex(RuntimeError,"still being read"):self.status()
    def test_first_record_survives_a_reload_of_the_python_plugins(self):
        self.file("Drops/Drops.pyp","1")
        with mock.patch.object(sys,"moosh_mcp_plugin_files",None,create=True):
            self.p.remember_plugins();self.file("Drops/Drops.pyp","2");again,fake=load();again.plugin_roots=self.p.plugin_roots;fake.plugins.FilterPluginList=lambda *a:[]
            again.remember_plugins();self.assertEqual(again.plugin_status("")["plugins"][0]["state"],"changed_on_disk")

class Commands(Base):
    def setUp(self):
        super().setUp();self.code=self.file("Drops/Drops.pyp");self.called=[];self.enabled=True
        self.registered=[Registered(11,"Drops: Recalculate",self.code),Registered(12,"Drops: Create",self.code),Registered(5,"Save","")]
        self.c4d.IsCommandEnabled=lambda i:self.enabled;self.c4d.CallCommand=lambda i:self.called.append(i) or True
    def run_it(self,command):return self.p.dispatch("run_plugin_command",{"command":command})
    def test_runs_by_name_or_number_after_one_question_for_the_plugin(self):
        self.assertEqual(self.run_it("drops: recalculate")["command_id"],11);self.run_it(12)
        self.assertEqual(self.called,[11,12]);self.assertEqual(len(self.asked),1)
        self.assertIn("Drops",self.asked[0]);self.assertIn("Recalculate",self.asked[0])
    def test_refusal_runs_nothing(self):
        self.yes=False
        with self.assertRaisesRegex(PermissionError,"did not allow"):self.run_it(11)
        self.assertEqual(self.called,[])
    def test_cinemas_own_commands_stay_closed(self):
        for command in (5,"Save"):
            with self.assertRaisesRegex(ValueError,"No command"):self.run_it(command)
        self.assertEqual((self.called,self.asked),([],[]))
    def test_moosh_cannot_press_its_own_permission_buttons(self):
        own=Path(self.p.__file__).resolve();self.p.plugin_roots=lambda:[own.parent.parent];self.registered=[Registered(self.p.PYTHON_ID,"Moosh MCP: Toggle Full Python Console",own)]
        with self.assertRaisesRegex(ValueError,"No command"):self.run_it(self.p.PYTHON_ID)
        self.assertEqual((self.called,self.asked),([],[]))
    def test_unclear_and_unavailable_commands(self):
        self.registered.append(Registered(13,"Drops: Create",self.code))
        with self.assertRaisesRegex(ValueError,"12, 13"):self.run_it("Drops: Create")
        self.enabled=False
        with self.assertRaisesRegex(ValueError,"not available"):self.run_it(11)
        self.assertEqual(self.asked,[])
    def test_unknown_name_suggests_what_exists(self):
        with self.assertRaisesRegex(ValueError,"Drops: Recalculate"):self.run_it("Recalculate drops")
    def test_permission_ends_with_the_bridge(self):
        self.run_it(11);self.p.STATE_FILE=self.root/"none";self.p.stop();self.p.WRITE=True;self.run_it(11);self.assertEqual(len(self.asked),2)
    def test_read_only_never_runs_or_asks(self):
        self.p.WRITE=False
        with self.assertRaises(PermissionError):self.run_it(11)
        self.assertEqual((self.called,self.asked),([],[]))
    def test_list_shows_only_commands_of_installed_plugins(self):
        rows=self.p.dispatch("list_plugins",{"type":"command"})
        self.assertEqual(rows,[{"name":"Drops: Create","id":12,"plugin":"Drops"},{"name":"Drops: Recalculate","id":11,"plugin":"Drops"}])
    def test_only_full_profile_may_run_commands(self):
        for profile in ("inspect","model","render"):self.assertNotIn("run_plugin_command",self.p.permitted_tools(profile))

class Restart(Base):
    def setUp(self):
        super().setUp();self.can=self.root/"can.c4d";self.can.write_text("c4d");self.projects=[Project(self.can)];self.p.docs=lambda:list(self.projects)
        self.c4d.documents.GetActiveDocument=lambda:self.projects[0];self.c4d.documents.SetActiveDocument=lambda d:None
        self.restarts=0
        def restart_me():self.restarts+=1;return True
        self.c4d.RestartMe=restart_me;self.opened=[]
        self.load=lambda path:self.opened.append(path) or Project(path)
        self.c4d.documents.LoadDocument=lambda path,flags,thread:self.load(path)
        self.c4d.documents.InsertBaseDocument=self.projects.append;self.c4d.documents.KillDocument=self.projects.remove
        self.note=self.p.STATE_DIR/"reopen.json"
    def ask(self,**p):return self.p.dispatch("restart_cinema4d",p)
    def test_answers_first_and_restarts_a_moment_later(self):
        answer=self.ask(reason="Load the new Drops")
        self.assertTrue(answer["restarting"]);self.assertEqual(answer["reopens"],[str(self.can)]);self.assertEqual(self.restarts,0)
        self.assertIn("Load the new Drops",self.asked[0])
        self.p.restart_step();self.assertEqual(self.restarts,0)
        self.p.RESTART_AT=time.monotonic()-1;self.p.restart_step();self.assertEqual(self.restarts,1)
        self.p.restart_step();self.assertEqual(self.restarts,1)
    def test_no_means_no(self):
        self.yes=False;answer=self.ask();self.assertFalse(answer["restarting"]);self.assertIsNone(self.p.RESTART_AT);self.assertFalse(self.note.exists())
    def test_project_without_a_file_is_reported(self):
        self.projects.append(Project(changed=True));self.c4d.gui.MessageDialog=lambda *a:self.c4d.GEMB_R_NO
        answer=self.ask();self.assertEqual(answer["not_reopened"],["Untitled 1"])
    def test_untouched_empty_project_is_not_worth_a_word(self):
        self.projects.append(Project());self.assertEqual(self.ask()["not_reopened"],[])
    def test_empty_project_of_the_new_start_makes_room(self):
        self.ask();empty=Project();used=Project(changed=True,name="Untitled 2");self.projects[:]=[empty,used]
        self.p.reopen_projects();self.assertEqual([d.name for d in self.projects],["Untitled 2","can.c4d"])
    def test_no_new_call_is_accepted_while_it_closes(self):
        self.ask()
        with self.assertRaisesRegex(RuntimeError,"restarting"):self.p.submit("ping",{},"request-1")
    def test_refused_restart_frees_the_bridge_again(self):
        self.ask();self.c4d.RestartMe=lambda:False;self.p.RESTART_AT=time.monotonic()-1;self.p.restart_step()
        self.assertFalse(self.note.exists());self.assertIsNone(self.p.RESTART_AT);self.assertIn("by hand",self.asked[-1])
    def test_bridge_works_again_when_cinema_did_not_close_after_all(self):
        """The person can still cancel in a question of Cinema 4D itself."""
        self.ask();self.p.RESTART_AT=time.monotonic()-1;self.p.restart_step();self.p.restart_step()
        with self.assertRaisesRegex(RuntimeError,"restarting"):self.p.submit("ping",{},"request-1")
        self.p.CLOSING=time.monotonic()-self.p.CLOSE_SECONDS-1;self.p.restart_step()
        self.p.submit("ping",{},"request-1");self.assertFalse(self.note.exists());self.assertEqual(self.restarts,1)
    def test_next_start_opens_the_projects_once(self):
        other=self.root/"b.c4d";other.write_text("c4d");self.projects.append(Project(other));self.ask()
        self.assertEqual(self.p.reopen_projects(),[str(other),str(self.can)])   # the front one last
        self.assertEqual(self.opened,[str(other),str(self.can)]);self.assertFalse(self.note.exists());self.assertEqual(self.p.reopen_projects(),[])
    def test_old_or_damaged_notes_open_nothing(self):
        self.ask();data=json.loads(self.note.read_text());data["written"]-=3600;self.note.write_text(json.dumps(data));self.assertEqual(self.p.reopen_projects(),[])
        for text in ("{","[]",json.dumps({"written":time.time(),"projects":["relative.c4d",str(self.root/"gone.c4d"),str(self.file("run.pyp")),5]})):
            self.note.write_text(text);self.assertEqual(self.p.reopen_projects(),[])
        self.assertEqual(self.opened,[])
    def test_note_is_gone_before_a_project_is_read(self):
        """A project that crashes Cinema 4D must not be opened again and again."""
        self.ask();seen=[];self.load=lambda path:seen.append(self.note.exists());self.p.reopen_projects();self.assertEqual(seen,[False])
    def test_update_restart_also_brings_the_projects_back(self):
        self.p.UPDATE.update(state="updated",restart_asked=False);self.assertTrue(self.p.offer_restart());self.assertEqual(self.p.reopen_projects(),[str(self.can)])

class Adapter(unittest.TestCase):
    def setUp(self):
        self.now=0.0;self.answers=[]
        folder=tempfile.TemporaryDirectory();self.addCleanup(folder.cleanup);self.state=Path(folder.name)
        def sleep(s):self.now+=s
        for target,name,value in ((restart,"time",mock.Mock(monotonic=lambda:self.now,sleep=sleep,time=time.time)),(restart,"STATE",self.state)):
            p=mock.patch.object(target,name,value);p.start();self.addCleanup(p.stop)
    def call(self,name,args,rid=None,timeout=12):
        value=self.answers.pop(0) if len(self.answers)>1 else self.answers[0]
        if isinstance(value,Exception):raise value
        return value
    def test_waits_for_a_new_session(self):
        self.answers=[{"session_id":"old"},server.Closed("closed"),{"session_id":"new"}]
        self.assertTrue(restart.wait_new_session(self.call,"old"))
    def test_gives_up_when_it_does_not_come_back(self):
        self.answers=[server.Closed("closed")];self.assertFalse(restart.wait_new_session(self.call,"old"));self.assertGreaterEqual(self.now,restart.OPEN_SECONDS)
    def test_refusal_is_passed_on_without_waiting(self):
        with mock.patch.object(server,"invoke",lambda name,*a,**k:{"session_id":"old"} if name=="ping" else {"restarting":False,"reason":"no"}),mock.patch.object(restart,"wait_new_session",side_effect=AssertionError):
            self.assertEqual(server.restart_normally({},None,None),{"restarting":False,"reason":"no"})
    def test_reports_the_projects_after_the_restart(self):
        replies={"ping":{"session_id":"old"},"restart_cinema4d":{"restarting":True,"reopens":["/a.c4d"],"not_reopened":[]},"list_documents":[{"name":"a.c4d"}]}
        with mock.patch.object(server,"invoke",lambda name,*a,**k:replies[name]),mock.patch.object(restart,"wait_new_session",lambda *a:True):
            result=server.restart_normally({},None,None)
        self.assertTrue(result["restarted"]);self.assertEqual(result["documents"],[{"name":"a.c4d"}])
    def test_another_call_does_not_open_a_second_cinema_meanwhile(self):
        (self.state/"reopen.json").write_text("{}");self.answers=[server.Closed("closed")];opened=[]
        with mock.patch.object(restart,"processes",lambda:[]),mock.patch.object(restart,"reopen",opened.append),mock.patch.object(restart,"find_app",lambda:"/app"):
            with self.assertRaises(RuntimeError):restart.open_closed(self.call)
            self.assertEqual(opened,[])
            os.utime(self.state/"reopen.json",(1,1))
            with self.assertRaises(RuntimeError):restart.open_closed(self.call)
            self.assertEqual(opened,["/app"])

if __name__=="__main__":unittest.main()
