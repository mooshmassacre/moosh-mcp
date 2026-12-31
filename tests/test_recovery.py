"""Recovery from a frozen render without a question. No test touches a real Cinema 4D or shows a dialog."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path[:0]=[str(Path(__file__).resolve().parent),str(Path(__file__).resolve().parents[1])]
import client_config, fake_c4d, restart, server
from test_force_restart import APP, Flow
Silent=server.Busy

class Alone(Flow):
    """The same program flow, with the switch on and copies of the projects at hand."""
    def setUp(self):
        super().setUp();self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        p=mock.patch.object(restart,"STATE",Path(self.temp.name));p.start();self.addCleanup(p.stop);restart.heard();restart.time.time=lambda:1000.0
        self.note={"pid":10,"written":1,"projects":[{"copy":"/x/0.c4d","folder":"/work","name":"can.c4d"}]};self.write()
        self.renders=[];plain=self.ping;self.state=True;self.used=0.0
        for name,value in dict(frozen=lambda pid:self.state,cpu=lambda pid:self.used).items():
            p=mock.patch.object(restart,name,value);p.start();self.addCleanup(p.stop)
        def ping(name,args,rid=None,timeout=12):
            if name=="list_jobs":return {"active_calls":[],"renders":self.renders}
            return plain(name,args,rid,timeout)
        self.ping=ping
    def write(self):(restart.STATE/"recovery.json").write_text(json.dumps(self.note))
    def again(self):
        r=self.run_it()
        for _ in range(20):
            if not r.get("waiting"):return r
            r=self.run_it()
        return r
for name in [n for n in dir(Flow) if n.startswith("test_")]:setattr(Alone,name,None)   # only its own tests

class FrozenRender(Alone):
    def test_restarts_without_a_question_after_a_long_silence(self):
        first=self.run_it();self.assertTrue(first["waiting"]);self.untouched()
        result=self.again();self.assertTrue(result["restarted"]);self.assertEqual(self.asked,[]);self.assertEqual(self.killed,[10])
        self.assertGreaterEqual(self.now,restart.ALONE_SECONDS)
        self.assertEqual(json.loads((restart.STATE/"reopen.json").read_text())["projects"],self.note["projects"])
    def test_an_answer_in_between_starts_the_wait_again(self):
        self.run_it();restart.heard();before=self.now
        self.again();self.assertGreaterEqual(self.now-before,restart.ALONE_SECONDS)
    def test_without_copies_the_person_decides(self):
        (restart.STATE/"recovery.json").unlink();self.choice=False
        self.assertFalse(self.run_it()["restarted"]);self.assertEqual(len(self.asked),1);self.untouched()
    def test_copies_of_another_program_do_not_count(self):
        self.note["pid"]=99;self.write();self.choice=False;self.run_it();self.assertEqual(len(self.asked),1);self.untouched()
    def test_damaged_note_does_not_count(self):
        for text in ("","[]",'{"pid":10}','{"pid":10,"projects":3}'):
            (restart.STATE/"recovery.json").write_text(text);self.choice=False;self.asked.clear();self.run_it();self.assertEqual(len(self.asked),1,text)

    def test_program_that_only_waits_for_an_answer_is_not_ended_alone(self):
        for self.state in (False,None):
            self.choice=False;self.asked.clear();self.again();self.assertEqual(len(self.asked),1,self.state);self.untouched()

class Watch(Alone):
    """Nobody calls a tool: the adapter looks by itself while a render runs."""
    def look(self,seconds):
        watch=restart.Watch(self.ping,(Silent,));end=self.now+seconds;result=None
        while self.now<end and not result:self.now+=restart.WATCH_SECONDS;result=watch.look()
        return result
    def test_frozen_render_comes_back_without_any_call(self):
        result=self.look(700);self.assertTrue(result["restarted"]);self.assertEqual((self.killed,self.asked),([10],[]))
        self.assertGreaterEqual(self.now,restart.ALONE_SECONDS)
    def test_working_program_gets_more_time(self):
        plain=restart.cpu
        with mock.patch.object(restart,"cpu",lambda pid:self.now):self.assertIsNone(self.look(restart.BUSY_SECONDS-60));self.untouched()
    def test_new_frames_count_as_life(self):
        folder=restart.STATE/"out";folder.mkdir();frame=folder/"frame0001.png";frame.write_text("x");self.note["directories"]=[str(folder)];self.write()
        import os as o
        watch=restart.Watch(self.ping,(Silent,))
        for i in range(90):self.now+=10;frame.write_text("x"*(i+1));o.utime(frame,(i,i));self.assertIsNone(watch.look())
        self.untouched()
    def test_nothing_happens_without_a_render_or_an_unclear_state(self):
        (restart.STATE/"recovery.json").unlink();self.assertIsNone(self.look(2000));self.write()
        for self.state in (False,None):self.assertIsNone(self.look(2000))
        self.assertEqual(self.asked,[]);self.untouched()
    def test_copies_that_vanish_never_lead_to_a_question(self):
        with mock.patch.object(restart,"copies",lambda pid:None):self.look(2000)
        self.assertEqual(self.asked,[]);self.untouched()
    def test_second_adapter_stays_out(self):
        (restart.STATE/"recovering").write_text("x");real=(restart.STATE/"recovering").stat().st_mtime
        with mock.patch.object(restart.time,"time",lambda:real+5):self.assertIsNone(self.look(2000))
        self.untouched()
    def test_crash_leaves_the_projects_for_the_next_start(self):
        self.running=[];self.look(20);self.assertEqual(json.loads((restart.STATE/"reopen.json").read_text())["projects"],self.note["projects"]);self.assertFalse((restart.STATE/"recovery.json").exists());self.untouched()

class StuckRender(Alone):
    def setUp(self):
        super().setUp();self.answers=[{"session_id":"a"}]*50
    def stuck(self,seconds,state="progress"):self.renders=[{"job_id":"j","state":state,"mode":"start_queued_render","stop_ignored_seconds":seconds}]
    def test_render_that_ignores_the_stop_is_enough(self):
        self.stuck(90);result=self.run_it();self.assertTrue(result["restarted"]);self.assertEqual((self.asked,self.killed),([],[10]))
    def test_short_wait_or_finished_render_is_refused(self):
        for seconds,state in ((20,"progress"),(90,"stopped")):
            self.stuck(seconds,state)
            with self.assertRaisesRegex(RuntimeError,"is responding"):self.run_it()
        self.untouched()
    def test_without_the_switch_the_person_is_asked_about_the_render(self):
        (restart.STATE/"recovery.json").unlink();self.stuck(90);self.choice=False
        self.assertFalse(self.run_it()["restarted"]);self.assertIn("render",self.asked[0]);self.untouched()

class Doc:
    def __init__(self,name,folder="",changed=True):self.name,self.folder,self.changed,self.dirty=name,folder,changed,1
    def GetDocumentName(self):return self.name
    def SetDocumentName(self,v):self.name=v
    def GetDocumentPath(self):return self.folder
    def SetDocumentPath(self,v):self.folder=v
    def GetChanged(self):return self.changed
    def SetChanged(self):self.changed=True
    def GetDirty(self,*_):return self.dirty
    def GetClone(self,*_):return Doc(self.name,self.folder,self.changed)

class Copies(unittest.TestCase):
    def setUp(self):
        self.p,self.c4d=fake_c4d.load();self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.p.STATE_DIR=Path(self.temp.name)/"state";self.saved=[]
        def save(doc,path,*_):Path(path).write_text(doc.name);self.saved.append(doc.name);return True
        self.c4d.documents.SaveDocument=save
        self.saved_file=Path(self.temp.name)/"kept.c4d";self.saved_file.write_text("x")
        self.all=[Doc("can.c4d","/work"),Doc("kept.c4d",self.temp.name,False),Doc("Untitled 1","",False)]
        self.p.docs=lambda:self.all;self.c4d.documents.GetActiveDocument=lambda:self.all[0]
        self.note=self.p.STATE_DIR/"recovery.json"
    def test_switch_is_on_until_the_person_turns_it_off(self):
        self.assertTrue(self.p.recovery());self.assertFalse(self.p.recovery(False));self.p.keep_copies();self.assertEqual(self.saved,[]);self.assertFalse(self.note.exists())
        self.assertTrue(self.p.recovery(True))
    def test_stopping_the_bridge_ends_the_recovery(self):
        self.p.keep_copies();self.assertTrue(self.note.exists());self.p.stop();self.assertFalse(self.note.exists())
    def test_note_names_the_folder_of_the_render(self):
        self.p.RENDER_JOBS['j']={'state':'progress','directory':'/out'};self.p.keep_copies();self.assertEqual(json.loads(self.note.read_text())['directories'],['/out'])
    def test_changed_projects_are_copied_and_saved_ones_only_noted(self):
        self.p.recovery(True);self.p.keep_copies();data=json.loads(self.note.read_text())
        self.assertEqual(data["pid"],os.getpid());self.assertEqual(self.saved,["can.c4d"])
        kept,can=data["projects"];self.assertEqual(kept,str(self.saved_file));self.assertEqual((can["name"],can["folder"]),("can.c4d","/work"));self.assertTrue(Path(can["copy"]).is_file())
    def test_unchanged_project_is_not_copied_twice(self):
        self.p.recovery(True);self.p.keep_copies();self.p.keep_copies();self.assertEqual(len(self.saved),1)
        self.all[0].dirty=2;self.p.keep_copies();self.assertEqual(len(self.saved),2)
    def test_failed_copy_leaves_no_note(self):
        self.p.recovery(True);self.p.keep_copies();self.all[0].dirty=3;self.c4d.documents.SaveDocument=lambda *_:False
        self.p.keep_copies();self.assertFalse(self.note.exists())
    def test_copies_of_an_earlier_program_go_after_a_week(self):
        folder=self.p.STATE_DIR/"recovery";folder.mkdir(parents=True);import time as t
        for name,days in (("0123456789ab.c4d",8),("ba9876543210.c4d",6),("mine.c4d",30)):(folder/name).write_text("x");os.utime(folder/name,(t.time()-days*86400,)*2)
        with mock.patch.object(self.p.time,"time",t.time):self.p.keep_copies()
        self.assertEqual({f.name for f in folder.iterdir()}&{"0123456789ab.c4d","ba9876543210.c4d","mine.c4d"},{"ba9876543210.c4d","mine.c4d"})
    def test_note_goes_when_no_render_runs(self):
        self.p.recovery(True);self.p.keep_copies();self.p.watch_recovery();self.assertFalse(self.note.exists())
    def test_copy_opens_as_the_project_it_came_from(self):
        self.p.recovery(True);self.p.keep_copies();projects=json.loads(self.note.read_text())["projects"];opened=[]
        import time
        (self.p.STATE_DIR/"reopen.json").write_text(json.dumps({"written":time.time(),"projects":projects[1:]}))
        self.c4d.documents.LoadDocument=lambda path,*_:Doc("0.c4d","/state",False);self.c4d.documents.InsertBaseDocument=opened.append;self.c4d.documents.SetActiveDocument=lambda d:None
        self.all.clear();self.p.reopen_projects();d=opened[0];self.assertEqual((d.name,d.folder,d.changed),("can.c4d","/work",True))

class Connection(unittest.TestCase):
    def test_running_bridge_writes_a_lost_connection_file_again(self):
        p,_=fake_c4d.load();p.TOKEN="t"*43;p.keep_connection();self.assertFalse(p.STATE_FILE.exists())   # the bridge is off
        p.HTTP=object();p.keep_connection();self.assertEqual(json.loads(p.STATE_FILE.read_text())["token"],p.TOKEN)
        before=p.STATE_FILE.stat().st_mtime_ns;p.keep_connection();self.assertEqual(p.STATE_FILE.stat().st_mtime_ns,before)
    def test_tests_never_use_the_real_folder(self):
        p,_=fake_c4d.load();self.assertNotIn(Path.home()/".moosh-c4d-mcp",(p.STATE_DIR,p.STATE_FILE.parent))

class Registered:
    def __init__(self,i,name):self.i,self.name,self.on=i,name,True
    def GetID(self):return self.i
    def GetName(self):return self.name
    def __getitem__(self,k):return self.on
    def __setitem__(self,k,v):self.on=v
class Native(unittest.TestCase):
    """The MCP server that comes with Cinema 4D gives way, through its own command."""
    def setUp(self):
        self.p,self.c4d=fake_c4d.load();self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);root=Path(self.temp.name);self.p.STATE_DIR=root/"state"
        self.folder=root/"resource/mxn_plugins/mcp_adapter"
        for lang,name in (("en-US","Stop MCP Server"),("pt-BR","Parar servidor MCP")):
            d=self.folder/f"res/strings_{lang}";d.mkdir(parents=True);(d/"c4d_strings.str").write_text(f'STRINGTABLE\n{{\n\tIDS_MCPADAPTER_PREFS_NAME\t\t"MCP";\n\tIDS_MCPADAPTER_CMD_DISABLE_NAME\t\t"{name}";\n}}',encoding="utf-8")
        self.page=Registered(5,"MCP");self.commands=[Registered(7,"Parar servidor MCP"),Registered(8,"Cube")];self.called=[]
        self.c4d.PLUGINTYPE_PREFS,self.c4d.PLUGINTYPE_COMMAND=901,902
        self.c4d.plugins.FilterPluginList=lambda kind,_:{901:[self.page] if self.page else [],902:self.commands}[kind]
        self.c4d.storage.GeGetStartupPath=lambda:str(root);self.c4d.IsCommandEnabled=lambda i:True
        def call(i):self.called.append(i);self.page.on=False
        self.c4d.CallCommand=call
    def test_running_server_is_stopped_in_any_language(self):
        self.assertEqual(self.p.take_over(),"stopped");self.assertEqual(self.called,[7]);self.assertEqual(self.p.take_over(),"off");self.assertEqual(self.called,[7])
    def test_command_without_effect_falls_back_to_the_option(self):
        self.c4d.CallCommand=self.called.append;self.assertEqual(self.p.take_over(),"stopped");self.assertFalse(self.page.on)
    def test_absent_or_unloaded_server_is_left_alone(self):
        self.commands=[];self.page=None;self.assertEqual(self.p.take_over(),"off");self.assertEqual(self.called,[])
        import shutil;shutil.rmtree(self.folder);self.assertEqual(self.p.take_over(),"absent")
    def test_unclear_commands_are_not_pressed(self):
        self.commands.append(Registered(9,"Stop MCP Server"));self.page.on=True;self.p.take_over();self.assertEqual(self.called,[]);self.assertFalse(self.page.on)

RELAY=["/Applications/Maxon Cinema 4D 2027/resource/mxn_plugins/mcp_adapter/scripts/stdio_relay.py","http://127.0.0.1:1/mcp"]
class Clients(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name);(self.root/"server.py").write_text("");self.ours=client_config.entry(sys.executable,self.root)
    def run_it(self,client,path):return client_config.take_over(client,sys.executable,self.root,path)
    def test_native_entry_goes_and_the_rest_stays(self):
        path=self.root/"c.json";data={"theme":"x","mcpServers":{"moosh-mcp":self.ours,"cinema4d":{"command":"python","args":RELAY},"other":{"command":"o","args":[]}}};path.write_text(json.dumps(data))
        out=self.run_it("claude-desktop",path);self.assertEqual(out["removed"],["cinema4d"]);self.assertEqual(json.loads(Path(out["backup"]).read_text()),data)
        del data["mcpServers"]["cinema4d"];self.assertEqual(json.loads(path.read_text()),data);self.assertEqual(self.run_it("claude-desktop",path)["removed"],[])
    def test_client_without_ours_keeps_the_native_one(self):
        path=self.root/"c.json";text=json.dumps({"mcpServers":{"cinema4d":{"command":"python","args":RELAY}}});path.write_text(text)
        self.assertEqual(self.run_it("claude-code",path)["removed"],[]);self.assertEqual(path.read_text(),text)
    def test_codex_table(self):
        path=self.root/"c.toml";path.write_text('model="x"\n\n'+client_config.toml_snippet(self.ours)+f'\n[mcp_servers.cinema4d]\ncommand = "python"\nargs = {json.dumps(RELAY)}\n\n[other]\na=1\n')
        self.assertEqual(self.run_it("codex",path)["removed"],["cinema4d"]);self.assertEqual(path.read_text().count("stdio_relay"),0);self.assertIn("[other]",path.read_text());self.assertIn("moosh-mcp",path.read_text())
    def test_missing_file_is_not_created(self):
        path=self.root/"none.json";self.assertEqual(self.run_it("claude-code",path)["removed"],[]);self.assertFalse(path.exists())

if __name__=="__main__":unittest.main()
